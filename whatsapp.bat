@echo off
goto bridge_main
rem .........................................................................................................................................................................................................................................................................................................................................................................................................................................................................................................................................................................................................................................................................................................................................
goto bridge_main
:bridge_main
cd /d "%~dp0whatsapp-bot"
title Teams Auto-Join WhatsApp bot
mode con: cols=110 lines=50
where node >nul 2>nul || (echo Node.js is not installed. Get it from https://nodejs.org & pause & exit /b 1)
if not exist node_modules (
  echo Installing the WhatsApp bot, one time only...
  set PUPPETEER_SKIP_DOWNLOAD=true
  call npm install --no-audit --no-fund
)
if not exist config.json copy config.example.json config.json >nul
rem First run shows a QR code here: on your phone open WhatsApp > Settings > Linked devices > Link a device.
rem Keeps running; restarts after 30 seconds if it stops.
:loop
start "" /b /wait /belownormal node index.js
echo Bot stopped. Restarting in 30 seconds (close this window to stop for good)...
timeout /t 30 /nobreak >nul
goto loop
