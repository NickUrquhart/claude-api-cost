@echo off
rem claude-api-cost, installed by Scoop. Runs with Scoop's own Python, by full path.
rem -I: ignore PYTHONPATH, user site-packages and the current folder.
setlocal
set "PY=%~dp0..\..\python\current\python.exe"
if not exist "%PY%" (
  echo claude-api-cost needs Scoop's Python. Run: scoop install main/python 1>&2
  exit /b 1
)
"%PY%" -I "%~dp0run.py" %*
exit /b %errorlevel%
