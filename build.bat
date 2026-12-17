@echo off
setlocal EnableExtensions
cd /d %~dp0

echo ============================================
echo   KARTPULSE v1.0 - OPTIMIZED BUILD (Fast + Small)
echo ============================================
echo.

rem 1. Ищем Python
where py >nul 2>nul
if errorlevel 1 (
  where python >nul 2>nul
  if errorlevel 1 (
    echo [ERROR] Python not found.
    echo Install Python 3.10+ from https://python.org
    pause
    exit /b 1
  )
  set "PY=python"
) else (
  set "PY=py"
)

rem 2. Создаем чистое виртуальное окружение (если его еще нет)
echo [1/4] Creating clean virtual environment (venv)...
if not exist venv (
  %PY% -m venv venv
)

rem 3. Активируем окружение и ставим ТОЛЬКО нужные библиотеки
echo [2/4] Installing minimal dependencies inside venv...
call venv\Scripts\activate.bat
python -m pip install --upgrade pip >nul
python -m pip install -r requirements.txt pyinstaller
if errorlevel 1 (
  echo [ERROR] Could not install dependencies.
  pause
  exit /b 1
)

rem 4. Собираем в режиме ONEDIR (папка) вместо ONEFILE (один архив)
echo.
echo [3/4] Building KARTPULSE (ONEDIR mode for instant launch)...
rem Внимание: мы игнорируем старый .spec файл, чтобы принудительно включить папочный режим
python -m PyInstaller --noconfirm --windowed --onedir --icon="kartpulse.ico" --add-data "kartpulse.png;." --add-data "kartpulse.ico;." --name="KARTPULSE" KARTPULSE.py

if errorlevel 1 (
  echo [ERROR] Build failed. Read the output above.
  pause
  exit /b 1
)

rem 5. Очистка временных файлов
echo.
echo [4/4] Done!
if exist dist\KARTPULSE\KARTPULSE.exe (
  rmdir /s /q build 2>nul
  echo.
  echo   ============================================
  echo   OUTPUT: dist\KARTPULSE\ (FOLDER)
  echo   The EXE is inside this folder.
  echo   This folder starts INSTANTLY (no unpacking delay).
  echo   You can zip this folder and send it to anyone.
  echo   ============================================
  echo.
  start explorer dist
) else (
  echo [ERROR] dist\KARTPULSE\KARTPULSE.exe not found - see output above.
)
pause