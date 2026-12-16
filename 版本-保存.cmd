@echo off
chcp 65001 >nul
title TransNote ±£´æ
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0app\scripts\git-save.ps1" %*
echo.
pause