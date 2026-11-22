@echo off
rem Start the FoxProfile web panel and API from this folder, preferring the project's virtual environment.
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -m src.server
) else (
    python -m src.server
)
