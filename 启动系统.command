#!/bin/bash
# macOS 启动脚本：双击运行（首次需在终端执行 chmod +x 启动系统.command）
cd "$(dirname "$0")/backend"
echo "============================================"
echo "  集团通讯卡台账管理系统  正在启动..."
echo "============================================"
echo ""
echo "  本机访问:   http://localhost:8000"
IP=$(ipconfig getifaddr en0 2>/dev/null || ipconfig getifaddr en1 2>/dev/null)
echo "  局域网访问: http://${IP:-本机IP}:8000"
echo ""
echo "  关闭本窗口 / 按 Ctrl+C 即停止服务。"
echo "============================================"
# 使用项目虚拟环境的 Python（依赖装在 .venv 里）
../.venv/bin/python -m uvicorn app:app --host 0.0.0.0 --port 8000
