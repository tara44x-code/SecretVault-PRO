"""
Secret Vault PRO - النواة (بدون واجهة)

كل ما يخص الأمان هنا: الإعدادات، اشتقاق المفاتيح، تشفير الملفات، الفهرس، سجل المتطفلين.
هذا الملف لا يعتمد على tkinter حتى يمكن اختباره بشكل مستقل.

تصميم المفاتيح:
  - لكل خزنة (الماستر / التمويه) مفتاح بيانات عشوائي DEK بطول 256 بت.
  - الـ DEK يُغلَّف (يُشفَّر) بمفتاح مشتق من الرمز عبر scrypt، فتغيير الرمز لا يحتاج إعادة تشفير الملفات.
  - مفتاح خزنة التمويه مغلّف أيضاً بمفتاح الماستر، حتى يستطيع الماستر تغيير رمز التمويه.
  - سجل المتطفلين يُشفَّر بمفتاح عام RSA (لا نملك مفتاح الماستر وقت المحاولة الفاشلة)،
    والمفتاح الخاص محفوظ مشفّراً بمفتاح الماستر.
"""
import base64
import json
import os
import secrets
import shutil
import struct
import threading
import time
import uuid
import zipfile

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

APP_VERSION = "8.0"
APP_NAME = "Secret Vault PRO"

CHUNK_SIZE = 1024 * 1024            # 1 MB لكل قطعة مشفّرة
FILE_MAGIC = b"SVLT8\x00"
MIN_CODE_LEN = 4
FREE_ATTEMPTS = 3                   # بعدها يبدأ القفل المؤقت
MAX_LOCKOUT_SEC = 15 * 60

SCRYPT_N = 2 ** 15
SCRYPT_R = 8
SCRYPT_P = 1

IMAGE_EXT = {"jpg", "jpeg", "png", "gif", "bmp", "webp", "tif", "tiff", "ico"}
VIDEO_EXT = {"mp4", "avi", "mkv", "mov", "wmv", "flv", "webm", "m4v", "3gp", "mpg", "mpeg", "ts"}
AUDIO_EXT = {"mp3", "wav", "flac", "aac", "ogg", "m4a", "wma", "opus", "amr"}
CATEGORIES = ("Files", "Images", "Videos", "Audio")

DEFAULT_SETTINGS = {
    "auto_lock_min": 2,         # 0 = معطّل
    "lock_on_minimize": True,
    "delete_original": True,
    "intruder_photo": True,
}

_WIN_RESERVED = '<>:"/\\|?*'


class VaultError(Exception):
    """خطأ يمكن عرضه للمستخدم."""


class CorruptFileError(VaultError):
    pass


# ================= أدوات عامة =================
def b64e(b: bytes) -> str:
    return base64.b64encode(b).decode("ascii")


def b64d(s: str) -> bytes:
    return base64.b64decode(s)


def default_data_dir() -> str:
    """مكان الخزنة: داخل AppData باسم عادي غير ملفت، وليس بجانب البرنامج."""
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or os.path.expanduser("~")
    else:
        base = os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "CalcCache")


def hide_path(path: str) -> None:
    """إخفاء مجلد/ملف في ويندوز (مخفي + ملف نظام)."""
    if os.name != "nt":
        return
    try:
        import ctypes
        ctypes.windll.kernel32.SetFileAttributesW(str(path), 0x02 | 0x04)
    except Exception:
        pass


def category_for(filename: str) -> str:
    ext = os.path.splitext(filename)[1].lower().lstrip(".")
    if ext in IMAGE_EXT:
        return "Images"
    if ext in VIDEO_EXT:
        return "Videos"
    if ext in AUDIO_EXT:
        return "Audio"
    return "Files"


def safe_filename(name: str) -> str:
    # لا نستخدم os.path.basename: في ويندوز يعتبر "a:" اسم قرص
    name = name.replace("\\", "/").rsplit("/", 1)[-1] or "file"
    cleaned = "".join("_" if (c in _WIN_RESERVED or ord(c) < 32) else c for c in name).strip(" .")
    return cleaned or "file"


def unique_path(path: str) -> str:
    """إذا كان الملف موجوداً نضيف (1)، (2)... بدل الكتابة فوقه."""
    if not os.path.exists(path):
        return path
    root, ext = os.path.splitext(path)
    i = 1
    while os.path.exists(f"{root} ({i}){ext}"):
        i += 1
    return f"{root} ({i}){ext}"


