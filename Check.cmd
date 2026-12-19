@echo off
setlocal
pushd "%~dp0"
echo Offline compatibility check in a private Android 14 emulator.
python -u tools\compat.py --image 34 --runs 1
set "result=%errorlevel%"
if "%result%"=="2" echo The game process exited or crashed. See results and .local\logs.
if "%result%"=="0" echo Process still alive. Inspect the final screenshot in .local\logs.
if "%result%"=="1" echo Diagnostic tool failed. See the error above.
popd
pause
exit /b %result%
