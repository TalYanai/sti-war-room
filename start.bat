@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
title STI War Room

where python >nul 2>nul
if errorlevel 1 (
  echo [!] Python was not found. Install Python 3.10+ from https://www.python.org/downloads/ ^(check "Add to PATH"^).
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo [*] Creating virtual environment...
  python -m venv .venv || (echo [!] Failed to create venv & pause & exit /b 1)
)

rem Install / update dependencies only when requirements.txt changed
fc /b requirements.txt ".venv\installed-requirements.txt" >nul 2>nul
if errorlevel 1 (
  echo [*] Installing dependencies ^(first run can take a few minutes^)...
  ".venv\Scripts\python.exe" -m pip install --upgrade pip >nul
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt || (echo [!] pip install failed & pause & exit /b 1)
  copy /y requirements.txt ".venv\installed-requirements.txt" >nul
)

if not exist ".env" (
  copy ".env.example" ".env" >nul
  echo [!] Created .env - open it and paste your GEMINI_API_KEY or ANTHROPIC_API_KEY.
  notepad .env
)

".venv\Scripts\python.exe" run.py
if errorlevel 1 pause
