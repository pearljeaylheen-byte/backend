@echo off
cd /d "%~dp0"

rem Clears CA settings left over from other programs (fixes pip SSL errors)
set REQUESTS_CA_BUNDLE=
set SSL_CERT_FILE=
set CURL_CA_BUNDLE=

echo [1/3] Setting up Python backend...
cd backend
if not exist .venv python -m venv .venv
call .venv\Scripts\activate.bat
python -m pip install -q -r requirements.txt
if errorlevel 1 goto :error

echo [2/3] Building frontend...
cd ..\frontend
call npm install
if errorlevel 1 goto :error
call npm run build
if errorlevel 1 goto :error
cd ..\backend

echo [3/3] Starting Offline Karaoke at http://127.0.0.1:8000
echo Keep this window open. Press Ctrl+C to stop.
start "" cmd /c "timeout /t 3 >nul & start http://127.0.0.1:8000"
uvicorn main:app --host 127.0.0.1 --port 8000
goto :end

:error
echo.
echo Something failed. Read the error above.
cd /d "%~dp0"

:end
pause
