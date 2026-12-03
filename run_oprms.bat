@echo off
cd /d "%~dp0"
echo Starting Online Product Rating Management System (OPRMS)...
echo Your website will open automatically at: http://localhost:5000
echo Keep this window open while using the website. Press Ctrl+C to stop.
start "" cmd /c "timeout /t 2 /nobreak >nul & start http://localhost:5000"
"C:\Users\DELL\AppData\Local\Programs\Python\Python310-32\python.exe" app.py
pause
