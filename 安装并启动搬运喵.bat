@echo off
chcp 65001 >nul
cd /d "%~dp0"
PowerShell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install-context-menu.ps1"
if errorlevel 1 (
    echo.
    echo 安装失败。请确认已经完整解压安装包，再重新运行。
    pause
    exit /b 1
)
echo.
echo 安装完成！现在可以右键文件体验搬运喵。
timeout /t 3 >nul
