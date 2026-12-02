@echo off
setlocal
title Vedio AI
chcp 65001 >nul
set "PSModulePath="
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -ExecutionPolicy RemoteSigned -File "%~dp0launch.ps1"
if errorlevel 1 pause