def human_size(n: int) -> str:
    size = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def iter_files(paths):
    """يعيد كل الملفات من قائمة مسارات (يدخل المجلدات بشكل متكرر)."""
    for p in paths:
        if os.path.isdir(p):
            for root, _dirs, files in os.walk(p):
                for f in files:
                    yield os.path.join(root, f)
        elif os.path.isfile(p):
            yield p


def _atomic_write(path: str, data: bytes) -> None:
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


# ================= التشفير =================
def derive_key(code: str, salt: bytes) -> bytes:
    kdf = Scrypt(salt=salt, length=32, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P)
    return kdf.derive(code.encode("utf-8"))


def seal(key: bytes, data: bytes, aad: bytes) -> bytes:
    nonce = secrets.token_bytes(12)
    return nonce + AESGCM(key).encrypt(nonce, data, aad)


def unseal(key: bytes, blob: bytes, aad: bytes) -> bytes:
    return AESGCM(key).decrypt(blob[:12], blob[12:], aad)


def _chunk_aad(file_id: str, index: int, last: bool) -> bytes:
    return file_id.encode("ascii") + struct.pack(">I", index) + (b"\x01" if last else b"\x00")


def encrypt_file(key: bytes, file_id: str, src: str, dst: str, progress=None) -> None:
    """تشفير ملف على شكل قطع (يتحمّل الملفات الكبيرة جداً دون استهلاك الذاكرة).
    كل قطعة مربوطة برقمها ومعرّف الملف وعلامة "الأخيرة" لمنع التلاعب أو القص."""
    aes = AESGCM(key)
    prefix = secrets.token_bytes(8)
    tmp = dst + ".part"
    total = os.path.getsize(src)
    done = 0
    try:
        with open(src, "rb") as fi, open(tmp, "wb") as fo:
            fo.write(FILE_MAGIC + prefix)
            i = 0
            chunk = fi.read(CHUNK_SIZE)
            while True:
                nxt = fi.read(CHUNK_SIZE)
                last = not nxt
                ct = aes.encrypt(prefix + struct.pack(">I", i), chunk, _chunk_aad(file_id, i, last))
                fo.write(struct.pack(">I", len(ct)) + ct)
                done += len(chunk)
                if progress:
                    progress(done, total)
                if last:
                    break
                chunk = nxt
                i += 1
        os.replace(tmp, dst)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def decrypt_stream(key: bytes, file_id: str, src: str):
    aes = AESGCM(key)
    size = os.path.getsize(src)
    with open(src, "rb") as f:
        if f.read(len(FILE_MAGIC)) != FILE_MAGIC:
            raise CorruptFileError("الملف المشفّر تالف أو ليس من هذه الخزنة")
        prefix = f.read(8)
        i = 0
        while True:
            hdr = f.read(4)
            if len(hdr) < 4:
                raise CorruptFileError("الملف المشفّر ناقص")
            n = struct.unpack(">I", hdr)[0]
            ct = f.read(n)
            if len(ct) != n:
                raise CorruptFileError("الملف المشفّر ناقص")
            last = f.tell() == size
            try:
                yield aes.decrypt(prefix + struct.pack(">I", i), ct, _chunk_aad(file_id, i, last))
            except InvalidTag:
                raise CorruptFileError("فشل التحقق من سلامة الملف (تالف أو تم التلاعب به)") from None
            if last:
                return
            i += 1


def wipe_file(path: str) -> None:
    """الكتابة فوق الملف بأصفار ثم حذفه (أفضل ما يمكن على مستوى البرنامج)."""
    try:
        size = os.path.getsize(path)
        with open(path, "r+b") as f:
            zeros = b"\x00" * CHUNK_SIZE
            left = size
            while left > 0:
                n = min(left, CHUNK_SIZE)
                f.write(zeros[:n])
                left -= n
            f.flush()
            os.fsync(f.fileno())
    except OSError:
        pass
    try:
        os.remove(path)
    except OSError:
        pass


