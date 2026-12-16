@echo off
title Repair OpenCV
cd /d "%~dp0"

echo === 1. Checking pyproject.toml has the OpenCV fix ===
findstr /c:"opencv-contrib-python" pyproject.toml >nul
if errorlevel 1 goto oldtoml
findstr /c:"override-dependencies" pyproject.toml >nul
if errorlevel 1 goto oldtoml
echo OK, pyproject.toml is the fixed one.

echo.
echo === 2. Deleting the old .venv folder ===
if exist .venv (
    rmdir /s /q .venv
    if exist .venv (
        echo [ERROR] Could not delete .venv. Close any other PowerShell or run.bat windows and try again.
        pause
        exit /b 1
    )
)
echo Done.

echo.
echo === 3. Reinstalling everything with uv sync (big download, please wait) ===
uv sync
if errorlevel 1 (
    echo.
    echo [ERROR] uv sync failed. Copy the red text above and send it to Claude.
    pause
    exit /b 1
)

echo.
echo === 4. OpenCV packages installed. There must be exactly ONE line below ===
uv pip list 2>nul | findstr /i opencv

echo.
echo === 5. Testing import cv2 ===
uv run python -c "import cv2; print('cv2 OK, version', cv2.__version__)"

echo.
echo Finished. Send Claude everything above if anything looks wrong.
pause
exit /b 0

:oldtoml
echo.
echo [ERROR] This pyproject.toml is the OLD one. Replace it with the new pyproject.toml
echo from Claude, save it in this folder, and run this file again.
pause
exit /b 1
