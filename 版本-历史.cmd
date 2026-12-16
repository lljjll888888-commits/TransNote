@echo off
chcp 65001 >nul
title TransNote ÀúÊ·
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0app\scripts\git-log.ps1" %*
echo.
pause