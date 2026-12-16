@echo off
title ShogunsRyo GUI

:: Re-launch as administrator if not already (needed so Roblox accepts clicks)
net session >nul 2>&1
if %errorlevel% neq 0 (
    echo Requesting administrator rights...
    powershell -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)

:: Run from the folder this file is in
cd /d "%~dp0"

where uv >nul 2>&1
if %errorlevel% neq 0 (
    echo.
    echo [ERROR] uv is not installed or not on PATH.
    echo Install it with:  winget install --id=astral-sh.uv -e
    echo.
    pause
    exit /b 1
)

:: Use the Python that uv manages (3.12), never a newer system Python
set UV_PYTHON_PREFERENCE=only-managed

:: The window reads and writes .env itself, so the keys and settings are set there (Config tab).
if exist ".env" (
    uv run --env-file .env python -m shogunsryo.gui
) else (
    uv run python -m shogunsryo.gui
)

if %errorlevel% neq 0 (
    echo.
    echo The window closed with an error. Copy the text above and send it along.
    pause
)
