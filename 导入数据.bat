@echo off
chcp 65001 >nul
cd /d %~dp0
echo ============================================
echo   导入 / 更新台账数据（从 Excel 到数据库）
echo ============================================
echo.
set /p XLSX=请把 Excel 文件拖到此处后回车（直接回车则用桌面的 集团通讯卡台账.xlsx）:
python backend\import_data.py %XLSX%
echo.
pause
