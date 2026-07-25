@echo off
chcp 65001 >nul
cd /d %~dp0\backend
echo ============================================
echo   集团通讯卡台账管理系统  正在启动...
echo ============================================
echo.
echo   本机访问:   http://localhost:8000
echo   局域网访问: http://本机IP:8000  (下方 ipconfig 可查看)
echo.
ipconfig | findstr /i "IPv4"
echo.
echo   关闭本窗口即停止服务。
echo ============================================
python -m uvicorn app:app --host 0.0.0.0 --port 8000
pause
