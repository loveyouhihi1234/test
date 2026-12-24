@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title TaxCap Desktop - Khoi chay

echo ============================================================
echo   TaxCap Desktop - Khoi chay ban nguon - Python + PyWebView
echo ============================================================
echo.

set "PY_CMD="
set "PY_VER="

rem --- Buoc 0: Tim Python 3.10+ that tren may, tranh Microsoft Store stub ---
py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if not errorlevel 1 goto :USE_PY_LAUNCHER

python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if not errorlevel 1 goto :USE_PYTHON

python3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if not errorlevel 1 goto :USE_PYTHON3

goto :NO_PYTHON

:USE_PY_LAUNCHER
set "PY_CMD=py -3"
goto :PYTHON_FOUND

:USE_PYTHON
set "PY_CMD=python"
goto :PYTHON_FOUND

:USE_PYTHON3
set "PY_CMD=python3"
goto :PYTHON_FOUND

:NO_PYTHON
echo [LOI] Chua tim thay Python 3.10 tro len tren may.
echo.
echo Vui long cai dat Python 3.11 hoac 3.12 tai:
echo   https://www.python.org/downloads/
echo Luu y: Tick chon o 'Add python.exe to PATH' khi cai dat.
echo Neu may da cai Python, hay tat 'App execution aliases' cua Python
echo trong Windows Settings roi mo lai file nay.
echo.
pause
exit /b 1

:PYTHON_FOUND
for /f "delims=" %%v in ('%PY_CMD% -c "import sys; print(sys.version.split()[0])"') do set "PY_VER=%%v"
echo [OK] Phat hien Python %PY_VER% [%PY_CMD%]
echo.

rem --- Buoc 1: Tao moi truong ao .venv neu chua co ---
if exist ".venv\Scripts\python.exe" goto :CHECK_DEPS
echo [1/3] Dang tao moi truong ao .venv lan dau...
%PY_CMD% -m venv .venv
if errorlevel 1 goto :VENV_FAIL
if not exist ".venv\Scripts\python.exe" goto :VENV_FAIL
goto :CHECK_DEPS

:VENV_FAIL
echo.
echo [LOI] Khong the tao moi truong ao .venv.
echo Hay kiem tra quyen ghi thu muc hien tai hoac cai lai Python 3.11/3.12.
echo.
pause
exit /b 1

:CHECK_DEPS
if exist ".venv\.deps_installed_v2" goto :LAUNCH_APP
echo [2/3] Dang cai dat cac thu vien cot loi lan dau - vui long cho 1-2 phut...
".venv\Scripts\python.exe" -m pip install --upgrade pip --disable-pip-version-check
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check "pywebview>=5.3.0" "requests>=2.32.0" "websocket-client>=1.8.0" "openpyxl>=3.1.5" "pypdf>=5.1.0" "Pillow>=10.4.0"
if errorlevel 1 goto :DEPS_FAIL

echo.
echo [2/3] Dang cai dat thu vien giai Captcha ONNX tuy chon...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check "numpy>=1.26.4" "onnxruntime>=1.19.0"
if errorlevel 1 goto :ONNX_WARN
goto :MARK_DEPS_OK

:ONNX_WARN
echo.
echo [CANH BAO] Chua cai duoc onnxruntime/numpy cho Python %PY_VER%.
echo   - Phan he Hoa don dien tu - HDDT van hoat dong 100%% binh thuong.
echo   - Neu can giai Captcha ONNX cho DVC/Thue dien tu, hay dung Python 3.11 hoac 3.12.
echo.
goto :MARK_DEPS_OK

:MARK_DEPS_OK
echo ok > ".venv\.deps_installed_v2"
goto :LAUNCH_APP

:DEPS_FAIL
echo.
echo [LOI] Cai dat thu vien cot loi that bai.
echo Hay kiem tra ket noi mang, tat VPN/Proxy chan PyPI, hoac dung Python 3.11/3.12.
echo Neu truoc do thu muc .venv bi hong, hay xoa thu muc .venv va chay lai.
echo.
pause
exit /b 1

:LAUNCH_APP
echo [3/3] Dang mo ung dung TaxCap Desktop...
echo.
".venv\Scripts\python.exe" app.py
set EXIT_CODE=%errorlevel%
if not "%EXIT_CODE%"=="0" goto :APP_ERROR
goto :END_OK

:APP_ERROR
echo.
echo ============================================================
echo [LOI] TaxCap Desktop vua dong voi ma loi %EXIT_CODE%.
echo Chi tiet loi da duoc luu tai: "%APPDATA%\TaxCapDesktop\taxcap_error.log"
echo ============================================================
echo.
pause
exit /b %EXIT_CODE%

:END_OK
endlocal
exit /b 0
