@echo off
chcp 65001 >nul
set "PROJECT_DIR=%~dp0"
cd /d "%PROJECT_DIR%"
if not exist "%PROJECT_DIR%data" mkdir "%PROJECT_DIR%data"
"%PROJECT_DIR%.venv\Scripts\python.exe" -m backend.pipeline %* >> "%PROJECT_DIR%data\daily_run.log" 2>&1
