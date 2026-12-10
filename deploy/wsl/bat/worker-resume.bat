@echo off
@rem Clears the stop file (if any) and starts the worker.
setlocal
call "%~dp0_config.bat"

echo Starting the worker.
echo.

wsl.exe %WSLD% -- bash -lc "cd '%REPO%' && ./deploy/wsl/resume.sh"

echo.
pause
endlocal
