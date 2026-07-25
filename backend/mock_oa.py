# -*- coding: utf-8 -*-
"""
模拟 OA 系统（演示用，独立服务）
- 接收台账系统推送的审批流程
- 提供一个简易审批界面：通过 / 驳回
- 审批后自动回调台账系统，触发落台账

运行: uvicorn mock_oa:app --host 0.0.0.0 --port 8001
将来对接真实 OA 后，本服务即可下线。
"""
import os
import json
import sqlite3
import urllib.request
from datetime import datetime

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel
from typing import Optional

HERE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(HERE, "..", "data", "mock_oa.db")
OA_TOKEN = os.environ.get("OA_SHARED_TOKEN", "rqjt-oa-2026")

app = FastAPI(title="模拟OA系统", version="0.1")


def get_conn():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE IF NOT EXISTS processes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            oa_no TEXT, title TEXT, source_no TEXT,
            applicant TEXT, apply_unit TEXT, reason TEXT,
            form_json TEXT, callback_url TEXT,
            status TEXT DEFAULT 'pending',   -- pending/approved/rejected/cancelled
            comment TEXT, decided_at TEXT, created_at TEXT
        )""")
    return conn


def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------- 接口

class ProcessIn(BaseModel):
    token: str
    title: str
    source_no: str
    applicant: Optional[str] = None
    apply_unit: Optional[str] = None
    reason: Optional[str] = None
    form: list = []
    callback_url: str


@app.post("/oa/api/processes")
def create_process(req: ProcessIn):
    if req.token != OA_TOKEN:
        raise HTTPException(status_code=403, detail="token 不正确")
    conn = get_conn()
    day = datetime.now().strftime("%Y%m%d")
    n = conn.execute("SELECT COUNT(*) c FROM processes WHERE oa_no LIKE ?",
                     (f"OA{day}%",)).fetchone()["c"]
    oa_no = f"OA{day}{n + 1:04d}"
    conn.execute(
        """INSERT INTO processes (oa_no,title,source_no,applicant,apply_unit,reason,
           form_json,callback_url,status,created_at) VALUES (?,?,?,?,?,?,?,?,'pending',?)""",
        (oa_no, req.title, req.source_no, req.applicant, req.apply_unit, req.reason,
         json.dumps(req.form, ensure_ascii=False), req.callback_url, now_str()))
    conn.commit(); conn.close()
    return {"ok": True, "oa_no": oa_no}


class TokenOnly(BaseModel):
    token: str


@app.post("/oa/api/processes/{oa_no}/cancel")
def cancel_process(oa_no: str, req: TokenOnly):
    if req.token != OA_TOKEN:
        raise HTTPException(status_code=403, detail="token 不正确")
    conn = get_conn()
    conn.execute("UPDATE processes SET status='cancelled',decided_at=? WHERE oa_no=? AND status='pending'",
                 (now_str(), oa_no))
    conn.commit(); conn.close()
    return {"ok": True}


@app.get("/oa/api/list")
def list_processes():
    conn = get_conn()
    rows = [dict(r) for r in conn.execute(
        "SELECT * FROM processes ORDER BY id DESC LIMIT 100").fetchall()]
    conn.close()
    for r in rows:
        r["form"] = json.loads(r.pop("form_json") or "[]")
    return {"items": rows}


class DecideReq(BaseModel):
    oa_no: str
    result: str            # approved / rejected
    comment: Optional[str] = None
    approver: Optional[str] = "OA审批员（模拟）"


@app.post("/oa/api/decide")
def decide(req: DecideReq):
    if req.result not in ("approved", "rejected"):
        raise HTTPException(status_code=400, detail="result 须为 approved/rejected")
    conn = get_conn()
    row = conn.execute("SELECT * FROM processes WHERE oa_no=?", (req.oa_no,)).fetchone()
    if not row:
        conn.close(); raise HTTPException(status_code=404, detail="流程不存在")
    if row["status"] != "pending":
        conn.close(); raise HTTPException(status_code=400, detail="该流程已办结")
    # 回调台账系统
    cb = {"token": OA_TOKEN, "oa_no": req.oa_no, "source_no": row["source_no"],
          "result": req.result, "approver": req.approver, "comment": req.comment}
    cb_ok, cb_msg = True, ""
    try:
        data = json.dumps(cb, ensure_ascii=False).encode("utf-8")
        r = urllib.request.Request(row["callback_url"], data=data,
                                   headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(r, timeout=5) as resp:
            json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        cb_ok, cb_msg = False, str(e)
    conn.execute("UPDATE processes SET status=?,comment=?,decided_at=? WHERE oa_no=?",
                 (req.result, req.comment, now_str(), req.oa_no))
    conn.commit(); conn.close()
    return {"ok": True, "callback_ok": cb_ok, "callback_msg": cb_msg}


# ---------------------------------------------------------------- 审批界面

PAGE = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>模拟OA系统 · 审批中心</title>
<style>
*{box-sizing:border-box}body{margin:0;font-family:"Microsoft YaHei",system-ui,sans-serif;
background:#f0f2f7;color:#222;font-size:14px}
.top{background:#0a5cad;color:#fff;padding:14px 26px;display:flex;align-items:center;gap:12px}
.top .logo{background:#fff;color:#0a5cad;font-weight:800;border-radius:6px;padding:4px 8px}
.top small{opacity:.8;margin-left:auto}
.wrap{max-width:1060px;margin:22px auto;padding:0 16px}
h2{font-size:16px;margin:18px 0 10px}
.card{background:#fff;border:1px solid #e2e6ef;border-radius:10px;padding:16px 18px;margin-bottom:14px;
box-shadow:0 1px 3px rgba(30,50,90,.06)}
.head{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.head b{font-size:15px}
.tag{font-size:12px;border-radius:12px;padding:2px 10px;font-weight:600}
.tag.p{background:#fff3df;color:#b26a00}.tag.a{background:#e2f6ea;color:#0f8a4d}
.tag.r{background:#fde7e7;color:#c4302b}.tag.c{background:#eceef3;color:#667}
.meta{color:#667;font-size:12px;margin-top:4px}
.form{margin:10px 0;display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:4px 18px}
.form div{font-size:13px;color:#333}.form span{color:#8a93a6}
.form .phead{grid-column:1/-1;margin-top:8px;padding-top:6px;border-top:1px dashed #dbe1ee;
font-weight:600;color:#0a5cad;display:flex;align-items:center;gap:8px}
.form .phead:first-child{margin-top:0;border-top:none;padding-top:0}
.form .phead b{background:#eaf1fb;color:#0a5cad;border-radius:4px;padding:1px 9px;font-size:12px;font-weight:700}
.form .phead .nm{color:#222;font-weight:600}
.btns{margin-top:10px;display:flex;gap:10px;align-items:center}
button{cursor:pointer;border-radius:7px;padding:8px 18px;font-size:13px;border:1px solid transparent}
.ok{background:#0a5cad;color:#fff}.no{background:#fff;color:#c4302b;border-color:#e3b4b2}
input{border:1px solid #d6dbe6;border-radius:7px;padding:8px 10px;font-size:13px;flex:1;max-width:380px}
.empty{color:#8a93a6;text-align:center;padding:40px}
.cbmsg{font-size:12px;color:#0f8a4d}
</style></head><body>
<div class="top"><span class="logo">OA</span><b>集团协同办公平台（模拟）</b>
<span>· 通讯卡审批中心</span><small>演示环境 · 审批后自动回传台账系统</small></div>
<div class="wrap">
  <h2>待审批流程 <span id="pcount"></span></h2>
  <div id="pending"></div>
  <h2>已办结</h2>
  <div id="done"></div>
</div>
<script>
'use strict';
const esc = v => v==null?'':String(v).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const TAG = {pending:['待审批','p'],approved:['已通过','a'],rejected:['已驳回','r'],cancelled:['已撤销','c']};
async function load(){
  // 正在输入审批意见时跳过自动刷新，避免清空输入
  const ae = document.activeElement;
  if (ae && ae.tagName === 'INPUT') return;
  if ([...document.querySelectorAll('input')].some(i => i.value)) return;
  const r = await fetch('/oa/api/list'); const d = await r.json();
  const pend = d.items.filter(x=>x.status==='pending');
  const done = d.items.filter(x=>x.status!=='pending');
  document.getElementById('pcount').textContent = pend.length ? '('+pend.length+')' : '';
  document.getElementById('pending').innerHTML = pend.length ? pend.map(card).join('') :
    '<div class="card empty">暂无待审批流程。请在台账系统中提交申请，会自动推送到这里。</div>';
  document.getElementById('done').innerHTML = done.length ? done.map(card).join('') :
    '<div class="card empty">暂无记录</div>';
  document.querySelectorAll('button[data-no]').forEach(b=>b.onclick=()=>decide(b.dataset.no,b.dataset.r));
}
function card(x){
  const t = TAG[x.status]||[x.status,'c'];
  return `<div class="card">
    <div class="head"><b>${esc(x.title)}</b><span class="tag ${t[1]}">${t[0]}</span></div>
    <div class="meta">OA单号 ${esc(x.oa_no)} · 来源单号 ${esc(x.source_no)} · 申请人 ${esc(x.applicant||'-')} ·
      单位 ${esc(x.apply_unit||'-')} · ${esc(x.created_at)}</div>
    ${x.reason?`<div class="meta">申请事由：${esc(x.reason)}</div>`:''}
    <div class="form">${(x.form||[]).map(f=>
      /^第\\d+人$/.test(f.label)
        ? `<div class="phead"><b>${esc(f.label)}</b><span class="nm">${esc(f.value)}</span></div>`
        : `<div><span>${esc(f.label)}：</span>${esc(f.value)}</div>`).join('')}</div>
    ${x.status==='pending'?`<div class="btns">
        <input id="c_${esc(x.oa_no)}" placeholder="审批意见（选填）">
        <button class="ok" data-no="${esc(x.oa_no)}" data-r="approved">审批通过</button>
        <button class="no" data-no="${esc(x.oa_no)}" data-r="rejected">驳回</button>
      </div>`:
      `<div class="meta">办结时间 ${esc(x.decided_at||'')} ${x.comment?('· 意见：'+esc(x.comment)):''}</div>`}
  </div>`;
}
async function decide(no,result){
  const c = document.getElementById('c_'+no);
  const r = await fetch('/oa/api/decide',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({oa_no:no,result,comment:c?c.value:''})});
  const d = await r.json();
  if(!r.ok){alert(d.detail||'操作失败');return;}
  if(!d.callback_ok) alert('已办结，但回传台账系统失败：'+d.callback_msg);
  load();
}
load(); setInterval(load, 5000);
</script></body></html>"""


@app.get("/", response_class=HTMLResponse)
def index():
    return HTMLResponse(PAGE, headers={"Cache-Control": "no-cache, no-store, must-revalidate"})
