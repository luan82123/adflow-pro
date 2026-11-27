@echo off
setlocal
cd /d "%~dp0"
REM Build ban ban tren may Windows bang .venv cuc bo. Khong cai vao Python cua user.
REM AdFlow.sold.spec dong template, tro giup, khoa cong khai. Khong dong khoa rieng, khong dong license demo.
if not exist ".venv\Scripts\python.exe" (
  py -3 -m venv .venv
  if errorlevel 1 (
    echo Khong tao duoc .venv. Cai dat that bai.
    exit /b 1
  )
)
call ".venv\Scripts\python.exe" -m pip install -r requirements.txt pyinstaller
if errorlevel 1 (
  echo Cai dat requirements hoac pyinstaller that bai.
  exit /b 1
)
set SHORTSHA=unknown
for /f %%s in ('git rev-parse --short HEAD') do set SHORTSHA=%%s
> version.py echo APP_VERSION = "1.0.0-rc+%SHORTSHA%"
call ".venv\Scripts\python.exe" -m PyInstaller --noconfirm AdFlow.sold.spec
if errorlevel 1 (
  echo PyInstaller that bai.
  exit /b 1
)
if not exist "dist\AdFlowPro.exe" (
  echo Khong thay dist\AdFlowPro.exe.
  exit /b 1
)
echo Ban exe: dist\AdFlowPro.exe
echo Phien ban: 1.0.0-rc+%SHORTSHA%
echo Dong cua so console se thoat AdFlow.
echo Ban ban ket noi qua AdFlow. Khong can dan ADFLOW_APP_SECRET.
echo ADFLOW_BROKER_URL la tuy chon. Mac dinh da tro https://adflow-broker.adflowpro.workers.dev
exit /b 0
