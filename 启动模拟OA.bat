@echo off
chcp 65001 >nul
cd /d %~dp0\backend
echo ============================================
echo   模拟OA系统（演示）  正在启动...
echo ============================================
echo.
echo   审批界面: http://localhost:8001
echo   台账系统提交的申请会自动出现在这里，
echo   审批后结果自动回传台账系统。
echo.
echo   关闭本窗口即停止服务。
echo ============================================
python -m uvicorn mock_oa:app --host 0.0.0.0 --port 8001
pause
