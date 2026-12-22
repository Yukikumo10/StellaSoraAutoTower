@echo off
chcp 65001 >nul
setlocal
set "TARGET=%~1"
if "%TARGET%"=="" (
    echo 请直接把要卸载扩展的 MaaStellaSora 根目录文件夹拖进此窗口，或粘贴路径后按回车：
    set /p "TARGET="
)
set "TARGET=%TARGET:"=%"
if "%TARGET%"=="" (
    echo [错误] 未输入 MaaStellaSora 目录路径。
    pause
    exit /b 1
)
if not exist "%TARGET%\python\python.exe" (
    echo [错误] 未找到 %TARGET%\python\python.exe，请确认选择的是包含 interface.json 的根目录。
    pause
    exit /b 1
)
"%TARGET%\python\python.exe" "%~dp0install.py" --target "%TARGET%" --uninstall
pause
