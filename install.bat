@echo off
cd /d "%~dp0"
echo Installing Teams Auto-Join...
python -m venv .venv || (echo Python not found. Install it from https://www.python.org/downloads/ and tick "Add to PATH". & pause & exit /b 1)
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip >nul
python -m pip install -r requirements.txt
if not exist timetable.json copy timetable.example.json timetable.json >nul
echo.
echo Done. Next:
echo   1. Open timetable.json and put in your classes and their Teams links.
echo   2. Double-click login.bat and sign in to Teams once.
echo   3. Double-click start.bat and leave it running.
pause
