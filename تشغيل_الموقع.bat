@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
title تشغيل موقع إسطبل الموريات للفروسية

cd /d "%~dp0"
set "PROJECT_DIR=%CD%"
set "PORT=8000"
set "URL=http://127.0.0.1:%PORT%"
set "HEALTH_URL=%URL%/api/health"
set "VENV_DIR=%PROJECT_DIR%\.venv"
set "VENV_PY=%VENV_DIR%\Scripts\python.exe"
set "REQ_FILE=%PROJECT_DIR%\requirements.txt"
set "REQ_STAMP=%VENV_DIR%\.requirements.installed"
set "DATA_DIR=%PROJECT_DIR%\data"
set "PID_FILE=%DATA_DIR%\.server.pid"
set "LOG_FILE=%DATA_DIR%\server_runtime.log"

if not exist "%DATA_DIR%" mkdir "%DATA_DIR%"

echo ========================================================
echo   إسطبل الموريات للفروسية - تشغيل الموقع محلياً
echo ========================================================
echo.

REM 1) Check if Al-Muriyat server is already running
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "try { $r = Invoke-RestMethod -Uri '%HEALTH_URL%' -TimeoutSec 2; if ($r.app -eq 'al-muriyat-equestrian') { exit 0 } else { exit 1 } } catch { exit 1 }"
if "%ERRORLEVEL%"=="0" (
  echo الخادم يعمل بالفعل على %URL%
  goto :OPEN_BROWSER
)

REM 2) Detect a compatible Python version (3.10+)
set "SYS_PY="
where py >nul 2>nul
if "%ERRORLEVEL%"=="0" (
  py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)" >nul 2>nul
  if "%ERRORLEVEL%"=="0" set "SYS_PY=py -3"
)

if not defined SYS_PY (
  where python >nul 2>nul
  if "%ERRORLEVEL%"=="0" (
    python -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)" >nul 2>nul
    if "%ERRORLEVEL%"=="0" set "SYS_PY=python"
  )
)

if not defined SYS_PY (
  where python3 >nul 2>nul
  if "%ERRORLEVEL%"=="0" (
    python3 -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)" >nul 2>nul
    if "%ERRORLEVEL%"=="0" set "SYS_PY=python3"
  )
)

if not defined SYS_PY (
  echo [خطأ] لم يتم العثور على إصدار Python متوافق ^(Python 3.10 أو أحدث^).
  echo يرجى تثبيت Python من الموقع الرسمي python.org مع تفعيل خيار:
  echo   Add Python to PATH
  echo ثم أعد تشغيل هذا الملف.
  echo.
  pause
  exit /b 1
)

for /f "delims=" %%v in ('%SYS_PY% -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}')"') do set "PY_VER=%%v"
echo [1/4] تم العثور على Python الإصدار: %PY_VER%

REM 3) Create local virtual environment if needed
if not exist "%VENV_PY%" (
  echo [2/4] جارٍ إنشاء البيئة الافتراضية المحلية ^(.venv^)...
  %SYS_PY% -m venv "%VENV_DIR%"
  if errorlevel 1 (
    echo [خطأ] تعذر إنشاء البيئة الافتراضية المحلية ^(.venv^).
    echo تأكد من توفر صلاحيات الكتابة في مجلد المشروع والمساحة الحرة.
    echo.
    pause
    exit /b 1
  )
) else (
  echo [2/4] البيئة الافتراضية المحلية جاهزة ^(.venv^).
)

REM 4) Install requirements.txt if missing or changed
if not exist "%REQ_FILE%" (
  echo [خطأ] ملف requirements.txt غير موجود داخل مجلد المشروع.
  echo.
  pause
  exit /b 1
)

set "NEED_INSTALL=1"
if exist "%REQ_STAMP%" (
  powershell -NoProfile -ExecutionPolicy Bypass -Command ^
    "$h1 = (Get-FileHash -LiteralPath '%REQ_FILE%' -Algorithm SHA256).Hash; $h2 = (Get-Content -LiteralPath '%REQ_STAMP%' -ErrorAction SilentlyContinue | Select-Object -First 1); if ($h1 -eq $h2) { exit 0 } else { exit 1 }"
  if "%ERRORLEVEL%"=="0" set "NEED_INSTALL=0"
)

