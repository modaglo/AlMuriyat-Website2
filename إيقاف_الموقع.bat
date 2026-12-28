@echo off
setlocal EnableExtensions
chcp 65001 >nul
title إيقاف موقع إسطبل الموريات للفروسية

cd /d "%~dp0"
set "PROJECT_DIR=%CD%"
set "PORT=8000"
set "PID_FILE=%PROJECT_DIR%\data\.server.pid"

echo ========================================================
echo   إسطبل الموريات للفروسية - إيقاف الخادم بأمان
echo ========================================================
echo.

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$ErrorActionPreference = 'SilentlyContinue';" ^
  "$pidFile = '%PID_FILE%';" ^
  "$proj = '%PROJECT_DIR%';" ^
  "$port = %PORT%;" ^
  "$stopped = 0;" ^
  "if (Test-Path -LiteralPath $pidFile) {" ^
  "  $savedPid = (Get-Content -LiteralPath $pidFile | Select-Object -First 1).Trim();" ^
  "  if ($savedPid -match '^\d+$') {" ^
  "    $proc = Get-CimInstance Win32_Process -Filter "ProcessId = $savedPid";" ^
  "    if ($proc -and $proc.CommandLine -and ($proc.CommandLine -like '*backend.main:app*' -or $proc.CommandLine -like '*uvicorn*')) {" ^
  "      Stop-Process -Id ([int]$savedPid) -Force;" ^
  "      $stopped = 1;" ^
  "    }" ^
  "  }" ^
  "  Remove-Item -LiteralPath $pidFile -Force;" ^
  "}" ^
  "if ($stopped -eq 0) {" ^
  "  $conns = Get-NetTCPConnection -LocalPort $port -State Listen;" ^
  "  foreach ($c in $conns) {" ^
  "    $proc = Get-CimInstance Win32_Process -Filter "ProcessId = $($c.OwningProcess)";" ^
  "    if ($proc -and $proc.CommandLine -and ($proc.CommandLine -like '*backend.main:app*')) {" ^
  "      Stop-Process -Id ([int]$proc.ProcessId) -Force;" ^
  "      $stopped = 1;" ^
  "    }" ^
  "  }" ^
  "}" ^
  "if ($stopped -eq 1) { Write-Host 'تم إيقاف خادم إسطبل الموريات للفروسية بأمان دون المساس بقاعدة البيانات.'; exit 0 } else { Write-Host 'لم يتم العثور على خادم إسطبل الموريات قيد التشغيل حالياً.'; exit 0 }"

if errorlevel 1 (
  echo.
  echo [خطأ] تعذر التحقق من حالة الخادم أو إيقافه تلقائياً.
  echo لم يتم حذف أي ملفات أو تعديل قاعدة البيانات.
  echo.
  pause
  exit /b 1
)

echo.
pause
exit /b 0
