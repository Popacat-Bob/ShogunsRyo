@echo off
title Fix OCR model permissions

net session >nul 2>&1
if %errorlevel% neq 0 (
    echo Requesting administrator rights...
    powershell -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)

echo Giving your user account access to "%USERPROFILE%\.paddlex" ...
icacls "%USERPROFILE%\.paddlex" /grant "%USERNAME%:(OI)(CI)F" /T /C >nul
echo.
echo Done. Files downloaded while running as administrator can now be read by normal windows too.
pause
