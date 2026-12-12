@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
if exist ".orbit-launch-mode" goto selected
if exist "ORBIT.exe" goto classic
if exist "ORBIT_RUNTIME\ORBIT-RD.exe" goto modular
goto missing
:selected
findstr /x /l /c:"modular" ".orbit-launch-mode" >nul 2>nul
if not errorlevel 1 goto modular
findstr /x /l /c:"classic" ".orbit-launch-mode" >nul 2>nul
if not errorlevel 1 goto classic
goto missing
:modular
if not exist "ORBIT_RUNTIME\ORBIT-RD.exe" goto missing
start "" /D "%~dp0ORBIT_RUNTIME" "%~dp0ORBIT_RUNTIME\ORBIT-RD.exe"
exit /b 0
:classic
if not exist "ORBIT.exe" goto missing
start "" "%~dp0ORBIT.exe"
exit /b 0
:missing
echo Lance SETUP_EXE.bat pour preparer ORBIT.
pause
exit /b 1
