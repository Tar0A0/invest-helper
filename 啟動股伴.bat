@echo off
chcp 65001 >nul
title 股伴
cd /d "%~dp0"
set "PY="
for %%P in ("py -3" "python" "python3") do if not defined PY %%~P -c "import sys; sys.exit(sys.version_info < (3, 12))" >nul 2>nul && set "PY=%%~P"
if defined PY goto start
echo.
echo   找不到 Python 3.12 或更新的版本，股伴還不能啟動。
echo.
echo   1. 打開 https://www.python.org/downloads/ 下載並安裝 Python。
echo   2. 安裝畫面最下面的「Add python.exe to PATH」要打勾。
echo   3. 裝好以後，再點兩下「啟動股伴」。
echo.
pause
exit /b 1
:start
echo.
echo   正在啟動股伴，瀏覽器會自動打開。使用時請讓這個視窗開著，可以縮小。
echo   關掉這個視窗，股伴就會停止。
echo.
%PY% -X utf8 -m stockmate --open
if errorlevel 1 (
  echo.
  echo   股伴停止了，原因寫在上面。
  pause
)
