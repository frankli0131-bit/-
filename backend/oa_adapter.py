# -*- coding: utf-8 -*-
"""
OA 对接适配层。
当前实现对接「模拟OA系统」(mock_oa.py, 默认 http://127.0.0.1:8001)。
将来对接公司真实 OA 时，只需改写本文件的 push_application / cancel_process，
保持函数签名不变，主系统 app.py 无需改动。

可用环境变量覆盖：
  OA_BASE_URL      OA 服务地址（默认 http://127.0.0.1:8001）
  OA_CALLBACK_URL  本系统回调地址（默认 http://127.0.0.1:8000/api/oa/callback）
  OA_SHARED_TOKEN  双方共享密钥，用于校验回调合法性
"""
import os
import json
import urllib.request
import urllib.error

OA_BASE = os.environ.get("OA_BASE_URL", "http://127.0.0.1:8001").rstrip("/")
CALLBACK_URL = os.environ.get("OA_CALLBACK_URL", "http://127.0.0.1:8000/api/oa/callback")
OA_TOKEN = os.environ.get("OA_SHARED_TOKEN", "rqjt-oa-2026")

TIMEOUT = 5  # 秒


def _post(url, payload):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data,
                                 headers={"Content-Type": "application/json"},
                                 method="POST")
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return json.loads(r.read().decode("utf-8"))


def push_application(title, source_no, applicant, apply_unit, form_items, reason=""):
    """把申请推送到 OA，发起审批流程。

    form_items: [{"label": 中文字段名, "value": 值}, ...]
    返回 (True, oa_no) 或 (False, 错误信息)
    """
    try:
        res = _post(OA_BASE + "/oa/api/processes", {
            "token": OA_TOKEN,
            "title": title,
            "source_no": source_no,
            "applicant": applicant,
            "apply_unit": apply_unit,
            "reason": reason,
            "form": form_items,
            "callback_url": CALLBACK_URL,
        })
        oa_no = res.get("oa_no")
        if not oa_no:
            return False, "OA未返回流程单号"
        return True, oa_no
    except urllib.error.URLError as e:
        return False, f"无法连接OA：{getattr(e, 'reason', e)}"
    except Exception as e:
        return False, f"推送OA失败：{e}"


def cancel_process(oa_no):
    """撤销 OA 中的流程（尽力而为，失败不阻断本系统撤销）。"""
    try:
        _post(f"{OA_BASE}/oa/api/processes/{oa_no}/cancel", {"token": OA_TOKEN})
        return True
    except Exception:
        return False