if "%NEED_INSTALL%"=="1" (
  echo [3/4] جارٍ تثبيت المتطلبات من requirements.txt...
  "%VENV_PY%" -m pip install --upgrade pip >nul 2>nul
  "%VENV_PY%" -m pip install -r "%REQ_FILE%"
  if errorlevel 1 (
    echo.
    echo [خطأ] فشل تثبيت المكتبات المطلوبة من requirements.txt.
    echo تأكد من الاتصال بالإنترنت ثم أعد المحاولة.
    echo.
    pause
    exit /b 1
  )
  powershell -NoProfile -ExecutionPolicy Bypass -Command ^
    "(Get-FileHash -LiteralPath '%REQ_FILE%' -Algorithm SHA256).Hash | Set-Content -LiteralPath '%REQ_STAMP%' -Encoding ASCII"
) else (
  echo [3/4] المتطلبات مثبتة ومطابقة لملف requirements.txt.
)

REM 5) Start FastAPI server (detached) and record its exact PID
echo [4/4] جارٍ تشغيل خادم FastAPI على %URL%...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$p = Start-Process -FilePath '%VENV_PY%' -ArgumentList '-m','uvicorn','backend.main:app','--host','127.0.0.1','--port','%PORT%' -WorkingDirectory '%PROJECT_DIR%' -WindowStyle Minimized -PassThru; Set-Content -LiteralPath '%PID_FILE%' -Value $p.Id -Encoding ASCII"
if errorlevel 1 (
  echo [خطأ] تعذر تشغيل خادم FastAPI.
  echo.
  pause
  exit /b 1
)

REM 6) Wait until /api/health confirms server is ready (max ~40 seconds)
set "READY=0"
for /l %%i in (1,1,40) do (
  powershell -NoProfile -ExecutionPolicy Bypass -Command ^
    "try { $r = Invoke-RestMethod -Uri '%HEALTH_URL%' -TimeoutSec 2; if ($r.status -eq 'ok' -and $r.app -eq 'al-muriyat-equestrian') { exit 0 } else { exit 1 } } catch { exit 1 }"
  if "!ERRORLEVEL!"=="0" (
    set "READY=1"
    goto :SERVER_READY
  )
  timeout /t 1 /nobreak >nul
)

:SERVER_READY
if "%READY%"=="0" (
  echo.
  echo [خطأ] لم يستجب خادم إسطبل الموريات على %HEALTH_URL% خلال الوقت المحدد.
  echo قد يكون المنفذ %PORT% مستخدماً من تطبيق آخر أو حدث خطأ أثناء التشغيل.
  echo يمكنك إيقاف المحاولة عبر ملف إيقاف_الموقع.bat ثم إعادة المحاولة.
  echo.
  pause
  exit /b 1
)

echo تم تشغيل الخادم بنجاح والتحقق من جاهزيته عبر %HEALTH_URL%.

:OPEN_BROWSER
echo جارٍ فتح الموقع في المتصفح...
set "CHROME_EXE="
if exist "%ProgramFiles%\Google\Chrome\Application\chrome.exe" set "CHROME_EXE=%ProgramFiles%\Google\Chrome\Application\chrome.exe"
if not defined CHROME_EXE if exist "%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe" set "CHROME_EXE=%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"
if not defined CHROME_EXE if exist "%LocalAppData%\Google\Chrome\Application\chrome.exe" set "CHROME_EXE=%LocalAppData%\Google\Chrome\Application\chrome.exe"

if defined CHROME_EXE (
  start "" "%CHROME_EXE%" "%URL%"
) else (
  start "" "%URL%"
)

echo.
echo الموقع يعمل الآن على: %URL%
echo لإيقاف الخادم بأمان، شغّل ملف: إيقاف_الموقع.bat
echo.
pause
exit /b 0
