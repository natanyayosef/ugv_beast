@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] Virtual environment not found at ugv_ai_worker\.venv
    exit /b 1
)
set "FIRST=%~1"
if "%FIRST%"=="" (
    .venv\Scripts\python.exe ai_worker.py
) else if "%FIRST:~0,1%"=="-" (
    .venv\Scripts\python.exe ai_worker.py %*
) else (
    .venv\Scripts\python.exe ai_worker.py --url %*
)
