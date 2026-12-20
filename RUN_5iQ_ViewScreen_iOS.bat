@echo off
cd /d "%~dp0"
set "PYW=%~dp0..\.conda\pythonw.exe"
if not exist "%PYW%" set "PYW=pythonw.exe"
start "" "%PYW%" "%~dp0view_screen_ios.py"
