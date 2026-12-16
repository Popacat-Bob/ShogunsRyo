@echo off
title UI probe

:: Needs administrator rights, like run.bat (the OCR models were downloaded as administrator).
net session >nul 2>&1
if %errorlevel% neq 0 (
    echo Requesting administrator rights...
    powershell -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)

cd /d "%~dp0"
set OCR_FAST=1
set MOUSE_SPEED=fast
uv run python tools\ui_probe.py
echo.
pause
