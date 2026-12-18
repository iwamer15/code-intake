@echo off
rem Open code-intake (double-click)
cd /d "%~dp0"
set "CHECK=import sys; sys.exit(sys.version_info < (3, 10))"
py -3 -c "%CHECK%" >nul 2>nul
if not errorlevel 1 (
  py -3 -m code_intake
  goto done
)
python -c "%CHECK%" >nul 2>nul
if not errorlevel 1 (
  python -m code_intake
  goto done
)
echo Python 3.10 or later was not found.
pause
exit /b 1
:done
if errorlevel 1 pause
