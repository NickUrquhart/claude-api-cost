@echo off
rem claude-api-cost, installed by Scoop. Runs with Scoop's own Python, by full path.
rem -I: ignore PYTHONPATH, user site-packages and the current folder.
setlocal
set "PY=%~dp0..\..\python\current\python.exe"
if not exist "%PY%" (
  echo claude-api-cost needs Scoop's Python. Run: scoop install main/python 1>&2
  exit /b 1
)
rem `uninstall` deletes this file while it runs. (goto) ends the batch file first, so cmd.exe
rem never tries to read the rest of a file that is gone; Python's exit code is passed on.
(goto) 2>nul & "%PY%" -I "%~dp0run.py" %*
