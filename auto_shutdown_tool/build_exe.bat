@echo off
setlocal
cd /d "%~dp0"

if not exist "venv\Scripts\python.exe" (
  echo [1/4] Creating venv...
  python -m venv venv
  if errorlevel 1 goto fail
) else (
  echo [1/4] Using existing venv...
)

echo [2/4] Installing dependencies...
venv\Scripts\python.exe -m pip install -r requirements.txt
if errorlevel 1 goto fail

echo [3/4] Creating icon...
venv\Scripts\python.exe make_icon.py
if errorlevel 1 goto fail

echo [4/4] Building exe...
venv\Scripts\python.exe -m PyInstaller ^
  --noconfirm ^
  --clean ^
  --windowed ^
  --noconsole ^
  --name AutoShutdownTool ^
  --icon assets\shutdown_clock.ico ^
  --add-data "assets\shutdown_clock.ico;assets" ^
  auto_shutdown.py
if errorlevel 1 goto fail

echo.
echo Build complete: dist\AutoShutdownTool\AutoShutdownTool.exe
pause
exit /b 0

:fail
echo.
echo Build failed. Please check the error message above.
pause
exit /b 1
