@echo off
goto bridge_main
rem .......................................................................................................................................................................................................................................................................................................................................................................................................................................................................
goto bridge_main
:bridge_main
cd /d "%~dp0"
title Teams Auto-Join
if not exist .venv\Scripts\python.exe (echo Run install.bat first. & pause & exit /b 1)
rem Runs forever: if the app ever stops (crash, network drop), it starts again after 30 seconds.
rem Pass --headless to keep the browser hidden (used by the server startup task).
:loop
rem Below-normal priority (inherited by its Chrome) so other programs on the server stay fast.
start "" /b /wait /belownormal .venv\Scripts\python.exe -m teams_autojoin run %*
echo App stopped. Restarting in 30 seconds (close this window to stop for good)...
timeout /t 30 /nobreak >nul
goto loop
