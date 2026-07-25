# -*- coding: utf-8 -*-
"""
集团通讯卡台账管理系统 —— 后端 API (FastAPI + SQLite)
运行: uvicorn app:app --host 0.0.0.0 --port 8000
"""
import os
import re
import io
import json
import hashlib
import secrets
import sqlite3
from datetime import datetime
from typing import Optional

from fastapi import FastAPI, HTTPException, Depends, Header, Query, UploadFile, File
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import oa_adapter
import bill_import
import pdf_import

HERE = os.path.dirname(os.path.abspath(__file__))
# 数据库路径默认 data/ledger.db，可用环境变量 LEDGER_DB 覆盖（便于用副本测试、不动生产库）
DB_PATH = os.environ.get("LEDGER_DB") or os.path.join(HERE, "..", "data", "ledger.db")
FRONTEND_DIR = os.path.join(HERE, "..", "frontend")

app = FastAPI(title="集团通讯卡台账管理系统", version="0.1")

# ---------------------------------------------------------------- 数据库

def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    return conn


def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------- 工作流 / 日志建表

def ensure_workflow_tables():
    """审批工作流与操作日志表（独立于台账，重新导入数据时不会被清空）。"""
    conn = get_conn()
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS applications (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            app_no        TEXT,                 -- 申请单号 SQ+日期+序号
            app_type      TEXT,                 -- new / change / cancel
            status        TEXT DEFAULT 'submitted', -- submitted/approved/rejected/revoked
            apply_unit    TEXT,                 -- 申请单位（分子公司）
            applicant     TEXT,                 -- 申请人账号
            applicant_display TEXT,
            target_card_id INTEGER,             -- 变更/注销时指向的实名卡
            payload       TEXT,                 -- 申请内容(JSON，新增/变更的字段值)
            reason        TEXT,                 -- 申请事由
            reviewer      TEXT,                 -- 审批人
            review_time   TEXT,
            review_comment TEXT,
            result_card_id INTEGER,             -- 通过后落地/影响的卡ID
            created_at    TEXT,
            updated_at    TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_app_status ON applications(status);
        CREATE INDEX IF NOT EXISTS idx_app_unit ON applications(apply_unit);

        CREATE TABLE IF NOT EXISTS op_logs (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            module      TEXT,                   -- realname/iot/application/import
            action      TEXT,                   -- create/update/delete/approve/reject/revoke/submit/import
            object_type TEXT,
            object_id   TEXT,
            object_name TEXT,
            description TEXT,
            old_data    TEXT,                   -- JSON
            new_data    TEXT,                   -- JSON
            operator    TEXT,
            operator_unit TEXT,
            created_at  TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_log_module ON op_logs(module);
        CREATE INDEX IF NOT EXISTS idx_log_time ON op_logs(created_at);
        """
    )
    # OA 对接字段 + 公开开卡申请字段（老库平滑升级）
    have = {r[1] for r in conn.execute("PRAGMA table_info(applications)").fetchall()}
    for col in ("oa_no", "oa_status", "oa_time", "oa_comment", "oa_pushed_at",
                "source", "contact_phone", "batch_no"):
        if col not in have:
            conn.execute(f"ALTER TABLE applications ADD COLUMN {col} TEXT")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_app_oano ON applications(oa_no)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_app_batch ON applications(batch_no)")
    # 账户账单表（物联网卡平台按账户出账）
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS account_bills (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            period TEXT, account_id TEXT, account_name TEXT, carrier_account TEXT,
            operator TEXT, devices REAL, total REAL, data_mb REAL, sms_count REAL,
            voice_dur TEXT, data_fee REAL, sms_fee REAL, voice_fee REAL,
            custom_fee REAL, adjust_fee REAL, contract_fee REAL, conn_fee REAL,
            other_fee REAL, imported_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_ab_period ON account_bills(period);
        CREATE INDEX IF NOT EXISTS idx_ab_account ON account_bills(carrier_account);
        """)
    conn.commit()
    conn.close()


def log_op(conn, user, module, action, object_type, object_id, object_name,
           description="", old=None, new=None):
    """写一条操作日志。conn 复用调用方连接，随其一起 commit。"""
    conn.execute(
        """INSERT INTO op_logs
           (module,action,object_type,object_id,object_name,description,
            old_data,new_data,operator,operator_unit,created_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (module, action, object_type, str(object_id) if object_id is not None else None,
         object_name, description,
         json.dumps(old, ensure_ascii=False) if old is not None else None,
         json.dumps(new, ensure_ascii=False) if new is not None else None,
         user["username"], user.get("unit"), now_str()),
    )


def gen_app_no(conn):
    day = datetime.now().strftime("%Y%m%d")
    prefix = "SQ" + day
    n = conn.execute("SELECT COUNT(*) c FROM applications WHERE app_no LIKE ?",
                     (prefix + "%",)).fetchone()["c"]
    return f"{prefix}{n + 1:03d}"


def gen_batch_no(conn):
    """合并申报批次号 PSQ+日期+序号（多人一单推 OA 用）。"""
    day = datetime.now().strftime("%Y%m%d")
    prefix = "PSQ" + day
    n = conn.execute("SELECT COUNT(DISTINCT batch_no) c FROM applications WHERE batch_no LIKE ?",
                     (prefix + "%",)).fetchone()["c"]
    return f"{prefix}{n + 1:03d}"


# ---------------------------------------------------------------- 用户 / 鉴权

def hash_pw(pw: str) -> str:
    return hashlib.sha256(("rqjt$" + pw).encode("utf-8")).hexdigest()


def ensure_users():
    """首次启动时建用户表，并按台账中的主管单位自动生成分公司账号。"""
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        """CREATE TABLE IF NOT EXISTS users (
            username TEXT PRIMARY KEY,
            pw_hash  TEXT NOT NULL,
            role     TEXT NOT NULL,      -- group=集团 / branch=分子公司
            unit     TEXT,               -- 分子公司账号对应的主管单位
            display  TEXT
        )"""
    )
    # 集团管理员
    cur.execute("SELECT 1 FROM users WHERE username=?", ("admin",))
    if not cur.fetchone():
        cur.execute(
            "INSERT INTO users(username,pw_hash,role,unit,display) VALUES(?,?,?,?,?)",
            ("admin", hash_pw("admin123"), "group", None, "集团管理员"),
        )
    # 各分子公司账号（用主管单位名做用户名，默认密码 123456）
    units = [r[0] for r in cur.execute(
        "SELECT DISTINCT manage_unit FROM realname_cards WHERE manage_unit IS NOT NULL AND manage_unit<>''"
    ).fetchall()]
    for u in units:
        cur.execute("SELECT 1 FROM users WHERE username=?", (u,))
        if not cur.fetchone():
            cur.execute(
                "INSERT INTO users(username,pw_hash,role,unit,display) VALUES(?,?,?,?,?)",
                (u, hash_pw("123456"), "branch", u, u),
            )
    conn.commit()
    conn.close()


# 内存态 token 表（原型够用；正式版可换 JWT / Redis）
SESSIONS = {}


class LoginReq(BaseModel):
    username: str
    password: str


def current_user(authorization: Optional[str] = Header(None),
                 x_token: Optional[str] = Header(None)):
    token = x_token
    if not token and authorization and authorization.startswith("Bearer "):
        token = authorization[7:]
    user = SESSIONS.get(token) if token else None
    if not user:
        raise HTTPException(status_code=401, detail="未登录或登录已过期")
    return user


@app.post("/api/login")
def login(req: LoginReq):
    conn = get_conn()
    row = conn.execute("SELECT * FROM users WHERE username=?", (req.username,)).fetchone()
    conn.close()
    if not row or row["pw_hash"] != hash_pw(req.password):
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    token = secrets.token_hex(16)
    user = {"username": row["username"], "role": row["role"],
            "unit": row["unit"], "display": row["display"]}
    SESSIONS[token] = user
    return {"token": token, **user}


@app.post("/api/logout")
def logout(authorization: Optional[str] = Header(None), x_token: Optional[str] = Header(None)):
    token = x_token or (authorization[7:] if authorization and authorization.startswith("Bearer ") else None)
    SESSIONS.pop(token, None)
    return {"ok": True}


@app.get("/api/me")
def me(user=Depends(current_user)):
    return user


# ---------------------------------------------------------------- 看板

@app.get("/api/dashboard")
def dashboard(user=Depends(current_user)):
    conn = get_conn()
    scope = ""
    params = []
    if user["role"] == "branch":
        scope = " WHERE manage_unit = ? "
        params = [user["unit"]]

    def rows(sql, p=()):
        return [dict(r) for r in conn.execute(sql, p).fetchall()]

    # 实名制卡
    rn_total = conn.execute(f"SELECT COUNT(*) c FROM realname_cards{scope}", params).fetchone()["c"]
    rn_status = rows(f"SELECT COALESCE(status,'未填') k, COUNT(*) v FROM realname_cards{scope} GROUP BY status ORDER BY v DESC", params)
    rn_operator = rows(f"SELECT COALESCE(operator,'未填') k, COUNT(*) v FROM realname_cards{scope} GROUP BY operator ORDER BY v DESC", params)
    rn_by_unit = rows("SELECT COALESCE(manage_unit,'未填') k, COUNT(*) v FROM realname_cards GROUP BY manage_unit ORDER BY v DESC LIMIT 20") if user["role"] == "group" else []

    # 物联网卡（集团级，分公司账号也可查看只读汇总）
    iot_total = conn.execute("SELECT COUNT(*) c FROM iot_cards").fetchone()["c"]
    iot_status = rows("SELECT COALESCE(sim_status,'未填') k, COUNT(*) v FROM iot_cards GROUP BY sim_status ORDER BY v DESC")
    iot_operator = rows("SELECT COALESCE(operator,'未填') k, COUNT(*) v FROM iot_cards GROUP BY operator ORDER BY v DESC")
    iot_usage = rows("SELECT COALESCE(usage_desc,'未填') k, COUNT(*) v FROM iot_cards GROUP BY usage_desc ORDER BY v DESC LIMIT 8")

    # 数据质量提醒（实名制卡）
    dq_no_device = conn.execute(f"SELECT COUNT(*) c FROM realname_cards{scope}{' AND' if scope else ' WHERE'} (device_model IS NULL OR device_model='')", params).fetchone()["c"]
    dq_pending = conn.execute(f"SELECT COUNT(*) c FROM realname_cards{scope}{' AND' if scope else ' WHERE'} status='待核实'", params).fetchone()["c"]

    # 超套预警（最近账期）；分公司只统计能匹配到本单位实名卡的号码
    last_period = conn.execute("SELECT MAX(period) p FROM bills").fetchone()["p"]
    if user["role"] == "branch":
        over_count = conn.execute(
            """SELECT COUNT(*) c FROM bills b WHERE b.period=? AND b.severe_over=1
               AND EXISTS (SELECT 1 FROM realname_cards r
                           WHERE REPLACE(r.phone,' ','')=REPLACE(b.phone,' ','') AND r.manage_unit=?)""",
            (last_period, user["unit"]),
        ).fetchone()["c"]
    else:
        over_count = conn.execute(
            "SELECT COUNT(*) c FROM bills WHERE period=? AND severe_over=1", (last_period,)
        ).fetchone()["c"]

    conn.close()
    return {
        "realname": {
            "total": rn_total, "status": rn_status, "operator": rn_operator,
            "by_unit": rn_by_unit,
            "dq_no_device": dq_no_device, "dq_pending": dq_pending,
        },
        "iot": {
            "total": iot_total, "status": iot_status,
            "operator": iot_operator, "usage": iot_usage,
        },
        "bills": {"last_period": last_period, "severe_over": over_count},
    }


@app.get("/api/dashboard/severe-over")
def severe_over_list(user=Depends(current_user), period: Optional[str] = None):
    """最近账期（或指定账期）严重超套的号码明细，关联实名卡带出使用人/主管单位。"""
    conn = get_conn()
    if not period:
        period = conn.execute("SELECT MAX(period) p FROM bills").fetchone()["p"]
    sql = """
        SELECT b.phone, b.period, b.total, b.over_fee, b.over_ratio, b.over_type,
               (SELECT user_name FROM realname_cards r
                  WHERE REPLACE(r.phone,' ','')=REPLACE(b.phone,' ','') LIMIT 1) AS user_name,
               (SELECT manage_unit FROM realname_cards r
                  WHERE REPLACE(r.phone,' ','')=REPLACE(b.phone,' ','') LIMIT 1) AS manage_unit
        FROM bills b
        WHERE b.period=? AND b.severe_over=1
    """
    params = [period]
    if user["role"] == "branch":
        sql += """ AND EXISTS (SELECT 1 FROM realname_cards r
                     WHERE REPLACE(r.phone,' ','')=REPLACE(b.phone,' ','') AND r.manage_unit=?)"""
        params.append(user["unit"])
    sql += " ORDER BY b.over_fee DESC LIMIT 500"
    items = [dict(r) for r in conn.execute(sql, params).fetchall()]
    conn.close()
    return {"period": period, "items": items}


# ---------------------------------------------------------------- 下拉选项

@app.get("/api/options")
def options(user=Depends(current_user)):
    conn = get_conn()

    def distinct(col, table):
        return [r[0] for r in conn.execute(
            f"SELECT DISTINCT {col} FROM {table} WHERE {col} IS NOT NULL AND {col}<>'' ORDER BY {col}"
        ).fetchall()]

    data = {
        "rn_status": distinct("status", "realname_cards"),
        "rn_operator": distinct("operator", "realname_cards"),
        "rn_manage_unit": distinct("manage_unit", "realname_cards"),
        "iot_status": distinct("sim_status", "iot_cards"),
        "iot_operator": distinct("operator", "iot_cards"),
        "iot_usage": distinct("usage_desc", "iot_cards"),
    }
    conn.close()
    return data


# ---------------------------------------------------------------- 实名制卡

RN_FIELDS = ["operator", "phone", "user_name", "id_card", "position", "user_unit",
             "business_scene", "access_system", "apn", "device_model", "device_no",
             "device_location", "dual_sim", "continuity", "package", "manage_unit",
             "remark", "status"]

# 开卡申请表单字段拆分（对齐 OA《实名通讯卡申请单》）
# 申请人自填（公开页）—— 使用人个人信息与设备信息
APPLICANT_FIELDS = [
    ("user_name", "使用人"), ("id_card", "身份证号"), ("user_unit", "现单位/部门"),
    ("position", "职务"), ("business_scene", "业务场景"),
    ("continuity", "通信连续性要求"), ("is_unit_device", "是否单位配发设备"),
    ("device_model", "绑定设备型号"), ("device_no", "绑定设备编号"),
    ("device_location", "绑定设备地点"),
]
# 管理员补充/可改（申请详情弹窗）—— 组织与资费/系统等信息
ADMIN_FIELDS = [
    ("app_category", "申请类别"), ("apply_dept", "申请部门"),
    ("submit_applicant", "申请人(经办)"), ("access_category", "访问系统类别"),
    ("access_system", "访问系统"), ("operator", "运营商"), ("package", "资费套餐"),
]
# 允许在申请 payload 中存储/编辑的键
APP_PAYLOAD_KEYS = [f for f, _ in APPLICANT_FIELDS] + [f for f, _ in ADMIN_FIELDS]


class RealnameCard(BaseModel):
    operator: Optional[str] = None
    phone: Optional[str] = None
    user_name: Optional[str] = None
    id_card: Optional[str] = None
    position: Optional[str] = None
    user_unit: Optional[str] = None
    business_scene: Optional[str] = None
    access_system: Optional[str] = None
    apn: Optional[str] = None
    device_model: Optional[str] = None
    device_no: Optional[str] = None
    device_location: Optional[str] = None
    dual_sim: Optional[str] = None
    continuity: Optional[str] = None
    package: Optional[str] = None
    manage_unit: Optional[str] = None
    remark: Optional[str] = None
    status: Optional[str] = "正常"


def branch_scope(user, params, where):
    """分公司账号只能看到/操作本单位的实名制卡。"""
    if user["role"] == "branch":
        where.append("manage_unit = ?")
        params.append(user["unit"])


@app.get("/api/realname")
def list_realname(
    user=Depends(current_user),
    q: Optional[str] = None,
    status: Optional[str] = None,
    operator: Optional[str] = None,
    manage_unit: Optional[str] = None,
    page: int = 1,
    size: int = 20,
    sort: str = "id",
    order: str = "desc",
):
    where, params = [], []
    branch_scope(user, params, where)
    if status:
        where.append("status = ?"); params.append(status)
    if operator:
        where.append("operator = ?"); params.append(operator)
    if manage_unit and user["role"] == "group":
        where.append("manage_unit = ?"); params.append(manage_unit)
    if q:
        where.append("(phone LIKE ? OR user_name LIKE ? OR id_card LIKE ? OR user_unit LIKE ? OR device_no LIKE ?)")
        like = f"%{q}%"
        params += [like, like, like, like, like]

    wsql = (" WHERE " + " AND ".join(where)) if where else ""
    sort = sort if sort in (RN_FIELDS + ["id", "updated_at"]) else "id"
    order = "ASC" if order.lower() == "asc" else "DESC"
    size = max(1, min(size, 200))
    offset = (max(1, page) - 1) * size

    conn = get_conn()
    total = conn.execute(f"SELECT COUNT(*) c FROM realname_cards{wsql}", params).fetchone()["c"]
    rows = conn.execute(
        f"SELECT * FROM realname_cards{wsql} ORDER BY {sort} {order} LIMIT ? OFFSET ?",
        params + [size, offset],
    ).fetchall()
    conn.close()
    return {"total": total, "page": page, "size": size,
            "items": [dict(r) for r in rows]}


def _rn_phone_dup(conn, phone, exclude_id=None):
    """查号码重复：台账中存在同号码且未注销的卡则返回该记录。"""
    if not phone:
        return None
    norm = re.sub(r"\D", "", str(phone))
    if not norm:
        return None
    sql = """SELECT id,user_name,manage_unit,status FROM realname_cards
             WHERE REPLACE(REPLACE(phone,' ',''),'-','')=? AND COALESCE(status,'')<>'已注销'"""
    params = [norm]
    if exclude_id:
        sql += " AND id<>?"; params.append(exclude_id)
    return conn.execute(sql, params).fetchone()


def _rn_dup_msg(dup):
    return (f'取消操作：号码已存在于台账（使用人 {dup["user_name"] or "未填"}，'
            f'{dup["manage_unit"] or "未填单位"}，状态 {dup["status"] or "未填"}）。'
            f'如确属换人使用，请编辑原记录或先注销。')


@app.post("/api/realname")
def create_realname(card: RealnameCard, user=Depends(current_user)):
    data = card.dict()
    if user["role"] == "branch":
        data["manage_unit"] = user["unit"]  # 强制归属本单位
    cols = ",".join(RN_FIELDS + ["updated_at"])
    ph = ",".join(["?"] * (len(RN_FIELDS) + 1))
    vals = [data.get(f) for f in RN_FIELDS] + [now_str()]
    conn = get_conn()
    dup = _rn_phone_dup(conn, data.get("phone"))
    if dup:
        conn.close()
        raise HTTPException(status_code=409, detail=_rn_dup_msg(dup))
    cur = conn.execute(f"INSERT INTO realname_cards ({cols}) VALUES ({ph})", vals)
    new_id = cur.lastrowid
    log_op(conn, user, "realname", "create", "实名制卡", new_id,
           f'{data.get("user_name") or ""} {data.get("phone") or ""}',
           description="新增实名制卡", new=data)
    conn.commit()
    conn.close()
    return {"id": new_id, "ok": True}


def _load_rn(conn, card_id):
    row = conn.execute("SELECT * FROM realname_cards WHERE id=?", (card_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="记录不存在")
    return row


@app.put("/api/realname/{card_id}")
def update_realname(card_id: int, card: RealnameCard, user=Depends(current_user)):
    conn = get_conn()
    row = _load_rn(conn, card_id)
    if user["role"] == "branch" and row["manage_unit"] != user["unit"]:
        conn.close()
        raise HTTPException(status_code=403, detail="无权修改其他单位的记录")
    data = card.dict()
    if user["role"] == "branch":
        data["manage_unit"] = user["unit"]
    dup = _rn_phone_dup(conn, data.get("phone"), exclude_id=card_id)
    if dup:
        conn.close()
        raise HTTPException(status_code=409, detail=_rn_dup_msg(dup))
    old = {f: row[f] for f in RN_FIELDS}
    sets = ",".join([f"{f}=?" for f in RN_FIELDS]) + ",updated_at=?"
    vals = [data.get(f) for f in RN_FIELDS] + [now_str(), card_id]
    conn.execute(f"UPDATE realname_cards SET {sets} WHERE id=?", vals)
    changed = {f: {"old": old[f], "new": data.get(f)} for f in RN_FIELDS if old[f] != data.get(f)}
    log_op(conn, user, "realname", "update", "实名制卡", card_id,
           f'{data.get("user_name") or ""} {data.get("phone") or ""}',
           description="编辑实名制卡", old=old, new={"changed": changed})
    conn.commit()
    conn.close()
    return {"ok": True}


@app.delete("/api/realname/{card_id}")
def delete_realname(card_id: int, user=Depends(current_user)):
    conn = get_conn()
    row = _load_rn(conn, card_id)
    if user["role"] == "branch" and row["manage_unit"] != user["unit"]:
        conn.close()
        raise HTTPException(status_code=403, detail="无权删除其他单位的记录")
    conn.execute("DELETE FROM realname_cards WHERE id=?", (card_id,))
    log_op(conn, user, "realname", "delete", "实名制卡", card_id,
           f'{row["user_name"] or ""} {row["phone"] or ""}',
           description="删除实名制卡", old={f: row[f] for f in RN_FIELDS})
    conn.commit()
    conn.close()
    return {"ok": True}


class BatchDeleteReq(BaseModel):
    ids: list


@app.post("/api/realname/batch-delete")
def batch_delete_realname(req: BatchDeleteReq, user=Depends(current_user)):
    if user["role"] != "group":
        raise HTTPException(status_code=403, detail="仅集团管理员可批量删除")
    ids = [int(i) for i in req.ids][:500]
    if not ids:
        raise HTTPException(status_code=400, detail="未选择记录")
    conn = get_conn()
    qs = ",".join("?" * len(ids))
    rows = conn.execute(f"SELECT id,phone,user_name FROM realname_cards WHERE id IN ({qs})", ids).fetchall()
    conn.execute(f"DELETE FROM realname_cards WHERE id IN ({qs})", ids)
    names = "、".join(f'{r["user_name"] or ""}{r["phone"] or "(无号)"}' for r in rows[:10])
    log_op(conn, user, "realname", "delete", "实名制卡", None, f"批量删除{len(rows)}条",
           description=f'批量删除 {len(rows)} 条：{names}{"…" if len(rows) > 10 else ""}')
    conn.commit(); conn.close()
    return {"ok": True, "deleted": len(rows)}


@app.post("/api/iot/batch-delete")
def batch_delete_iot(req: BatchDeleteReq, user=Depends(current_user)):
    require_group(user)
    ids = [int(i) for i in req.ids][:500]
    if not ids:
        raise HTTPException(status_code=400, detail="未选择记录")
    conn = get_conn()
    qs = ",".join("?" * len(ids))
    rows = conn.execute(f"SELECT id,iccid,msisdn FROM iot_cards WHERE id IN ({qs})", ids).fetchall()
    conn.execute(f"DELETE FROM iot_cards WHERE id IN ({qs})", ids)
    names = "、".join((r["msisdn"] or r["iccid"] or "(空)") for r in rows[:10])
    log_op(conn, user, "iot", "delete", "物联网卡", None, f"批量删除{len(rows)}条",
           description=f'批量删除 {len(rows)} 条：{names}{"…" if len(rows) > 10 else ""}')
    conn.commit(); conn.close()
    return {"ok": True, "deleted": len(rows)}


@app.get("/api/realname/{card_id}/bills")
def realname_bills(card_id: int, user=Depends(current_user)):
    conn = get_conn()
    row = _load_rn(conn, card_id)
    phone = re.sub(r"\D", "", row["phone"] or "")
    bills = conn.execute(
        "SELECT * FROM bills WHERE REPLACE(phone,' ','')=? ORDER BY period DESC LIMIT 24",
        (phone,)
    ).fetchall()
    conn.close()
    return {"items": [dict(b) for b in bills]}


# ---------------------------------------------------------------- 物联网卡

IOT_FIELDS = ["iccid", "msisdn", "apn", "sim_status", "open_time", "project_no",
              "usage_desc", "package", "operator", "card_type", "base_fee", "manage_unit"]


class IotCard(BaseModel):
    iccid: Optional[str] = None
    msisdn: Optional[str] = None
    apn: Optional[str] = None
    sim_status: Optional[str] = None
    open_time: Optional[str] = None
    project_no: Optional[str] = None
    usage_desc: Optional[str] = None
    package: Optional[str] = None
    operator: Optional[str] = None
    card_type: Optional[str] = None
    base_fee: Optional[float] = None
    manage_unit: Optional[str] = None


@app.get("/api/iot")
def list_iot(
    user=Depends(current_user),
    q: Optional[str] = None,
    sim_status: Optional[str] = None,
    operator: Optional[str] = None,
    usage_desc: Optional[str] = None,
    page: int = 1,
    size: int = 20,
    sort: str = "id",
    order: str = "desc",
):
    where, params = [], []
    if sim_status:
        where.append("sim_status = ?"); params.append(sim_status)
    if operator:
        where.append("operator = ?"); params.append(operator)
    if usage_desc:
        where.append("usage_desc = ?"); params.append(usage_desc)
    if q:
        where.append("(iccid LIKE ? OR msisdn LIKE ? OR project_no LIKE ? OR usage_desc LIKE ?)")
        like = f"%{q}%"
        params += [like, like, like, like]

    wsql = (" WHERE " + " AND ".join(where)) if where else ""
    sort = sort if sort in (IOT_FIELDS + ["id"]) else "id"
    order = "ASC" if order.lower() == "asc" else "DESC"
    size = max(1, min(size, 200))
    offset = (max(1, page) - 1) * size

    conn = get_conn()
    total = conn.execute(f"SELECT COUNT(*) c FROM iot_cards{wsql}", params).fetchone()["c"]
    rows = conn.execute(
        f"SELECT * FROM iot_cards{wsql} ORDER BY {sort} {order} LIMIT ? OFFSET ?",
        params + [size, offset],
    ).fetchall()
    conn.close()
    return {"total": total, "page": page, "size": size,
            "items": [dict(r) for r in rows]}


def require_group(user):
    if user["role"] != "group":
        raise HTTPException(status_code=403, detail="物联网卡由集团统一维护")


def _iot_dup(conn, data, exclude_id=None):
    """ICCID 或 MSISDN 与现有未失效卡重复则返回该记录。"""
    for col in ("iccid", "msisdn"):
        v = (data.get(col) or "").strip()
        if not v:
            continue
        sql = f"""SELECT id,iccid,msisdn,sim_status FROM iot_cards
                  WHERE {col}=? AND COALESCE(sim_status,'')<>'已失效'"""
        params = [v]
        if exclude_id:
            sql += " AND id<>?"; params.append(exclude_id)
        row = conn.execute(sql, params).fetchone()
        if row:
            return col.upper(), row
    return None


@app.post("/api/iot")
def create_iot(card: IotCard, user=Depends(current_user)):
    require_group(user)
    data = card.dict()
    cols = ",".join(IOT_FIELDS + ["updated_at"])
    ph = ",".join(["?"] * (len(IOT_FIELDS) + 1))
    vals = [data.get(f) for f in IOT_FIELDS] + [now_str()]
    conn = get_conn()
    dup = _iot_dup(conn, data)
    if dup:
        col, row = dup
        conn.close()
        raise HTTPException(status_code=409,
                            detail=f'取消操作：{col} 已存在于台账（状态 {row["sim_status"] or "未填"}）')
    cur = conn.execute(f"INSERT INTO iot_cards ({cols}) VALUES ({ph})", vals)
    new_id = cur.lastrowid
    log_op(conn, user, "iot", "create", "物联网卡", new_id,
           data.get("msisdn") or data.get("iccid") or "", description="新增物联网卡", new=data)
    conn.commit()
    conn.close()
    return {"id": new_id, "ok": True}


@app.put("/api/iot/{card_id}")
def update_iot(card_id: int, card: IotCard, user=Depends(current_user)):
    require_group(user)
    data = card.dict()
    sets = ",".join([f"{f}=?" for f in IOT_FIELDS]) + ",updated_at=?"
    vals = [data.get(f) for f in IOT_FIELDS] + [now_str(), card_id]
    conn = get_conn()
    row = conn.execute("SELECT * FROM iot_cards WHERE id=?", (card_id,)).fetchone()
    if not row:
        conn.close(); raise HTTPException(status_code=404, detail="记录不存在")
    dup = _iot_dup(conn, data, exclude_id=card_id)
    if dup:
        col, drow = dup
        conn.close()
        raise HTTPException(status_code=409,
                            detail=f'取消操作：{col} 已存在于台账（状态 {drow["sim_status"] or "未填"}）')
    conn.execute(f"UPDATE iot_cards SET {sets} WHERE id=?", vals)
    log_op(conn, user, "iot", "update", "物联网卡", card_id,
           data.get("msisdn") or data.get("iccid") or "", description="编辑物联网卡",
           old={f: row[f] for f in IOT_FIELDS}, new=data)
    conn.commit()
    conn.close()
    return {"ok": True}


@app.delete("/api/iot/{card_id}")
def delete_iot(card_id: int, user=Depends(current_user)):
    require_group(user)
    conn = get_conn()
    row = conn.execute("SELECT * FROM iot_cards WHERE id=?", (card_id,)).fetchone()
    conn.execute("DELETE FROM iot_cards WHERE id=?", (card_id,))
    if row:
        log_op(conn, user, "iot", "delete", "物联网卡", card_id,
               row["msisdn"] or row["iccid"] or "", description="删除物联网卡",
               old={f: row[f] for f in IOT_FIELDS})
    conn.commit()
    conn.close()
    return {"ok": True}


# ================================================================ 申请—审批工作流

APP_TYPE_CN = {"new": "新增", "change": "变更", "cancel": "注销"}


class AppCreate(BaseModel):
    app_type: str
    target_card_id: Optional[int] = None
    payload: Optional[dict] = None
    reason: Optional[str] = None


class ReviewReq(BaseModel):
    comment: Optional[str] = None


def _write_change_record(conn, phone, prev_status, cur_status, change_type, app):
    """审批通过后向「变更记录」写一条，沿用原台账结构。"""
    conn.execute(
        """INSERT INTO change_records
           (phone,cur_status,prev_status,change_type,apply_date,apply_unit,
            applicant,applicant_id,applicant_phone,apply_month,last_bill_month,overdue)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (phone, cur_status, prev_status, change_type,
         datetime.now().strftime("%Y-%m-%d"), app["apply_unit"],
         app["applicant_display"], None, None,
         datetime.now().strftime("%Y%m"), None, 0),
    )


def _apply_application(conn, app, user):
    """把已通过的申请落地到台账，并写变更记录 + 操作日志。返回受影响的卡ID。"""
    payload = json.loads(app["payload"] or "{}")
    atype = app["app_type"]
    if atype == "new":
        # 新增开卡：OA 通过后先落「待开卡」占位卡，号码留空，待运营商发号后由分公司负责人补填
        data = {f: payload.get(f) for f in RN_FIELDS}
        data["manage_unit"] = app["apply_unit"]
        data["phone"] = None            # 号码此时未知，一律留空
        data["status"] = "待开卡"
        # 「是否单位配发设备」台账无独立列，并入备注留痕
        if payload.get("is_unit_device"):
            note = f'单位配发设备：{payload["is_unit_device"]}'
            data["remark"] = f'{data.get("remark")}；{note}' if data.get("remark") else note
        cols = ",".join(RN_FIELDS + ["updated_at"])
        ph = ",".join(["?"] * (len(RN_FIELDS) + 1))
        cur = conn.execute(f"INSERT INTO realname_cards ({cols}) VALUES ({ph})",
                           [data.get(f) for f in RN_FIELDS] + [now_str()])
        cid = cur.lastrowid
        log_op(conn, user, "application", "approve", "实名制卡", cid,
               f'{data.get("user_name") or ""}（待开卡）',
               description=f'审批通过·新增开卡，待补号码（申请单 {app["app_no"]}）', new=data)
        return cid
    # change / cancel 需要目标卡
    row = conn.execute("SELECT * FROM realname_cards WHERE id=?", (app["target_card_id"],)).fetchone()
    if not row:
        raise HTTPException(status_code=400, detail="目标卡已不存在，无法执行")
    old = {f: row[f] for f in RN_FIELDS}
    if atype == "change":
        data = dict(old)
        for f in RN_FIELDS:
            if f in payload and f != "manage_unit":
                data[f] = payload[f]
        if data.get("phone") != old.get("phone"):
            dup = _rn_phone_dup(conn, data.get("phone"), exclude_id=row["id"])
            if dup:
                raise HTTPException(status_code=409,
                                    detail=f'申请单 {app["app_no"]} 落地失败：' + _rn_dup_msg(dup))
        sets = ",".join([f"{f}=?" for f in RN_FIELDS]) + ",updated_at=?"
        conn.execute(f"UPDATE realname_cards SET {sets} WHERE id=?",
                     [data.get(f) for f in RN_FIELDS] + [now_str(), row["id"]])
        _write_change_record(conn, data.get("phone"), old["status"], data.get("status"), "变更", app)
        log_op(conn, user, "application", "approve", "实名制卡", row["id"],
               f'{data.get("user_name") or ""} {data.get("phone") or ""}',
               description=f'审批通过·变更（申请单 {app["app_no"]}）', old=old, new=data)
        return row["id"]
    if atype == "cancel":
        conn.execute("UPDATE realname_cards SET status='已注销',updated_at=? WHERE id=?",
                     (now_str(), row["id"]))
        _write_change_record(conn, old.get("phone"), old["status"], "已注销", "注销", app)
        log_op(conn, user, "application", "approve", "实名制卡", row["id"],
               f'{old.get("user_name") or ""} {old.get("phone") or ""}',
               description=f'审批通过·注销（申请单 {app["app_no"]}）', old=old,
               new={"status": "已注销"})
        return row["id"]
    raise HTTPException(status_code=400, detail="未知申请类型")


@app.post("/api/applications")
def create_application(req: AppCreate, user=Depends(current_user)):
    if req.app_type not in APP_TYPE_CN:
        raise HTTPException(status_code=400, detail="申请类型不正确")
    payload = req.payload or {}
    apply_unit = user["unit"] if user["role"] == "branch" else (payload.get("manage_unit") or "集团")
    conn = get_conn()
    # 校验
    if req.app_type == "new":
        if not payload.get("phone") or not payload.get("user_name"):
            conn.close(); raise HTTPException(status_code=400, detail="新增申请需填写电话号和使用人")
    else:
        if not req.target_card_id:
            conn.close(); raise HTTPException(status_code=400, detail="变更/注销申请需指定目标卡")
        row = conn.execute("SELECT * FROM realname_cards WHERE id=?", (req.target_card_id,)).fetchone()
        if not row:
            conn.close(); raise HTTPException(status_code=404, detail="目标卡不存在")
        if user["role"] == "branch" and row["manage_unit"] != user["unit"]:
            conn.close(); raise HTTPException(status_code=403, detail="只能对本单位的卡发起申请")
        apply_unit = row["manage_unit"] or apply_unit
    app_no = gen_app_no(conn)
    cur = conn.execute(
        """INSERT INTO applications
           (app_no,app_type,status,apply_unit,applicant,applicant_display,
            target_card_id,payload,reason,created_at,updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (app_no, req.app_type, "submitted", apply_unit, user["username"], user["display"],
         req.target_card_id, json.dumps(payload, ensure_ascii=False), req.reason,
         now_str(), now_str()),
    )
    aid = cur.lastrowid
    log_op(conn, user, "application", "submit", "申请单", aid, app_no,
           description=f'提交{APP_TYPE_CN[req.app_type]}申请')
    conn.commit()
    # 自动推送到 OA 发起审批流程
    ok, info = _push_app_to_oa(conn, aid)
    conn.commit()
    conn.close()
    return {"id": aid, "app_no": app_no, "ok": True,
            "oa_pushed": ok, "oa_info": info}


# ---------------------------------------------------------------- 公开开卡申请（免登录）

def _known_units(conn):
    """可选的「所属分公司」列表：分公司账号 + 台账中出现过的主管单位，去重排序。"""
    a = [r[0] for r in conn.execute(
        "SELECT username FROM users WHERE role='branch'").fetchall()]
    b = [r[0] for r in conn.execute(
        "SELECT DISTINCT manage_unit FROM realname_cards "
        "WHERE manage_unit IS NOT NULL AND manage_unit<>''").fetchall()]
    return sorted(set(a) | set(b))


@app.get("/api/public/units")
def public_units():
    """公开：供开卡申请页的「所属分公司」下拉使用。"""
    conn = get_conn()
    units = _known_units(conn)
    conn.close()
    return {"units": units}


class PublicApply(BaseModel):
    user_name: str
    id_card: Optional[str] = None
    user_unit: Optional[str] = None
    position: Optional[str] = None
    business_scene: Optional[str] = None
    continuity: Optional[str] = None
    is_unit_device: Optional[str] = None       # 是 / 否
    device_model: Optional[str] = None
    device_no: Optional[str] = None
    device_location: Optional[str] = None
    manage_unit: str                 # 所属分公司（决定由哪个分公司负责人提交）
    contact_phone: Optional[str] = None
    reason: Optional[str] = None


@app.post("/api/public/apply")
def public_apply(req: PublicApply):
    """公开：开卡人自助提交新增开卡申请，落为「待提交」，等本单位负责人合并推 OA。"""
    name = (req.user_name or "").strip()
    unit = (req.manage_unit or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="请填写使用人姓名")
    if not unit:
        raise HTTPException(status_code=400, detail="请选择所属分公司")
    is_unit_device = (req.is_unit_device or "").strip() or None
    dev_model = (req.device_model or "").strip() or None
    if is_unit_device == "是" and not dev_model:
        raise HTTPException(status_code=400, detail="单位配发设备时，请填写绑定设备型号")
    conn = get_conn()
    if unit not in _known_units(conn):
        conn.close(); raise HTTPException(status_code=400, detail="所属分公司不在名单内，请重新选择")
    s = lambda v: (v or "").strip() or None
    payload = {
        "user_name": name,
        "id_card": s(req.id_card),
        "user_unit": s(req.user_unit),
        "position": s(req.position),
        "business_scene": s(req.business_scene),
        "continuity": s(req.continuity),
        "is_unit_device": is_unit_device,
        # 非单位配发则不保留设备信息
        "device_model": dev_model if is_unit_device == "是" else None,
        "device_no": s(req.device_no) if is_unit_device == "是" else None,
        "device_location": s(req.device_location) if is_unit_device == "是" else None,
    }
    app_no = gen_app_no(conn)
    cur = conn.execute(
        """INSERT INTO applications
           (app_no,app_type,status,source,apply_unit,applicant,applicant_display,
            contact_phone,payload,reason,created_at,updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (app_no, "new", "draft", "public", unit, "(开卡人自助)", name,
         (req.contact_phone or "").strip() or None,
         json.dumps(payload, ensure_ascii=False), (req.reason or "").strip() or None,
         now_str(), now_str()))
    aid = cur.lastrowid
    conn.execute(
        """INSERT INTO op_logs (module,action,object_type,object_id,object_name,
           description,operator,operator_unit,created_at)
           VALUES ('application','submit','申请单',?,?,?,?,?,?)""",
        (aid, app_no, f'开卡人自助提交开卡申请（{name}）', "public", unit, now_str()))
    conn.commit(); conn.close()
    return {"ok": True, "app_no": app_no, "manage_unit": unit}


def _oa_form_items(app_row, payload, conn):
    """把申请内容整理成 [{label, value}] 给 OA 展示。"""
    label = dict((f, cn) for f, cn in RN_EXPORT)
    items = []
    if app_row["app_type"] in ("change", "cancel") and app_row["target_card_id"]:
        t = conn.execute("SELECT * FROM realname_cards WHERE id=?",
                         (app_row["target_card_id"],)).fetchone()
        if t:
            items.append({"label": "目标卡", "value": f'{t["user_name"] or ""} {t["phone"] or ""}'})
    if app_row["app_type"] == "cancel":
        items.append({"label": "申请内容", "value": "注销该卡"})
    else:
        for f, cn in RN_EXPORT:
            v = payload.get(f)
            if v not in (None, ""):
                items.append({"label": cn, "value": str(v)})
    return items


def _push_app_to_oa(conn, app_id):
    """把申请单推送到 OA。成功→状态 pending_oa；失败→保持 submitted 可重推。"""
    app_row = conn.execute("SELECT * FROM applications WHERE id=?", (app_id,)).fetchone()
    if not app_row:
        return False, "申请单不存在"
    payload = json.loads(app_row["payload"] or "{}")
    title = f'通讯卡{APP_TYPE_CN.get(app_row["app_type"], "")}申请 · {app_row["apply_unit"] or ""} · {app_row["app_no"]}'
    ok, info = oa_adapter.push_application(
        title=title, source_no=app_row["app_no"],
        applicant=app_row["applicant_display"] or app_row["applicant"],
        apply_unit=app_row["apply_unit"] or "",
        form_items=_oa_form_items(app_row, payload, conn),
        reason=app_row["reason"] or "")
    if ok:
        conn.execute("""UPDATE applications SET status='pending_oa',oa_no=?,
                        oa_status='待OA审批',oa_pushed_at=?,oa_comment=NULL,updated_at=?
                        WHERE id=?""", (info, now_str(), now_str(), app_id))
        conn.execute(
            """INSERT INTO op_logs (module,action,object_type,object_id,object_name,
               description,operator,operator_unit,created_at)
               VALUES ('application','push','申请单',?,?,?,'system',NULL,?)""",
            (app_id, app_row["app_no"], f"已推送OA，流程单号 {info}", now_str()))
    else:
        conn.execute("UPDATE applications SET oa_comment=?,updated_at=? WHERE id=?",
                     (f"推送OA失败：{info}", now_str(), app_id))
    return ok, info


@app.post("/api/applications/{app_id}/push-oa")
def push_oa(app_id: int, user=Depends(current_user)):
    """推送失败后手动重推（申请单位或集团均可）。"""
    conn = get_conn()
    row = _load_app(conn, app_id)
    if user["role"] == "branch" and row["apply_unit"] != user["unit"]:
        conn.close(); raise HTTPException(status_code=403, detail="无权操作")
    if row["status"] != "submitted":
        conn.close(); raise HTTPException(status_code=400, detail="该申请已推送或已办结")
    ok, info = _push_app_to_oa(conn, app_id)
    conn.commit(); conn.close()
    if not ok:
        raise HTTPException(status_code=502, detail=info)
    return {"ok": True, "oa_no": info}


class AppUpdateReq(BaseModel):
    payload: Optional[dict] = None
    contact_phone: Optional[str] = None
    reason: Optional[str] = None


@app.put("/api/applications/{app_id}")
def update_application(app_id: int, req: AppUpdateReq, user=Depends(current_user)):
    """管理员/负责人在提交 OA 前编辑「待提交」开卡申请（申请人信息 + 补充管理员字段）。"""
    conn = get_conn()
    app = _load_app(conn, app_id)
    if app["status"] != "draft":
        conn.close(); raise HTTPException(status_code=400, detail="仅「待提交」的申请可编辑")
    if user["role"] == "branch" and app["apply_unit"] != user["unit"]:
        conn.close(); raise HTTPException(status_code=403, detail="无权编辑该申请")
    old_payload = json.loads(app["payload"] or "{}")
    new_payload = dict(old_payload)
    incoming = req.payload or {}
    for k in APP_PAYLOAD_KEYS:              # 只接受白名单字段
        if k in incoming:
            v = incoming[k]
            v = v.strip() if isinstance(v, str) else v
            new_payload[k] = v or None
    un = new_payload.get("user_name")
    if not (un.strip() if isinstance(un, str) else un):
        conn.close(); raise HTTPException(status_code=400, detail="使用人姓名不能为空")
    # 非单位配发设备时清空设备信息
    if new_payload.get("is_unit_device") != "是":
        for k in ("device_model", "device_no", "device_location"):
            new_payload[k] = None
    sets, params = ["payload=?", "applicant_display=?"], [
        json.dumps(new_payload, ensure_ascii=False), new_payload.get("user_name")]
    if req.contact_phone is not None:
        sets.append("contact_phone=?"); params.append(req.contact_phone.strip() or None)
    if req.reason is not None:
        sets.append("reason=?"); params.append(req.reason.strip() or None)
    sets.append("updated_at=?"); params.append(now_str())
    params.append(app_id)
    conn.execute(f"UPDATE applications SET {','.join(sets)} WHERE id=?", params)
    log_op(conn, user, "application", "update", "申请单", app_id, app["app_no"],
           description="提交OA前编辑开卡申请信息", old=old_payload, new=new_payload)
    conn.commit(); conn.close()
    return {"ok": True}


class BatchSubmitReq(BaseModel):
    app_ids: list
    reason: Optional[str] = None


@app.post("/api/applications/batch-submit")
def batch_submit(req: BatchSubmitReq, user=Depends(current_user)):
    """分公司负责人勾选多张「待提交」开卡申请 → 合并成一条 OA 流程推送（多人一单）。"""
    ids = [int(x) for x in (req.app_ids or [])]
    if not ids:
        raise HTTPException(status_code=400, detail="未选择任何申请单")
    conn = get_conn()
    rows = conn.execute(
        f"SELECT * FROM applications WHERE id IN ({','.join('?' * len(ids))})", ids
    ).fetchall()
    if len(rows) != len(ids):
        conn.close(); raise HTTPException(status_code=404, detail="部分申请单不存在")
    units = set()
    for r in rows:
        if r["status"] != "draft":
            conn.close(); raise HTTPException(status_code=400, detail=f'申请单 {r["app_no"]} 非「待提交」状态')
        if r["app_type"] != "new":
            conn.close(); raise HTTPException(status_code=400, detail="批量提交仅支持新增开卡申请")
        if user["role"] == "branch" and r["apply_unit"] != user["unit"]:
            conn.close(); raise HTTPException(status_code=403, detail="只能提交本单位的申请")
        units.add(r["apply_unit"] or "")
    if len(units) > 1:
        conn.close(); raise HTTPException(status_code=400, detail="所选申请单位不一致，请分单位提交")
    apply_unit = units.pop() if units else (user.get("unit") or "集团")

    # 组合 OA 表单：每人一段，段首用「第N人」表头分隔（OA 侧据此整齐分组）
    # 字段顺序对齐 OA《实名通讯卡申请单》：申请类别→个人/设备→访问系统→资费
    form_items = [{"label": "申请事项", "value": f"通讯卡新增开卡 · 共 {len(rows)} 人"}]
    OA_PERSON_ORDER = [
        ("app_category", "申请类别"), ("apply_dept", "申请部门"),
        ("id_card", "身份证号"), ("user_unit", "现单位/部门"), ("position", "职务"),
        ("business_scene", "业务场景"), ("is_unit_device", "是否单位配发设备"),
        ("device_model", "绑定设备型号"), ("device_no", "绑定设备编号"),
        ("device_location", "绑定设备地点"), ("continuity", "通信连续性要求"),
        ("access_category", "访问系统类别"), ("access_system", "访问系统"),
        ("operator", "运营商"), ("package", "资费套餐"),
    ]
    for i, r in enumerate(rows, 1):
        p = json.loads(r["payload"] or "{}")
        nm = p.get("user_name") or r["applicant_display"] or ""
        form_items.append({"label": f"第{i}人", "value": f'{nm}（{r["app_no"]}）'})
        for f, cn in OA_PERSON_ORDER:
            v = p.get(f)
            if v not in (None, ""):
                form_items.append({"label": cn, "value": str(v)})
        if r["contact_phone"]:
            form_items.append({"label": "联系电话", "value": r["contact_phone"]})
        if r["reason"]:
            form_items.append({"label": "申请事由", "value": r["reason"]})

    batch_no = gen_batch_no(conn)
    title = f'通讯卡新增开卡申请 · {apply_unit} · {len(rows)}人 · {batch_no}'
    ok, info = oa_adapter.push_application(
        title=title, source_no=batch_no,
        applicant=user["display"], apply_unit=apply_unit,
        form_items=form_items, reason=req.reason or "分公司批量提交开卡申请")
    if not ok:
        conn.close(); raise HTTPException(status_code=502, detail=f"推送OA失败：{info}")

    for r in rows:
        conn.execute("""UPDATE applications SET status='pending_oa',oa_no=?,batch_no=?,
                        oa_status='待OA审批',oa_pushed_at=?,updated_at=? WHERE id=?""",
                     (info, batch_no, now_str(), now_str(), r["id"]))
        log_op(conn, user, "application", "push", "申请单", r["id"], r["app_no"],
               description=f'合并提交OA（批次 {batch_no}，流程单号 {info}）')
    conn.commit(); conn.close()
    return {"ok": True, "batch_no": batch_no, "oa_no": info, "count": len(rows)}


@app.get("/api/applications")
def list_applications(user=Depends(current_user), status: Optional[str] = None,
                      app_type: Optional[str] = None, q: Optional[str] = None,
                      page: int = 1, size: int = 20):
    where, params = [], []
    if user["role"] == "branch":
        where.append("apply_unit = ?"); params.append(user["unit"])
    if status:
        where.append("status = ?"); params.append(status)
    if app_type:
        where.append("app_type = ?"); params.append(app_type)
    if q:
        where.append("(app_no LIKE ? OR applicant_display LIKE ?)")
        params += [f"%{q}%", f"%{q}%"]
    wsql = (" WHERE " + " AND ".join(where)) if where else ""
    size = max(1, min(size, 200)); offset = (max(1, page) - 1) * size
    conn = get_conn()
    total = conn.execute(f"SELECT COUNT(*) c FROM applications{wsql}", params).fetchone()["c"]
    rows = conn.execute(
        f"SELECT * FROM applications{wsql} ORDER BY id DESC LIMIT ? OFFSET ?",
        params + [size, offset]).fetchall()
    conn.close()
    return {"total": total, "page": page, "size": size,
            "items": [dict(r) for r in rows]}


@app.get("/api/applications/stats")
def application_stats(user=Depends(current_user)):
    conn = get_conn()
    if user["role"] == "branch":
        u = (user["unit"],)
        pending = conn.execute(
            "SELECT COUNT(*) c FROM applications WHERE status IN ('submitted','pending_oa') AND apply_unit=?",
            u).fetchone()["c"]
        drafts = conn.execute(
            "SELECT COUNT(*) c FROM applications WHERE status='draft' AND apply_unit=?",
            u).fetchone()["c"]
        pending_open = conn.execute(
            "SELECT COUNT(*) c FROM realname_cards WHERE status='待开卡' AND manage_unit=?",
            u).fetchone()["c"]
    else:
        pending = conn.execute(
            "SELECT COUNT(*) c FROM applications WHERE status IN ('submitted','pending_oa')").fetchone()["c"]
        drafts = conn.execute(
            "SELECT COUNT(*) c FROM applications WHERE status='draft'").fetchone()["c"]
        pending_open = conn.execute(
            "SELECT COUNT(*) c FROM realname_cards WHERE status='待开卡'").fetchone()["c"]
    conn.close()
    return {"pending": pending, "drafts": drafts, "pending_open": pending_open}


@app.get("/api/applications/{app_id}")
def get_application(app_id: int, user=Depends(current_user)):
    conn = get_conn()
    row = conn.execute("SELECT * FROM applications WHERE id=?", (app_id,)).fetchone()
    if not row:
        conn.close(); raise HTTPException(status_code=404, detail="申请单不存在")
    if user["role"] == "branch" and row["apply_unit"] != user["unit"]:
        conn.close(); raise HTTPException(status_code=403, detail="无权查看")
    app = dict(row)
    app["payload"] = json.loads(app["payload"] or "{}")
    target = None
    if app["target_card_id"]:
        t = conn.execute("SELECT * FROM realname_cards WHERE id=?", (app["target_card_id"],)).fetchone()
        target = dict(t) if t else None
    conn.close()
    return {"application": app, "target": target}


def _load_app(conn, app_id):
    row = conn.execute("SELECT * FROM applications WHERE id=?", (app_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="申请单不存在")
    return row


# OA 回调/登记时使用的虚拟操作账号（写日志用）
OA_USER = {"username": "oa-system", "display": "OA系统", "unit": None, "role": "group"}


def _finish_with_oa_result(conn, app, result, approver, comment, operator_user):
    """OA 审批结束（回调或手工登记）：通过→落台账；驳回→留痕。"""
    if result == "approved":
        cid = _apply_application(conn, app, operator_user)
        conn.execute("""UPDATE applications SET status='approved',reviewer=?,review_time=?,
                        review_comment=?,result_card_id=?,oa_status='OA已通过',oa_time=?,
                        oa_comment=?,updated_at=? WHERE id=?""",
                     (approver, now_str(), comment, cid, now_str(), comment,
                      now_str(), app["id"]))
        return {"ok": True, "result_card_id": cid}
    conn.execute("""UPDATE applications SET status='rejected',reviewer=?,review_time=?,
                    review_comment=?,oa_status='OA已驳回',oa_time=?,oa_comment=?,updated_at=?
                    WHERE id=?""",
                 (approver, now_str(), comment, now_str(), comment, now_str(), app["id"]))
    log_op(conn, operator_user, "application", "reject", "申请单", app["id"], app["app_no"],
           description=f"OA驳回（{approver}）：" + (comment or ""))
    return {"ok": True}


def _apps_by_oa(conn, oa_no, source_no=None):
    """按 OA 流程单号取回同一流程下的全部申请单（多人合并一单会有多条）。
    oa_no 匹配不到时用 source_no 兜底（可能是批次号 batch_no 或单据号 app_no）。"""
    rows = conn.execute("SELECT * FROM applications WHERE oa_no=?", (oa_no,)).fetchall()
    if not rows and source_no:
        rows = conn.execute(
            "SELECT * FROM applications WHERE batch_no=? OR app_no=?",
            (source_no, source_no)).fetchall()
    return rows


def _finish_apps(conn, rows, result, approver, comment, operator_user):
    """对一组申请单统一落地 OA 结果。返回处理结果汇总。"""
    done, ignored, card_ids = 0, 0, []
    for row in rows:
        if row["status"] not in ("pending_oa", "submitted"):
            ignored += 1
            continue
        res = _finish_with_oa_result(conn, row, result, approver, comment, operator_user)
        done += 1
        if res.get("result_card_id"):
            card_ids.append(res["result_card_id"])
    return {"ok": True, "finished": done, "ignored": ignored, "result_card_ids": card_ids}


class OACallback(BaseModel):
    token: str
    oa_no: str
    source_no: Optional[str] = None
    result: str                      # approved / rejected
    approver: Optional[str] = None
    comment: Optional[str] = None


@app.post("/api/oa/callback")
def oa_callback(req: OACallback):
    """OA 审批结束后的自动回传入口（以共享密钥鉴权，非登录态）。
    支持多人合并一单：一个 oa_no 对应多条申请单时，一次性全部落地。"""
    if req.token != oa_adapter.OA_TOKEN:
        raise HTTPException(status_code=403, detail="回调密钥不正确")
    if req.result not in ("approved", "rejected"):
        raise HTTPException(status_code=400, detail="result 须为 approved/rejected")
    conn = get_conn()
    rows = _apps_by_oa(conn, req.oa_no, req.source_no)
    if not rows:
        conn.close(); raise HTTPException(status_code=404, detail="未找到对应申请单")
    pending = [r for r in rows if r["status"] in ("pending_oa", "submitted")]
    if not pending:
        conn.close()
        return {"ok": True, "note": "该流程已办结，忽略重复回调"}
    approver = req.approver or "OA审批人"
    res = _finish_apps(conn, pending, req.result, approver, req.comment, OA_USER)
    conn.commit(); conn.close()
    return res


class RegisterOAReq(BaseModel):
    result: str                      # approved / rejected
    oa_no: Optional[str] = None      # 可补录 OA 单号
    comment: Optional[str] = None


@app.post("/api/applications/{app_id}/register-oa")
def register_oa(app_id: int, req: RegisterOAReq, user=Depends(current_user)):
    """兜底：集团管理员人工登记 OA 审批结果（如 OA 回调不可用时）。"""
    if user["role"] != "group":
        raise HTTPException(status_code=403, detail="仅集团管理员可登记OA结果")
    if req.result not in ("approved", "rejected"):
        raise HTTPException(status_code=400, detail="result 须为 approved/rejected")
    conn = get_conn()
    app = _load_app(conn, app_id)
    if app["status"] not in ("pending_oa", "submitted"):
        conn.close(); raise HTTPException(status_code=400, detail="该申请已办结")
    if req.oa_no:
        conn.execute("UPDATE applications SET oa_no=? WHERE id=?", (req.oa_no, app_id))
        app = _load_app(conn, app_id)
    # 若属于合并批次，人工登记同样一次性处理整批
    if app["oa_no"]:
        rows = _apps_by_oa(conn, app["oa_no"])
        pending = [r for r in rows if r["status"] in ("pending_oa", "submitted")]
    else:
        pending = [app]
    res = _finish_apps(conn, pending, req.result,
                       f'{user["display"]}（人工登记）', req.comment, user)
    conn.commit(); conn.close()
    return res


@app.post("/api/applications/{app_id}/revoke")
def revoke_application(app_id: int, user=Depends(current_user)):
    conn = get_conn()
    app = _load_app(conn, app_id)
    if user["role"] == "branch" and app["apply_unit"] != user["unit"]:
        conn.close(); raise HTTPException(status_code=403, detail="无权撤销")
    if app["status"] not in ("submitted", "pending_oa"):
        conn.close(); raise HTTPException(status_code=400, detail="仅未办结的申请可撤销")
    if app["status"] == "pending_oa" and app["oa_no"]:
        oa_adapter.cancel_process(app["oa_no"])  # 尽力撤 OA 流程，失败不阻断
    conn.execute("""UPDATE applications SET status='revoked',oa_status='已撤销',updated_at=?
                    WHERE id=?""", (now_str(), app_id))
    log_op(conn, user, "application", "revoke", "申请单", app_id, app["app_no"],
           description="撤销申请")
    conn.commit(); conn.close()
    return {"ok": True}


# ================================================================ 操作日志

@app.get("/api/logs")
def list_logs(user=Depends(current_user), module: Optional[str] = None,
              action: Optional[str] = None, q: Optional[str] = None,
              date_from: Optional[str] = None, date_to: Optional[str] = None,
              page: int = 1, size: int = 20):
    if user["role"] != "group":
        raise HTTPException(status_code=403, detail="仅集团可查看操作日志")
    where, params = [], []
    if module:
        where.append("module = ?"); params.append(module)
    if action:
        where.append("action = ?"); params.append(action)
    if q:
        where.append("(object_name LIKE ? OR operator LIKE ? OR description LIKE ?)")
        params += [f"%{q}%", f"%{q}%", f"%{q}%"]
    if date_from:
        where.append("created_at >= ?"); params.append(date_from + " 00:00:00")
    if date_to:
        where.append("created_at <= ?"); params.append(date_to + " 23:59:59")
    wsql = (" WHERE " + " AND ".join(where)) if where else ""
    size = max(1, min(size, 200)); offset = (max(1, page) - 1) * size
    conn = get_conn()
    total = conn.execute(f"SELECT COUNT(*) c FROM op_logs{wsql}", params).fetchone()["c"]
    rows = conn.execute(f"SELECT * FROM op_logs{wsql} ORDER BY id DESC LIMIT ? OFFSET ?",
                        params + [size, offset]).fetchall()
    conn.close()
    return {"total": total, "page": page, "size": size,
            "items": [dict(r) for r in rows]}


# ================================================================ Excel 导入 / 导出

RN_EXPORT = [("phone", "电话号"), ("operator", "运营商"), ("user_name", "使用人姓名"),
             ("id_card", "使用人身份证号"), ("position", "使用人岗位"), ("user_unit", "使用人单位"),
             ("business_scene", "业务场景"), ("access_system", "访问系统"), ("apn", "APN"),
             ("device_model", "绑定设备名称及型号"), ("device_no", "绑定设备编号"),
             ("device_location", "绑定设备安装地点"), ("dual_sim", "设备是否支持双卡双待"),
             ("continuity", "对通信连续性要求"), ("package", "固定套餐"),
             ("manage_unit", "主管单位"), ("remark", "备注"), ("status", "使用状态")]

IOT_EXPORT = [("iccid", "ICCID"), ("msisdn", "MSISDN"), ("apn", "APN"),
              ("sim_status", "SIM卡状态"), ("open_time", "开卡时间"), ("project_no", "项目编号"),
              ("usage_desc", "用途"), ("package", "套餐"), ("operator", "运营商"),
              ("card_type", "卡类型"), ("base_fee", "基础费用")]


def _xlsx_response(headers, rows, filename):
    from openpyxl import Workbook
    wb = Workbook(write_only=True)
    ws = wb.create_sheet("台账")
    ws.append(headers)
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={filename}"})


# ---- 复刻原《集团通讯卡台账.xlsx》两个台账 sheet 的格式（表头/列序/样式均一致）----

RN_SHEET = {
    "name": "实名制卡台账",
    "fill": "FFE699",            # 原表头填充：主题色4 淡60%（浅金）
    "freeze": "F2",
    "row1_height": 28,
    "widths": {"A": 8.7, "B": 8.7, "C": 15.3, "D": 8.7, "E": 21.1, "F": 8.7, "G": 15.5,
               "H": 18.6, "I": 27.7, "J": 20.3, "K": 12.6, "L": 12.0, "M": 10.3,
               "N": 12.2, "O": 15.2, "P": 21.6, "Q": 11.3, "R": 26.2, "S": 8.7},
    "cols": [(None, "序号"), ("operator", "运营商"), ("phone", "电话号"),
             ("user_name", "使用人\n姓名"), ("id_card", "使用人身份证号"),
             ("position", "使用人岗位"), ("user_unit", "使用人单位"),
             ("business_scene", "业务场景"), ("access_system", "访问系统"), ("apn", "APN"),
             ("device_model", "绑定设备\n名称及型号"), ("device_no", "绑定设备\n编号"),
             ("device_location", "绑定设备\n安装地点"), ("dual_sim", "设备是否支持双卡双待"),
             ("continuity", "对通信连续性要求"), ("package", "固定套餐"),
             ("manage_unit", "主管单位"), ("remark", "备注"), ("status", "使用状态")],
    "wrap_data": True,           # 原数据区：居中+自动换行
}

IOT_SHEET = {
    "name": "物联网卡台账",
    "fill": "A9D08E",            # 原表头填充：主题色6 淡40%（浅绿）
    "freeze": "A2",
    "row1_height": None,
    "widths": {"A": 9.8, "B": 24.7, "C": 15.8, "D": 27.3, "E": 16.7, "F": 26.0, "G": 15.1,
               "H": 14.2, "I": 24.6, "J": 12.9, "K": 29.2, "L": 15.1},
    "cols": [(None, "序号"), ("iccid", "ICCID"), ("msisdn", "MSISDN"), ("apn", "APN"),
             ("sim_status", "SIM卡状态"), ("open_time", "开卡时间"), ("project_no", "项目编号"),
             ("usage_desc", "用途"), ("package", "套餐"), ("operator", "运营商"),
             ("card_type", "卡类型"), ("base_fee", "基础费用")],
    "wrap_data": False,
}


def _ledger_xlsx_response(spec, rows):
    """按原台账格式导出：序号列 + 原列序 + 表头/数据样式 + 冻结窗格 + 原列宽。"""
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from urllib.parse import quote

    wb = Workbook(write_only=True)
    ws = wb.create_sheet(spec["name"])
    for col, w in spec["widths"].items():
        ws.column_dimensions[col].width = w
    ws.freeze_panes = spec["freeze"]
    if spec["row1_height"]:
        ws.row_dimensions[1].height = spec["row1_height"]

    thin = Side(style="thin")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    h_font = Font(name="宋体", size=11, bold=True)
    h_fill = PatternFill("solid", start_color=spec["fill"])
    center = Alignment(horizontal="center", vertical="center", wrap_text=True)
    d_font = Font(name="宋体", size=11)
    d_align = center if spec["wrap_data"] else None

    def styled(v, font, fill=None, align=None):
        c = WriteOnlyCell(ws, value=v)
        c.font = font; c.border = border
        if fill: c.fill = fill
        if align: c.alignment = align
        return c

    ws.append([styled(cn, h_font, h_fill, center) for _, cn in spec["cols"]])
    for i, r in enumerate(rows, 1):
        ws.append([styled(i if f is None else r[f], d_font, None, d_align)
                   for f, _ in spec["cols"]])

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    fname = f'{spec["name"]}_{datetime.now():%Y%m%d}.xlsx'
    return StreamingResponse(
        buf, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition":
                 f"attachment; filename=ledger.xlsx; filename*=UTF-8''{quote(fname)}"})


def _rn_filter(user, q, status, operator, manage_unit):
    where, params = [], []
    if user["role"] == "branch":
        where.append("manage_unit = ?"); params.append(user["unit"])
    if status:
        where.append("status = ?"); params.append(status)
    if operator:
        where.append("operator = ?"); params.append(operator)
    if manage_unit and user["role"] == "group":
        where.append("manage_unit = ?"); params.append(manage_unit)
    if q:
        where.append("(phone LIKE ? OR user_name LIKE ? OR id_card LIKE ? OR user_unit LIKE ? OR device_no LIKE ?)")
        params += [f"%{q}%"] * 5
    return ((" WHERE " + " AND ".join(where)) if where else ""), params


@app.get("/api/realname/export")
def export_realname(user=Depends(current_user), q: Optional[str] = None,
                    status: Optional[str] = None, operator: Optional[str] = None,
                    manage_unit: Optional[str] = None):
    wsql, params = _rn_filter(user, q, status, operator, manage_unit)
    conn = get_conn()
    rows = conn.execute(f"SELECT * FROM realname_cards{wsql} ORDER BY id LIMIT 100000", params).fetchall()
    conn.close()
    return _ledger_xlsx_response(RN_SHEET, rows)


@app.get("/api/iot/export")
def export_iot(user=Depends(current_user), q: Optional[str] = None,
               sim_status: Optional[str] = None, operator: Optional[str] = None,
               usage_desc: Optional[str] = None):
    where, params = [], []
    if sim_status:
        where.append("sim_status = ?"); params.append(sim_status)
    if operator:
        where.append("operator = ?"); params.append(operator)
    if usage_desc:
        where.append("usage_desc = ?"); params.append(usage_desc)
    if q:
        where.append("(iccid LIKE ? OR msisdn LIKE ? OR project_no LIKE ? OR usage_desc LIKE ?)")
        params += [f"%{q}%"] * 4
    wsql = (" WHERE " + " AND ".join(where)) if where else ""
    conn = get_conn()
    rows = conn.execute(f"SELECT * FROM iot_cards{wsql} ORDER BY id LIMIT 200000", params).fetchall()
    conn.close()
    return _ledger_xlsx_response(IOT_SHEET, rows)


@app.get("/api/realname/template")
def realname_template(user=Depends(current_user)):
    return _xlsx_response([cn for _, cn in RN_EXPORT], [], "realname_template.xlsx")


@app.post("/api/realname/import")
async def import_realname(user=Depends(current_user), file: UploadFile = File(...)):
    import openpyxl
    content = await file.read()
    try:
        wb = openpyxl.load_workbook(io.BytesIO(content), data_only=True, read_only=True)
    except Exception:
        raise HTTPException(status_code=400, detail="无法读取该文件，请上传 .xlsx 格式")
    ws = wb.active
    # 归一化表头（去换行/空格），兼容原台账的多行表头如「使用人\n姓名」「绑定设备\n编号」
    norm = lambda s: re.sub(r"\s+", "", str(s)) if s is not None else ""
    label2field = {norm(cn): f for f, cn in RN_EXPORT}
    label2field.update({norm(cn): f for f, cn in RN_SHEET["cols"] if f})
    rows_iter = ws.iter_rows(values_only=True)
    try:
        header = next(rows_iter)
    except StopIteration:
        raise HTTPException(status_code=400, detail="文件为空")
    col_field = [label2field.get(norm(cell)) for cell in header]
    if "phone" not in [c for c in col_field if c] or "user_name" not in [c for c in col_field if c]:
        raise HTTPException(status_code=400, detail="表头需包含「电话号」和「使用人姓名」，建议下载模板后填写")

    conn = get_conn()
    inserted = updated = skipped = 0
    for row in rows_iter:
        rec = {}
        for i, f in enumerate(col_field):
            if f and i < len(row):
                v = row[i]
                if isinstance(v, float) and v.is_integer():
                    v = int(v)
                rec[f] = None if v is None or str(v).strip() == "" else str(v).strip()
        if not rec.get("phone") or not rec.get("user_name"):
            skipped += 1
            continue
        if user["role"] == "branch":
            rec["manage_unit"] = user["unit"]
        rec.setdefault("status", "正常")
        # 按电话号在可见范围内 upsert
        scope_sql = "phone=?"
        scope_p = [rec["phone"]]
        if user["role"] == "branch":
            scope_sql += " AND manage_unit=?"; scope_p.append(user["unit"])
        exist = conn.execute(f"SELECT id FROM realname_cards WHERE {scope_sql}", scope_p).fetchone()
        if exist:
            sets = ",".join([f"{f}=?" for f in RN_FIELDS]) + ",updated_at=?"
            conn.execute(f"UPDATE realname_cards SET {sets} WHERE id=?",
                         [rec.get(f) for f in RN_FIELDS] + [now_str(), exist["id"]])
            updated += 1
        else:
            cols = ",".join(RN_FIELDS + ["updated_at"])
            ph = ",".join(["?"] * (len(RN_FIELDS) + 1))
            conn.execute(f"INSERT INTO realname_cards ({cols}) VALUES ({ph})",
                         [rec.get(f) for f in RN_FIELDS] + [now_str()])
            inserted += 1
    log_op(conn, user, "import", "import", "实名制卡", None, file.filename,
           description=f"Excel导入：新增{inserted}、更新{updated}、跳过{skipped}")
    conn.commit(); conn.close()
    return {"ok": True, "inserted": inserted, "updated": updated, "skipped": skipped}


# ================================================================ 申请单 PDF 识别导入

@app.post("/api/pdf-import")
async def pdf_import_api(user=Depends(current_user), file: UploadFile = File(...),
                         dry_run: int = 1):
    """识别 OA 申请单 PDF 并导入台账。
    实名卡·新增 → 建卡（号码空、状态「待开卡」）；实名卡·销号 → 号码状态改「待销号」；
    物联网卡·新装 → 按卡数量建占位卡（ICCID 空、状态「待开卡」）。"""
    if user["role"] != "group":
        raise HTTPException(status_code=403, detail="仅集团管理员可导入申请单PDF")
    content = await file.read()
    try:
        res = pdf_import.parse_pdf(content)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    f = res["fields"]
    conn = get_conn()
    units = [r[0] for r in conn.execute(
        "SELECT DISTINCT manage_unit FROM realname_cards WHERE manage_unit IS NOT NULL AND manage_unit<>''").fetchall()]
    unit = pdf_import.map_unit(f.get("申请单位"), units)
    base = {"doc_type": res["doc_type"], "category": res["category"],
            "apply_unit_pdf": f.get("申请单位"), "apply_unit": unit,
            "applicant": f.get("申请人"), "applicant_phone": f.get("联系电话"),
            "operator": f.get("运营商"), "package": f.get("资费套餐"),
            "reason": res["reason"], "filename": file.filename}

    # ---------- 实名卡 · 新增 ----------
    if res["doc_type"] == "realname" and res["category"] == "新增":
        items = []
        for r in res["rows"]:
            dup = conn.execute(
                """SELECT id FROM realname_cards WHERE id_card=? AND status='待开卡'
                   AND (phone IS NULL OR phone='')""", (r.get("id_card"),)).fetchone()
            action = "跳过（已有同身份证的待开卡记录）" if dup else "新建卡（待开卡，号码待补）"
            if not dup and r.get("phone"):
                pd = _rn_phone_dup(conn, r["phone"])
                if pd:
                    dup = pd
                    action = f'跳过（号码已存在：{pd["user_name"] or ""}/{pd["status"]}）'
                else:
                    action = "新建卡（待开卡）"
            items.append({**r, "action": action, "dup": bool(dup)})
        if dry_run:
            conn.close()
            return {"dry_run": True, **base, "items": items,
                    "will_create": sum(1 for i in items if not i["dup"])}
        created = 0
        for i in items:
            if i["dup"]:
                continue
            conn.execute(
                """INSERT INTO realname_cards (operator,phone,user_name,id_card,position,
                   user_unit,business_scene,access_system,package,manage_unit,continuity,
                   device_model,device_no,device_location,remark,status,updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (f.get("运营商"), i.get("phone"), i.get("user_name"), i.get("id_card"),
                 i.get("position"), i.get("user_unit"), i.get("business_scene"),
                 res.get("access_text"), f.get("资费套餐"), unit, i.get("continuity"),
                 i.get("device_model"), i.get("device_no"), i.get("device_location"),
                 f'PDF申请单导入：{f.get("申请人") or ""}；{res["reason"] or ""}',
                 "待开卡", now_str()))
            created += 1
        log_op(conn, user, "import", "pdf", "实名卡新增申请单", None, file.filename,
               description=f'PDF导入：{unit} 新增 {created} 张待开卡（申请人 {f.get("申请人")}）')
        conn.commit(); conn.close()
        return {"dry_run": False, **base, "created": created,
                "skipped": len(items) - created}

    # ---------- 实名卡 · 销号 ----------
    if res["doc_type"] == "realname" and res["category"] == "销号":
        items = []
        for r in res["rows"]:
            card = conn.execute(
                "SELECT id,user_name,manage_unit,status FROM realname_cards WHERE REPLACE(phone,' ','')=?",
                (r.get("phone"),)).fetchone() if r.get("phone") else None
            if card:
                warn = ""
                if card["user_name"] and r.get("user_name") and card["user_name"] != r["user_name"]:
                    warn = f'（注意：台账使用人为 {card["user_name"]}）'
                items.append({**r, "matched": True, "card_id": card["id"],
                              "cur_status": card["status"],
                              "action": f'状态 {card["status"]} → 待销号{warn}'})
            else:
                items.append({**r, "matched": False, "action": "未在台账中找到该号码，跳过"})
        if dry_run:
            conn.close()
            return {"dry_run": True, **base, "items": items,
                    "will_mark": sum(1 for i in items if i["matched"])}
        marked = 0
        for i in items:
            if not i["matched"]:
                continue
            conn.execute("UPDATE realname_cards SET status='待销号',updated_at=? WHERE id=?",
                         (now_str(), i["card_id"]))
            marked += 1
        log_op(conn, user, "import", "pdf", "实名卡销号申请单", None, file.filename,
               description=f'PDF导入：{unit} {marked} 个号码置为待销号（申请人 {f.get("申请人")}）')
        conn.commit(); conn.close()
        return {"dry_run": False, **base, "marked": marked,
                "unmatched": [i.get("phone") for i in items if not i["matched"]]}

    # ---------- 物联网卡 · 新装 ----------
    if res["doc_type"] == "iot" and res["category"] in ("已报计划新装", "未报计划新装"):
        try:
            count = int(re.sub(r"\D", "", f.get("卡数量") or ""))
        except ValueError:
            count = 0
        if count <= 0 or count > 10000:
            conn.close()
            raise HTTPException(status_code=400, detail=f'卡数量识别异常：{f.get("卡数量")}')
        project = f.get("项目编号")
        if project in ("无", "-", "/"):
            project = None
        base.update({"count": count, "apn": f.get("APN"), "card_type": f.get("网络制式"),
                     "usage_desc": f.get("业务场景"), "project_no": project})
        if dry_run:
            conn.close()
            return {"dry_run": True, **base,
                    "items": [{"action": f'新建 {count} 张物联网卡（ICCID 待补，状态「待开卡」）'}]}
        now = now_str()
        for _ in range(count):
            conn.execute(
                """INSERT INTO iot_cards (iccid,msisdn,apn,sim_status,project_no,usage_desc,
                   package,operator,card_type,manage_unit,updated_at)
                   VALUES (NULL,NULL,?,?,?,?,?,?,?,?,?)""",
                (f.get("APN"), "待开卡", project, f.get("业务场景"), f.get("资费套餐"),
                 f.get("运营商"), f.get("网络制式"), unit, now))
        log_op(conn, user, "import", "pdf", "物联网卡开卡申请单", None, file.filename,
               description=f'PDF导入：{unit} 新建 {count} 张待开卡物联网卡（{f.get("运营商")} {f.get("资费套餐")}）')
        conn.commit(); conn.close()
        return {"dry_run": False, **base, "created": count}

    conn.close()
    raise HTTPException(status_code=400,
                        detail=f'暂不支持自动导入「{res["category"] or "未识别类别"}」类申请单'
                               f'（当前支持：实名卡 新增/销号、物联网卡 新装）')


# ================================================================ 账单账期分析

@app.get("/api/bills/periods")
def bill_periods(user=Depends(current_user)):
    conn = get_conn()
    rows = conn.execute(
        "SELECT DISTINCT period FROM bills WHERE period IS NOT NULL ORDER BY period DESC").fetchall()
    acc = conn.execute(
        "SELECT DISTINCT period FROM account_bills WHERE period IS NOT NULL ORDER BY period DESC").fetchall()
    conn.close()
    return {"periods": [r["period"] for r in rows],
            "account_periods": [r["period"] for r in acc]}


# ---------------------------------------------------------------- 账单明细查询

@app.get("/api/bills")
def list_bills(user=Depends(current_user), period: Optional[str] = None,
               q: Optional[str] = None, severe: int = 0,
               page: int = 1, size: int = 20):
    where, params = [], []
    if period:
        where.append("b.period=?"); params.append(period)
    if q:
        where.append("b.phone LIKE ?"); params.append(f"%{re.sub(r'[^0-9]', '', q)}%")
    if severe:
        where.append("b.severe_over=1")
    if user["role"] == "branch":
        where.append("""EXISTS (SELECT 1 FROM realname_cards r
            WHERE REPLACE(r.phone,' ','')=REPLACE(b.phone,' ','') AND r.manage_unit=?)""")
        params.append(user["unit"])
    wsql = (" WHERE " + " AND ".join(where)) if where else ""
    size = max(1, min(size, 200)); offset = (max(1, page) - 1) * size
    conn = get_conn()
    total = conn.execute(f"SELECT COUNT(*) c FROM bills b{wsql}", params).fetchone()["c"]
    rows = conn.execute(
        f"""SELECT b.*,
              (SELECT user_name FROM realname_cards r
                 WHERE REPLACE(r.phone,' ','')=REPLACE(b.phone,' ','') LIMIT 1) user_name,
              (SELECT manage_unit FROM realname_cards r
                 WHERE REPLACE(r.phone,' ','')=REPLACE(b.phone,' ','') LIMIT 1) manage_unit
            FROM bills b{wsql}
            ORDER BY b.period DESC, b.over_fee DESC LIMIT ? OFFSET ?""",
        params + [size, offset]).fetchall()
    conn.close()
    return {"total": total, "page": page, "size": size, "items": [dict(r) for r in rows]}


@app.get("/api/bills/accounts")
def list_account_bills(user=Depends(current_user), period: Optional[str] = None,
                       page: int = 1, size: int = 50):
    where, params = [], []
    if period:
        where.append("period=?"); params.append(period)
    wsql = (" WHERE " + " AND ".join(where)) if where else ""
    size = max(1, min(size, 200)); offset = (max(1, page) - 1) * size
    conn = get_conn()
    total = conn.execute(f"SELECT COUNT(*) c FROM account_bills{wsql}", params).fetchone()["c"]
    rows = conn.execute(
        f"""SELECT * FROM account_bills{wsql}
            ORDER BY period DESC, total DESC LIMIT ? OFFSET ?""",
        params + [size, offset]).fetchall()
    # 趋势：各账户逐月总费用（近24期）
    trend = [dict(r) for r in conn.execute(
        """SELECT period, SUM(total) v, SUM(devices) d FROM account_bills
           GROUP BY period ORDER BY period DESC LIMIT 24""").fetchall()][::-1]
    conn.close()
    return {"total": total, "page": page, "size": size,
            "items": [dict(r) for r in rows], "trend": trend}


# ---------------------------------------------------------------- 账单导入（多模板）

@app.post("/api/bills/import")
async def import_bills(user=Depends(current_user), file: UploadFile = File(...),
                       dry_run: int = 1, operator: Optional[str] = None):
    """多模板账单导入。dry_run=1 仅解析预览；dry_run=0 正式入库（按 号码/账户+账期 覆盖）。"""
    if user["role"] != "group":
        raise HTTPException(status_code=403, detail="仅集团管理员可导入账单")
    content = await file.read()
    try:
        res = bill_import.parse(file.filename or "", content)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    preview = {"kind": res["kind"], "format": res["format"], "mapping": res["mapping"],
               "unmapped": res["unmapped"], "count": len(res["rows"]),
               "skipped": res["skipped"], "periods": res["periods"],
               "sample": res["rows"][:5]}
    if dry_run:
        return {"dry_run": True, **preview}

    conn = get_conn()
    now = now_str()
    if res["kind"] == "number":
        replaced = 0
        for r in res["rows"]:
            replaced += conn.execute(
                "DELETE FROM bills WHERE REPLACE(phone,' ','')=? AND period=?",
                (r["phone"], r["period"])).rowcount
            if not r.get("company"):
                m = conn.execute(
                    "SELECT manage_unit FROM realname_cards WHERE REPLACE(phone,' ','')=? LIMIT 1",
                    (r["phone"],)).fetchone()
                r["company"] = m["manage_unit"] if m else None
            conn.execute(
                """INSERT INTO bills (phone,period,package_fee,voice_over,data_over,sms_over,
                   total,over_fee,over_ratio,severe_over,company,over_type)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (r["phone"], r["period"], r.get("package_fee"), r.get("voice_over"),
                 r.get("data_over"), r.get("sms_over"), r.get("total"), r.get("over_fee"),
                 r.get("over_ratio"), r.get("severe_over", 0), r.get("company"),
                 r.get("over_type")))
    else:
        replaced = 0
        for r in res["rows"]:
            key = r.get("carrier_account") or r.get("account_id")
            replaced += conn.execute(
                """DELETE FROM account_bills
                   WHERE COALESCE(carrier_account,account_id)=? AND period=?""",
                (key, r["period"])).rowcount
            conn.execute(
                """INSERT INTO account_bills (period,account_id,account_name,carrier_account,
                   operator,devices,total,data_mb,sms_count,voice_dur,data_fee,sms_fee,
                   voice_fee,custom_fee,adjust_fee,contract_fee,conn_fee,other_fee,imported_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (r["period"], r.get("account_id"), r.get("account_name"),
                 r.get("carrier_account"), operator, r.get("devices"), r.get("total"),
                 r.get("data_mb"), r.get("sms_count"), r.get("voice_dur"), r.get("data_fee"),
                 r.get("sms_fee"), r.get("voice_fee"), r.get("custom_fee"),
                 r.get("adjust_fee"), r.get("contract_fee"), r.get("conn_fee"),
                 r.get("other_fee"), now))
    kind_cn = "号码账单" if res["kind"] == "number" else "账户账单"
    log_op(conn, user, "bills", "import", kind_cn, None, file.filename,
           description=f'导入{kind_cn} {len(res["rows"])} 行（覆盖 {replaced} 行），'
                       f'账期 {res["periods"][0]}~{res["periods"][-1]}，格式 {res["format"]}')
    conn.commit(); conn.close()
    return {"dry_run": False, "imported": len(res["rows"]), "replaced": replaced, **preview}


@app.get("/api/bills/stats")
def bill_stats(user=Depends(current_user), period: Optional[str] = None):
    conn = get_conn()
    if not period:
        period = conn.execute("SELECT MAX(period) p FROM bills").fetchone()["p"]
    # 分公司范围：仅统计号码能匹配到本单位实名卡的账单
    scope = ""
    params = [period]
    if user["role"] == "branch":
        scope = """ AND EXISTS (SELECT 1 FROM realname_cards r
                    WHERE REPLACE(r.phone,' ','')=REPLACE(b.phone,' ','') AND r.manage_unit=?)"""
        params.append(user["unit"])
    agg = conn.execute(
        f"""SELECT COUNT(*) cnt,
                   COALESCE(SUM(b.total),0) total_sum,
                   COALESCE(SUM(b.over_fee),0) over_sum,
                   COALESCE(SUM(b.package_fee),0) package_sum,
                   COALESCE(SUM(CASE WHEN b.severe_over=1 THEN 1 ELSE 0 END),0) severe_cnt
            FROM bills b WHERE b.period=?{scope}""", params).fetchone()
    by_type = [dict(r) for r in conn.execute(
        f"""SELECT COALESCE(NULLIF(b.over_type,''),'其它') k, COUNT(*) v
            FROM bills b WHERE b.period=? AND b.over_fee>0{scope}
            GROUP BY b.over_type ORDER BY v DESC LIMIT 10""", params).fetchall()]
    by_unit = []
    if user["role"] == "group":
        by_unit = [dict(r) for r in conn.execute(
            """SELECT COALESCE(r.manage_unit,'未匹配') k,
                      COALESCE(SUM(b.over_fee),0) v
               FROM bills b
               LEFT JOIN (SELECT REPLACE(phone,' ','') p, MAX(manage_unit) manage_unit
                          FROM realname_cards GROUP BY REPLACE(phone,' ','')) r
                 ON r.p = REPLACE(b.phone,' ','')
               WHERE b.period=? AND b.over_fee>0
               GROUP BY r.manage_unit ORDER BY v DESC LIMIT 15""", (period,)).fetchall()]
    conn.close()
    return {"period": period, "summary": dict(agg), "by_type": by_type, "by_unit": by_unit}


# ================================================================ 合同费用台账（专线&通讯卡）

import contract_import
import payment_doc_import
import assets_import
import project_calc
import apply_export
import phone_import


def ensure_contract_tables():
    """合同台账与报销/付款批次表（独立于卡台账，重新导入卡数据不受影响）。"""
    conn = get_conn()
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS contracts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_no TEXT,            -- 项目编号 24ZX002
            contract_key TEXT,          -- 所属合同（如 24ZX004-南港专线）
            operator TEXT,              -- 运营商
            contract_name TEXT,
            project_name TEXT,
            contract_no TEXT,           -- OA合同编号
            amount REAL,                -- 合同金额
            start_period TEXT, end_period TEXT,          -- 起止 YYYYMM
            reimburse_period TEXT, prepay_period TEXT,   -- 报销/预付账期
            paid_amount REAL DEFAULT 0,     -- 已付款金额
            written_off REAL DEFAULT 0,     -- 已核销金额
            unwritten REAL DEFAULT 0,       -- 已付款-未核销（派生值：恒等于 已付款-已核销）
            remark TEXT,
            updated_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_ct_key ON contracts(contract_key);

        CREATE TABLE IF NOT EXISTS contract_txns (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            contract_id INTEGER,
            txn_type TEXT,              -- 核销 / 支付 / 预付（报销已并入核销）
            period_text TEXT,           -- 费用期间（如 2026年5月-2026年8月）
            amount REAL,                -- 本次金额
            invoices TEXT,              -- 发票金额列表 JSON
            invoice_total REAL, bill_amount REAL, invoice_no TEXT,
            attach_count INTEGER,
            progress REAL, cum_progress REAL,   -- 本次/累计进度（占合同金额比例）
            calc_text TEXT,             -- 本次拨款额计算
            condition_text TEXT,        -- 付款条件实际完成情况
            remark_text TEXT,           -- 备注（合同名称（项目编号））
            summary_text TEXT,          -- 摘要
            note TEXT,                  -- 内部备注
            applied INTEGER DEFAULT 0,  -- 1=已计入合同累计数
            source TEXT DEFAULT 'manual',
            created_by TEXT, created_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_ctt_cid ON contract_txns(contract_id);

        -- 续建项目：资产统计（月费用 O 的来源）
        CREATE TABLE IF NOT EXISTS assets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            operator TEXT, project_no TEXT, contract_key TEXT, category TEXT,
            spec TEXT, qty REAL, base_price REAL, actual_price REAL,
            line_fee REAL,              -- 数量×(实际单价?:基础单价)
            apply_unit TEXT, usage TEXT, device TEXT, system TEXT, remark TEXT,
            imported_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_asset_key ON assets(contract_key);

        -- 续建项目：项目级预算（年度预算/已付款人工填）
        CREATE TABLE IF NOT EXISTS projects (
            project_no TEXT PRIMARY KEY,
            project_name TEXT,
            annual_budget REAL,         -- 2026申报年度预算 AB
            year_paid REAL DEFAULT 0,   -- 2026年度已付款 AC
            remark TEXT,
            updated_at TEXT
        );

        -- 续建项目：月度申报（一张申报期表 = 若干项目的申请金额）
        CREATE TABLE IF NOT EXISTS apply_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            report_period TEXT,         -- 申报期/哪张表 YYYYMM
            project_no TEXT,
            apply_month TEXT,           -- 申报月列 YYYYMM（默认=report_period）
            amount REAL,                -- 申请金额（元）
            note TEXT,
            created_by TEXT, created_at TEXT
        );
        CREATE UNIQUE INDEX IF NOT EXISTS idx_apply_uni
            ON apply_records(report_period, project_no);
        """
    )
    # 历史数据迁移：付款类型「报销」与「核销」统一命名为「核销」
    conn.execute("UPDATE contract_txns SET txn_type='核销' WHERE txn_type='报销'")
    # 「已付款-未核销」改为派生值（不再取 Excel 表内数字），存量数据一次性重算
    conn.execute("""UPDATE contracts SET unwritten=
                    ROUND(COALESCE(paid_amount,0)-COALESCE(written_off,0),2)""")
    # 续建项目新增列（幂等）
    _add_column(conn, "contracts", "payment_adjust", "REAL DEFAULT 0")
    _add_column(conn, "contract_txns", "prev_prepay_period", "TEXT")
    _add_column(conn, "contract_txns", "prev_reimburse_period", "TEXT")
    conn.commit()
    conn.close()


def _add_column(conn, table, col, decl):
    """给表补列（若不存在），用于版本升级时的幂等迁移。"""
    cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
    if col not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")


CT_FIELDS = contract_import.CONTRACT_FIELDS

# 批次类型 -> (计入已付款, 计入已核销)
CT_EFFECT = {"核销": (0, 1), "支付": (1, 1), "预付": (1, 0)}
# 批次类型 -> (付款条件用词, 摘要用词)：核销批次在付款条件文本里仍用「报销」措辞，
# 与《合同明细》页及付款说明文档格式一致
CT_VERB = {"核销": ("报销", "核销"), "支付": ("支付", "支付"), "预付": ("预付", "预付")}


def ct_norm_type(t):
    """旧类型「报销」统一为「核销」。"""
    t = (t or "").strip()
    return "核销" if t == "报销" else t


def _ct_fmt_amt(v):
    s = f"{float(v):.2f}".rstrip("0").rstrip(".")
    return s


def _ct_gen_texts(contract, ttype, period_text, amount, invoice_count):
    """按《合同明细》页的固定格式生成申请文本。"""
    v1, v2 = CT_VERB.get(ttype, (ttype, ttype))
    amt = _ct_fmt_amt(amount)
    total = contract["amount"] or 0
    progress = (amount / total) if total else None
    texts = {
        "condition_text": f"现需要按照合同要求{v1}{period_text}费用，费用为{amt}元。",
        "summary_text": f"{v2}{contract['project_name'] or ''}项目{period_text}费用。",
        "remark_text": f"{contract['contract_name'] or ''}（{contract['project_no'] or ''}）",
        "calc_text": f"{_ct_fmt_amt(total)}*{progress * 100:.1f}%" if progress is not None else None,
        "attach_count": (invoice_count + 3) if invoice_count else None,
        "progress": progress,
    }
    return texts


def _ct_load(conn, cid):
    row = conn.execute("SELECT * FROM contracts WHERE id=?", (cid,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="合同不存在")
    return row


# 批次类型 -> 需要推进的账期列（预付→预付账期，核销→报销账期，支付→两者）
CT_PERIOD_COLS = {
    "预付": [("prepay_period", "prev_prepay_period")],
    "核销": [("reimburse_period", "prev_reimburse_period")],
    "支付": [("prepay_period", "prev_prepay_period"),
             ("reimburse_period", "prev_reimburse_period")],
}


def _ct_period_advance(conn, contract, txn_row, sign):
    """随批次入账(+1)前移账期 / 冲销(-1)回退账期。

    +1：解析费用期间末月 to_period，若比现账期更晚，则把旧值存到批次的 prev_*，
        再把合同账期推进到 to_period。
    -1：若批次记过 prev_*，把合同账期恢复为该前值并清空 prev_*。
    返回 True=已处理，False=费用期间解析不出（+1 时账期未动，供调用方提示）。
    """
    targets = CT_PERIOD_COLS.get(txn_row["txn_type"])
    if not targets:
        return True
    keys = txn_row.keys()
    if sign > 0:
        to_p = project_calc.parse_end_period(txn_row["period_text"])
        if to_p is None:
            return False
        for cur_col, prev_col in targets:
            cur = project_calc._norm_period(contract[cur_col])
            if cur is None or to_p > cur:
                conn.execute(f"UPDATE contract_txns SET {prev_col}=? WHERE id=?",
                             (contract[cur_col], txn_row["id"]))
                conn.execute(f"UPDATE contracts SET {cur_col}=? WHERE id=?",
                             (str(to_p), contract["id"]))
    else:
        for cur_col, prev_col in targets:
            prev = txn_row[prev_col] if prev_col in keys else None
            if prev is not None:
                conn.execute(f"UPDATE contracts SET {cur_col}=? WHERE id=?",
                             (prev, contract["id"]))
                conn.execute(f"UPDATE contract_txns SET {prev_col}=NULL WHERE id=?",
                             (txn_row["id"],))
    return True


def _ct_apply(conn, contract, txn_row, sign):
    """把批次金额计入(+1)/冲销(-1)合同累计数，并同步前移/回退账期。
    未核销 = 已付款-已核销（派生）。"""
    ep, ew = CT_EFFECT.get(txn_row["txn_type"], (0, 0))
    amt = txn_row["amount"] or 0
    conn.execute(
        """UPDATE contracts SET paid_amount=ROUND(COALESCE(paid_amount,0)+?,2),
           written_off=ROUND(COALESCE(written_off,0)+?,2),
           unwritten=ROUND(COALESCE(paid_amount,0)+?-COALESCE(written_off,0)-?,2),
           updated_at=? WHERE id=?""",
        (sign * ep * amt, sign * ew * amt, sign * ep * amt, sign * ew * amt,
         now_str(), contract["id"]))
    _ct_period_advance(conn, contract, txn_row, sign)


def _ct_register_txn(conn, user, c, txn_type, period_text, amount, invoices=None,
                     bill_amount=None, invoice_no=None, note=None,
                     apply_now=True, source="manual", dedupe=False):
    """登记一笔付款批次：生成申请文本、写入记录，apply_now 时同步计入合同累计数。
    dedupe=True 时先撤掉同来源同类型同期间的旧批次（重复导入同一文档幂等）。返回批次 id。"""
    invoices = invoices or []
    amount = round(float(amount), 2)
    if dedupe:
        for old in conn.execute(
                """SELECT * FROM contract_txns WHERE contract_id=? AND source=?
                   AND txn_type=? AND COALESCE(period_text,'')=?""",
                (c["id"], source, txn_type, period_text or "")).fetchall():
            if old["applied"]:
                _ct_apply(conn, c, old, -1)
                c = _ct_load(conn, c["id"])
            conn.execute("DELETE FROM contract_txns WHERE id=?", (old["id"],))
    invoice_total = round(sum(invoices), 2) if invoices else None
    texts = _ct_gen_texts(c, txn_type, period_text, amount, len(invoices))
    base_cum = (c["written_off"] if CT_EFFECT[txn_type][1] else c["paid_amount"]) or 0
    cum = ((base_cum + amount) / c["amount"]) if c["amount"] else None
    cur = conn.execute(
        """INSERT INTO contract_txns
           (contract_id,txn_type,period_text,amount,invoices,invoice_total,bill_amount,
            invoice_no,attach_count,progress,cum_progress,calc_text,condition_text,
            remark_text,summary_text,note,applied,source,created_by,created_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (c["id"], txn_type, period_text, amount, json.dumps(invoices),
         invoice_total, bill_amount, invoice_no, texts["attach_count"],
         texts["progress"], cum, texts["calc_text"], texts["condition_text"],
         texts["remark_text"], texts["summary_text"], note,
         1 if apply_now else 0, source, user["username"], now_str()))
    tid = cur.lastrowid
    if apply_now:
        txn = conn.execute("SELECT * FROM contract_txns WHERE id=?", (tid,)).fetchone()
        _ct_apply(conn, c, txn, +1)
    log_op(conn, user, "contract", "txn", "付款登记", tid,
           f'{c["contract_key"]} {txn_type} {period_text}',
           description=f'登记{txn_type} {_ct_fmt_amt(amount)}元'
                       f'{"（已计入累计数）" if apply_now else "（未入账）"}'
                       f'{"，来源：付款说明文档" if source == "docx" else ""}',
           new={"amount": amount, "invoices": invoices, **texts})
    return tid


class ContractReq(BaseModel):
    project_no: Optional[str] = None
    contract_key: Optional[str] = None
    operator: Optional[str] = None
    contract_name: Optional[str] = None
    project_name: Optional[str] = None
    contract_no: Optional[str] = None
    amount: Optional[float] = None
    start_period: Optional[str] = None
    end_period: Optional[str] = None
    reimburse_period: Optional[str] = None
    prepay_period: Optional[str] = None
    paid_amount: Optional[float] = 0
    written_off: Optional[float] = 0
    unwritten: Optional[float] = 0
    remark: Optional[str] = None


class ContractTxnReq(BaseModel):
    txn_type: str                    # 核销 / 支付 / 预付（报销自动并入核销）
    period_text: str                 # 费用期间文本
    amount: Optional[float] = None   # 不填则取发票合计
    invoices: Optional[list] = None  # 发票金额列表
    bill_amount: Optional[float] = None
    invoice_no: Optional[str] = None
    note: Optional[str] = None
    apply_now: bool = True           # 保存即计入合同累计数


@app.get("/api/contracts")
def list_contracts(user=Depends(current_user), q: Optional[str] = None,
                   operator: Optional[str] = None):
    require_group(user)
    where, params = [], []
    if operator:
        where.append("operator=?"); params.append(operator)
    if q:
        where.append("(project_no LIKE ? OR contract_key LIKE ? OR contract_name LIKE ? "
                     "OR project_name LIKE ? OR contract_no LIKE ?)")
        like = f"%{q}%"; params += [like] * 5
    wsql = (" WHERE " + " AND ".join(where)) if where else ""
    conn = get_conn()
    rows = [dict(r) for r in conn.execute(
        f"""SELECT c.*, (SELECT COUNT(*) FROM contract_txns t WHERE t.contract_id=c.id) txn_count,
              (SELECT COUNT(*) FROM contract_txns t WHERE t.contract_id=c.id AND t.applied=0) pending_txns
            FROM contracts c{wsql} ORDER BY c.contract_key, c.id""", params).fetchall()]
    s = conn.execute(
        """SELECT COUNT(*) cnt, COALESCE(SUM(amount),0) amount_sum,
                  COALESCE(SUM(paid_amount),0) paid_sum,
                  COALESCE(SUM(amount-COALESCE(paid_amount,0)),0) remain_sum,
                  COALESCE(SUM(unwritten),0) unwritten_sum
           FROM contracts""").fetchone()
    by_op = [dict(r) for r in conn.execute(
        """SELECT COALESCE(operator,'未填') k, CAST(COALESCE(SUM(amount),0) AS INTEGER) v
           FROM contracts GROUP BY operator ORDER BY v DESC""").fetchall()]
    operators = [r[0] for r in conn.execute(
        "SELECT DISTINCT operator FROM contracts WHERE operator IS NOT NULL AND operator<>'' ORDER BY operator")]
    conn.close()
    return {"items": rows, "summary": dict(s), "by_operator": by_op, "operators": operators}


@app.get("/api/contracts/export")
def export_contracts(user=Depends(current_user)):
    require_group(user)
    from openpyxl import Workbook
    from openpyxl.styles import Font
    conn = get_conn()
    cs = conn.execute("SELECT * FROM contracts ORDER BY contract_key, id").fetchall()
    ts = conn.execute(
        """SELECT t.*, c.contract_key, c.project_name FROM contract_txns t
           JOIN contracts c ON c.id=t.contract_id ORDER BY c.contract_key, t.id""").fetchall()
    wb = Workbook()
    w1 = wb.active; w1.title = "合同台账"
    head1 = ["项目编号", "所属合同", "运营商", "合同名称", "项目名称", "合同编号",
             "合同金额", "起始日期", "截止日期", "报销账期", "预付账期",
             "已付款金额", "合同剩余金额", "已核销金额", "已付款-未核销金额", "备注"]
    w1.append(head1)
    for c in cs:
        w1.append([c["project_no"], c["contract_key"], c["operator"], c["contract_name"],
                   c["project_name"], c["contract_no"], c["amount"], c["start_period"],
                   c["end_period"], c["reimburse_period"], c["prepay_period"],
                   c["paid_amount"], (c["amount"] or 0) - (c["paid_amount"] or 0),
                   c["written_off"], c["unwritten"], c["remark"]])
    w2 = wb.create_sheet("付款登记记录")
    head2 = ["所属合同", "项目名称", "类型", "费用期间", "本次金额", "发票金额",
             "账单金额", "发票号", "附件数量", "本次进度", "累计进度",
             "本次拨款额计算", "付款条件实际完成情况", "备注", "摘要", "已入账", "登记时间"]
    w2.append(head2)
    for t in ts:
        w2.append([t["contract_key"], t["project_name"], t["txn_type"], t["period_text"],
                   t["amount"], t["invoice_total"], t["bill_amount"], t["invoice_no"],
                   t["attach_count"],
                   f'{t["progress"] * 100:.1f}%' if t["progress"] is not None else None,
                   f'{t["cum_progress"] * 100:.1f}%' if t["cum_progress"] is not None else None,
                   t["calc_text"], t["condition_text"], t["remark_text"],
                   t["summary_text"], "是" if t["applied"] else "否", t["created_at"]])
    for ws_, head in ((w1, head1), (w2, head2)):
        for c_ in ws_[1]:
            c_.font = Font(name="宋体", bold=True)
        ws_.freeze_panes = "A2"
    conn.close()
    buf = io.BytesIO(); wb.save(buf); buf.seek(0)
    name = f"合同费用台账_{datetime.now().strftime('%Y%m%d')}.xlsx"
    from urllib.parse import quote
    return StreamingResponse(
        buf, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition":
                 f"attachment; filename=contracts_{datetime.now():%Y%m%d}.xlsx; "
                 f"filename*=UTF-8''{quote(name)}"})


@app.get("/api/contracts/{cid}")
def get_contract(cid: int, user=Depends(current_user)):
    require_group(user)
    conn = get_conn()
    c = dict(_ct_load(conn, cid))
    txns = [dict(r) for r in conn.execute(
        "SELECT * FROM contract_txns WHERE contract_id=? ORDER BY id DESC", (cid,)).fetchall()]
    conn.close()
    for t in txns:
        try:
            t["invoices"] = json.loads(t["invoices"] or "[]")
        except ValueError:
            t["invoices"] = []
    return {"contract": c, "txns": txns}


@app.post("/api/contracts")
def create_contract(req: ContractReq, user=Depends(current_user)):
    require_group(user)
    data = req.dict()
    if not data.get("contract_key"):
        raise HTTPException(status_code=400, detail="「所属合同」为必填（如 24ZX002）")
    data["unwritten"] = round((data.get("paid_amount") or 0) - (data.get("written_off") or 0), 2)
    conn = get_conn()
    cols = ",".join(CT_FIELDS)
    ph = ",".join("?" * (len(CT_FIELDS) + 1))
    cur = conn.execute(f"INSERT INTO contracts ({cols},updated_at) VALUES ({ph})",
                       [data.get(f) for f in CT_FIELDS] + [now_str()])
    cid = cur.lastrowid
    log_op(conn, user, "contract", "create", "合同", cid, data["contract_key"],
           description="新增合同", new=data)
    conn.commit(); conn.close()
    return {"id": cid, "ok": True}


@app.put("/api/contracts/{cid}")
def update_contract(cid: int, req: ContractReq, user=Depends(current_user)):
    require_group(user)
    conn = get_conn()
    row = _ct_load(conn, cid)
    data = req.dict()
    data["unwritten"] = round((data.get("paid_amount") or 0) - (data.get("written_off") or 0), 2)
    old = {f: row[f] for f in CT_FIELDS}
    sets = ",".join(f"{f}=?" for f in CT_FIELDS) + ",updated_at=?"
    conn.execute(f"UPDATE contracts SET {sets} WHERE id=?",
                 [data.get(f) for f in CT_FIELDS] + [now_str(), cid])
    changed = {f: {"old": old[f], "new": data.get(f)} for f in CT_FIELDS if old[f] != data.get(f)}
    log_op(conn, user, "contract", "update", "合同", cid, data.get("contract_key") or "",
           description="编辑合同", old=old, new={"changed": changed})
    conn.commit(); conn.close()
    return {"ok": True}


@app.delete("/api/contracts/{cid}")
def delete_contract(cid: int, user=Depends(current_user)):
    require_group(user)
    conn = get_conn()
    row = _ct_load(conn, cid)
    conn.execute("DELETE FROM contract_txns WHERE contract_id=?", (cid,))
    conn.execute("DELETE FROM contracts WHERE id=?", (cid,))
    log_op(conn, user, "contract", "delete", "合同", cid, row["contract_key"] or "",
           description="删除合同（含其下报销登记记录）", old={f: row[f] for f in CT_FIELDS})
    conn.commit(); conn.close()
    return {"ok": True}


@app.post("/api/contracts/{cid}/txns")
def create_contract_txn(cid: int, req: ContractTxnReq, user=Depends(current_user)):
    require_group(user)
    ttype = ct_norm_type(req.txn_type)
    if ttype not in CT_EFFECT:
        raise HTTPException(status_code=400, detail="类型应为 核销/支付/预付")
    if not req.period_text:
        raise HTTPException(status_code=400, detail="请填写费用期间（如 2026年5月-2026年8月）")
    invoices = [round(float(x), 2) for x in (req.invoices or []) if x not in (None, "")]
    amount = req.amount if req.amount else (round(sum(invoices), 2) if invoices else None)
    if not amount:
        raise HTTPException(status_code=400, detail="请填写本次金额或至少一张发票金额")
    conn = get_conn()
    c = _ct_load(conn, cid)
    tid = _ct_register_txn(conn, user, c, ttype, req.period_text, amount,
                           invoices=invoices, bill_amount=req.bill_amount,
                           invoice_no=req.invoice_no, note=req.note,
                           apply_now=req.apply_now)
    conn.commit()
    txn = dict(conn.execute("SELECT * FROM contract_txns WHERE id=?", (tid,)).fetchone())
    conn.close()
    txn["invoices"] = invoices
    return {"ok": True, "txn": txn}


@app.post("/api/contracts/txns/{tid}/toggle-apply")
def toggle_txn_apply(tid: int, user=Depends(current_user)):
    """入账 / 冲销：把批次金额计入或退出合同累计数。"""
    require_group(user)
    conn = get_conn()
    t = conn.execute("SELECT * FROM contract_txns WHERE id=?", (tid,)).fetchone()
    if not t:
        conn.close(); raise HTTPException(status_code=404, detail="记录不存在")
    c = _ct_load(conn, t["contract_id"])
    sign = -1 if t["applied"] else +1
    _ct_apply(conn, c, t, sign)
    conn.execute("UPDATE contract_txns SET applied=? WHERE id=?",
                 (0 if t["applied"] else 1, tid))
    log_op(conn, user, "contract", "txn", "付款登记", tid,
           f'{c["contract_key"]} {t["txn_type"]} {t["period_text"] or ""}',
           description=("冲销出累计数" if t["applied"] else "入账计入累计数")
                       + f'：{_ct_fmt_amt(t["amount"] or 0)}元')
    conn.commit(); conn.close()
    return {"ok": True, "applied": 0 if t["applied"] else 1}


@app.delete("/api/contracts/txns/{tid}")
def delete_contract_txn(tid: int, user=Depends(current_user)):
    require_group(user)
    conn = get_conn()
    t = conn.execute("SELECT * FROM contract_txns WHERE id=?", (tid,)).fetchone()
    if not t:
        conn.close(); raise HTTPException(status_code=404, detail="记录不存在")
    c = _ct_load(conn, t["contract_id"])
    if t["applied"]:
        _ct_apply(conn, c, t, -1)
    conn.execute("DELETE FROM contract_txns WHERE id=?", (tid,))
    log_op(conn, user, "contract", "delete", "付款登记", tid,
           f'{c["contract_key"]} {t["txn_type"]} {t["period_text"] or ""}',
           description=f'删除登记记录 {_ct_fmt_amt(t["amount"] or 0)}元'
                       f'{"（已同步冲销累计数）" if t["applied"] else ""}',
           old=dict(t))
    conn.commit(); conn.close()
    return {"ok": True}


@app.post("/api/contracts/import")
async def import_contracts(user=Depends(current_user), file: UploadFile = File(...),
                           dry_run: int = 1):
    """上传《合同明细》页所在的 xlsx：dry_run=1 预览，0 正式导入（按所属合同+合同编号 upsert）。"""
    require_group(user)
    content = await file.read()
    try:
        parsed = contract_import.parse(content)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not parsed["contracts"]:
        raise HTTPException(status_code=400, detail="未解析到任何合同行")
    preview = [{"contract_key": c["contract_key"], "operator": c["operator"],
                "project_name": c["project_name"], "amount": c["amount"],
                "txn": (f'{c["txn"]["txn_type"]} {c["txn"]["period_text"] or ""} '
                        f'{_ct_fmt_amt(c["txn"]["amount"])}元') if c["txn"] else None}
               for c in parsed["contracts"]]
    if dry_run:
        return {"dry_run": True, "count": len(preview), "skipped": parsed["skipped"],
                "items": preview}
    conn = get_conn()
    ins, upd, txns = contract_import.import_into(conn, parsed, now_str())
    log_op(conn, user, "contract", "import", "合同台账", None, file.filename,
           description=f"导入合同明细：新增 {ins}、更新 {upd}、批次 {txns}")
    conn.commit(); conn.close()
    return {"dry_run": False, "inserted": ins, "updated": upd, "txns": txns}


@app.post("/api/contracts/import-payment-doc")
async def import_payment_doc(user=Depends(current_user), file: UploadFile = File(...),
                             dry_run: int = 1, contract_id: Optional[int] = None,
                             apply_now: int = 1):
    """上传报账材料中的《付款说明》docx：识别 项目编号/付款类型/费用期间/金额。
    dry_run=1 返回识别结果、候选合同与生成文本预览；0 登记为付款批次
    （apply_now=1 同步计入合同累计数，即更新合同进度）。重复导入同一期间会覆盖。"""
    require_group(user)
    content = await file.read()
    try:
        parsed = payment_doc_import.parse(content)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    conn = get_conn()
    cands = []
    if parsed["project_no"]:
        cands = conn.execute("SELECT * FROM contracts WHERE project_no=? ORDER BY id",
                             (parsed["project_no"],)).fetchall()
    if not cands and parsed["project_name"]:
        cands = conn.execute("SELECT * FROM contracts WHERE project_name LIKE ? ORDER BY id",
                             (f"%{parsed['project_name']}%",)).fetchall()
    # 同一项目编号可能对应多个合同（如 24ZX004 移动/联通），按正文出现的运营商/项目名称优先
    text = parsed["raw_text"] or ""
    cands = sorted(cands, key=lambda c: -(
        (2 if c["operator"] and c["operator"] in text else 0)
        + (1 if c["project_name"] and c["project_name"] in text else 0)))
    chosen = None
    if contract_id:
        chosen = next((c for c in cands if c["id"] == contract_id), None) \
            or conn.execute("SELECT * FROM contracts WHERE id=?", (contract_id,)).fetchone()
    elif cands:
        chosen = cands[0]

    warnings = []
    if not parsed["project_no"]:
        warnings.append("未识别到项目编号")
    if not parsed["txn_type"]:
        warnings.append("未识别到付款类型（报销/预付/支付）")
    if not parsed["period_text"]:
        warnings.append("未识别到费用期间")
    if not parsed["amount"]:
        warnings.append("未识别到付款金额")
    if not chosen:
        warnings.append("台账中没有匹配的合同，请先建立/导入合同")
    elif parsed["contract_total"] and chosen["amount"] \
            and abs(parsed["contract_total"] - chosen["amount"]) > 0.01:
        warnings.append(f'文档中的合同总价 {_ct_fmt_amt(parsed["contract_total"])} 元'
                        f'与台账合同金额 {_ct_fmt_amt(chosen["amount"])} 元不一致，请核对')
    if chosen and parsed["txn_type"] and parsed["period_text"]:
        dups = conn.execute(
            """SELECT source, COUNT(*) n FROM contract_txns
               WHERE contract_id=? AND txn_type=? AND COALESCE(period_text,'')=?
               GROUP BY source""",
            (chosen["id"], parsed["txn_type"], parsed["period_text"])).fetchall()
        if any(r["source"] == "docx" for r in dups):
            warnings.append("该期间批次此前已通过付款说明导入过，确认后将覆盖旧批次（不会重复累计）")
        if any(r["source"] != "docx" for r in dups):
            warnings.append("该合同下已有同类型同期间的登记批次（手动或表格导入），请注意避免重复入账")

    if dry_run:
        preview = None
        if chosen and parsed["txn_type"] and parsed["period_text"] and parsed["amount"]:
            texts = _ct_gen_texts(chosen, parsed["txn_type"], parsed["period_text"],
                                  parsed["amount"], 0)
            base = (chosen["written_off"] if CT_EFFECT[parsed["txn_type"]][1]
                    else chosen["paid_amount"]) or 0
            preview = {**texts, "cum_progress":
                       ((base + parsed["amount"]) / chosen["amount"]) if chosen["amount"] else None}
        conn.close()
        parsed.pop("raw_text", None)
        return {"dry_run": True, "parsed": parsed, "warnings": warnings,
                "chosen_id": chosen["id"] if chosen else None,
                "candidates": [{k: c[k] for k in
                                ("id", "contract_key", "operator", "project_name", "amount",
                                 "paid_amount", "written_off", "unwritten")} for c in cands],
                "texts": preview}

    missing = [w for w in warnings if w.startswith("未识别") or "没有匹配" in w]
    if missing:
        conn.close()
        raise HTTPException(status_code=400, detail="；".join(missing))
    tid = _ct_register_txn(conn, user, chosen, parsed["txn_type"], parsed["period_text"],
                           parsed["amount"], note=f"识别自付款说明《{file.filename}》",
                           apply_now=bool(apply_now), source="docx", dedupe=True)
    conn.commit()
    txn = dict(conn.execute("SELECT * FROM contract_txns WHERE id=?", (tid,)).fetchone())
    contract = dict(conn.execute("SELECT * FROM contracts WHERE id=?",
                                 (chosen["id"],)).fetchone())
    conn.close()
    txn["invoices"] = []
    return {"dry_run": False, "ok": True, "txn": txn, "contract": contract,
            "warnings": warnings}


# ================================================================ 续建项目预算台账

def _asset_fees(conn):
    """按 合同 汇总月费用 O：{contract_key: {类别: 费用, "_total": 合计}}。"""
    out = {}
    for r in conn.execute(
            """SELECT contract_key, category, SUM(line_fee) f
               FROM assets GROUP BY contract_key, category"""):
        d = out.setdefault(r["contract_key"], {"_total": 0.0})
        d[r["category"]] = round(r["f"] or 0, 2)
        d["_total"] = round(d["_total"] + (r["f"] or 0), 2)
    return out


def _compute_overview(conn):
    """实时计算续建项目总览（项目级 + 下属合同行级）。纯读，无缓存。"""
    from collections import OrderedDict
    fees = _asset_fees(conn)
    projs = {p["project_no"]: dict(p)
             for p in conn.execute("SELECT * FROM projects").fetchall()}
    groups = OrderedDict()
    for c in conn.execute(
            "SELECT * FROM contracts ORDER BY project_no, contract_key, id").fetchall():
        groups.setdefault(c["project_no"], []).append(c)
    result = []
    for pno, cs in groups.items():
        lines = []
        for c in cs:
            fee = fees.get(c["contract_key"], {})
            m = project_calc.line_metrics(c, fee.get("_total", 0))
            # 合同截止早于预付账期（剩余付款月份为负）= 已到期/历史合同行，
            # 不计入续建项目汇总，仅标记展示
            expired = m["G"] is not None and m["G"] < 0
            lines.append({
                "contract_id": c["id"], "contract_key": c["contract_key"],
                "operator": c["operator"], "end_period": c["end_period"],
                "prepay_period": c["prepay_period"],
                "reimburse_period": c["reimburse_period"],
                "unwritten": c["unwritten"], "payment_adjust": c["payment_adjust"] or 0,
                "expired": expired,
                "categories": {k: v for k, v in fee.items() if k != "_total"}, **m})
        p = projs.get(pno, {})
        active = [l for l in lines if not l["expired"]]
        pm = project_calc.project_metrics(
            active, p.get("annual_budget"), p.get("year_paid") or 0)
        result.append({
            "project_no": pno,
            "project_name": p.get("project_name") or (cs[0]["project_name"] if cs else None),
            "annual_budget": p.get("annual_budget"),
            "year_paid": p.get("year_paid") or 0, "remark": p.get("remark"),
            **pm, "contracts": lines})
    return result


@app.get("/api/projects/overview")
def projects_overview(user=Depends(current_user)):
    require_group(user)
    conn = get_conn()
    data = _compute_overview(conn)
    conn.close()
    return {"projects": data}


class ProjectReq(BaseModel):
    project_name: Optional[str] = None
    annual_budget: Optional[float] = None
    year_paid: Optional[float] = None
    remark: Optional[str] = None


@app.put("/api/projects/{project_no}")
def update_project(project_no: str, req: ProjectReq, user=Depends(current_user)):
    require_group(user)
    conn = get_conn()
    exists = conn.execute("SELECT 1 FROM projects WHERE project_no=?",
                          (project_no,)).fetchone()
    if exists:
        conn.execute(
            """UPDATE projects SET project_name=?, annual_budget=?, year_paid=?,
               remark=?, updated_at=? WHERE project_no=?""",
            (req.project_name, req.annual_budget, req.year_paid or 0, req.remark,
             now_str(), project_no))
    else:
        conn.execute(
            """INSERT INTO projects (project_no, project_name, annual_budget, year_paid,
               remark, updated_at) VALUES (?,?,?,?,?,?)""",
            (project_no, req.project_name, req.annual_budget, req.year_paid or 0,
             req.remark, now_str()))
    log_op(conn, user, "project", "update", "续建项目", project_no, project_no,
           description=f"年度预算={req.annual_budget}，年度已付款={req.year_paid}")
    conn.commit(); conn.close()
    return {"ok": True}


class AdjustReq(BaseModel):
    payment_adjust: Optional[float] = 0


@app.put("/api/contracts/{cid}/adjust")
def update_contract_adjust(cid: int, req: AdjustReq, user=Depends(current_user)):
    require_group(user)
    conn = get_conn()
    c = _ct_load(conn, cid)
    conn.execute("UPDATE contracts SET payment_adjust=?, updated_at=? WHERE id=?",
                 (req.payment_adjust or 0, now_str(), cid))
    log_op(conn, user, "contract", "update", "合同", cid, c["contract_key"],
           description=f"付款总额修正={req.payment_adjust}")
    conn.commit(); conn.close()
    return {"ok": True}


@app.post("/api/assets/import")
async def import_assets(user=Depends(current_user), file: UploadFile = File(...),
                        dry_run: int = 1):
    """上传含「资产统计」页的 xlsx：dry_run=1 预览按合同+类别的月费用，0 正式导入（整表替换）。"""
    require_group(user)
    content = await file.read()
    try:
        parsed = assets_import.parse(content)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if dry_run:
        from collections import defaultdict
        agg = defaultdict(float)
        for a in parsed["assets"]:
            agg[(a["contract_key"], a["category"])] += a["line_fee"]
        items = [{"contract_key": k[0], "category": k[1], "monthly_fee": round(v, 2)}
                 for k, v in sorted(agg.items())]
        return {"dry_run": True, "count": parsed["count"], "lines": items}
    conn = get_conn()
    n, keys, newp = assets_import.import_into(conn, parsed, now_str())
    log_op(conn, user, "asset", "import", "资产统计", None, file.filename,
           description=f"导入资产 {n} 行，覆盖合同 {keys} 个，新建项目 {newp} 个")
    conn.commit(); conn.close()
    return {"dry_run": False, "inserted": n, "contracts": keys, "new_projects": newp}


@app.get("/api/apply/{report_period}")
def get_apply(report_period: str, user=Depends(current_user)):
    """月度申报：给定申报期，列出各项目默认申请值（预计剩余付款总额 Z）与已存覆盖值。"""
    require_group(user)
    conn = get_conn()
    ov = _compute_overview(conn)
    saved = {r["project_no"]: dict(r) for r in conn.execute(
        "SELECT * FROM apply_records WHERE report_period=?", (report_period,))}
    items = []
    for p in ov:
        s = saved.get(p["project_no"])
        items.append({
            "project_no": p["project_no"], "project_name": p["project_name"],
            "default_amount": p["payable"],          # 剩余应付款 = Σ max(0, G×O+P)
            "amount": s["amount"] if s else p["payable"],
            "apply_month": (s["apply_month"] if s else report_period),
            "note": s["note"] if s else None, "saved": bool(s),
            "fully_paid": p["fully_paid"], "missing_period": p["missing_period"],
            "contracts": [{"contract_id": c["contract_id"], "contract_key": c["contract_key"],
                           "operator": c["operator"], "end_period": c["end_period"],
                           "prepay_period": c["prepay_period"],
                           "reimburse_period": c["reimburse_period"], "O": c["O"],
                           "payable": c["payable"], "expired": c["expired"]}
                          for c in p["contracts"] if not c["expired"]]})
    conn.close()
    return {"report_period": report_period, "items": items}


class ApplyReq(BaseModel):
    items: Optional[list] = None     # [{project_no, amount(元或null删除), apply_month, note}]


@app.put("/api/apply/{report_period}")
def save_apply(report_period: str, req: ApplyReq, user=Depends(current_user)):
    require_group(user)
    conn = get_conn()
    for it in (req.items or []):
        pno = it.get("project_no")
        if not pno:
            continue
        if it.get("amount") in (None, ""):
            conn.execute("DELETE FROM apply_records WHERE report_period=? AND project_no=?",
                         (report_period, pno))
            continue
        conn.execute(
            """INSERT INTO apply_records
               (report_period, project_no, apply_month, amount, note, created_by, created_at)
               VALUES (?,?,?,?,?,?,?)
               ON CONFLICT(report_period, project_no) DO UPDATE SET
               amount=excluded.amount, apply_month=excluded.apply_month,
               note=excluded.note""",
            (report_period, pno, it.get("apply_month") or report_period,
             round(float(it["amount"]), 2), it.get("note"), user["username"], now_str()))
    log_op(conn, user, "apply", "save", "月度申报", report_period, report_period,
           description=f"保存 {len(req.items or [])} 项")
    conn.commit(); conn.close()
    return {"ok": True}


@app.get("/api/apply/{report_period}/export")
def export_apply(report_period: str, user=Depends(current_user)):
    """导出月度申报 Excel，沿用 7月/8月 sheet 版式（万元、灰底宋体表头）。"""
    require_group(user)
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM apply_records WHERE report_period=? ORDER BY project_no",
        (report_period,)).fetchall()
    names = {p["project_no"]: (p["project_name"] or "")
             for p in conn.execute("SELECT project_no, project_name FROM projects")}
    ovn = {p["project_no"]: p["project_name"] for p in _compute_overview(conn)}
    conn.close()
    items = [{"project_no": r["project_no"],
              "project_name": names.get(r["project_no"]) or ovn.get(r["project_no"]) or "",
              "amount": r["amount"] or 0,
              "apply_month": r["apply_month"] or report_period} for r in rows]
    buf = apply_export.build_workbook(report_period, items)
    from urllib.parse import quote
    name = f"信息化专线项目申报_{report_period}.xlsx"
    return StreamingResponse(
        buf, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition":
                 f"attachment; filename=apply_{report_period}.xlsx; "
                 f"filename*=UTF-8''{quote(name)}"})


# ================================================================ 实名卡开卡补号导入

def _norm_key(s):
    return re.sub(r"\s", "", str(s or "")).upper()


def _match_phone_rows(conn, rows):
    """把手机号明细行匹配到"待开卡"的实名卡。
    键优先级：设备编号 > 身份证(+业务场景/设备型号) > 姓名+单位。分不清 → ambiguous 交人工。"""
    from collections import Counter
    pool = [dict(r) for r in conn.execute(
        "SELECT * FROM realname_cards WHERE status='待开卡'").fetchall()]
    used = {}
    for r in conn.execute("""SELECT phone, user_name, user_unit FROM realname_cards
                             WHERE phone IS NOT NULL AND phone!='' AND status!='已注销'"""):
        used.setdefault(_norm_key(r["phone"]), (r["user_name"], r["user_unit"]))

    items = []
    for i, row in enumerate(rows):
        card, method, cands = None, None, []
        dno, idc = _norm_key(row.get("device_no")), _norm_key(row.get("id_card"))
        if dno:
            m = [c for c in pool if _norm_key(c.get("device_no")) == dno]
            if len(m) == 1:
                card, method = m[0], "设备编号"
            elif len(m) > 1:
                cands = m
        if not card and not cands and idc:
            m = [c for c in pool if _norm_key(c.get("id_card")) == idc]
            if len(m) == 1:
                card, method = m[0], "身份证"
            elif len(m) > 1:
                bs = _norm_key(row.get("business_scene"))
                m2 = [c for c in m if bs and _norm_key(c.get("business_scene")) == bs]
                dm = _norm_key(row.get("device_model"))
                m3 = [c for c in m if dm and _norm_key(c.get("device_model")) == dm]
                if len(m2) == 1:
                    card, method = m2[0], "身份证+业务场景"
                elif len(m3) == 1:
                    card, method = m3[0], "身份证+设备型号"
                else:
                    cands = m
        if not card and not cands and row.get("name"):
            nm = [c for c in pool if c.get("user_name") == row["name"]
                  and (not row.get("unit") or c.get("user_unit") == row["unit"])]
            if len(nm) == 1:
                card, method = nm[0], "姓名+单位"
            elif len(nm) > 1:
                cands = nm

        conflict = used.get(_norm_key(row.get("phone"))) if row.get("phone") else None
        if not row.get("phone"):
            status = "no_phone"
        elif conflict:
            status = "conflict"
        elif card:
            status = "auto"
        elif cands:
            status = "ambiguous"
        else:
            status = "unmatched"
        cand_cards = cands or ([card] if card else [])
        items.append({
            "idx": i, "name": row.get("name"), "phone": row.get("phone"),
            "id_card": row.get("id_card"), "unit": row.get("unit"),
            "business_scene": row.get("business_scene"), "device_no": row.get("device_no"),
            "device_model": row.get("device_model"), "activated": row.get("activated"),
            "status": status, "method": method, "card_id": card["id"] if card else None,
            "candidates": [{"card_id": c["id"], "user_name": c["user_name"],
                            "user_unit": c["user_unit"], "business_scene": c["business_scene"],
                            "device_no": c["device_no"], "operator": c["operator"]}
                           for c in cand_cards],
            "conflict_holder": (f'{conflict[0] or ""}（{conflict[1] or ""}）' if conflict else None)})

    # 同一张待开卡被多行自动占用 → 一律降级人工，避免串号
    dup = {k for k, v in Counter(it["card_id"] for it in items
                                 if it["status"] == "auto" and it["card_id"]).items() if v > 1}
    for it in items:
        if it["status"] == "auto" and it["card_id"] in dup:
            it["status"] = "ambiguous"
    return items, dict(Counter(it["status"] for it in items))


@app.post("/api/realname/import-phones")
async def import_phones(user=Depends(current_user), file: UploadFile = File(...),
                        phone_col: int = -1):
    """上传开卡后手机号明细表 → 匹配"待开卡"的卡（预览，不落库）。phone_col 可指定号码列。"""
    require_group(user)
    content = await file.read()
    try:
        parsed = phone_import.parse(content, phone_col if phone_col >= 0 else None)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    conn = get_conn()
    items, summary = _match_phone_rows(conn, parsed["rows"])
    pending = conn.execute("SELECT COUNT(*) c FROM realname_cards WHERE status='待开卡'").fetchone()["c"]
    conn.close()
    return {"sheet": parsed["sheet"], "columns": parsed["columns"],
            "phone_col": parsed["phone_col"], "phone_candidates": parsed["phone_candidates"],
            "pending_cards": pending, "count": len(items), "summary": summary, "items": items}


class CommitPhonesReq(BaseModel):
    assignments: Optional[list] = None     # [{card_id, phone, activated}]


@app.post("/api/realname/commit-phones")
def commit_phones(req: CommitPhonesReq, user=Depends(current_user)):
    """把确认后的 号码→待开卡 写入：只动待开卡且号码为空、且号码不与在用卡重复的。"""
    require_group(user)
    conn = get_conn()
    written, skipped = 0, []
    for a in (req.assignments or []):
        cid = a.get("card_id")
        phone = phone_import.clean_phone(a.get("phone"))
        tag = {"card_id": cid, "phone": a.get("phone"), "name": a.get("name")}
        if not cid or not phone:
            skipped.append({**tag, "reason": "缺少卡或号码无效"}); continue
        card = conn.execute("SELECT * FROM realname_cards WHERE id=?", (cid,)).fetchone()
        if not card:
            skipped.append({**tag, "reason": "卡不存在"}); continue
        if card["status"] != "待开卡":
            skipped.append({**tag, "reason": f"卡状态为「{card['status']}」，非待开卡"}); continue
        if card["phone"]:
            skipped.append({**tag, "reason": "该卡已有号码"}); continue
        dup = conn.execute("""SELECT user_name, user_unit FROM realname_cards
                              WHERE phone=? AND status!='已注销' AND id!=?""",
                           (phone, cid)).fetchone()
        if dup:
            skipped.append({**tag, "reason": f"号码已被 {dup['user_name']}（{dup['user_unit'] or ''}）占用"})
            continue
        conn.execute("UPDATE realname_cards SET phone=?, status='正常', updated_at=? WHERE id=?",
                     (phone, now_str(), cid))
        log_op(conn, user, "realname", "update", "实名卡", cid,
               f'{card["user_name"] or ""} {phone}',
               description=f"开卡补号：{phone}，状态 待开卡→正常",
               old={"phone": card["phone"], "status": card["status"]},
               new={"phone": phone, "status": "正常"})
        written += 1
    conn.commit(); conn.close()
    return {"ok": True, "written": written, "skipped": skipped}


class FillPhoneReq(BaseModel):
    phone: str


@app.post("/api/realname/{card_id}/fill-phone")
def fill_phone(card_id: int, req: FillPhoneReq, user=Depends(current_user)):
    """运营商发号后补填号码：待开卡→正常。集团可补任意卡，分公司仅限本单位。"""
    phone = phone_import.clean_phone(req.phone)
    if not phone:
        raise HTTPException(status_code=400, detail="号码无效")
    conn = get_conn()
    card = conn.execute("SELECT * FROM realname_cards WHERE id=?", (card_id,)).fetchone()
    if not card:
        conn.close(); raise HTTPException(status_code=404, detail="卡不存在")
    if user["role"] == "branch" and card["manage_unit"] != user["unit"]:
        conn.close(); raise HTTPException(status_code=403, detail="只能补填本单位的卡")
    if card["status"] != "待开卡":
        conn.close(); raise HTTPException(status_code=400, detail=f'该卡状态为「{card["status"]}」，非待开卡')
    if card["phone"]:
        conn.close(); raise HTTPException(status_code=400, detail="该卡已有号码")
    dup = conn.execute("""SELECT user_name, user_unit FROM realname_cards
                          WHERE phone=? AND status!='已注销' AND id!=?""",
                       (phone, card_id)).fetchone()
    if dup:
        conn.close()
        raise HTTPException(status_code=409,
                            detail=f'号码已被 {dup["user_name"]}（{dup["user_unit"] or ""}）占用')
    conn.execute("UPDATE realname_cards SET phone=?, status='正常', updated_at=? WHERE id=?",
                 (phone, now_str(), card_id))
    _write_change_record(conn, phone, "待开卡", "正常", "新增",
                         {"apply_unit": card["manage_unit"],
                          "applicant_display": user["display"]})
    log_op(conn, user, "realname", "update", "实名卡", card_id,
           f'{card["user_name"] or ""} {phone}',
           description=f"开卡补号：{phone}，状态 待开卡→正常",
           old={"phone": card["phone"], "status": card["status"]},
           new={"phone": phone, "status": "正常"})
    conn.commit(); conn.close()
    return {"ok": True, "phone": phone}


# ---------------------------------------------------------------- 前端静态资源

@app.get("/apply")
def apply_page():
    """公开开卡申请页（免登录）。"""
    return FileResponse(os.path.join(FRONTEND_DIR, "apply.html"),
                        headers={"Cache-Control": "no-cache, no-store, must-revalidate"})


@app.get("/")
def index():
    return FileResponse(os.path.join(FRONTEND_DIR, "index.html"),
                        headers={"Cache-Control": "no-cache, no-store, must-revalidate"})


class NoCacheStatic(StaticFiles):
    """前端资源禁用缓存，避免改动后浏览器读旧文件（局域网内网场景更省心）。"""
    def is_not_modified(self, response_headers, request_headers) -> bool:
        return False

    async def get_response(self, path, scope):
        resp = await super().get_response(path, scope)
        resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        return resp


@app.on_event("startup")
def on_startup():
    if not os.path.exists(DB_PATH):
        raise RuntimeError("未找到数据库，请先运行 import_data.py 导入数据")
    ensure_users()
    ensure_workflow_tables()
    ensure_contract_tables()


# 静态资源挂载在最后，避免遮蔽上面的 /api 路由
app.mount("/", NoCacheStatic(directory=FRONTEND_DIR, html=True), name="static")
