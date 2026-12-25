@echo off
cd /d "%~dp0"
where pythonw >nul 2>nul || (echo Install Python from python.org and tick "Add python.exe to PATH" & pause & exit /b)
start "" pythonw app.py
