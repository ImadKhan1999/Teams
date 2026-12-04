@echo off
cd /d "%~dp0"
call .venv\Scripts\activate.bat
python -m teams_autojoin login
pause
