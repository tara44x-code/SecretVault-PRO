@echo off
REM Build a single Calculator.exe with the icon
pip install -r requirements.txt pyinstaller
pyinstaller --noconfirm --clean --onefile --noconsole ^
  --name Calculator ^
  --icon assets\calc.ico ^
  --add-data "assets;assets" ^
  --collect-data customtkinter ^
  --collect-all tkinterdnd2 ^
  secret_vault.py
echo.
echo Done: dist\Calculator.exe
pause
