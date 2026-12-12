@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title O.R.B.I.T. - Setup portable
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
where py >nul 2>nul
if errorlevel 1 goto fallback
py -3 -X utf8 scripts\setup_auto.py --tidy %*
goto done
:fallback
where python >nul 2>nul
if errorlevel 1 goto missing
python -X utf8 scripts\setup_auto.py --tidy %*
:done
set "RC=%ERRORLEVEL%"
if "%RC%"=="0" echo TERMINE : utilise LANCER.bat.
if not "%RC%"=="0" echo SETUP non valide. Consulte le dernier rapport et le journal local.
pause
exit /b %RC%
:missing
echo Python 3.11+ requis pour SETUP. Pour un runtime deja installe, utilise LANCER.bat.
pause
exit /b 1
