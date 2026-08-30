@echo off
cd /d "%~dp0"
if exist "%~dp0PawPaste.exe" (
    start "PawPaste" "%~dp0PawPaste.exe"
) else (
    start "PawPaste" pythonw "%~dp0pawpaste.py"
)
