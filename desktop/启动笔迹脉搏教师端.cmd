@echo off
chcp 65001 >nul
setlocal DisableDelayedExpansion
if exist "%LOCALAPPDATA%\Programs\InkPulseTeacher\InkPulseTeacher.exe" (
    start "" "%LOCALAPPDATA%\Programs\InkPulseTeacher\InkPulseTeacher.exe"
    exit /b 0
)
if exist "%~dp0platform-tools\adb.exe" set "INKPULSE_ADB=%~dp0platform-tools\adb.exe"
title 笔迹脉搏教师端
python.exe -c "import sys; sys.exit(sys.version_info[:2] < (3, 10))" >nul 2>nul
if errorlevel 1 goto try_launcher
python.exe -B -X utf8 "%~dp0launch.py"
goto finished
:try_launcher
py -3.13 -c "import sys" >nul 2>nul
if errorlevel 1 goto try_default
py -3.13 -B -X utf8 "%~dp0launch.py"
goto finished
:try_default
py -3 -c "import sys; sys.exit(sys.version_info[:2] < (3, 10))" >nul 2>nul
if errorlevel 1 goto missing
py -3 -B -X utf8 "%~dp0launch.py"
goto finished
:missing
echo 请先安装 Python 3.10 或更高版本，然后重新运行本启动器。
goto problem
:finished
if not errorlevel 1 exit /b 0
:problem
set /p "dismiss=请按回车键退出。"
exit /b 1
