@echo off
@rem Stops the worker cleanly: it finishes the analysis it is in the middle of,
@rem posts that result, then exits. A reboot starts it again.
@rem
@rem To keep it down across a reboot instead, use worker-stop-until-resumed.bat
@rem
@rem This runs sudo inside WSL, so it may ask for your WSL password. The window
@rem stays open for you to type it. See allow-sudoless-control.sh to skip that.
setlocal
call "%~dp0_config.bat"

echo Stopping the worker. It waits for the analysis in hand - up to 15 minutes
echo with a large model. Leave this window open.
echo.

wsl.exe %WSLD% -- bash -lc "cd '%REPO%' && ./deploy/wsl/stop.sh"

echo.
pause
endlocal
