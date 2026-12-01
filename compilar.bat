@echo off
cd /d "%~dp0"
pip install pyinstaller flask flask-socketio
pyinstaller --onefile --noconsole --name DamasGratis --add-data "templates;templates" --add-data "static;static" --hidden-import engineio.async_drivers.threading server.py
echo.
echo Listo: el ejecutable esta en la carpeta dist\DamasGratis.exe
pause