def wipe_temp(data_dir: str) -> int:
    """مسح ملفات العرض المؤقتة. يعيد عدد الملفات التي لم تُحذف (مفتوحة في برنامج آخر)."""
    tmp = os.path.join(data_dir, "tmp")
    if not os.path.isdir(tmp):
        return 0
    for root, _dirs, files in os.walk(tmp):
        for f in files:
            wipe_file(os.path.join(root, f))
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.kernel32.SetFileAttributesW(tmp, 0x80)  # إزالة "مخفي/نظام" قبل الحذف
        except Exception:
            pass
    shutil.rmtree(tmp, ignore_errors=True)
    remaining = 0
    if os.path.isdir(tmp):
        for _root, _dirs, files in os.walk(tmp):
            remaining += len(files)
    return remaining


# ================= الإعدادات والمفاتيح =================
class VaultConfig:
    def __init__(self, data_dir: str | None = None):
        self.dir = data_dir or default_data_dir()
        self.path = os.path.join(self.dir, "settings.dat")
        self.data = None
        self._lock = threading.RLock()
        if os.path.exists(self.path):
            self.load()

    # ---------- حفظ / تحميل ----------
    def exists(self) -> bool:
        return self.data is not None

    def load(self) -> None:
        with open(self.path, "r", encoding="utf-8") as f:
            self.data = json.load(f)
        self.data.setdefault("settings", {})
        for k, v in DEFAULT_SETTINGS.items():
            self.data["settings"].setdefault(k, v)
        self.data.setdefault("security", {"fails": 0, "lock_until": 0})

    def save(self) -> None:
        with self._lock:
            os.makedirs(self.dir, exist_ok=True)
            _atomic_write(self.path, json.dumps(self.data, ensure_ascii=False).encode("utf-8"))

    # ---------- الإنشاء ----------
    @staticmethod
    def validate_code(code: str) -> str:
        code = (code or "").strip()
        if len(code) < MIN_CODE_LEN:
            raise VaultError(f"الرمز يجب أن يكون {MIN_CODE_LEN} خانات على الأقل")
        return code

    def _wrap_for_code(self, dek: bytes, code: str, role: str) -> dict:
        salt = secrets.token_bytes(16)
        kek = derive_key(code, salt)
        return {"salt": b64e(salt), "dek": b64e(seal(kek, dek, role.encode()))}

    def create(self, master_code: str, assistant_code: str) -> None:
        master_code = self.validate_code(master_code)
        assistant_code = self.validate_code(assistant_code)
        if master_code == assistant_code:
            raise VaultError("يجب أن يكون الرمزان مختلفين")

        os.makedirs(self.dir, exist_ok=True)
        hide_path(self.dir)

        m_dek = AESGCM.generate_key(256)
        a_dek = AESGCM.generate_key(256)
        priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        pub_pem = priv.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        priv_der = priv.private_bytes(
            serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())

        assistant = self._wrap_for_code(a_dek, assistant_code, "assistant")
        assistant["by_master"] = b64e(seal(m_dek, a_dek, b"assistant-dek"))
        self.data = {
            "version": 8,
            "vaults": {
                "master": self._wrap_for_code(m_dek, master_code, "master"),
                "assistant": assistant,
            },
            "intruder_pub": pub_pem.decode("ascii"),
            "intruder_priv": b64e(seal(m_dek, priv_der, b"intruder-key")),
            "security": {"fails": 0, "lock_until": 0},
            "settings": dict(DEFAULT_SETTINGS),
        }
        self.save()
        Vault(self, "master", m_dek)
        Vault(self, "assistant", a_dek)

    # ---------- الدخول ----------
    def unlock(self, code: str):
        """يعيد (الدور، المفتاح) أو None. لا يُعرف الرمز إلا بفك التغليف بنجاح."""
        code = (code or "").strip()
        if not code or not self.exists():
            return None
        for role in ("master", "assistant"):
            v = self.data["vaults"][role]
            kek = derive_key(code, b64d(v["salt"]))
            try:
                return role, unseal(kek, b64d(v["dek"]), role.encode())
            except InvalidTag:
                continue
        return None

    def assistant_dek(self, master_dek: bytes) -> bytes:
        """الماستر يستطيع الوصول لمفتاح خزنة التمويه (لتغيير رمزها)."""
        return unseal(master_dek, b64d(self.data["vaults"]["assistant"]["by_master"]), b"assistant-dek")

    def change_code(self, role: str, new_code: str, dek: bytes) -> None:
        """تغيير رمز خزنة. dek هو مفتاح نفس الخزنة (لا يُعاد تشفير الملفات)."""
        new_code = self.validate_code(new_code)
        v = self.data["vaults"][role]
        other = "assistant" if role == "master" else "master"
        found = self.unlock(new_code)
        if found and found[0] == other:
            raise VaultError("هذا الرمز مستخدم للخزنة الأخرى، اختر رمزاً مختلفاً")
        v.update(self._wrap_for_code(dek, new_code, role))
        self.save()

    def intruder_count(self) -> int:
        if not os.path.isdir(self.intruder_dir):
            return 0
        return sum(1 for n in os.listdir(self.intruder_dir) if n.endswith(".bin"))

    # ---------- الحماية من التخمين ----------
    def lockout_remaining(self) -> float:
        return max(0.0, self.data["security"].get("lock_until", 0) - time.time())

    def register_failure(self) -> int:
        s = self.data["security"]
        s["fails"] = s.get("fails", 0) + 1
        if s["fails"] >= FREE_ATTEMPTS:
            delay = min(30 * 2 ** (s["fails"] - FREE_ATTEMPTS), MAX_LOCKOUT_SEC)
            s["lock_until"] = time.time() + delay
        self.save()
        return s["fails"]

    def register_success(self) -> None:
        self.data["security"] = {"fails": 0, "lock_until": 0}
        self.save()

    # ---------- إعدادات عامة ----------
    def get(self, key):
        return self.data["settings"].get(key, DEFAULT_SETTINGS.get(key))

    def set(self, key, value) -> None:
        self.data["settings"][key] = value
        self.save()

    # ---------- سجل المتطفلين ----------
    @property
    def intruder_dir(self) -> str:
        return os.path.join(self.dir, "logs")

    def record_intruder(self, attempts: int, photo_jpeg: bytes | None = None) -> None:
        pub = serialization.load_pem_public_key(self.data["intruder_pub"].encode("ascii"))
        key = AESGCM.generate_key(256)
        payload = json.dumps({
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "attempts": attempts,
            "photo": b64e(photo_jpeg) if photo_jpeg else None,
        }).encode("utf-8")
        wrapped = pub.encrypt(key, padding.OAEP(
            mgf=padding.MGF1(algorithm=hashes.SHA256()), algorithm=hashes.SHA256(), label=None))
        os.makedirs(self.intruder_dir, exist_ok=True)
        name = f"{int(time.time() * 1000)}_{secrets.token_hex(3)}.bin"
        _atomic_write(os.path.join(self.intruder_dir, name),
                      struct.pack(">H", len(wrapped)) + wrapped + seal(key, payload, b"intruder"))

    def read_intruders(self, master_dek: bytes) -> list:
        priv = serialization.load_der_private_key(
            unseal(master_dek, b64d(self.data["intruder_priv"]), b"intruder-key"), password=None)
        out = []
        if not os.path.isdir(self.intruder_dir):
            return out
        for name in sorted(os.listdir(self.intruder_dir), reverse=True):
            if not name.endswith(".bin"):
                continue
            try:
                with open(os.path.join(self.intruder_dir, name), "rb") as f:
                    raw = f.read()
                n = struct.unpack(">H", raw[:2])[0]
                key = priv.decrypt(raw[2:2 + n], padding.OAEP(
                    mgf=padding.MGF1(algorithm=hashes.SHA256()), algorithm=hashes.SHA256(), label=None))
                entry = json.loads(unseal(key, raw[2 + n:], b"intruder"))
                entry["photo"] = b64d(entry["photo"]) if entry.get("photo") else None
                out.append(entry)
            except Exception:
                continue
        return out

    def clear_intruders(self) -> None:
        shutil.rmtree(self.intruder_dir, ignore_errors=True)

    # ---------- نسخ احتياطي ----------
    def backup(self, dest_zip: str) -> int:
        """نسخة احتياطية للخزنة كاملة (الملفات تبقى مشفّرة داخل الـ zip)."""
        count = 0
        with zipfile.ZipFile(dest_zip, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as z:
            for root, dirs, files in os.walk(self.dir):
                dirs[:] = [d for d in dirs if d != "tmp"]
                for f in files:
                    if f.endswith((".part", ".tmp")):
                        continue
                    full = os.path.join(root, f)
                    z.write(full, os.path.relpath(full, self.dir))
                    count += 1
        return count


# ================= الخزنة =================
class Vault:
    def __init__(self, cfg: VaultConfig, role: str, dek: bytes):
        self.cfg = cfg
        self.role = role
        self.dek = dek
        self.dir = os.path.join(cfg.dir, "store_a" if role == "master" else "store_b")
        self.blobs = os.path.join(self.dir, "blobs")
        self.index_path = os.path.join(self.dir, "index.dat")
        self.temp_root = os.path.join(cfg.dir, "tmp")
        self._lock = threading.RLock()
        self.index = {}
        os.makedirs(self.blobs, exist_ok=True)
        self._load_index()

    def _load_index(self) -> None:
        if os.path.exists(self.index_path):
            with open(self.index_path, "rb") as f:
                try:
                    self.index = json.loads(unseal(self.dek, f.read(), b"index"))
                except InvalidTag:
                    raise CorruptFileError("فهرس الخزنة تالف") from None
        else:
            self.index = {}
            self._save_index()

    def _save_index(self) -> None:
        with self._lock:
            data = json.dumps(self.index, ensure_ascii=False).encode("utf-8")
            _atomic_write(self.index_path, seal(self.dek, data, b"index"))

    # ---------- إضافة ----------
    def add_file(self, src: str, progress=None) -> str:
        name = os.path.basename(src)
        size = os.path.getsize(src)
        fid = uuid.uuid4().hex
        encrypt_file(self.dek, fid, src, os.path.join(self.blobs, fid), progress)
        with self._lock:
            self.index[fid] = {"name": name, "cat": category_for(name), "size": size, "added": time.time()}
            self._save_index()
        return fid

    # ---------- قراءة ----------
    def info(self, fid: str) -> dict:
        with self._lock:
            return dict(self.index[fid])

    def list(self, category: str | None = None, query: str = "", sort: str = "newest") -> list:
        q = (query or "").strip().lower()
        with self._lock:
            items = [(fid, dict(m)) for fid, m in self.index.items()
                     if (category is None or m["cat"] == category) and (not q or q in m["name"].lower())]
        if sort == "name":
            items.sort(key=lambda x: x[1]["name"].lower())
        elif sort == "size":
            items.sort(key=lambda x: x[1]["size"], reverse=True)
        else:
            items.sort(key=lambda x: x[1]["added"], reverse=True)
        return items

    def counts(self) -> dict:
        c = {cat: 0 for cat in CATEGORIES}
        with self._lock:
            for m in self.index.values():
                c[m["cat"]] = c.get(m["cat"], 0) + 1
        return c

    def read_bytes(self, fid: str) -> bytes:
        return b"".join(decrypt_stream(self.dek, fid, os.path.join(self.blobs, fid)))

    def decrypt_to(self, fid: str, dest: str) -> str:
        tmp = dest + ".part"
        try:
            with open(tmp, "wb") as f:
                for chunk in decrypt_stream(self.dek, fid, os.path.join(self.blobs, fid)):
                    f.write(chunk)
            os.replace(tmp, dest)
        except BaseException:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
        return dest

    def decrypt_to_temp(self, fid: str) -> str:
        """فك تشفير مؤقت للعرض. يُمسح عند القفل أو الخروج."""
        d = os.path.join(self.temp_root, secrets.token_hex(8))
        os.makedirs(d, exist_ok=True)
        hide_path(self.temp_root)
        return self.decrypt_to(fid, os.path.join(d, safe_filename(self.info(fid)["name"])))

    # ---------- استرجاع وحذف ----------
    def export(self, fid: str, dest: str, remove: bool = True) -> str:
        """dest إما مجلد أو مسار ملف كامل. لا يكتب فوق ملف موجود أبداً."""
        if os.path.isdir(dest):
            dest = os.path.join(dest, safe_filename(self.info(fid)["name"]))
        final = self.decrypt_to(fid, unique_path(dest))
        if remove:
            self.delete([fid])
        return final

    def rename(self, fid: str, new_name: str) -> None:
        new_name = safe_filename((new_name or "").strip())
        with self._lock:
            self.index[fid]["name"] = new_name
            self.index[fid]["cat"] = category_for(new_name)
            self._save_index()

    def delete(self, fids) -> None:
        with self._lock:
            for fid in list(fids):
                try:
                    os.remove(os.path.join(self.blobs, fid))
                except FileNotFoundError:
                    pass
                self.index.pop(fid, None)
            self._save_index()
