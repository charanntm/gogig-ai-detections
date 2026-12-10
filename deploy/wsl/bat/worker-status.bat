@echo off
@rem Is the worker running, is it armed for boot, and is anything holding it down?
@rem Needs no sudo - every query it runs is read-only.
setlocal
call "%~dp0_config.bat"

wsl.exe %WSLD% -- bash -lc "cd '%REPO%' && ./deploy/wsl/status.sh"

echo.
pause
endlocal
