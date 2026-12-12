@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title O.R.B.I.T. - Developer Kit
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
if exist ".build-venv\Scripts\python.exe" goto :venv
where py >nul 2>nul
if not errorlevel 1 goto :py
where python >nul 2>nul
if not errorlevel 1 goto :python
echo Python 3.11+ requis pour les outils de developpement.
pause
exit /b 1
:venv
".build-venv\Scripts\python.exe" -X utf8 scripts\odk_entry.py %*
goto :done
:py
py -3 -X utf8 scripts\odk_entry.py %*
goto :done
:python
python -X utf8 scripts\odk_entry.py %*
:done
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" pause
exit /b %RC%
