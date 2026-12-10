@echo off
@rem Follows the worker's log. Ctrl-C to stop watching (does not stop the worker).
setlocal
call "%~dp0_config.bat"

echo Following logs/worker.log  -  Ctrl-C to stop watching.
echo (This does NOT stop the worker.)
echo.

wsl.exe %WSLD% -- bash -lc "cd '%REPO%' && tail -n 40 -f logs/worker.log"

endlocal
