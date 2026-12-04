@echo off
cd /d "%~dp0"
echo Start Teams Auto-Join automatically on this Windows PC / server.
echo.
echo   1. When I log in to Windows (browser visible)  - most reliable.
echo      For a server, also turn on automatic login so it logs in after every reboot.
echo   2. When the server starts, even if nobody logs in (browser hidden).
echo      Windows will ask for your account password to save the task.
echo   3. Remove the automatic start.
echo.
choice /c 123 /n /m "Choose 1, 2 or 3: "
set TASK=Teams Auto-Join
if errorlevel 3 goto remove
if errorlevel 2 goto boot

schtasks /Create /TN "%TASK%" /TR "\"%~dp0start.bat\"" /SC ONLOGON /RU "%USERDOMAIN%\%USERNAME%" /IT /F
goto done

:boot
schtasks /Create /TN "%TASK%" /TR "\"%~dp0start.bat\" --headless" /SC ONSTART /RU "%USERDOMAIN%\%USERNAME%" /RP * /F
goto done

:remove
schtasks /Delete /TN "%TASK%" /F
goto end

:done
echo.
echo Done. To keep it awake for classes, set Sleep to Never:
echo   powercfg /change standby-timeout-ac 0
:end
pause
