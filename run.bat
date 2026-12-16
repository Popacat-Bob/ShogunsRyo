@echo off
title ShogunsRyo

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

if not exist ".env" (
    echo.
    echo [ERROR] No .env file found in this folder.
    echo Copy .env.example to .env and put your GEMINI_API_KEY and GROQ_API_KEY in it.
    echo.
    pause
    exit /b 1
)

:: Mouse speed: fast = about 3x quicker. Change to safe if clicks or scrolls start missing.
set MOUSE_SPEED=fast
:: OCR device: auto = GPU if it works, otherwise CPU. Use cpu to force the CPU.
set OCR_DEVICE=auto
:: Speed: 1 = read the one-line boxes of a letter (From, intent, claims...) in one batch. 0 = one by one.
set OCR_FAST=1
:: Records list: the program measures how far one wheel notch scrolls it and steps accordingly.
:: If it ever misreads the list, force a step by removing the :: below (notches per step).
:: set RECORDS_SCROLL_STEP=3
:: Boost: stops Windows slowing this program down while the game is in front. 0 = off.
set BOOST=1
:: Tokens: how hard the Groq GPT-OSS models think (low / medium / high). low costs far fewer tokens.
set GROQ_REASONING=low
:: The models take turns so every free allowance is used evenly. all = every model takes turns;
:: a number N = only the first N take turns and the rest are a reserve (4 keeps the small Mistral models in reserve).
set MODEL_ROTATE=all
:: Only the villages a letter can be about are sent to the model. Remove the :: to send all six.
:: set SEND_ALL_VILLAGES=1

echo.
echo Starting... (first run installs packages and can take a few minutes)
echo Put Roblox in fullscreen, then press P to start/stop. Ctrl+C here to quit.
echo.

uv run --env-file .env python -m shogunsryo.main

echo.
echo Stopped.
pause
