@echo off
setlocal
set "APP_DIR=%~dp0"
set "PYW=%APP_DIR%.venv\Scripts\pythonw.exe"
if not exist "%PYW%" set "PYW=%USERPROFILE%\.gemini\antigravity\scratch\jarvis-freefall\.venv\Scripts\pythonw.exe"
if not exist "%PYW%" set "PYW=pythonw.exe"
start "" "%PYW%" "%APP_DIR%app.py"
