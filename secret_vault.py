"""
Secret Vault PRO V8 - خزنة ملفات مشفّرة متخفّية على شكل آلة حاسبة.
تطوير: مهند سات لنك
"""
import ast
import io
import operator as op
import os
import queue
import sys
import threading
import time
import traceback
from datetime import datetime

import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog

import customtkinter as ctk
from PIL import Image, ImageOps, ImageTk

import vault_core as vc

try:
    from tkinterdnd2 import TkinterDnD, DND_FILES
    DND_AVAILABLE = True
except Exception:
    DND_AVAILABLE = False

def _use_bundled_vlc():
    """استخدام نسخة VLC المضمّنة داخل البرنامج، فلا يحتاج المستخدم تثبيت VLC."""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    vlc_dir = os.path.join(base, "vlc")
    lib = os.path.join(vlc_dir, "libvlc.dll")
    if os.name != "nt" or not os.path.exists(lib):
        return
    plugins = os.path.join(vlc_dir, "plugins")
    os.environ["PYTHON_VLC_LIB_PATH"] = lib
    os.environ["PYTHON_VLC_MODULE_PATH"] = plugins
    os.environ["VLC_PLUGIN_PATH"] = plugins
    os.environ["PATH"] = vlc_dir + os.pathsep + os.environ.get("PATH", "")
    try:
        os.add_dll_directory(vlc_dir)
    except Exception:
        pass


_use_bundled_vlc()

try:
    import vlc
    VLC_AVAILABLE = True
except Exception:          # المكتبة أو برنامج VLC نفسه غير مثبت
    VLC_AVAILABLE = False

try:
    import cv2
    CV2_AVAILABLE = True
except Exception:
    CV2_AVAILABLE = False

if getattr(sys, "frozen", False):
    BASE_DIR = os.path.dirname(sys.executable)
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))

APP_USER_MODEL_ID = "CalcLite.Calculator.8"
WINDOW_TITLE = "Calculator"   # العنوان يبقى "حاسبة" دائماً حتى داخل الخزنة
MAX_ROWS = 400

ROW_COLOR = "#222222"
ROW_SELECTED = "#2980b9"
ACCENT = "#3498db"

CATEGORY_LABELS = [("📁 الملفات", "Files"), ("🖼 الصور", "Images"), ("🎬 الفيديو", "Videos"), ("🎵 الصوت", "Audio")]
CATEGORY_ICONS = {"Files": "📄", "Images": "🖼", "Videos": "🎬", "Audio": "🎵"}
SORT_OPTIONS = {"الأحدث": "newest", "الاسم": "name", "الحجم": "size"}
AUTOLOCK_OPTIONS = {"معطّل": 0, "1 دقيقة": 1, "2 دقيقة": 2, "5 دقائق": 5, "10 دقائق": 10, "30 دقيقة": 30}


def resource_path(rel: str) -> str:
    """مسار الملفات المرفقة (يعمل مع PyInstaller --onefile)."""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, rel)


# ================= حاسبة آمنة (بدل eval) =================
_OPS = {ast.Add: op.add, ast.Sub: op.sub, ast.Mult: op.mul, ast.Div: op.truediv,
        ast.USub: op.neg, ast.UAdd: op.pos}


def safe_eval(expr: str):
    expr = expr.replace("×", "*").replace("÷", "/").replace("−", "-").replace("%", "/100")
    if len(expr) > 200:
        raise ValueError("expression too long")

    def ev(n):
        if isinstance(n, ast.Constant) and type(n.value) in (int, float):
            return n.value
        if isinstance(n, ast.BinOp) and type(n.op) in _OPS:
            return _OPS[type(n.op)](ev(n.left), ev(n.right))
        if isinstance(n, ast.UnaryOp) and type(n.op) in _OPS:
            return _OPS[type(n.op)](ev(n.operand))
        raise ValueError("not allowed")

    return ev(ast.parse(expr, mode="eval").body)


def format_number(val) -> str:
    if isinstance(val, float):
        if val.is_integer() and abs(val) < 1e15:
            return str(int(val))
        return f"{val:.10g}"
    return str(val)


def looks_like_code(text: str) -> bool:
    """نص بدون عمليات حسابية = محاولة إدخال رمز."""
    return len(text) >= vc.MIN_CODE_LEN and not any(c in text for c in "+-*/×÷−%()")


