@echo off
@rem Stops the worker AND keeps it down across reboots, until worker-resume.bat.
@rem Use before a Windows update, or when you want the GPU for something else.
setlocal
call "%~dp0_config.bat"

set "REASON=stopped from Windows by %USERNAME% on %DATE% %TIME%"

echo Stopping the worker and keeping it down until you resume.
echo It waits for the analysis in hand. Leave this window open.
echo.

wsl.exe %WSLD% -- bash -lc "cd '%REPO%' && ./deploy/wsl/stop.sh --keep-stopped '%REASON%'"

echo.
pause
endlocal
