@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo === 1/3 Зависимости ===
py -3.12 -m pip --version >nul 2>&1 && (set PY=py -3.12) || (set PY=py)
%PY% -m pip install --upgrade pip || goto :fail
%PY% -m pip install -r requirements.txt || goto :fail

echo === 2/3 Сборка (папка dist\DeadlockMoments) ===
%PY% -m PyInstaller --noconfirm --clean --windowed --name DeadlockMoments --icon assets\app.ico ^
  --collect-all mss --collect-all cv2 --collect-all soundcard --collect-all av ^
  --add-data "assets;assets" main.py || goto :fail

echo === 3/3 Самопроверка собранной программы ===
start /wait "" "dist\DeadlockMoments\DeadlockMoments.exe" --selftest --out "%~dp0selftest_build.txt"
set RC=%errorlevel%
type "%~dp0selftest_build.txt"
if not "%RC%"=="0" goto :fail

echo.
echo Готово: dist\DeadlockMoments\DeadlockMoments.exe
echo Установщик: build_installer.bat
if not "%1"=="nopause" pause
exit /b 0

:fail
echo.
echo Сборка или проверка завершились с ошибкой.
if not "%1"=="nopause" pause
exit /b 1