# ================= عارض الوسائط =================
class MediaViewer(ctk.CTkToplevel):
    def __init__(self, app, vault, ids, idx, category):
        super().__init__(app)
        self.app, self.vault, self.ids, self.idx, self.category = app, vault, list(ids), idx, category
        self.is_media = category in ("Videos", "Audio")
        self.title(WINDOW_TITLE)
        self.geometry("900x640")
        self.minsize(480, 360)
        self.configure(fg_color="#000000")
        app.apply_icon(self)
        self.protocol("WM_DELETE_WINDOW", self.close)

        self._closed = False
        self._token = 0
        self._tick_id = None
        self._resize_id = None
        self._pil = None
        self._photo = None
        self._temp_files = []
        self.is_playing = False
        self.instance = self.player = None
        if self.is_media and VLC_AVAILABLE:
            try:
                self.instance = vlc.Instance("--no-video-title-show", "--quiet")
                self.player = self.instance.media_player_new()
            except Exception:
                self.instance = self.player = None

        self._build()
        for seq, fn in (("<Left>", self.prev_file), ("<Right>", self.next_file),
                        ("<space>", self.toggle_play), ("<Escape>", self.close)):
            self.bind(seq, lambda e, f=fn: f())
        self.after(150, self.load_current)
        self.after(200, self.focus_force)

    # ---------- الواجهة ----------
    def _build(self):
        ctrl = ctk.CTkFrame(self, fg_color="#1a1a1a", corner_radius=0)
        ctrl.pack(side="bottom", fill="x")

        if self.is_media:
            self.slider = ctk.CTkSlider(ctrl, from_=0, to=100, command=self.seek)
            self.slider.set(0)
            self.slider.pack(fill="x", padx=20, pady=(12, 4))
            self.time_label = ctk.CTkLabel(ctrl, text="00:00 / 00:00", text_color="gray", font=("Arial", 11))
            self.time_label.pack()

        btns = ctk.CTkFrame(ctrl, fg_color="transparent")
        btns.pack(pady=6)
        ctk.CTkButton(btns, text="⏮ السابق", width=90, fg_color="#34495e", command=self.prev_file).pack(side="left", padx=8)
        if self.is_media:
            self.play_btn = ctk.CTkButton(btns, text="⏸ إيقاف", width=100, fg_color="#e67e22", command=self.toggle_play)
            self.play_btn.pack(side="left", padx=8)
        ctk.CTkButton(btns, text="التالي ⏭", width=90, fg_color="#34495e", command=self.next_file).pack(side="left", padx=8)

        self.info_label = ctk.CTkLabel(ctrl, text="", text_color="gray", font=("Arial", 12))
        self.info_label.pack(pady=(0, 8))

        self.display = tk.Frame(self, bg="black", highlightthickness=0)
        self.display.pack(fill="both", expand=True)
        self.message = tk.Label(self.display, bg="black", fg="#888888", font=("Arial", 14))
        self.message.place(relx=0.5, rely=0.5, anchor="center")
        if self.category == "Images":
            self.image_label = tk.Label(self.display, bg="black", bd=0)
            self.image_label.place(relx=0.5, rely=0.5, anchor="center")
            self.display.bind("<Configure>", self._on_resize)

    def _set_message(self, text):
        self.message.configure(text=text)
        self.message.place(relx=0.5, rely=0.5, anchor="center")
        self.message.lift()

    # ---------- التحميل ----------
    def load_current(self):
        if self._closed or not self.ids:
            return
        fid = self.ids[self.idx]
        try:
            info = self.vault.info(fid)
        except KeyError:
            self._set_message("الملف لم يعد موجوداً")
            return
        self.info_label.configure(text=f"[{self.idx + 1}/{len(self.ids)}]  {info['name']}")
        self._token += 1
        token = self._token
        if self.player:
            self.player.stop()
            self.is_playing = False

        if self.category == "Images":
            self.image_label.configure(image="")
            self._set_message("⏳ جارٍ فك التشفير...")

            def work():
                img = Image.open(io.BytesIO(self.vault.read_bytes(fid)))
                img = ImageOps.exif_transpose(img)
                img.load()
                return img

            self.app.run_async(work, lambda img: self._show_image(token, img),
                               lambda e: self._load_error(token, e))
        else:
            self._set_message("⏳ جارٍ التحضير...")
            self.app.run_async(lambda: self.vault.decrypt_to_temp(fid),
                               lambda path: self._play(token, path),
                               lambda e: self._load_error(token, e))

    def _load_error(self, token, err):
        if not self._closed and token == self._token:
            self._set_message(f"تعذّر العرض: {err}")

    def _show_image(self, token, img):
        if self._closed or token != self._token:
            return
        self._pil = img
        self.message.configure(text="")
        self._render_image()

    def _on_resize(self, _e=None):
        if self._resize_id:
            self.after_cancel(self._resize_id)
        self._resize_id = self.after(120, self._render_image)

    def _render_image(self):
        self._resize_id = None
        if self._closed or self._pil is None:
            return
        w, h = self.display.winfo_width(), self.display.winfo_height()
        if w < 20 or h < 20:
            w, h = 860, 520
        iw, ih = self._pil.size
        scale = min(w / iw, h / ih, 1.0)          # يحافظ على النسبة ولا يكبّر الصور الصغيرة
        size = (max(1, int(iw * scale)), max(1, int(ih * scale)))
        img = self._pil if self._pil.mode in ("RGB", "RGBA") else self._pil.convert("RGBA")
        self._photo = ImageTk.PhotoImage(img.resize(size, Image.LANCZOS))
        self.image_label.configure(image=self._photo)
        self.image_label.lift()

    def _play(self, token, path):
        self._temp_files.append(path)
        if self._closed or token != self._token:
            return
        name = os.path.basename(path)
        if not self.player:
            try:
                os.startfile(path)  # type: ignore[attr-defined]
                self._set_message("VLC غير مثبت — تم الفتح بالمشغّل الافتراضي\n(الملف المؤقت يُمسح عند القفل)")
            except Exception as e:
                self._set_message(f"تعذّر التشغيل: {e}")
            return
        self.update_idletasks()
        wid = self.display.winfo_id()
        if sys.platform.startswith("win"):
            self.player.set_hwnd(wid)
        elif sys.platform == "darwin":
            self.player.set_nsobject(wid)
        else:
            self.player.set_xwindow(wid)
        self.player.set_media(self.instance.media_new(path))
        self.player.play()
        self.is_playing = True
        self.play_btn.configure(text="⏸ إيقاف")
        if self.category == "Audio":
            self._set_message(f"🎵 {name}")
        else:
            self.message.place_forget()   # أي عنصر فوق إطار الفيديو سيغطي الصورة
        if not self._tick_id:
            self._tick()

    # ---------- التحكم ----------
    def toggle_play(self):
        if not self.player:
            return
        if self.is_playing:
            self.player.pause()
            self.play_btn.configure(text="▶ تشغيل")
        else:
            if self.player.get_state() == vlc.State.Ended:
                self.player.stop()
            self.player.play()
            self.play_btn.configure(text="⏸ إيقاف")
        self.is_playing = not self.is_playing

    def seek(self, value):
        if self.player:
            length = self.player.get_length()
            if length > 0:
                self.player.set_time(int(float(value) / 100.0 * length))

    @staticmethod
    def _fmt(ms):
        s = max(0, int(ms // 1000))
        return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60:02d}:{s % 60:02d}"

    def _tick(self):
        self._tick_id = None
        if self._closed:
            return
        if self.player:
            length, cur = self.player.get_length(), self.player.get_time()
            if length > 0:
                self.slider.set(cur / length * 100)
                self.time_label.configure(text=f"{self._fmt(cur)} / {self._fmt(length)}")
            if self.is_playing:
                self.app.touch()     # المشاهدة تُحسب نشاطاً فلا يُقفل البرنامج أثناءها
                if self.player.get_state() == vlc.State.Ended:
                    self.is_playing = False
                    self.play_btn.configure(text="▶ تشغيل")
        self._tick_id = self.after(500, self._tick)

    def next_file(self):
        if self.idx < len(self.ids) - 1:
            self.idx += 1
            self.load_current()

    def prev_file(self):
        if self.idx > 0:
            self.idx -= 1
            self.load_current()

    def close(self):
        if self._closed:
            return
        self._closed = True
        for aid in (self._tick_id, self._resize_id):
            if aid:
                try:
                    self.after_cancel(aid)
                except Exception:
                    pass
        try:
            if self.player:
                self.player.stop()
                self.player.release()
            if self.instance:
                self.instance.release()
        except Exception:
            pass
        files = list(self._temp_files)
        threading.Thread(target=lambda: [vc.wipe_file(p) for p in files], daemon=True).start()
        self.app.on_viewer_closed(self)
        try:
            self.destroy()
        except Exception:
            pass


# ================= سجل المتطفلين =================
class IntruderWindow(ctk.CTkToplevel):
    def __init__(self, app, entries):
        super().__init__(app)
        self.app = app
        self.title(WINDOW_TITLE)
        self.geometry("520x600")
        app.apply_icon(self)
        self._images = []
        ctk.CTkLabel(self, text="🕵️ سجل محاولات الدخول الخاطئة", font=("Arial", 18, "bold")).pack(pady=12)
        frame = ctk.CTkScrollableFrame(self, fg_color="#181818")
        frame.pack(fill="both", expand=True, padx=12, pady=6)
        if not entries:
            ctk.CTkLabel(frame, text="لم يحاول أحد الدخول حتى الآن ✅", text_color="gray").pack(pady=60)
        for e in entries:
            card = ctk.CTkFrame(frame, fg_color="#222222")
            card.pack(fill="x", padx=6, pady=6)
            ctk.CTkLabel(card, text=f"🕒 {e['time']}   —   المحاولة رقم {e['attempts']}",
                         font=("Arial", 13)).pack(anchor="w", padx=12, pady=(8, 4))
            if e.get("photo"):
                try:
                    img = Image.open(io.BytesIO(e["photo"]))
                    img.thumbnail((440, 330))
                    cimg = ctk.CTkImage(light_image=img, dark_image=img, size=img.size)
                    self._images.append(cimg)
                    ctk.CTkLabel(card, image=cimg, text="").pack(padx=12, pady=(0, 10))
                except Exception:
                    pass
            else:
                ctk.CTkLabel(card, text="(بدون صورة)", text_color="gray").pack(anchor="w", padx=12, pady=(0, 8))
        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.pack(fill="x", pady=10)
        ctk.CTkButton(bar, text="🗑 مسح السجل", fg_color="#c0392b", hover_color="#962d22",
                      command=self.clear).pack(side="left", padx=12)
        ctk.CTkButton(bar, text="إغلاق", command=self.destroy).pack(side="right", padx=12)

    def clear(self):
        if messagebox.askyesno("تأكيد", "مسح سجل المتطفلين بالكامل؟", parent=self):
            self.app.cfg.clear_intruders()
            self.app.cfg.set("intruders_seen", 0)
            self.destroy()


# ================= التطبيق الرئيسي =================
_BASES = (ctk.CTk, TkinterDnD.DnDWrapper) if DND_AVAILABLE else (ctk.CTk,)


class SecretVaultApp(*_BASES):
    def __init__(self):
        super().__init__()
        if DND_AVAILABLE:
            try:
                self.TkdndVersion = TkinterDnD._require(self)
            except Exception:
                pass
        self.cfg = vc.VaultConfig()
        self.mode = ""                 # setup / calc / vault
        self.vault = None
        self.role = ""
        self.master_dek = None
        self.session = 0
        self.viewer = None
        self.busy = False
        self.cancel_event = threading.Event()
        self.last_activity = time.monotonic()
        self._autolock_id = None
        self._search_id = None
        self._ui_queue = queue.Queue()
        self.current_category = "Files"
        self.current_items = []
        self.selected = set()
        self.rows = {}
        self.anchor_idx = None
        self.cat_buttons = {}

        self.title(WINDOW_TITLE)
        self.apply_icon(self)
        self.protocol("WM_DELETE_WINDOW", self.on_exit)

        # روابط ثابتة (كل دالة تتحقق من الوضع الحالي بنفسها)
        self.bind_all("<Any-KeyPress>", self.touch, add="+")
        self.bind_all("<Button>", self.touch, add="+")
        self.bind_all("<Motion>", self.touch, add="+")
        self.bind_all("<F12>", lambda e: self.panic(), add="+")
        self.bind("<Return>", self._on_return)
        self.bind("<KP_Enter>", self._on_return)
        self.bind("<Escape>", lambda e: self.calc_click("C") if self.mode == "calc" else None)
        self.bind("<Delete>", lambda e: self._vault_key(self.delete_selected))
        self.bind("<Control-a>", lambda e: self._vault_key(self.select_all))
        self.bind("<Unmap>", self._on_unmap)

        self.after(50, self._poll_ui_queue)
        threading.Thread(target=vc.wipe_temp, args=(self.cfg.dir,), daemon=True).start()

        if self.cfg.exists():
            self.show_calculator()
        else:
            self.show_first_run_setup()

    # ---------- أدوات عامة ----------
    def apply_icon(self, win):
        ico = resource_path(os.path.join("assets", "calc.ico"))
        png = resource_path(os.path.join("assets", "calc.png"))

        def setit():
            try:
                if os.name == "nt" and os.path.exists(ico):
                    win.iconbitmap(ico)
                elif os.path.exists(png):
                    win.iconphoto(False, tk.PhotoImage(file=png))
            except Exception:
                pass
        setit()
        win.after(300, setit)   # CTkToplevel يستبدل الأيقونة بعد لحظة، نعيدها

    def post(self, cb, *args):
        """تنفيذ دالة على خيط الواجهة من خيط خلفي."""
        self._ui_queue.put((cb, args))

    def run_async(self, fn, on_done=None, on_error=None):
        def worker():
            try:
                res = fn()
            except Exception as e:
                self.post(on_error, e)
            else:
                self.post(on_done, res)
        threading.Thread(target=worker, daemon=True).start()

    def _poll_ui_queue(self):
        try:
            while True:
                cb, args = self._ui_queue.get_nowait()
                if cb:
                    try:
                        cb(*args)
                    except Exception:
                        traceback.print_exc()
        except queue.Empty:
            pass
        self.after(50, self._poll_ui_queue)

    def clear_window(self):
        for w in self.winfo_children():
            if not isinstance(w, tk.Toplevel):
                w.destroy()

    def touch(self, _e=None):
        self.last_activity = time.monotonic()

    def _focus_in_entry(self):
        try:
            return isinstance(self.focus_get(), tk.Entry)
        except Exception:
            return False

    def _vault_key(self, fn):
        if self.mode == "vault" and not self._focus_in_entry():
            fn()

    def _on_return(self, _e=None):
        if self.mode == "calc":
            self.calc_click("=")
        elif self.mode == "setup":
            self.save_setup()

    # ================= الإعداد الأول =================
    def show_first_run_setup(self):
        self.mode = "setup"
        self.clear_window()
        self.geometry("460x560")
        self.resizable(False, False)
        ctk.CTkLabel(self, text="إعداد الخزنة لأول مرة", font=("Arial", 22, "bold")).pack(pady=(25, 6))
        ctk.CTkLabel(self, text="يُفضَّل أن تكون الرموز أرقاماً فقط (4 خانات أو أكثر)\nحتى تُكتب من أزرار الحاسبة ثم تضغط =",
                     text_color="gray").pack(pady=(0, 12))
        self.setup_entries = []
        for ph in ("رمز الخزنة الرئيسية", "تأكيد رمز الخزنة الرئيسية", "رمز خزنة التمويه", "تأكيد رمز خزنة التمويه"):
            e = ctk.CTkEntry(self, placeholder_text=ph, show="*", font=("Arial", 14), height=40)
            e.pack(pady=6, padx=30, fill="x")
            self.setup_entries.append(e)
        legacy = os.path.isdir(os.path.join(BASE_DIR, "Vault_Data_Master"))
        if legacy:
            ctk.CTkLabel(self, text="📦 وُجدت بيانات من النسخة القديمة V7.\nبعد الدخول: الإعدادات ← استيراد من V7",
                         text_color="#f1c40f").pack(pady=6)
        ctk.CTkButton(self, text="إنشاء الخزنتين", font=("Arial", 14, "bold"), height=45, fg_color="#2ecc71",
                      hover_color="#27ae60", command=self.save_setup).pack(pady=18, padx=30, fill="x")

    def save_setup(self):
        m, m2, a, a2 = (e.get().strip() for e in self.setup_entries)
        if m != m2 or a != a2:
            return messagebox.showerror("خطأ", "الرمز وتأكيده غير متطابقين")
        try:
            self.cfg.create(m, a)
        except vc.VaultError as e:
            return messagebox.showerror("خطأ", str(e))
        messagebox.showinfo("تم", "تم إنشاء الخزنة.\nاكتب رمزك في الحاسبة ثم اضغط = للدخول.")
        self.show_calculator()

    # ================= الحاسبة =================
    def show_calculator(self):
        self.mode = "calc"
        self.clear_window()
        self.title(WINDOW_TITLE)
        self.geometry("340x560")
        self.resizable(False, False)
        self.calc_hist = ctk.CTkLabel(self, text="", text_color="gray", anchor="e", font=("Arial", 14))
        self.calc_hist.pack(fill="x", padx=20, pady=(14, 0))
        self.calc_display = ctk.CTkEntry(self, font=("Arial", 30), justify="right", height=64,
                                         fg_color="#1e1e1e", border_width=0)
        self.calc_display.pack(pady=(2, 10), padx=15, fill="x")
        self.after(100, self.calc_display.focus)

        grid = ctk.CTkFrame(self, fg_color="transparent")
        grid.pack(fill="both", expand=True, padx=12, pady=(0, 12))
        layout = [["C", "⌫", "%", "÷"], ["7", "8", "9", "×"], ["4", "5", "6", "−"],
                  ["1", "2", "3", "+"], ["±", "0", ".", "="]]
        for r, row in enumerate(layout):
            for c, key in enumerate(row):
                if key in "÷×−+=":
                    bg, hv = "#ff9f0a", "#cc7f08"
                elif key in ("C", "⌫", "%", "±"):
                    bg, hv = "#a5a5a5", "#8e8e8e"
                else:
                    bg, hv = "#333333", "#444444"
                ctk.CTkButton(grid, text=key, font=("Arial", 22, "bold"), fg_color=bg, hover_color=hv,
                              text_color="black" if bg == "#a5a5a5" else "white", width=66, height=66,
                              corner_radius=33, command=lambda k=key: self.calc_click(k)
                              ).grid(row=r, column=c, padx=5, pady=5, sticky="nsew")
        for i in range(4):
            grid.grid_columnconfigure(i, weight=1)
        for i in range(5):
            grid.grid_rowconfigure(i, weight=1)

    def _calc_set(self, text):
        self.calc_display.delete(0, "end")
        self.calc_display.insert(0, text)

    def calc_click(self, key):
        if self.mode != "calc":
            return
        text = self.calc_display.get()
        if text == "Error":
            text = ""
            self._calc_set("")
        if key == "C":
            self._calc_set("")
            self.calc_hist.configure(text="")
        elif key == "⌫":
            self._calc_set(text[:-1])
        elif key == "±":
            try:
                self._calc_set(format_number(-safe_eval(text)))
            except Exception:
                pass
        elif key == "=":
            self.calc_equals(text.strip())
        else:
            self.calc_display.insert("end", {"÷": "/", "×": "*", "−": "-"}.get(key, key))

    def calc_equals(self, text):
        if not text:
            return
        if self.cfg.lockout_remaining() <= 0:      # أثناء القفل المؤقت تتصرف كحاسبة عادية فقط
            found = self.cfg.unlock(text)
            if found:
                self.cfg.register_success()
                self._calc_set("")
                self.open_vault(*found)
                return
            if looks_like_code(text):
                attempts = self.cfg.register_failure()
                if attempts >= vc.FREE_ATTEMPTS:
                    self.capture_intruder(attempts)
        try:
            result = format_number(safe_eval(text))
            self.calc_hist.configure(text=f"{text} =")
            self._calc_set(result)
        except Exception:
            self._calc_set("Error")

    def capture_intruder(self, attempts):
        cfg = self.cfg
        want_photo = CV2_AVAILABLE and cfg.get("intruder_photo")

        def work():
            photo = None
            if want_photo:
                cap = None
                try:
                    cap = cv2.VideoCapture(0, cv2.CAP_DSHOW if os.name == "nt" else cv2.CAP_ANY)
                    ok, frame = False, None
                    for _ in range(6):          # أول لقطات الكاميرا تكون مظلمة
                        ok, frame = cap.read()
                    if ok:
                        good, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 80])
                        photo = buf.tobytes() if good else None
                except Exception:
                    pass
                finally:
                    if cap is not None:
                        cap.release()
            try:
                cfg.record_intruder(attempts, photo)
            except Exception:
                traceback.print_exc()
        threading.Thread(target=work, daemon=True).start()

    # ================= فتح / قفل الخزنة =================
    def open_vault(self, role, dek):
        try:
            self.vault = vc.Vault(self.cfg, role, dek)
        except Exception as e:
            self.vault = None
            return messagebox.showerror("خطأ", f"تعذّر فتح الخزنة: {e}")
        self.role = role
        self.master_dek = dek if role == "master" else None
        self.session += 1
        self.mode = "vault"
        self.current_category = "Files"
        self.touch()
        self.show_vault()
        self._schedule_autolock()
        if role == "master":
            new = self.cfg.intruder_count() - int(self.cfg.get("intruders_seen") or 0)
            if new > 0:
                self.set_status(f"⚠️ يوجد {new} محاولة دخول خاطئة جديدة — راجع سجل المتطفلين في الإعدادات", "#e67e22")

    def panic(self):
        if self.mode != "vault":
            return
        self.cancel_event.set()
        if self.viewer:
            self.viewer.close()
        for w in self.winfo_children():
            if isinstance(w, tk.Toplevel):
                try:
                    w.destroy()
                except Exception:
                    pass
        if self._autolock_id:
            self.after_cancel(self._autolock_id)
            self._autolock_id = None
        self.vault = None
        self.master_dek = None
        self.role = ""
        self.session += 1
        self.selected.clear()
        self.rows.clear()
        self.show_calculator()
        threading.Thread(target=vc.wipe_temp, args=(self.cfg.dir,), daemon=True).start()

    def _schedule_autolock(self):
        if self._autolock_id:
            self.after_cancel(self._autolock_id)
        self._autolock_id = self.after(5000, self._check_autolock)

    def _check_autolock(self):
        self._autolock_id = None
        if self.mode != "vault":
            return
        mins = int(self.cfg.get("auto_lock_min") or 0)
        if mins and not self.busy and time.monotonic() - self.last_activity > mins * 60:
            self.panic()
            return
        self._schedule_autolock()

    def _on_unmap(self, event):
        if event.widget is self and self.mode == "vault" and self.cfg.get("lock_on_minimize"):
            self.after(150, lambda: self.panic() if self.mode == "vault" and self.state() == "iconic" else None)

    def on_exit(self):
        self.cancel_event.set()
        if self.viewer:
            self.viewer.close()
        self.vault = None
        self.master_dek = None
        try:
            vc.wipe_temp(self.cfg.dir)
        except Exception:
            pass
        self.destroy()

    # ================= واجهة الخزنة =================
    def show_vault(self):
        self.clear_window()
        self.title(WINDOW_TITLE)
        self.resizable(True, True)
        self.geometry("1000x640")
        self.minsize(820, 520)

        sidebar = ctk.CTkFrame(self, width=220, fg_color="#1a1a1a", corner_radius=0)
        sidebar.pack(side="left", fill="y")
        sidebar.pack_propagate(False)
        ctk.CTkLabel(sidebar, text="الخزنة 🔒", font=("Arial", 20, "bold"), text_color=ACCENT).pack(pady=(25, 15))
        self.cat_buttons = {}
        for label, cat in CATEGORY_LABELS:
            b = ctk.CTkButton(sidebar, text=label, font=("Arial", 14), fg_color="transparent", anchor="w",
                              hover_color="#2c2c2c", command=lambda c=cat: self.load_category(c))
            b.pack(pady=4, padx=12, fill="x")
            self.cat_buttons[cat] = (b, label)

        ctk.CTkButton(sidebar, text="🚨 قفل سريع (F12)", font=("Arial", 13, "bold"), fg_color="#c0392b",
                      hover_color="#962d22", command=self.panic).pack(side="bottom", pady=(5, 20), padx=12, fill="x")
        ctk.CTkButton(sidebar, text="⚙ الإعدادات", font=("Arial", 14), fg_color="transparent", anchor="w",
                      hover_color="#2c2c2c", command=self.show_settings).pack(side="bottom", pady=5, padx=12, fill="x")

        self.main_area = ctk.CTkFrame(self, fg_color="#121212", corner_radius=0)
        self.main_area.pack(side="right", fill="both", expand=True)
        if DND_AVAILABLE:
            try:
                self.main_area.drop_target_register(DND_FILES)
                self.main_area.dnd_bind("<<Drop>>", self.handle_drop)
            except Exception:
                pass

        self.status_label = ctk.CTkLabel(self.main_area, text="", text_color="gray", anchor="w", font=("Arial", 12))
        self.status_label.pack(side="bottom", fill="x", padx=16, pady=(0, 8))
        self.content = ctk.CTkFrame(self.main_area, fg_color="transparent")
        self.content.pack(fill="both", expand=True, padx=12, pady=12)
        self.load_category("Files")

    def set_status(self, text, color="gray"):
        try:
            self.status_label.configure(text=text, text_color=color)
        except Exception:
            pass

    def _update_counts(self):
        if not self.vault:
            return
        counts = self.vault.counts()
        for cat, (btn, label) in self.cat_buttons.items():
            active = cat == self.current_category and getattr(self, "_page", "") == "list"
            btn.configure(text=f"{label}  ({counts.get(cat, 0)})", fg_color="#2c3e50" if active else "transparent")

    def load_category(self, category):
        if self.mode != "vault":
            return
        self.current_category = category
        self._page = "list"
        for w in self.content.winfo_children():
            w.destroy()

        header = ctk.CTkFrame(self.content, fg_color="transparent")
        header.pack(fill="x", pady=(0, 6))
        ctk.CTkLabel(header, text=f"قسم: {dict((c, l) for l, c in CATEGORY_LABELS)[category]}",
                     font=("Arial", 18, "bold")).pack(side="left", padx=6)
        ctk.CTkButton(header, text="+ مجلد", width=80, fg_color="#16a085", hover_color="#138d75",
                      command=self.add_folder).pack(side="right", padx=4)
        ctk.CTkButton(header, text="+ ملفات", width=80, fg_color=ACCENT, command=self.add_files).pack(side="right", padx=4)

        tools = ctk.CTkFrame(self.content, fg_color="transparent")
        tools.pack(fill="x", pady=(0, 6))
        ctk.CTkLabel(tools, text="🔍").pack(side="left", padx=(6, 2))
        self.search_var = tk.StringVar()
        ctk.CTkEntry(tools, textvariable=self.search_var, width=260).pack(side="left", padx=4)
        self.search_var.trace_add("write", lambda *_: self._debounce_search())
        self.sort_menu = ctk.CTkOptionMenu(tools, values=list(SORT_OPTIONS), width=110,
                                           command=lambda _v: self.refresh_list())
        self.sort_menu.set("الأحدث")
        self.sort_menu.pack(side="right", padx=4)
        ctk.CTkLabel(tools, text="ترتيب:").pack(side="right")

        self.progress_row = ctk.CTkFrame(self.content, fg_color="#1c1c1c")
        self.progress_label = ctk.CTkLabel(self.progress_row, text="", anchor="w")
        self.progress_label.pack(side="left", padx=10, pady=6)
        ctk.CTkButton(self.progress_row, text="إلغاء", width=60, fg_color="#7f8c8d",
                      command=self.cancel_event.set).pack(side="right", padx=8)
        self.progress_bar = ctk.CTkProgressBar(self.progress_row)
        self.progress_bar.pack(side="right", fill="x", expand=True, padx=10)
        self.progress_bar.set(0)
        if self.busy:
            self.progress_row.pack(fill="x", pady=(0, 6))

        self.list_frame = ctk.CTkScrollableFrame(self.content, fg_color="#181818")
        self.list_frame.pack(fill="both", expand=True)
        self.refresh_list()

    def _debounce_search(self):
        if self._search_id:
            self.after_cancel(self._search_id)
        self._search_id = self.after(250, self.refresh_list)

    def refresh_list(self):
        self._search_id = None
        if self.mode != "vault" or getattr(self, "_page", "") != "list":
            return
        for w in self.list_frame.winfo_children():
            w.destroy()
        self.rows.clear()
        self.selected.clear()
        self.anchor_idx = None
        self.current_items = self.vault.list(self.current_category, self.search_var.get(),
                                             SORT_OPTIONS.get(self.sort_menu.get(), "newest"))
        self._update_counts()
        if not self.current_items:
            msg = "لا توجد نتائج." if self.search_var.get().strip() else \
                "لا توجد ملفات حالياً.\nاسحب الملفات أو المجلدات وأفلتها هنا، أو اضغط + ملفات."
            ctk.CTkLabel(self.list_frame, text=msg, text_color="gray").pack(pady=100)
            self.set_status("")
            return
        icon = CATEGORY_ICONS[self.current_category]
        for i, (fid, meta) in enumerate(self.current_items[:MAX_ROWS]):
            row = ctk.CTkFrame(self.list_frame, fg_color=ROW_COLOR, height=42, corner_radius=8)
            row.pack(fill="x", padx=6, pady=3)
            row.pack_propagate(False)
            size = ctk.CTkLabel(row, text=vc.human_size(meta["size"]), text_color="gray", width=80)
            size.pack(side="right", padx=10)
            name = ctk.CTkLabel(row, text=f"{icon}  {meta['name']}", anchor="w", font=("Arial", 13), cursor="hand2")
            name.pack(side="left", padx=12, fill="x", expand=True)
            for w in (row, name, size):
                w.bind("<Button-1>", lambda e, f=fid, idx=i: self.on_row_click(e, f, idx))
                w.bind("<Button-3>", lambda e, f=fid, idx=i: self.show_context_menu(e, f, idx))
            self.rows[fid] = row
        extra = f"  (يظهر أول {MAX_ROWS} — استخدم البحث)" if len(self.current_items) > MAX_ROWS else ""
        self.set_status(f"{len(self.current_items)} ملف{extra}   •   Ctrl+نقرة / Shift+نقرة للتحديد   •   Delete للحذف")

    # ---------- التحديد ----------
    def _paint(self, fid):
        row = self.rows.get(fid)
        if row:
            row.configure(fg_color=ROW_SELECTED if fid in self.selected else ROW_COLOR)

    def _select_only(self, fid):
        old = list(self.selected)
        self.selected = {fid}
        for f in old:
            self._paint(f)
        self._paint(fid)

    def select_all(self):
        self.selected = set(self.rows)
        for f in self.rows:
            self._paint(f)

    def on_row_click(self, event, fid, idx):
        if event.state & 0x0001 and self.anchor_idx is not None:          # Shift
            lo, hi = sorted((self.anchor_idx, idx))
            for f, _m in self.current_items[lo:hi + 1]:
                if f in self.rows:
                    self.selected.add(f)
                    self._paint(f)
        elif event.state & 0x0004:                                          # Ctrl
            self.selected.symmetric_difference_update({fid})
            self._paint(fid)
            self.anchor_idx = idx
        else:
            self.anchor_idx = idx
            self.open_item(fid)

    def show_context_menu(self, event, fid, idx):
        if fid not in self.selected:
            self._select_only(fid)
            self.anchor_idx = idx
        n = len(self.selected)
        m = tk.Menu(self, tearoff=0, font=("Arial", 11), bg="#222222", fg="white",
                    activebackground=ROW_SELECTED, activeforeground="white")
        if n == 1:
            m.add_command(label="▶️ فتح", command=lambda: self.open_item(fid))
            m.add_command(label="✏️ إعادة تسمية", command=lambda: self.rename_item(fid))
        m.add_command(label=f"↩️ استرجاع ({n})", command=self.restore_selected)
        m.add_command(label="☑️ تحديد الكل", command=self.select_all)
        m.add_separator()
        m.add_command(label=f"❌ حذف نهائي ({n})", command=self.delete_selected, foreground="#e74c3c")
        try:
            m.tk_popup(event.x_root, event.y_root)
        finally:
            m.grab_release()

    # ---------- الفتح ----------
    def open_item(self, fid):
        if not self.vault:
            return
        cat = self.vault.info(fid)["cat"]
        if cat == "Files":
            self.open_external(fid)
            return
        ids = [f for f, _m in self.current_items]
        self.launch_viewer(ids, ids.index(fid) if fid in ids else 0, cat)

    def launch_viewer(self, ids, idx, category):
        if self.viewer:
            self.viewer.close()
        self.viewer = MediaViewer(self, self.vault, ids, idx, category)

    def on_viewer_closed(self, viewer):
        if self.viewer is viewer:
            self.viewer = None

    def open_external(self, fid):
        name = self.vault.info(fid)["name"]
        self.set_status(f"⏳ جارٍ فك تشفير {name} ...")
        session = self.session

        def done(path):
            if session != self.session:
                vc.wipe_file(path)
                return
            try:
                if os.name == "nt":
                    os.startfile(path)  # type: ignore[attr-defined]
                else:
                    import subprocess
                    subprocess.Popen(["xdg-open", path])
                self.set_status(f"📂 {name} مفتوح بنسخة مؤقتة — تُمسح تلقائياً عند القفل أو الخروج", "#f1c40f")
            except Exception as e:
                messagebox.showerror("خطأ", f"تعذّر فتح الملف: {e}")

        self.run_async(lambda: self.vault.decrypt_to_temp(fid), done,
                       lambda e: messagebox.showerror("خطأ", f"تعذّر فك التشفير: {e}"))

    # ---------- العمليات الخلفية ----------
    def run_job(self, title, items, fn, name_of=str, on_finish=None):
        if self.busy:
            messagebox.showwarning("انتظر", "هناك عملية أخرى قيد التنفيذ")
            return
        self.busy = True
        self.cancel_event.clear()
        session = self.session
        total = len(items)
        self._job_ui(session, f"{title}: 0/{total}", 0)

        def worker():
            done, errors, last_post = 0, [], 0.0
            for i, item in enumerate(items):
                if self.cancel_event.is_set():
                    break
                name = name_of(item)

                def prog(d, t, i=i, name=name):
                    nonlocal last_post
                    now = time.monotonic()
                    if now - last_post > 0.1:
                        last_post = now
                        frac = (i + (d / t if t else 1)) / total
                        self.post(self._job_ui, session, f"{title}: {i + 1}/{total} — {name}", frac)

                self.post(self._job_ui, session, f"{title}: {i + 1}/{total} — {name}", i / total)
                try:
                    fn(item, prog)
                    done += 1
                except Exception as e:
                    errors.append(f"{name}: {e}")
            self.post(self._job_finished, session, title, done, total, errors, on_finish)

        threading.Thread(target=worker, daemon=True).start()

    def _job_ui(self, session, text, frac):
        if session != self.session or getattr(self, "_page", "") != "list":
            return
        try:
            if not self.progress_row.winfo_ismapped():
                self.progress_row.pack(fill="x", pady=(0, 6), before=self.list_frame)
            self.progress_label.configure(text=text)
            self.progress_bar.set(max(0.0, min(1.0, frac)))
        except Exception:
            pass

    def _job_finished(self, session, title, done, total, errors, on_finish):
        self.busy = False
        if on_finish:
            try:
                on_finish()
            except Exception:
                traceback.print_exc()
        if session != self.session:
            return
        try:
            self.progress_row.pack_forget()
        except Exception:
            pass
        if getattr(self, "_page", "") == "list":
            self.refresh_list()
        cancelled = " (تم الإلغاء)" if done + len(errors) < total else ""
        self.set_status(f"✅ {title}: {done} من {total}{cancelled}", "#2ecc71")
        if errors:
            more = f"\n... و{len(errors) - 10} أخرى" if len(errors) > 10 else ""
            messagebox.showwarning("تنبيه", f"تعذّر إكمال {len(errors)} ملف:\n\n" + "\n".join(errors[:10]) + more)

    # ---------- الإضافة ----------
    def add_files(self):
        paths = filedialog.askopenfilenames(title="اختر الملفات لإخفائها")
        if paths:
            self.import_paths(list(paths))

    def add_folder(self):
        path = filedialog.askdirectory(title="اختر مجلداً لإخفاء كل ما فيه")
        if path:
            self.import_paths([path])

    def handle_drop(self, event):
        self.import_paths(list(self.tk.splitlist(event.data)))
        return event.action

    def import_paths(self, paths, delete_original=None):
        if not self.vault:
            return
        data_dir = os.path.normcase(os.path.abspath(self.cfg.dir))
        files = [f for f in vc.iter_files(paths)
                 if not os.path.normcase(os.path.abspath(f)).startswith(data_dir)]
        if not files:
            return
        if delete_original is None:
            delete_original = bool(self.cfg.get("delete_original"))
        vault = self.vault
        dirs = [p for p in paths if os.path.isdir(p)]

        def do(path, prog):
            vault.add_file(path, prog)
            if delete_original:
                try:
                    os.remove(path)
                except OSError as e:
                    raise vc.VaultError(f"أُخفي في الخزنة لكن تعذّر حذف الأصل ({e})")

        def cleanup_dirs():
            if not delete_original:
                return
            for d in dirs:
                for root, _sub, _files in sorted(os.walk(d), key=lambda x: -len(x[0])):
                    try:
                        os.rmdir(root)
                    except OSError:
                        pass

        self.run_job("إخفاء", files, do, name_of=os.path.basename, on_finish=cleanup_dirs)

    # ---------- إعادة تسمية / استرجاع / حذف ----------
    def rename_item(self, fid):
        old = self.vault.info(fid)["name"]
        new = simpledialog.askstring("إعادة تسمية", "الاسم الجديد:", initialvalue=old, parent=self)
        if new and new.strip() and new.strip() != old:
            self.vault.rename(fid, new)
            self.refresh_list()

    def _close_viewer(self):
        if self.viewer:
            self.viewer.close()

    def restore_selected(self):
        ids = list(self.selected)
        if not ids:
            return
        self._close_viewer()
        if len(ids) == 1:
            dest = filedialog.asksaveasfilename(initialfile=self.vault.info(ids[0])["name"], title="استرجاع الملف إلى:")
        else:
            dest = filedialog.askdirectory(title=f"اختر مجلداً لاسترجاع {len(ids)} ملفات")
        if not dest:
            return
        vault = self.vault
        names = {f: vault.info(f)["name"] for f in ids}
        self.run_job("استرجاع", ids, lambda fid, prog: vault.export(fid, dest, remove=True), name_of=names.get)

    def restore_all(self):
        ids = [f for f, _m in self.vault.list()]
        if not ids:
            return messagebox.showinfo("فارغة", "لا توجد ملفات في الخزنة")
        dest = filedialog.askdirectory(title=f"اختر مجلداً لاسترجاع كل الملفات ({len(ids)})")
        if not dest:
            return
        self._close_viewer()
        vault = self.vault
        names = {f: vault.info(f)["name"] for f in ids}
        self.load_category(self.current_category)
        self.run_job("استرجاع الكل", ids, lambda fid, prog: vault.export(fid, dest, remove=True), name_of=names.get)

    def delete_selected(self):
        ids = list(self.selected)
        if not ids or self.busy:
            return
        msg = (f"حذف '{self.vault.info(ids[0])['name']}' نهائياً؟" if len(ids) == 1
               else f"حذف {len(ids)} ملفات نهائياً؟") + "\nلا يمكن التراجع عن هذا."
        if messagebox.askyesno("تأكيد الحذف", msg, icon="warning"):
            self._close_viewer()
            self.vault.delete(ids)
            self.refresh_list()
            self.set_status(f"🗑 تم حذف {len(ids)} ملف", "#e74c3c")

    # ================= الإعدادات =================
    def show_settings(self):
        self._page = "settings"
        self._update_counts()
        for w in self.content.winfo_children():
            w.destroy()
        self.set_status("")
        page = ctk.CTkScrollableFrame(self.content, fg_color="transparent")
        page.pack(fill="both", expand=True)
        is_master = self.role == "master"

        def section(title):
            ctk.CTkLabel(page, text=title, font=("Arial", 16, "bold"), text_color=ACCENT).pack(anchor="w", padx=20, pady=(18, 4))

        def row(label):
            f = ctk.CTkFrame(page, fg_color="#1c1c1c", height=50)
            f.pack(fill="x", padx=20, pady=4)
            ctk.CTkLabel(f, text=label).pack(side="left", padx=15, pady=10)
            return f

        def button(label, text, cmd, color=None):
            ctk.CTkButton(row(label), text=text, width=130, command=cmd,
                          **({"fg_color": color} if color else {})).pack(side="right", padx=12, pady=6)

        def switch(label, key, enabled=True):
            var = tk.BooleanVar(value=bool(self.cfg.get(key)))
            sw = ctk.CTkSwitch(row(label), text="", variable=var, command=lambda: self.cfg.set(key, var.get()))
            sw.pack(side="right", padx=12)
            if not enabled:
                sw.configure(state="disabled")

        ctk.CTkLabel(page, text="⚙ الإعدادات", font=("Arial", 22, "bold")).pack(pady=(10, 0))

        section("🔐 الأمان")
        button("تغيير رمز الدخول:", "تعديل", lambda: self.change_code_dialog(self.role))
        if is_master:
            button("تغيير رمز خزنة التمويه:", "تعديل", lambda: self.change_code_dialog("assistant"))

        f = row("القفل التلقائي بعد عدم النشاط:")
        current = int(self.cfg.get("auto_lock_min") or 0)
        opt = ctk.CTkOptionMenu(f, values=list(AUTOLOCK_OPTIONS), width=130,
                                command=lambda v: self.cfg.set("auto_lock_min", AUTOLOCK_OPTIONS[v]))
        opt.set(next((k for k, v in AUTOLOCK_OPTIONS.items() if v == current), "2 دقيقة"))
        opt.pack(side="right", padx=12)
        switch("القفل عند تصغير النافذة:", "lock_on_minimize")
        switch("حذف الملف الأصلي بعد إخفائه:", "delete_original")
        if is_master:
            label = "تصوير المتطفل بالكاميرا:" if CV2_AVAILABLE else "تصوير المتطفل (يتطلب opencv-python):"
            switch(label, "intruder_photo", enabled=CV2_AVAILABLE)
            n = self.cfg.intruder_count()
            button(f"سجل المتطفلين ({n}):", "عرض السجل 🕵️", self.show_intruders, "#8e44ad")

        section("💾 البيانات")
        button("استرجاع كل الملفات إلى الكمبيوتر:", "استرجاع", self.restore_all, "#27ae60")
        if is_master:
            button("نسخة احتياطية (مشفّرة) للخزنة كاملة:", "تصدير .zip", self.backup)
            button("استيراد ملفات من النسخة القديمة V7:", "استيراد", self.import_legacy, "#d35400")

        ctk.CTkLabel(page, text=f"تطوير: مهند سات لنك\nنسخة: PRO V{vc.APP_VERSION}  •  تشفير AES-256-GCM",
                     text_color="gray").pack(pady=25)

    def change_code_dialog(self, role):
        what = "رمز الدخول" if role == self.role else "رمز خزنة التمويه"
        a = simpledialog.askstring("تغيير الرمز", f"{what} الجديد ({vc.MIN_CODE_LEN} خانات على الأقل، يُفضَّل أرقام فقط):",
                                   show="*", parent=self)
        if a is None:
            return
        b = simpledialog.askstring("تأكيد", "أعد إدخال الرمز الجديد:", show="*", parent=self)
        if b is None:
            return
        if a.strip() != b.strip():
            return messagebox.showerror("خطأ", "الرمزان غير متطابقين")
        try:
            dek = self.vault.dek if role == self.role else self.cfg.assistant_dek(self.master_dek)
            self.cfg.change_code(role, a, dek)
        except vc.VaultError as e:
            return messagebox.showerror("خطأ", str(e))
        messagebox.showinfo("تم", f"تم تغيير {what} بنجاح.")

    def show_intruders(self):
        try:
            entries = self.cfg.read_intruders(self.master_dek)
        except Exception as e:
            return messagebox.showerror("خطأ", f"تعذّر قراءة السجل: {e}")
        self.cfg.set("intruders_seen", self.cfg.intruder_count())
        IntruderWindow(self, entries)

    def backup(self):
        dest = filedialog.asksaveasfilename(defaultextension=".zip", filetypes=[("ZIP", "*.zip")],
                                            initialfile=f"vault_backup_{datetime.now():%Y-%m-%d}.zip",
                                            title="حفظ النسخة الاحتياطية")
        if not dest:
            return
        self.set_status("⏳ جارٍ إنشاء النسخة الاحتياطية ...")
        self.run_async(lambda: self.cfg.backup(dest),
                       lambda n: (self.set_status(f"✅ تم حفظ النسخة الاحتياطية ({n} ملف)", "#2ecc71"),
                                  messagebox.showinfo("تم", "تم حفظ النسخة الاحتياطية.\nالملفات بداخلها تبقى مشفّرة "
                                                            "ولا تُفتح إلا برموزك.")),
                       lambda e: messagebox.showerror("خطأ", f"فشل النسخ الاحتياطي: {e}"))

    def import_legacy(self):
        initial = BASE_DIR if os.path.isdir(os.path.join(BASE_DIR, "Vault_Data_Master")) else None
        folder = filedialog.askdirectory(title="اختر مجلد Vault_Data_Master أو Vault_Data_Assistant من V7",
                                         initialdir=initial)
        if not folder:
            return
        if not messagebox.askyesno("استيراد", "سيتم تشفير كل الملفات داخل هذا المجلد ونقلها إلى الخزنة الحالية،\n"
                                               "ثم حذف النسخ غير المشفّرة القديمة. متابعة؟"):
            return
        old_cfg = os.path.join(os.path.dirname(folder), "config.json")

        def after():
            if os.path.exists(old_cfg) and messagebox.askyesno(
                    "تنظيف", "ملف config.json القديم يحتوي رموزك كنص واضح.\nحذفه الآن؟ (مستحسن)"):
                vc.wipe_file(old_cfg)

        self.load_category("Files")
        self.import_paths([folder], delete_original=True)
        # نُلحق التنظيف بعد انتهاء العملية
        self.after(500, lambda: self._wait_then(after))

    def _wait_then(self, fn):
        if self.busy:
            self.after(500, lambda: self._wait_then(fn))
        else:
            fn()


def main():
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
        except Exception:
            pass
    ctk.set_appearance_mode("Dark")
    ctk.set_default_color_theme("blue")
    app = SecretVaultApp()
    app.mainloop()


if __name__ == "__main__":
    main()
