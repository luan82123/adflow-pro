@echo off
setlocal
cd /d "%~dp0"
REM Build ban DESKTOP AdFlow Pro (cua so WebView2, khong cua so den, onedir) bang .venv cuc bo.
REM AdFlow.desktop.spec dong template, static, tro giup, khoa cong khai. Khong dong khoa rieng, khoa dev, license demo.
REM Dung: build_windows.bat [shortsha]. Khong truyen thi lay tu git, khong co git thi ghi "dev".
REM Sau khi build: dong goi bo cai bang makensis installer\AdFlowPro.nsi (xem README).
set SHORTSHA=%~1
if "%SHORTSHA%"=="" (
  for /f %%s in ('git rev-parse --short HEAD 2^>nul') do set SHORTSHA=%%s
)
if "%SHORTSHA%"=="" set SHORTSHA=dev
if not exist ".venv\Scripts\python.exe" (
  py -3 -m venv .venv
  if errorlevel 1 ( echo Khong tao duoc .venv. & exit /b 1 )
)
call ".venv\Scripts\python.exe" -m pip install -r requirements.txt pyinstaller "pywebview==6.2.1"
if errorlevel 1 ( echo Cai requirements/pyinstaller/pywebview that bai. & exit /b 1 )
> version.py echo APP_VERSION = "1.0.0-rc+%SHORTSHA%"
if exist "dist\AdFlowPro" rmdir /s /q "dist\AdFlowPro"
call ".venv\Scripts\python.exe" -m PyInstaller --noconfirm --workpath build\desktop AdFlow.desktop.spec
if errorlevel 1 ( echo PyInstaller that bai. & exit /b 1 )
if not exist "dist\AdFlowPro\AdFlowPro.exe" ( echo Khong thay dist\AdFlowPro\AdFlowPro.exe. & exit /b 1 )
if exist "dist\AdFlowPro-%SHORTSHA%-desktop.zip" del /q "dist\AdFlowPro-%SHORTSHA%-desktop.zip"
powershell -NoProfile -Command "Compress-Archive -Path 'dist\AdFlowPro' -DestinationPath 'dist\AdFlowPro-%SHORTSHA%-desktop.zip' -CompressionLevel Optimal"
if errorlevel 1 ( echo Nen zip that bai. & exit /b 1 )
echo XONG: dist\AdFlowPro-%SHORTSHA%-desktop.zip  (phien ban 1.0.0-rc+%SHORTSHA%)
echo DESKTOP_OK > "dist\DESKTOP_OK.txt"
exit /b 0
