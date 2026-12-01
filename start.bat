@echo off
cd /d "%~dp0"
title Teams Auto-Join
call .venv\Scripts\activate.bat
python -m teams_autojoin list
echo.
python -m teams_autojoin run
pause
