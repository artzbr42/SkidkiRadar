@echo off
chcp 65001 >nul
cd /d "%~dp0"
python -m pip install --upgrade pywebview "pythonnet>=3.2" pyinstaller || goto fail
python -m PyInstaller --noconfirm --noconsole --onefile --collect-all webview --add-data "ui.html;." --name SkidkiRadar app.py || goto fail
echo.
echo Готово: dist\SkidkiRadar.exe
explorer dist
pause
exit /b
:fail
echo.
echo Сборка не удалась. Пришлите текст из этого окна.
pause
