@echo off
title GPU check
cd /d "%~dp0"
uv run python tools\check_gpu.py
echo.
pause
