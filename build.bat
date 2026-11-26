@echo off
REM Build a single Calculator.exe with the icon
if not exist vlc\libvlc.dll (
  echo Copy libvlc.dll, libvlccore.dll and plugins from VLC into a folder named vlc first
  pause
  exit /b 1
)
pip install -r requirements.txt pyinstaller
pyinstaller --noconfirm --clean --onefile --noconsole ^
  --name Calculator ^
  --icon assets\calc.ico ^
  --add-data "assets;assets" ^
  --add-data "vlc;vlc" ^
  --collect-data customtkinter ^
  --collect-all tkinterdnd2 ^
  secret_vault.py
echo.
echo Done: dist\Calculator.exe
pause
