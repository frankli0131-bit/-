#!/bin/bash
# macOS 启动脚本：模拟OA系统（首次需 chmod +x 启动模拟OA.command）
cd "$(dirname "$0")/backend"
echo "============================================"
echo "  模拟OA系统（演示）  正在启动..."
echo "============================================"
echo ""
echo "  审批界面: http://localhost:8001"
echo ""
# 使用项目虚拟环境的 Python（依赖装在 .venv 里）
../.venv/bin/python -m uvicorn mock_oa:app --host 0.0.0.0 --port 8001
