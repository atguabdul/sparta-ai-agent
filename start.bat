@echo off
cd /d "%~dp0"
if exist .venv\Scripts\sparta.exe goto run
echo Installing Sparta. This happens once and takes about a minute...
python -m venv .venv || goto failed
.venv\Scripts\python.exe -m pip install -q --disable-pip-version-check -e . || goto failed
:run
echo Sparta is opening in your browser. Close this window to stop it.
.venv\Scripts\sparta.exe gui
if errorlevel 1 pause
exit /b
:failed
echo.
echo The installation failed. Install Python 3.10 or newer from python.org,
echo tick "Add python.exe to PATH", check your internet, then try again.
pause
exit /b 1
