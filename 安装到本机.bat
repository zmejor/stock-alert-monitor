@echo off
chcp 65001 >nul
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup_tasks.ps1"
if errorlevel 1 (
    echo.
    echo 安装失败，请把上面的错误信息截图反馈。
    pause
    exit /b 1
)
echo.
echo 安装完成：已注册计划任务并创建桌面/开机快捷方式。
echo 首次打开状态面板会自动弹出“推送接口配置”，请粘贴自己的企业微信群机器人 Webhook。
if exist "%~dp0python\pythonw.exe" (
    start "" "%~dp0python\pythonw.exe" "status_panel.pyw"
)
pause