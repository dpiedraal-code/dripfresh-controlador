@echo off
chcp 65001 >nul
cd /d "%~dp0"
py -3 --version >nul 2>&1
if errorlevel 1 (
  echo Falta Python. Instalalo desde https://www.python.org/downloads/ y vuelve a abrir este archivo.
  pause
  exit /b 1
)
echo Simulador Drip^&Fresh en marcha. Para cerrarlo, cierra esta ventana.
start "" /b cmd /c "timeout /t 3 /nobreak >nul & start msedge --app=http://127.0.0.1:8080 --window-size=816,519"
py -3 controlador.py --simular --datos "%LOCALAPPDATA%\DripFreshSimulador"
pause
