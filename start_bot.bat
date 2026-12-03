@echo off
chcp 65001 > nul
echo 家計簿Bot を起動しています...
echo 止めるには Ctrl+C を押してください。
echo.
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" bot.py
) else (
    python bot.py
)
pause
