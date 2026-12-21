@echo off
setlocal
cd /d "%~dp0.."
if not exist "venv\Scripts\python.exe" (
  echo Project Python was not found.
  pause
  exit /b 1
)
echo Starting the current combat release on port 15832.
echo The existing service on port 15830 is left running.
echo Open http://127.0.0.1:15832/ after the server is ready.
echo Keep this window open while playing. Ctrl+C stops this new service.
"venv\Scripts\python.exe" -X utf8 -m demos.combat.src.app --port 15832
echo.
echo The new service has exited. The old service was not stopped.
pause
