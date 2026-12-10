@echo off
rem 重新打包 OBS声音修复.exe（改完 obs_audio_fix.py 后双击这个）
cd /d "%~dp0"
if not exist ".venv\Scripts\pyinstaller.exe" (
  echo 正在创建虚拟环境...
  py -3.12 -m venv .venv || goto :err
  .venv\Scripts\python.exe -m pip install --upgrade pip
  .venv\Scripts\python.exe -m pip install -r requirements.txt pyinstaller || goto :err
)
.venv\Scripts\pyinstaller.exe --noconfirm --onefile --windowed --name "OBS声音修复" ^
  --hidden-import pycaw.pycaw --hidden-import comtypes --collect-submodules pycaw ^
  obs_audio_fix.py || goto :err
echo.
echo 打包完成：dist\OBS声音修复.exe
copy /y "dist\OBS声音修复.exe" "%USERPROFILE%\Desktop\OBS声音修复.exe" >nul
echo 已覆盖桌面版本。
pause
exit /b 0

:err
echo.
echo 打包失败，请看上面的报错。
pause
exit /b 1
