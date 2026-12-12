@echo off
setlocal
cd /d "%~dp0"
where py >nul 2>nul
if errorlevel 1 (
  echo CPython officiel x64 et son lanceur py sont requis sur la machine de production.
  pause
  exit /b 1
)
py -3 -X utf8 "%~dp0produire_ga.py"
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" echo Production non validee. Ne pas publier les fichiers incomplets.
pause
exit /b %RC%
