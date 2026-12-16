@echo off
chcp 65001 >nul
title TransNote »ØÍË
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0app\scripts\git-restore.ps1" %*
echo.
pause