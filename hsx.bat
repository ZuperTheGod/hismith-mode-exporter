@echo off
cd /d "%~dp0"
python -m pip install -q -r requirements.txt
echo.
echo === Hismith Mode Exporter ===
echo  1. Copy Hismith app from phone to emulator (USB)
echo  2. Copy Hismith app from phone to emulator (Wi-Fi)
echo  3. Capture + decode my modes
echo  4. Pair with my videos
echo  5. Review page
set /p C=Choose 1-5: 
if "%C%"=="1" python hsx.py install-app
if "%C%"=="2" python hsx.py install-app --wifi
if "%C%"=="3" python hsx.py capture
if "%C%"=="4" goto pair
if "%C%"=="5" goto review
goto end
:pair
set /p L=Video folder: 
python hsx.py pair --library "%L%"
goto end
:review
set /p L=Video folder: 
python hsx.py review --library "%L%"
:end
pause
