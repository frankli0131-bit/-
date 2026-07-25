#!/bin/bash
# macOS 数据导入脚本：双击运行（首次需 chmod +x 导入数据.command）
cd "$(dirname "$0")"
echo "============================================"
echo "  导入 / 更新台账数据（从 Excel 到数据库）"
echo "============================================"
echo ""
echo "请把 Excel 文件拖到此窗口后回车（直接回车则用桌面的 集团通讯卡台账.xlsx）:"
read XLSX
.venv/bin/python backend/import_data.py $XLSX
echo ""
echo "完成。按回车键关闭。"
read
