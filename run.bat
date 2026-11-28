@echo off
REM Start Smart Complaint on Windows from this folder (path-independent).
cd /d "%~dp0"
if not exist venv\Scripts\python.exe (
  python -m venv venv
  venv\Scripts\python -m pip install -r requirements.txt
)
if not exist .env copy .env.example .env
venv\Scripts\python run.py
pause
