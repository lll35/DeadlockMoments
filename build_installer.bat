@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

call build_exe.bat nopause || exit /b 1

set ISCC=
for %%P in ("%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" "%ProgramFiles%\Inno Setup 6\ISCC.exe" "%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe") do if exist %%P set ISCC=%%~P
if "%ISCC%"=="" (
  echo.
  echo Не найден Inno Setup 6. Установите: https://jrsoftware.org/isdl.php  или  winget install JRSoftware.InnoSetup
  pause
  exit /b 1
)
for /f %%V in ('py -c "import core;print(core.APP_VERSION)"') do set VER=%%V
"%ISCC%" /DAppVersion=%VER% installer\DeadlockMoments.iss || (pause & exit /b 1)
echo.
echo Установщик: dist_installer\DeadlockMoments-Setup-%VER%.exe
pause
