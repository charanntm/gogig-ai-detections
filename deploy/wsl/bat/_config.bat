@rem Shared settings for the worker .bat files. Edit this one, not the others.
@rem Called by each of them via:  call "%~dp0_config.bat"

@rem Which WSL distro. Leave EMPTY to use your default distro (`wsl -l -v`
@rem shows which has the *). Set it explicitly if you have more than one.
@rem
@rem Not auto-detected on purpose: `wsl -l -q` outputs UTF-16LE, which cmd's
@rem `for /f` reads as garbage with embedded nulls -- a classic way to get a
@rem distro name that looks right and does not match anything.
set "DISTRO="

@rem The repo path INSIDE WSL (a Linux path, not D:\...). ~ is expanded by bash.
set "REPO=~/gogig-ai-detections"

@rem ---- nothing below here normally needs changing ----------------------
if defined DISTRO (set "WSLD=-d %DISTRO%") else (set "WSLD=")
