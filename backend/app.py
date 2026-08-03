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
from datetime import date, datetime
from typing import Optional

from fastapi import FastAPI, HTTPException, Depends, Header, Query, UploadFile, File
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import oa_adapter
import bill_import
import pdf_import
import phone_import

HERE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("LEDGER_DB") or os.path.join(HERE, "..", "data", "ledger.db")
FRONTEND_DIR = os.path.join(HERE, "..", "frontend")

app = FastAPI(title="集团通讯卡台账管理系统", version="0.2")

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


PERMISSION_DEFS = [
    {"key": "dashboard.view", "label": "查看查询看板", "group": "基础"},
    {"key": "realname.view", "label": "查看实名卡", "group": "实名卡"},
    {"key": "realname.apply", "label": "发起实名卡申请", "group": "实名卡"},
    {"key": "iot.view", "label": "查看物联网卡", "group": "物联网卡"},
    {"key": "iot.manage", "label": "维护物联网卡", "group": "物联网卡"},
    {"key": "applications.view", "label": "查看申请审批", "group": "申请审批"},
    {"key": "applications.manage", "label": "编辑及提交申请", "group": "申请审批"},
    {"key": "bills.view", "label": "查看账单分析", "group": "账单"},
    {"key": "bills.manage", "label": "导入账单", "group": "账单"},
    {"key": "logs.view", "label": "查看操作日志", "group": "系统管理"},
    {"key": "permissions.manage", "label": "管理用户权限", "group": "系统管理"},
]
PERMISSION_KEYS = {item["key"] for item in PERMISSION_DEFS}
MANAGE_IMPLIES_VIEW = {
    "iot.manage": "iot.view",
    "applications.manage": "applications.view",
    "bills.manage": "bills.view",
}
GROUP_DEFAULT_PERMISSIONS = sorted(PERMISSION_KEYS)
BRANCH_DEFAULT_PERMISSIONS = [
    "dashboard.view", "realname.view", "realname.apply", "iot.view",
    "applications.view", "applications.manage", "bills.view",
]


def _normalize_permissions(permissions):
    result = {str(key) for key in (permissions or []) if str(key) in PERMISSION_KEYS}
    for manage, view in MANAGE_IMPLIES_VIEW.items():
        if manage in result:
            result.add(view)
    if "realname.apply" in result:
        result.add("realname.view")
    return sorted(result)


def ensure_permission_profiles():
    """为每个用户保存独立权限组合；空数组也会保留，不会在重启后被重新授权。"""
    conn = get_conn()
    conn.execute(
        """CREATE TABLE IF NOT EXISTS user_permission_profiles (
            username TEXT PRIMARY KEY,
            permissions TEXT NOT NULL,
            updated_at TEXT
        )"""
    )
    rows = conn.execute("SELECT username,role FROM users").fetchall()
    for row in rows:
        exists = conn.execute(
            "SELECT 1 FROM user_permission_profiles WHERE username=?",
            (row["username"],)).fetchone()
        if not exists:
            defaults = GROUP_DEFAULT_PERMISSIONS if row["role"] == "group" else BRANCH_DEFAULT_PERMISSIONS
            conn.execute(
                """INSERT INTO user_permission_profiles(username,permissions,updated_at)
                   VALUES (?,?,?)""",
                (row["username"], json.dumps(defaults, ensure_ascii=False), now_str()))
    conn.commit()
    conn.close()


def _user_permissions(conn, username, role=None):
    row = conn.execute(
        "SELECT permissions FROM user_permission_profiles WHERE username=?",
        (username,)).fetchone()
    if row:
        try:
            return _normalize_permissions(json.loads(row["permissions"] or "[]"))
        except Exception:
            return []
    defaults = GROUP_DEFAULT_PERMISSIONS if role == "group" else BRANCH_DEFAULT_PERMISSIONS
    return list(defaults)


def has_permission(user, permission):
    return permission in set(user.get("permissions") or [])


def require_permission(user, permission):
    if not has_permission(user, permission):
        label = next((item["label"] for item in PERMISSION_DEFS
                      if item["key"] == permission), permission)
        raise HTTPException(status_code=403, detail=f"当前账号没有“{label}”权限")


def require_any_permission(user, *permissions):
    if not any(has_permission(user, permission) for permission in permissions):
        labels = [next((item["label"] for item in PERMISSION_DEFS
                        if item["key"] == permission), permission)
                  for permission in permissions]
        raise HTTPException(status_code=403, detail="当前账号至少需要以下一项权限：" +
                            "、".join(labels))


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
    if not row or row["pw_hash"] != hash_pw(req.password):
        conn.close()
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    permissions = _user_permissions(conn, row["username"], row["role"])
    conn.close()
    token = secrets.token_hex(16)
    user = {"username": row["username"], "role": row["role"],
            "unit": row["unit"], "display": row["display"],
            "permissions": permissions}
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


def _permission_units(conn):
    """权限管理可选单位：已有分公司账号及实名卡主管单位的并集。"""
    account_units = [r[0] for r in conn.execute(
        "SELECT DISTINCT unit FROM users WHERE unit IS NOT NULL AND unit<>''").fetchall()]
    ledger_units = [r[0] for r in conn.execute(
        "SELECT DISTINCT manage_unit FROM realname_cards "
        "WHERE manage_unit IS NOT NULL AND manage_unit<>''").fetchall()]
    return sorted(set(account_units) | set(ledger_units))


@app.get("/api/users")
def list_users(user=Depends(current_user)):
    require_permission(user, "permissions.manage")
    conn = get_conn()
    rows = conn.execute(
        """SELECT username,display,role,unit FROM users
           ORDER BY CASE role WHEN 'group' THEN 0 ELSE 1 END,
                    COALESCE(unit,''),username"""
    ).fetchall()
    items = []
    for row in rows:
        item = dict(row)
        item["permissions"] = _user_permissions(conn, row["username"], row["role"])
        item["permission_labels"] = [
            definition["label"] for definition in PERMISSION_DEFS
            if definition["key"] in item["permissions"]
        ]
        item["is_current"] = row["username"] == user["username"]
        items.append(item)
    units = _permission_units(conn)
    conn.close()
    return {"items": items, "units": units, "permission_defs": PERMISSION_DEFS,
            "summary": {
                "total": len(items),
                "groups": sum(1 for item in items if item["role"] == "group"),
                "branches": sum(1 for item in items if item["role"] == "branch"),
                "permission_admins": sum(
                    1 for item in items if "permissions.manage" in item["permissions"]),
            }}


class BatchPermissionReq(BaseModel):
    usernames: list
    permissions: list
    role: Optional[str] = None
    unit: Optional[str] = None


@app.post("/api/users/batch-permissions")
def batch_update_permissions(req: BatchPermissionReq, user=Depends(current_user)):
    require_permission(user, "permissions.manage")
    usernames = list(dict.fromkeys(str(name).strip() for name in (req.usernames or [])
                                   if str(name).strip()))
    if not usernames:
        raise HTTPException(status_code=400, detail="请至少选择一个用户")
    if req.role not in (None, "", "group", "branch"):
        raise HTTPException(status_code=400, detail="目标权限不正确")
    target_permissions = _normalize_permissions(req.permissions)
    unknown = sorted(set(str(key) for key in (req.permissions or [])) - PERMISSION_KEYS)
    if unknown:
        raise HTTPException(status_code=400, detail="包含未知权限：" + "、".join(unknown))
    conn = get_conn()
    placeholders = ",".join("?" * len(usernames))
    rows = conn.execute(
        f"SELECT username,display,role,unit FROM users WHERE username IN ({placeholders})",
        usernames).fetchall()
    if len(rows) != len(usernames):
        found = {row["username"] for row in rows}
        conn.close()
        raise HTTPException(status_code=404, detail="用户不存在：" +
                            "、".join(name for name in usernames if name not in found))

    target_role = req.role or None
    target_unit = None
    if target_role == "branch":
        target_unit = (req.unit or "").strip()
        if not target_unit:
            conn.close()
            raise HTTPException(status_code=400, detail="分公司负责人必须指定所属单位")
        if target_unit not in _permission_units(conn):
            conn.close()
            raise HTTPException(status_code=400, detail="所属单位不在系统名单内")

    if target_role == "branch":
        group_count = conn.execute(
            "SELECT COUNT(*) c FROM users WHERE role='group'").fetchone()["c"]
        demotions = sum(1 for row in rows if row["role"] == "group")
        if group_count - demotions < 1:
            conn.close()
            raise HTTPException(status_code=400, detail="系统必须保留至少一个集团管理员")

    all_users = conn.execute("SELECT username,role FROM users").fetchall()
    resulting_profiles = {
        row["username"]: set(_user_permissions(conn, row["username"], row["role"]))
        for row in all_users
    }
    for username in usernames:
        resulting_profiles[username] = set(target_permissions)
    if not any("permissions.manage" in permissions
               for permissions in resulting_profiles.values()):
        conn.close()
        raise HTTPException(status_code=400, detail="系统必须保留至少一个“管理用户权限”的账号")

    changed = []
    for row in rows:
        old_permissions = _user_permissions(conn, row["username"], row["role"])
        new_role = target_role or row["role"]
        new_unit = (target_unit if target_role == "branch"
                    else (None if target_role == "group" else row["unit"]))
        old = {"role": row["role"], "unit": row["unit"],
               "permissions": old_permissions}
        new = {"role": new_role, "unit": new_unit,
               "permissions": target_permissions}
        if old == new:
            continue
        conn.execute("UPDATE users SET role=?,unit=? WHERE username=?",
                     (new_role, new_unit, row["username"]))
        conn.execute(
            """INSERT INTO user_permission_profiles(username,permissions,updated_at)
               VALUES (?,?,?)
               ON CONFLICT(username) DO UPDATE SET
                 permissions=excluded.permissions,updated_at=excluded.updated_at""",
            (row["username"], json.dumps(target_permissions, ensure_ascii=False), now_str()))
        log_op(conn, user, "user_permission", "permission", "用户", None,
               row["username"], description="批量修改用户权限", old=old, new=new)
        changed.append(row["username"])
    conn.commit()
    conn.close()

    # 内存会话同步更新，使权限变更无需重新登录即可生效。
    for session_user in SESSIONS.values():
        if session_user["username"] in usernames:
            row = next(item for item in rows
                       if item["username"] == session_user["username"])
            session_user["role"] = target_role or row["role"]
            session_user["unit"] = (
                target_unit if target_role == "branch"
                else (None if target_role == "group" else row["unit"]))
            session_user["permissions"] = target_permissions
    return {"ok": True, "selected": len(usernames), "changed": len(changed),
            "usernames": changed, "me": user}


# ---------------------------------------------------------------- 看板

@app.get("/api/dashboard")
def dashboard(user=Depends(current_user)):
    require_permission(user, "dashboard.view")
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
    require_permission(user, "dashboard.view")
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

# 批量新增模板只包含申请人填写内容；管理员字段在申请审批页补齐。
NEW_APPLICANT_REQUIRED = [
    ("user_name", "使用人姓名"), ("id_card", "身份证号"),
    ("user_unit", "现单位/部门"), ("business_scene", "业务场景"),
    ("continuity", "通信连续性要求"), ("is_unit_device", "是否单位配发设备"),
]
NEW_ADMIN_REQUIRED = ADMIN_FIELDS
COMMON_ADMIN_REQUIRED = [
    ("app_category", "申请类别"), ("apply_dept", "申请部门"),
    ("submit_applicant", "申请人(经办)"),
]


def _clean_text(value):
    return value.strip() if isinstance(value, str) else value


_FULLWIDTH_DIGITS = str.maketrans("０１２３４５６７８９Ｘｘ", "0123456789XX")
_NAME_SEPARATORS = set(" ·•.'’-－")
_TEXT_LIMITS = {
    "user_unit": ("现单位/部门", 100),
    "position": ("职务", 50),
    "business_scene": ("业务场景", 500),
    "device_model": ("绑定设备型号", 100),
    "device_no": ("绑定设备编号", 100),
    "device_location": ("绑定设备地点", 200),
    "apply_dept": ("申请部门", 100),
    "submit_applicant": ("申请人(经办)", 50),
    "access_category": ("访问系统类别", 50),
    "access_system": ("访问系统", 200),
    "operator": ("运营商", 30),
    "package": ("资费套餐", 100),
}


def _normalize_id_card(value):
    return re.sub(r"\s+", "", str(value or "").translate(_FULLWIDTH_DIGITS)).upper()


def _validate_person_name(value, label="使用人姓名"):
    """姓名允许中文、各语种字母、空格和常见姓名连接符，不允许数字/其他符号。"""
    name = re.sub(r"\s+", " ", str(value or "").strip())
    if not name:
        return None
    if len(name) > 30:
        return f"{label}不能超过30个字符"
    if not any(ch.isalpha() for ch in name):
        return f"{label}必须包含文字，不能填写纯数字或符号"
    invalid = [ch for ch in name if not ch.isalpha() and ch not in _NAME_SEPARATORS]
    if invalid:
        return f"{label}只能包含中文、英文字母、空格或姓名连接符，不能包含数字及其他符号"
    return None


def _validate_id_card(value):
    """校验中国大陆18位身份证：格式、出生日期和校验码。"""
    identity = _normalize_id_card(value)
    if not identity:
        return None
    if not re.fullmatch(r"\d{17}[\dX]", identity):
        return "身份证号格式不正确（应为18位，末位可为X）"
    if identity[:6] == "000000":
        return "身份证号行政区划码无效"
    try:
        birthday = datetime.strptime(identity[6:14], "%Y%m%d").date()
    except ValueError:
        return "身份证号中的出生日期无效"
    today = date.today()
    if birthday > today:
        return "身份证号中的出生日期不能晚于今天"
    age = today.year - birthday.year - ((today.month, today.day) < (birthday.month, birthday.day))
    if age > 120:
        return "身份证号中的出生日期超出合理范围"
    weights = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
    checks = "10X98765432"
    expected = checks[sum(int(n) * w for n, w in zip(identity[:17], weights)) % 11]
    if identity[-1] != expected:
        return "身份证号校验码不正确"
    return None


def _normalize_mobile(value):
    return phone_import.clean_phone(value)


def _validate_mobile(value, label="联系电话", required=False):
    raw = str(value or "").strip()
    if not raw:
        return f"{label}不能为空" if required else None
    if not _normalize_mobile(raw):
        return f"{label}格式不正确（应为11位中国大陆手机号）"
    return None


def _normalize_application_payload(payload):
    cleaned = {}
    for key, value in (payload or {}).items():
        if isinstance(value, str):
            value = value.strip()
        cleaned[key] = value
    if cleaned.get("user_name"):
        cleaned["user_name"] = re.sub(r"\s+", " ", str(cleaned["user_name"]))
    if cleaned.get("id_card"):
        cleaned["id_card"] = _normalize_id_card(cleaned["id_card"])
    if cleaned.get("phone"):
        cleaned["phone"] = _normalize_mobile(cleaned["phone"]) or cleaned["phone"]
    return cleaned


def _active_new_application_by_identity(conn, apply_unit, identity, exclude_id=None):
    """查找同单位、同身份证的未办结新增申请，避免重复手填或重复导入。"""
    identity = _normalize_id_card(identity)
    if not identity:
        return None
    sql = """SELECT id,app_no,payload FROM applications
             WHERE app_type='new' AND apply_unit=?
               AND status IN ('draft','submitted','pending_oa')"""
    params = [apply_unit]
    if exclude_id:
        sql += " AND id<>?"
        params.append(exclude_id)
    for row in conn.execute(sql, params).fetchall():
        if _normalize_id_card(json.loads(row["payload"] or "{}").get("id_card")) == identity:
            return row
    return None


def _validate_application_payload(app_type, payload, contact_phone=None, reason=None,
                                  require_admin=False):
    """返回申请字段错误列表。提交 OA 前由后端统一把关，前端校验只作提示。"""
    payload = payload or {}
    errors = []
    required = list(NEW_APPLICANT_REQUIRED) if app_type == "new" else []
    if require_admin:
        required += NEW_ADMIN_REQUIRED if app_type == "new" else COMMON_ADMIN_REQUIRED
    for field, label in required:
        value = _clean_text(payload.get(field))
        if value in (None, ""):
            errors.append(f"{label}不能为空")

    if payload.get("user_name"):
        name_error = _validate_person_name(payload.get("user_name"))
        if name_error:
            errors.append(name_error)
    if payload.get("id_card"):
        id_error = _validate_id_card(payload.get("id_card"))
        if id_error:
            errors.append(id_error)
    mobile_error = _validate_mobile(contact_phone)
    if mobile_error:
        errors.append(mobile_error)
    if payload.get("phone"):
        phone_error = _validate_mobile(payload.get("phone"), "电话号")
        if phone_error:
            errors.append(phone_error)
    for field, (label, limit) in _TEXT_LIMITS.items():
        value = str(payload.get(field) or "")
        if len(value) > limit:
            errors.append(f"{label}不能超过{limit}个字符")
        if "\x00" in value:
            errors.append(f"{label}不能包含空字符")
    reason_text = str(reason or "")
    if len(reason_text) > 500:
        errors.append("申请事由不能超过500个字符")
    if "\x00" in reason_text:
        errors.append("申请事由不能包含空字符")
    continuity = str(payload.get("continuity") or "").strip()
    if continuity and continuity not in ("高", "中", "低"):
        errors.append("通信连续性要求只能填写高、中或低")
    is_unit_device = str(payload.get("is_unit_device") or "").strip()
    if is_unit_device and is_unit_device not in ("是", "否"):
        errors.append("是否单位配发设备只能填写是或否")
    if is_unit_device == "是" and not str(payload.get("device_model") or "").strip():
        errors.append("单位配发设备时，绑定设备型号不能为空")
    category_map = {"new": "新增", "change": "变更", "suspend": "停机保号", "cancel": "销号"}
    category = str(payload.get("app_category") or "").strip()
    if require_admin and category and category != category_map.get(app_type):
        errors.append(f"申请类别应为“{category_map.get(app_type)}”")
    return errors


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
    require_permission(user, "realname.view")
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
    items = [dict(row) for row in rows]
    if items:
        ids = [item["id"] for item in items]
        active_rows = conn.execute(
            f"""SELECT target_card_id,app_no,app_type,status,batch_no
                FROM applications
                WHERE target_card_id IN ({','.join('?' * len(ids))})
                  AND status IN ('draft','submitted','pending_oa')
                ORDER BY id DESC""",
            ids,
        ).fetchall()
        active_by_card = {}
        for active in active_rows:
            active_by_card.setdefault(active["target_card_id"], dict(active))
        for item in items:
            active = active_by_card.get(item["id"])
            item["pending_application"] = active
    conn.close()
    return {"total": total, "page": page, "size": size,
            "items": items}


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
    require_permission(user, "realname.apply")
    raise HTTPException(status_code=409, detail="实名卡新增必须通过申请审批页提交 OA")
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
    require_permission(user, "realname.apply")
    raise HTTPException(status_code=409, detail="实名卡变更必须发起 OA 申请")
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
    require_permission(user, "realname.apply")
    raise HTTPException(status_code=409, detail="实名卡销卡必须发起 OA 申请")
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
    require_permission(user, "realname.apply")
    raise HTTPException(status_code=409, detail="实名卡批量删除已停用，请逐卡发起销卡 OA 申请")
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
    require_permission(user, "iot.manage")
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
    require_permission(user, "bills.view")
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
    require_permission(user, "iot.view")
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
    require_permission(user, "iot.manage")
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
    require_permission(user, "iot.manage")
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
    require_permission(user, "iot.manage")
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

APP_TYPE_CN = {"new": "新增", "change": "变更", "suspend": "停机", "cancel": "销号"}


class AppCreate(BaseModel):
    app_type: str
    target_card_id: Optional[int] = None
    payload: Optional[dict] = None
    contact_phone: Optional[str] = None
    reason: Optional[str] = None


class BatchCardApplicationReq(BaseModel):
    card_ids: list
    app_type: str
    payload_patch: Optional[dict] = None
    apply_dept: str
    submit_applicant: str
    reason: str


BATCH_CHANGE_FIELDS = {
    "operator": "运营商",
    "package": "固定套餐",
    "access_system": "访问系统",
    "business_scene": "业务场景",
    "remark": "备注",
}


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
    # change / suspend / cancel 需要目标卡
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
    if atype == "suspend":
        conn.execute("UPDATE realname_cards SET status='已停机',updated_at=? WHERE id=?",
                     (now_str(), row["id"]))
        _write_change_record(conn, old.get("phone"), old["status"], "已停机", "停机", app)
        log_op(conn, user, "application", "approve", "实名制卡", row["id"],
               f'{old.get("user_name") or ""} {old.get("phone") or ""}',
               description=f'审批通过·停机（申请单 {app["app_no"]}）', old=old,
               new={"status": "已停机"})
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
    require_permission(user, "realname.apply")
    if req.app_type not in APP_TYPE_CN:
        raise HTTPException(status_code=400, detail="申请类型不正确")
    payload = _normalize_application_payload(req.payload or {})
    contact_phone = _normalize_mobile(req.contact_phone) or (req.contact_phone or "").strip() or None
    apply_unit = user["unit"] if user["role"] == "branch" else (payload.get("manage_unit") or "集团")
    conn = get_conn()
    # 新增申请先进入申请审批页，由负责人补齐管理员字段后再批量送 OA。
    if req.app_type == "new":
        if user["role"] == "group" and apply_unit not in _known_units(conn):
            conn.close()
            raise HTTPException(status_code=400, detail="请选择有效的申请单位")
        errors = _validate_application_payload("new", payload, contact_phone, req.reason)
        if errors:
            conn.close()
            raise HTTPException(status_code=400, detail="；".join(errors))
        duplicate = _active_new_application_by_identity(
            conn, apply_unit, payload.get("id_card"))
        if duplicate:
            conn.close()
            raise HTTPException(status_code=409,
                                detail=f'该身份证已有未办结申请 {duplicate["app_no"]}')
    else:
        if not req.target_card_id:
            conn.close(); raise HTTPException(status_code=400, detail="变更/注销申请需指定目标卡")
        row = conn.execute("SELECT * FROM realname_cards WHERE id=?", (req.target_card_id,)).fetchone()
        if not row:
            conn.close(); raise HTTPException(status_code=404, detail="目标卡不存在")
        if user["role"] == "branch" and row["manage_unit"] != user["unit"]:
            conn.close(); raise HTTPException(status_code=403, detail="只能对本单位的卡发起申请")
        apply_unit = row["manage_unit"] or apply_unit
        active = conn.execute(
            """SELECT app_no FROM applications
               WHERE target_card_id=? AND status IN ('draft','submitted','pending_oa')
               ORDER BY id DESC LIMIT 1""",
            (req.target_card_id,),
        ).fetchone()
        if active:
            conn.close()
            raise HTTPException(status_code=409,
                                detail=f'该号码已有未办结申请 {active["app_no"]}')
        errors = _validate_application_payload(req.app_type, payload, contact_phone,
                                               req.reason, require_admin=True)
        if errors:
            conn.close()
            raise HTTPException(status_code=400, detail="；".join(errors))
    app_no = gen_app_no(conn)
    app_status = "draft"
    source = "manager" if req.app_type == "new" else "batch_manager"
    batch_no = None if req.app_type == "new" else gen_batch_no(conn)
    cur = conn.execute(
        """INSERT INTO applications
           (app_no,app_type,status,source,apply_unit,applicant,applicant_display,
            target_card_id,contact_phone,payload,reason,batch_no,created_at,updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (app_no, req.app_type, app_status, source, apply_unit, user["username"],
         payload.get("user_name") or user["display"], req.target_card_id,
         contact_phone,
         json.dumps(payload, ensure_ascii=False), (req.reason or "").strip() or None, batch_no,
         now_str(), now_str()),
    )
    aid = cur.lastrowid
    log_op(conn, user, "application", "submit", "申请单", aid, app_no,
           description=f'提交{APP_TYPE_CN[req.app_type]}申请')
    conn.commit()
    conn.close()
    return {"id": aid, "app_no": app_no, "ok": True, "status": "draft",
            "batch_no": batch_no, "oa_pushed": False,
            "oa_info": "已保存草稿，待复核后提交OA"}


@app.post("/api/applications/batch-cards")
def create_batch_card_application(req: BatchCardApplicationReq,
                                  user=Depends(current_user)):
    """管理员从实名卡台账勾选多人，并按管理单位保存为待复核草稿。"""
    require_permission(user, "realname.apply")
    require_permission(user, "applications.manage")
    if req.app_type not in ("change", "suspend", "cancel"):
        raise HTTPException(status_code=400, detail="批量申请仅支持变更、停机或销卡")
    try:
        card_ids = list(dict.fromkeys(int(value) for value in (req.card_ids or [])))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="号码选择数据不正确")
    if not card_ids:
        raise HTTPException(status_code=400, detail="请至少选择一个号码")
    if len(card_ids) > 100:
        raise HTTPException(status_code=400, detail="单次批量申请最多选择100个号码")

    apply_dept = (req.apply_dept or "").strip()
    submit_applicant = (req.submit_applicant or "").strip()
    reason = (req.reason or "").strip()
    missing = []
    if not apply_dept:
        missing.append("申请部门")
    if not submit_applicant:
        missing.append("申请人(经办)")
    if not reason:
        missing.append("申请事由")
    if missing:
        raise HTTPException(status_code=400, detail="请填写：" + "、".join(missing))

    patch = {}
    unknown = []
    for key, value in (req.payload_patch or {}).items():
        if key not in BATCH_CHANGE_FIELDS:
            unknown.append(str(key))
            continue
        if isinstance(value, dict) and value.get("clear") is True:
            patch[key] = None
            continue
        cleaned = _clean_text(value)
        if cleaned not in (None, ""):
            patch[key] = cleaned
    if unknown:
        raise HTTPException(status_code=400, detail="包含不允许批量变更的字段：" +
                            "、".join(unknown))
    if req.app_type == "change" and not patch:
        raise HTTPException(status_code=400, detail="批量变更至少填写一项统一变更内容")
    if req.app_type != "change" and patch:
        raise HTTPException(status_code=400, detail="停机或销卡申请不能包含变更字段")

    conn = get_conn()
    placeholders = ",".join("?" * len(card_ids))
    rows = conn.execute(
        f"SELECT * FROM realname_cards WHERE id IN ({placeholders})", card_ids
    ).fetchall()
    if len(rows) != len(card_ids):
        found = {row["id"] for row in rows}
        conn.close()
        raise HTTPException(status_code=404, detail="部分号码不存在：" +
                            "、".join(str(cid) for cid in card_ids if cid not in found))
    by_id = {row["id"]: row for row in rows}
    rows = [by_id[cid] for cid in card_ids]

    if user["role"] == "branch" and any(
            row["manage_unit"] != user["unit"] for row in rows):
        conn.close()
        raise HTTPException(status_code=403, detail="只能为本单位号码发起批量申请")
    invalid = []
    for row in rows:
        status = row["status"] or ""
        if status in ("待开卡", "已注销"):
            invalid.append(f'{row["user_name"] or ""} {row["phone"] or "（待补）"}（{status}）')
        elif req.app_type == "suspend" and status == "已停机":
            invalid.append(f'{row["user_name"] or ""} {row["phone"] or ""}（已停机）')
    if invalid:
        conn.close()
        raise HTTPException(status_code=400, detail="以下号码不适合当前批量申请：" +
                            "、".join(invalid[:10]))

    active = conn.execute(
        f"""SELECT target_card_id,app_no FROM applications
            WHERE target_card_id IN ({placeholders})
              AND status IN ('draft','submitted','pending_oa')""",
        card_ids,
    ).fetchall()
    if active:
        pending_by_card = {row["target_card_id"]: row["app_no"] for row in active}
        names = [
            f'{by_id[cid]["user_name"] or ""} {by_id[cid]["phone"] or ""}'
            f'（已有申请 {pending_by_card[cid]}）'
            for cid in card_ids if cid in pending_by_card
        ]
        conn.close()
        raise HTTPException(status_code=409, detail="以下号码已有未办结申请：" +
                            "、".join(names[:10]))

    category = {"change": "变更", "suspend": "停机保号", "cancel": "销号"}[req.app_type]
    rows_by_unit = {}
    for row in rows:
        apply_unit = str(row["manage_unit"] or "").strip() or (user.get("unit") or "集团")
        rows_by_unit.setdefault(apply_unit, []).append(row)

    batches = []
    for apply_unit, unit_rows in rows_by_unit.items():
        batch_no = gen_batch_no(conn)
        batch_dept = apply_unit if len(rows_by_unit) > 1 else apply_dept
        app_ids, app_nos = [], []
        for row in unit_rows:
            payload = {
                "app_category": category,
                "apply_dept": batch_dept,
                "submit_applicant": submit_applicant,
            }
            if req.app_type == "change":
                payload.update({field: row[field] for field in RN_FIELDS})
                payload.update(patch)
            app_no = gen_app_no(conn)
            cur = conn.execute(
                """INSERT INTO applications
                   (app_no,app_type,status,source,apply_unit,applicant,applicant_display,
                    target_card_id,payload,reason,batch_no,created_at,updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (app_no, req.app_type, "draft", "batch_manager", apply_unit,
                 user["username"], row["user_name"] or user["display"], row["id"],
                 json.dumps(payload, ensure_ascii=False), reason, batch_no,
                 now_str(), now_str()),
            )
            log_op(conn, user, "application", "create", "申请单", cur.lastrowid, app_no,
                   description=f'保存多人{category}申请草稿（批次 {batch_no}，'
                               f'{row["user_name"] or ""} {row["phone"] or ""}）')
            app_ids.append(cur.lastrowid)
            app_nos.append(app_no)
        batches.append({
            "batch_no": batch_no, "apply_unit": apply_unit,
            "count": len(app_ids), "app_ids": app_ids, "app_nos": app_nos,
            "status": "draft",
        })

    conn.commit()
    conn.close()
    return {
        "ok": True, "count": len(card_ids), "batch_count": len(batches),
        "batch_no": batches[0]["batch_no"] if len(batches) == 1 else None,
        "batches": batches, "status": "draft",
    }


# ---------------------------------------------------------------- 公开开卡申请（免登录）

def _known_units(conn):
    """可选的「所属分公司」列表：分公司账号 + 台账中出现过的主管单位，去重排序。"""
    a = [r[0] for r in conn.execute(
        "SELECT unit FROM users WHERE role='branch' AND unit IS NOT NULL AND unit<>''").fetchall()]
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
    name = re.sub(r"\s+", " ", (req.user_name or "").strip())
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
    payload = _normalize_application_payload({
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
    })
    contact_phone = _normalize_mobile(req.contact_phone) or (req.contact_phone or "").strip() or None
    errors = _validate_application_payload("new", payload, contact_phone, req.reason)
    if errors:
        conn.close()
        raise HTTPException(status_code=400, detail="；".join(errors))
    duplicate = _active_new_application_by_identity(conn, unit, payload.get("id_card"))
    if duplicate:
        conn.close()
        raise HTTPException(status_code=409,
                            detail=f'该身份证已有未办结申请 {duplicate["app_no"]}')
    app_no = gen_app_no(conn)
    cur = conn.execute(
        """INSERT INTO applications
           (app_no,app_type,status,source,apply_unit,applicant,applicant_display,
            contact_phone,payload,reason,created_at,updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (app_no, "new", "draft", "public", unit, "(开卡人自助)", name,
         contact_phone,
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
    for field, cn in ADMIN_FIELDS:
        value = payload.get(field)
        if value not in (None, ""):
            items.append({"label": cn, "value": str(value)})
    if app_row["app_type"] in ("change", "suspend", "cancel") and app_row["target_card_id"]:
        t = conn.execute("SELECT * FROM realname_cards WHERE id=?",
                         (app_row["target_card_id"],)).fetchone()
        if t:
            items.append({"label": "目标卡", "value": f'{t["user_name"] or ""} {t["phone"] or ""}'})
    if app_row["app_type"] in ("suspend", "cancel"):
        items.append({"label": "申请内容",
                      "value": "停机保号" if app_row["app_type"] == "suspend" else "销号"})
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
    errors = _validate_application_payload(
        app_row["app_type"], payload, app_row["contact_phone"], app_row["reason"],
        require_admin=True)
    if errors:
        return False, "提交 OA 前请补齐：" + "；".join(errors)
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


def _push_application_batch_to_oa(conn, rows, user):
    """把同批次的多人变更/停机/销卡申请合并为一条 OA 流程。"""
    rows = list(rows or [])
    if not rows:
        return False, "批次中没有申请单"
    app_types = {row["app_type"] for row in rows}
    units = {row["apply_unit"] or "" for row in rows}
    batch_nos = {row["batch_no"] or "" for row in rows}
    if len(app_types) != 1 or len(units) != 1 or len(batch_nos) != 1:
        return False, "批次申请的类型、单位或批次号不一致"
    app_type = next(iter(app_types))
    apply_unit = next(iter(units))
    batch_no = next(iter(batch_nos))
    if app_type not in ("change", "suspend", "cancel") or not batch_no:
        return False, "该申请不是可合并推送的多人批次"

    validation_errors = []
    parsed = []
    for row in rows:
        payload = json.loads(row["payload"] or "{}")
        errors = _validate_application_payload(
            app_type, payload, row["contact_phone"], row["reason"], require_admin=True)
        if errors:
            validation_errors.append(
                f'{row["app_no"]}：' + "、".join(errors))
        target = conn.execute(
            "SELECT * FROM realname_cards WHERE id=?", (row["target_card_id"],)
        ).fetchone()
        if not target:
            validation_errors.append(f'{row["app_no"]}：目标卡已不存在')
        parsed.append((row, payload, target))
    if validation_errors:
        return False, "提交 OA 前请处理：" + "；".join(validation_errors)

    category = APP_TYPE_CN[app_type]
    first_payload = parsed[0][1]
    form_items = [
        {"label": "申请事项", "value": f"实名通讯卡批量{category} · 共 {len(rows)} 人"},
        {"label": "申请类别", "value": first_payload.get("app_category") or category},
        {"label": "申请部门", "value": first_payload.get("apply_dept") or apply_unit},
        {"label": "申请人(经办)", "value": first_payload.get("submit_applicant") or user["display"]},
    ]
    field_labels = dict(RN_EXPORT)
    for index, (row, payload, target) in enumerate(parsed, 1):
        name = target["user_name"] or row["applicant_display"] or ""
        phone = target["phone"] or "（无号码）"
        form_items.append({
            "label": f"第{index}人",
            "value": f'{name} · {phone}（{row["app_no"]}）',
        })
        if target["user_unit"]:
            form_items.append({"label": "使用人单位", "value": target["user_unit"]})
        form_items.append({"label": "当前状态", "value": target["status"] or ""})
        if app_type == "change":
            for field in BATCH_CHANGE_FIELDS:
                before = target[field]
                after = payload.get(field)
                if str(before or "") != str(after or ""):
                    form_items.append({
                        "label": field_labels.get(field, BATCH_CHANGE_FIELDS[field]),
                        "value": f'{before or "（空）"} → {after or "（空）"}',
                    })
        else:
            form_items.append({
                "label": "申请内容",
                "value": "停机保号" if app_type == "suspend" else "销号",
            })

    title = f'通讯卡批量{category}申请 · {apply_unit} · {len(rows)}人 · {batch_no}'
    reason = rows[0]["reason"] or f"批量{category}申请"
    ok, info = oa_adapter.push_application(
        title=title, source_no=batch_no,
        applicant=user["display"] or user["username"],
        apply_unit=apply_unit, form_items=form_items, reason=reason)
    ids = [row["id"] for row in rows]
    placeholders = ",".join("?" * len(ids))
    if ok:
        conn.execute(
            f"""UPDATE applications SET status='pending_oa',oa_no=?,
                oa_status='待OA审批',oa_pushed_at=?,oa_comment=NULL,updated_at=?
                WHERE id IN ({placeholders})""",
            [info, now_str(), now_str()] + ids,
        )
        for row in rows:
            log_op(conn, user, "application", "push", "申请单", row["id"], row["app_no"],
                   description=f'多人批次推送OA（批次 {batch_no}，流程单号 {info}）')
    else:
        conn.execute(
            f"""UPDATE applications SET oa_comment=?,updated_at=?
                WHERE id IN ({placeholders})""",
            [f"推送OA失败：{info}", now_str()] + ids,
        )
    return ok, info


@app.post("/api/applications/{app_id}/push-oa")
def push_oa(app_id: int, user=Depends(current_user)):
    """推送失败后手动重推（申请单位或集团均可）。"""
    require_permission(user, "applications.manage")
    conn = get_conn()
    row = _load_app(conn, app_id)
    if user["role"] == "branch" and row["apply_unit"] != user["unit"]:
        conn.close(); raise HTTPException(status_code=403, detail="无权操作")
    if row["status"] != "submitted":
        conn.close(); raise HTTPException(status_code=400, detail="该申请已推送或已办结")
    batch_rows = []
    if row["batch_no"]:
        batch_rows = conn.execute(
            """SELECT * FROM applications
               WHERE batch_no=? AND status='submitted' ORDER BY id""",
            (row["batch_no"],),
        ).fetchall()
    if len(batch_rows) > 1 and row["app_type"] in ("change", "suspend", "cancel"):
        ok, info = _push_application_batch_to_oa(conn, batch_rows, user)
        count = len(batch_rows)
    else:
        ok, info = _push_app_to_oa(conn, app_id)
        count = 1
    conn.commit(); conn.close()
    if not ok:
        raise HTTPException(status_code=502, detail=info)
    return {"ok": True, "oa_no": info, "count": count}


class AppUpdateReq(BaseModel):
    payload: Optional[dict] = None
    contact_phone: Optional[str] = None
    reason: Optional[str] = None


@app.put("/api/applications/{app_id}")
def update_application(app_id: int, req: AppUpdateReq, user=Depends(current_user)):
    """管理员/负责人在提交 OA 前编辑「待提交」开卡申请（申请人信息 + 补充管理员字段）。"""
    require_permission(user, "applications.manage")
    conn = get_conn()
    app = _load_app(conn, app_id)
    if app["status"] != "draft":
        conn.close(); raise HTTPException(status_code=400, detail="仅「待提交」的申请可编辑")
    if user["role"] == "branch" and app["apply_unit"] != user["unit"]:
        conn.close(); raise HTTPException(status_code=403, detail="无权编辑该申请")
    old_payload = json.loads(app["payload"] or "{}")
    new_payload = dict(old_payload)
    incoming = _normalize_application_payload(req.payload or {})
    for k in APP_PAYLOAD_KEYS:              # 只接受白名单字段
        if k in incoming:
            v = incoming[k]
            v = v.strip() if isinstance(v, str) else v
            new_payload[k] = v or None
    # 非单位配发设备时清空设备信息
    if new_payload.get("is_unit_device") != "是":
        for k in ("device_model", "device_no", "device_location"):
            new_payload[k] = None
    next_contact = app["contact_phone"] if req.contact_phone is None else (
        _normalize_mobile(req.contact_phone) or req.contact_phone.strip() or None)
    next_reason = app["reason"] if req.reason is None else req.reason.strip() or None
    errors = _validate_application_payload(
        app["app_type"], new_payload, next_contact, next_reason,
        require_admin=app["app_type"] == "new")
    if errors:
        conn.close()
        raise HTTPException(status_code=400, detail="；".join(errors))
    if app["app_type"] == "new":
        duplicate = _active_new_application_by_identity(
            conn, app["apply_unit"], new_payload.get("id_card"), exclude_id=app_id)
        if duplicate:
            conn.close()
            raise HTTPException(status_code=409,
                                detail=f'该身份证已有未办结申请 {duplicate["app_no"]}')
    sets, params = ["payload=?", "applicant_display=?"], [
        json.dumps(new_payload, ensure_ascii=False), new_payload.get("user_name")]
    if req.contact_phone is not None:
        sets.append("contact_phone=?"); params.append(next_contact)
    if req.reason is not None:
        sets.append("reason=?"); params.append(next_reason)
    sets.append("updated_at=?"); params.append(now_str())
    params.append(app_id)
    conn.execute(f"UPDATE applications SET {','.join(sets)} WHERE id=?", params)
    log_op(conn, user, "application", "update", "申请单", app_id, app["app_no"],
           description="提交OA前编辑开卡申请信息", old=old_payload, new=new_payload)
    conn.commit(); conn.close()
    return {"ok": True}


BATCH_NEW_COLUMNS = [
    ("user_name", "使用人姓名*", True),
    ("id_card", "身份证号*", True),
    ("user_unit", "现单位/部门*", True),
    ("position", "职务", False),
    ("business_scene", "业务场景*", True),
    ("continuity", "通信连续性要求*", True),
    ("is_unit_device", "是否单位配发设备*", True),
    ("device_model", "绑定设备型号（单位配发时必填）", False),
    ("device_no", "绑定设备编号", False),
    ("device_location", "绑定设备地点", False),
    ("contact_phone", "联系电话", False),
    ("reason", "申请事由", False),
]


@app.get("/api/applications/new-template")
def new_application_template(user=Depends(current_user)):
    """负责人批量新增申请模板：只提供申请人需要填写的字段。"""
    require_any_permission(user, "realname.apply", "applications.manage")
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.worksheet.datavalidation import DataValidation
    from urllib.parse import quote

    wb = Workbook()
    ws = wb.active
    ws.title = "批量新增申请"
    headers = [label for _, label, _ in BATCH_NEW_COLUMNS]
    ws.append(headers)
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:L1"
    fill = PatternFill("solid", fgColor="DDEBFF")
    for cell in ws[1]:
        cell.font = Font(bold=True)
        cell.fill = fill
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    widths = [16, 22, 24, 16, 28, 18, 20, 30, 22, 20, 18, 30]
    for i, width in enumerate(widths, 1):
        ws.column_dimensions[ws.cell(1, i).column_letter].width = width
    ws.row_dimensions[1].height = 36
    for row in range(2, 202):
        ws.cell(row, 2).number_format = "@"
        ws.cell(row, 11).number_format = "@"
    continuity_dv = DataValidation(type="list", formula1='"高,中,低"', allow_blank=False)
    device_dv = DataValidation(type="list", formula1='"是,否"', allow_blank=False)
    ws.add_data_validation(continuity_dv); continuity_dv.add("F2:F201")
    ws.add_data_validation(device_dv); device_dv.add("G2:G201")

    guide = wb.create_sheet("填写说明")
    guide.append(["说明", "内容"])
    guide.append(["必填项", "标题带 * 的列必须填写；单位配发设备选择“是”时，绑定设备型号也必须填写。"])
    guide.append(["身份证号", "须为18位身份证号；请将单元格设为文本，避免格式变化。"])
    guide.append(["姓名", "只能填写中文、英文字母、空格或姓名连接符，不得填写数字及其他符号。"])
    guide.append(["联系电话", "如填写，应为11位中国大陆手机号；支持空格、短横线或 +86 前缀，导入时会统一清洗。"])
    guide.append(["校验方式", "系统逐行校验姓名、身份证日期及校验码、手机号、必填项、长度和重复身份证；任一行失败则整批不导入。"])
    guide.append(["下拉字段", "通信连续性要求只能填高/中/低；是否单位配发设备只能填是/否。"])
    guide.append(["管理员字段", "申请部门、经办人、访问系统、运营商、套餐等由负责人导入后在申请审批页补充。"])
    guide.column_dimensions["A"].width = 18
    guide.column_dimensions["B"].width = 88
    for cell in guide[1]:
        cell.font = Font(bold=True)
        cell.fill = fill
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    filename = quote("实名卡批量新增申请模板.xlsx")
    return StreamingResponse(
        buf, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"})


@app.post("/api/applications/import-new")
async def import_new_applications(
    user=Depends(current_user),
    apply_unit: Optional[str] = Query(None),
    file: UploadFile = File(...),
):
    """解析批量新增模板；全部行校验通过后，原子写入申请审批页的待提交列表。"""
    require_permission(user, "applications.manage")
    import openpyxl

    content = await file.read()
    if len(content) > 10 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="文件不能超过10MB")
    try:
        wb = openpyxl.load_workbook(io.BytesIO(content), data_only=True, read_only=True)
        ws = wb["批量新增申请"] if "批量新增申请" in wb.sheetnames else wb.active
    except Exception:
        raise HTTPException(status_code=400, detail="无法读取文件，请上传下载的 .xlsx 模板")

    conn = get_conn()
    unit = user["unit"] if user["role"] == "branch" else (apply_unit or "").strip()
    if not unit:
        conn.close()
        raise HTTPException(status_code=400, detail="集团管理员导入时必须选择申请单位")
    if unit not in _known_units(conn):
        conn.close()
        raise HTTPException(status_code=400, detail="申请单位不在系统名单内")

    norm = lambda value: re.sub(r"[\s*（）()]+", "", str(value or ""))
    aliases = {norm(label): field for field, label, _ in BATCH_NEW_COLUMNS}
    # 容忍用户删除“单位配发时必填”等提示字样。
    aliases.update({
        norm("绑定设备型号"): "device_model",
        norm("使用人"): "user_name",
    })
    rows_iter = ws.iter_rows(values_only=True)
    try:
        header = next(rows_iter)
    except StopIteration:
        conn.close()
        raise HTTPException(status_code=400, detail="文件为空")
    fields = [aliases.get(norm(cell)) for cell in header]
    required_headers = {f for f, _, required in BATCH_NEW_COLUMNS if required}
    missing_headers = required_headers - {f for f in fields if f}
    if missing_headers:
        labels = dict((f, label.rstrip("*")) for f, label, _ in BATCH_NEW_COLUMNS)
        conn.close()
        raise HTTPException(status_code=400, detail="模板缺少必填列：" +
                            "、".join(labels[f] for f in missing_headers))

    parsed, errors, seen_id_cards = [], [], set()
    for excel_row, values in enumerate(rows_iter, 2):
        if not any(value not in (None, "") for value in values):
            continue
        rec = {}
        for i, field in enumerate(fields):
            if not field or i >= len(values):
                continue
            value = values[i]
            if isinstance(value, float) and value.is_integer():
                value = int(value)
            rec[field] = str(value).strip() if value not in (None, "") else None
        payload = _normalize_application_payload({
            field: rec.get(field) for field, _, _ in BATCH_NEW_COLUMNS
            if field not in ("contact_phone", "reason")
        })
        raw_contact = rec.get("contact_phone")
        contact_phone = _normalize_mobile(raw_contact) or raw_contact
        row_errors = _validate_application_payload(
            "new", payload, contact_phone, rec.get("reason"))
        id_card = _normalize_id_card(payload.get("id_card"))
        if id_card and id_card in seen_id_cards:
            row_errors.append("身份证号在本文件中重复")
        if id_card:
            seen_id_cards.add(id_card)
        if row_errors:
            errors.append(f"第{excel_row}行：" + "；".join(row_errors))
        parsed.append((excel_row, payload, _normalize_mobile(raw_contact), rec.get("reason")))
        if len(parsed) > 200:
            errors.append(f"第{excel_row}行：单次最多导入200条申请")
            break
    if not parsed:
        conn.close()
        raise HTTPException(status_code=400, detail="模板中没有可导入的数据")
    # 防止重复上传同一批申请：同单位、同身份证的未办结新增申请只能有一条。
    existing = {}
    for row in conn.execute(
        """SELECT app_no,payload FROM applications
           WHERE app_type='new' AND apply_unit=?
             AND status IN ('draft','submitted','pending_oa')""", (unit,)).fetchall():
        old = json.loads(row["payload"] or "{}")
        identity = _normalize_id_card(old.get("id_card"))
        if identity:
            existing.setdefault(identity, row["app_no"])
    for excel_row, payload, _, _ in parsed:
        identity = _normalize_id_card(payload.get("id_card"))
        if identity in existing:
            errors.append(f"第{excel_row}行：该身份证已有未办结申请 {existing[identity]}")
    if errors:
        conn.close()
        detail = "导入校验未通过：\n" + "\n".join(errors[:20])
        if len(errors) > 20:
            detail += f"\n另有 {len(errors) - 20} 行错误"
        raise HTTPException(status_code=400, detail=detail)

    app_nos = []
    for _, payload, contact_phone, reason in parsed:
        app_no = gen_app_no(conn)
        cur = conn.execute(
            """INSERT INTO applications
               (app_no,app_type,status,source,apply_unit,applicant,applicant_display,
                contact_phone,payload,reason,created_at,updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (app_no, "new", "draft", "batch_import", unit, user["username"],
             payload.get("user_name"), contact_phone,
             json.dumps(payload, ensure_ascii=False), reason, now_str(), now_str()))
        log_op(conn, user, "application", "import", "申请单", cur.lastrowid, app_no,
               description=f'批量导入新增开卡申请（{payload.get("user_name") or ""}）')
        app_nos.append(app_no)
    conn.commit()
    conn.close()
    return {"ok": True, "imported": len(app_nos), "app_nos": app_nos, "apply_unit": unit}


class BatchSubmitReq(BaseModel):
    app_ids: list
    reason: Optional[str] = None


@app.post("/api/applications/batch-submit")
def batch_submit(req: BatchSubmitReq, user=Depends(current_user)):
    """分公司负责人勾选多张「待提交」开卡申请 → 合并成一条 OA 流程推送（多人一单）。"""
    require_permission(user, "applications.manage")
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
    validation_errors = []
    for r in rows:
        if r["status"] != "draft":
            conn.close(); raise HTTPException(status_code=400, detail=f'申请单 {r["app_no"]} 非「待提交」状态')
        if r["app_type"] != "new":
            conn.close(); raise HTTPException(status_code=400, detail="批量提交仅支持新增开卡申请")
        if user["role"] == "branch" and r["apply_unit"] != user["unit"]:
            conn.close(); raise HTTPException(status_code=403, detail="只能提交本单位的申请")
        units.add(r["apply_unit"] or "")
        payload = json.loads(r["payload"] or "{}")
        row_errors = _validate_application_payload(
            "new", payload, r["contact_phone"], r["reason"], require_admin=True)
        if row_errors:
            validation_errors.append(
                f'{r["app_no"]}（{payload.get("user_name") or r["applicant_display"] or "未命名"}）：'
                + "、".join(row_errors))
    if validation_errors:
        conn.close()
        raise HTTPException(
            status_code=400,
            detail="以下申请资料未完整，不能提交 OA：\n" + "\n".join(validation_errors))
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


def _application_batch_items(conn, user, batch_no=None):
    where = ["a.source='batch_manager'", "a.batch_no IS NOT NULL", "a.batch_no<>''"]
    params = []
    if user["role"] == "branch":
        where.append("a.apply_unit=?")
        params.append(user["unit"])
    if batch_no:
        where.append("a.batch_no=?")
        params.append(batch_no)
    rows = conn.execute(
        f"""SELECT a.*,c.phone target_phone,c.user_name target_user_name,
                   c.user_unit target_user_unit,c.status target_status,
                   c.operator target_operator,c.package target_package,
                   c.access_system target_access_system,
                   c.business_scene target_business_scene,c.remark target_remark
            FROM applications a
            LEFT JOIN realname_cards c ON c.id=a.target_card_id
            WHERE {' AND '.join(where)}
            ORDER BY a.id""",
        params,
    ).fetchall()
    grouped = {}
    for row in rows:
        batch = grouped.setdefault(row["batch_no"], {
            "batch_no": row["batch_no"], "app_type": row["app_type"],
            "apply_unit": row["apply_unit"], "reason": row["reason"],
            "created_at": row["created_at"], "oa_no": row["oa_no"],
            "statuses": set(), "members": [],
        })
        batch["statuses"].add(row["status"])
        batch["oa_no"] = batch["oa_no"] or row["oa_no"]
        payload = json.loads(row["payload"] or "{}")
        changes = []
        if row["app_type"] == "change":
            for field, label in BATCH_CHANGE_FIELDS.items():
                before = row[f"target_{field}"]
                after = payload.get(field)
                if str(before or "") != str(after or ""):
                    changes.append({
                        "field": field, "label": label,
                        "before": before, "after": after,
                    })
        batch["members"].append({
            "id": row["id"], "app_no": row["app_no"],
            "target_card_id": row["target_card_id"],
            "phone": row["target_phone"], "user_name": row["target_user_name"],
            "user_unit": row["target_user_unit"], "status": row["target_status"],
            "changes": changes,
        })
    result = []
    for batch in grouped.values():
        statuses = batch.pop("statuses")
        batch["status"] = next(iter(statuses)) if len(statuses) == 1 else "mixed"
        batch["count"] = len(batch["members"])
        result.append(batch)
    return sorted(result, key=lambda item: item["created_at"] or "", reverse=True)


@app.get("/api/application-batches")
def list_application_batches(user=Depends(current_user),
                             status: Optional[str] = None):
    require_permission(user, "applications.view")
    conn = get_conn()
    items = _application_batch_items(conn, user)
    conn.close()
    if status:
        items = [item for item in items if item["status"] == status]
    return {"items": items, "total": len(items)}


@app.get("/api/application-batches/{batch_no}")
def get_application_batch(batch_no: str, user=Depends(current_user)):
    require_permission(user, "applications.view")
    conn = get_conn()
    items = _application_batch_items(conn, user, batch_no)
    conn.close()
    if not items:
        raise HTTPException(status_code=404, detail="多人申请批次不存在")
    return items[0]


@app.post("/api/application-batches/{batch_no}/submit")
def submit_application_batch(batch_no: str, user=Depends(current_user)):
    require_permission(user, "applications.manage")
    conn = get_conn()
    rows = conn.execute(
        """SELECT * FROM applications
           WHERE batch_no=? AND source='batch_manager' ORDER BY id""",
        (batch_no,),
    ).fetchall()
    if not rows:
        conn.close()
        raise HTTPException(status_code=404, detail="多人申请批次不存在")
    if user["role"] == "branch" and any(
            row["apply_unit"] != user["unit"] for row in rows):
        conn.close()
        raise HTTPException(status_code=403, detail="无权提交该批次")
    if any(row["status"] not in ("draft", "submitted") for row in rows):
        conn.close()
        raise HTTPException(status_code=400, detail="该批次已提交或已办结")

    invalid = []
    for row in rows:
        target = conn.execute(
            "SELECT user_name,phone,status FROM realname_cards WHERE id=?",
            (row["target_card_id"],),
        ).fetchone()
        if not target:
            invalid.append(f'{row["app_no"]}（目标卡已不存在）')
            continue
        status = target["status"] or ""
        if status in ("待开卡", "已注销"):
            invalid.append(f'{target["user_name"] or ""} {target["phone"] or ""}（{status}）')
        elif row["app_type"] == "suspend" and status == "已停机":
            invalid.append(f'{target["user_name"] or ""} {target["phone"] or ""}（已停机）')
    if invalid:
        conn.close()
        raise HTTPException(status_code=409, detail="提交前复核发现状态变化：" +
                            "、".join(invalid[:10]))

    ok, info = _push_application_batch_to_oa(conn, rows, user)
    conn.commit()
    conn.close()
    if not ok:
        raise HTTPException(status_code=502, detail=info)
    return {"ok": True, "batch_no": batch_no, "oa_no": info, "count": len(rows)}


@app.post("/api/application-batches/{batch_no}/revoke")
def revoke_application_batch(batch_no: str, user=Depends(current_user)):
    require_permission(user, "applications.manage")
    conn = get_conn()
    rows = conn.execute(
        """SELECT * FROM applications
           WHERE batch_no=? AND source='batch_manager'
             AND status IN ('draft','submitted','pending_oa')
           ORDER BY id""",
        (batch_no,),
    ).fetchall()
    if not rows:
        conn.close()
        raise HTTPException(status_code=404, detail="批次不存在或已办结")
    if user["role"] == "branch" and any(
            row["apply_unit"] != user["unit"] for row in rows):
        conn.close()
        raise HTTPException(status_code=403, detail="无权撤销该批次")
    oa_no = next((row["oa_no"] for row in rows if row["oa_no"]), None)
    if oa_no:
        oa_adapter.cancel_process(oa_no)
    ids = [row["id"] for row in rows]
    conn.execute(
        f"""UPDATE applications SET status='revoked',oa_status='已撤销',updated_at=?
            WHERE id IN ({','.join('?' * len(ids))})""",
        [now_str()] + ids,
    )
    for row in rows:
        log_op(conn, user, "application", "revoke", "申请单", row["id"], row["app_no"],
               description=f"整批撤销（批次 {batch_no}）")
    conn.commit()
    conn.close()
    return {"ok": True, "batch_no": batch_no, "count": len(rows)}


@app.get("/api/applications")
def list_applications(user=Depends(current_user), status: Optional[str] = None,
                      app_type: Optional[str] = None, q: Optional[str] = None,
                      page: int = 1, size: int = 20):
    require_permission(user, "applications.view")
    where, params = [], []
    if user["role"] == "branch":
        where.append("apply_unit = ?"); params.append(user["unit"])
    if status:
        where.append("status = ?"); params.append(status)
    if app_type:
        where.append("app_type = ?"); params.append(app_type)
    if q:
        where.append("(app_no LIKE ? OR batch_no LIKE ? OR applicant_display LIKE ?)")
        params += [f"%{q}%", f"%{q}%", f"%{q}%"]
    wsql = (" WHERE " + " AND ".join(where)) if where else ""
    size = max(1, min(size, 200)); offset = (max(1, page) - 1) * size
    conn = get_conn()
    total = conn.execute(f"SELECT COUNT(*) c FROM applications{wsql}", params).fetchone()["c"]
    rows = conn.execute(
        f"SELECT * FROM applications{wsql} ORDER BY id DESC LIMIT ? OFFSET ?",
        params + [size, offset]).fetchall()
    conn.close()
    items = []
    for row in rows:
        item = dict(row)
        item["payload"] = json.loads(item.get("payload") or "{}")
        items.append(item)
    return {"total": total, "page": page, "size": size,
            "items": items}


@app.get("/api/applications/stats")
def application_stats(user=Depends(current_user)):
    require_permission(user, "applications.view")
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
    require_permission(user, "applications.view")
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
    require_permission(user, "applications.manage")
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
    require_permission(user, "applications.manage")
    conn = get_conn()
    app = _load_app(conn, app_id)
    if user["role"] == "branch" and app["apply_unit"] != user["unit"]:
        conn.close(); raise HTTPException(status_code=403, detail="无权撤销")
    if app["status"] not in ("draft", "submitted", "pending_oa"):
        conn.close(); raise HTTPException(status_code=400, detail="仅未办结的申请可撤销")
    rows = [app]
    if app["batch_no"]:
        rows = conn.execute(
            """SELECT * FROM applications
               WHERE batch_no=? AND status IN ('submitted','pending_oa')
               ORDER BY id""",
            (app["batch_no"],),
        ).fetchall()
    if app["status"] == "pending_oa" and app["oa_no"]:
        oa_adapter.cancel_process(app["oa_no"])  # 尽力撤 OA 流程，失败不阻断
    ids = [row["id"] for row in rows]
    placeholders = ",".join("?" * len(ids))
    conn.execute(
        f"""UPDATE applications SET status='revoked',oa_status='已撤销',updated_at=?
            WHERE id IN ({placeholders})""",
        [now_str()] + ids,
    )
    for row in rows:
        log_op(conn, user, "application", "revoke", "申请单", row["id"], row["app_no"],
               description=(f'整批撤销（批次 {app["batch_no"]}）'
                            if app["batch_no"] else "撤销申请"))
    conn.commit(); conn.close()
    return {"ok": True, "count": len(rows), "batch_no": app["batch_no"]}


# ================================================================ 操作日志

@app.get("/api/logs")
def list_logs(user=Depends(current_user), module: Optional[str] = None,
              action: Optional[str] = None, q: Optional[str] = None,
              date_from: Optional[str] = None, date_to: Optional[str] = None,
              page: int = 1, size: int = 20):
    require_permission(user, "logs.view")
    # 合同与月度申报日志已迁移到独立平台，本系统不再展示。
    where, params = ["module NOT IN ('contract','apply')"], []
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
    require_permission(user, "realname.view")
    wsql, params = _rn_filter(user, q, status, operator, manage_unit)
    conn = get_conn()
    rows = conn.execute(f"SELECT * FROM realname_cards{wsql} ORDER BY id LIMIT 100000", params).fetchall()
    conn.close()
    return _ledger_xlsx_response(RN_SHEET, rows)


@app.get("/api/iot/export")
def export_iot(user=Depends(current_user), q: Optional[str] = None,
               sim_status: Optional[str] = None, operator: Optional[str] = None,
               usage_desc: Optional[str] = None):
    require_permission(user, "iot.view")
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
    require_any_permission(user, "realname.apply", "applications.manage")
    return new_application_template(user)


@app.post("/api/realname/import")
async def import_realname(user=Depends(current_user), file: UploadFile = File(...)):
    require_permission(user, "applications.manage")
    raise HTTPException(status_code=409, detail="实名卡台账直导已停用，请使用申请审批页的“批量新增申请”")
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
    require_permission(user, "applications.manage")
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
    if user["role"] == "branch" and unit != user["unit"]:
        conn.close()
        raise HTTPException(status_code=403, detail="只能导入本单位的 OA 申请单")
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
    require_permission(user, "bills.view")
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
    require_permission(user, "bills.view")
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
    require_permission(user, "bills.view")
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
    require_permission(user, "bills.manage")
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
    require_permission(user, "bills.view")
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


# ================================================================ 实名卡开卡补号导入

def _norm_key(s):
    return re.sub(r"\s", "", str(s or "")).upper()


def _match_phone_rows(conn, rows, manage_unit=None):
    """把手机号明细行匹配到"待开卡"的实名卡。
    键优先级：设备编号 > 身份证(+业务场景/设备型号) > 姓名+单位。分不清 → ambiguous 交人工。"""
    from collections import Counter
    pool_sql = "SELECT * FROM realname_cards WHERE status='待开卡'"
    pool_params = []
    if manage_unit:
        pool_sql += " AND manage_unit=?"
        pool_params.append(manage_unit)
    pool = [dict(r) for r in conn.execute(pool_sql, pool_params).fetchall()]
    used = {}
    for r in conn.execute("""SELECT phone, user_name, user_unit FROM realname_cards
                             WHERE phone IS NOT NULL AND phone!='' AND status!='已注销'"""):
        used.setdefault(_norm_key(r["phone"]), (r["user_name"], r["user_unit"]))

    file_phone_counts = Counter(
        row.get("phone") for row in rows if row.get("phone"))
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
        validation_error = row.get("phone_error")
        if not validation_error and row.get("name"):
            validation_error = _validate_person_name(row.get("name"), "使用人姓名")
        if not validation_error and row.get("id_card"):
            validation_error = _validate_id_card(row.get("id_card"))
        if validation_error:
            status = "invalid_data"
        elif row.get("phone") and file_phone_counts[row["phone"]] > 1:
            status = "duplicate_phone"
            validation_error = "手机号在本文件中重复"
        elif not row.get("phone"):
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
            "idx": i, "row": row.get("row"), "name": row.get("name"),
            "phone": row.get("phone"), "phone_raw": row.get("phone_raw"),
            "validation_error": validation_error,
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
    require_permission(user, "realname.apply")
    content = await file.read()
    if len(content) > 10 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="文件不能超过10MB")
    try:
        parsed = phone_import.parse(content, phone_col if phone_col >= 0 else None)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if len(parsed["rows"]) > 2000:
        raise HTTPException(status_code=400, detail="单次最多解析2000行开卡号码")
    conn = get_conn()
    scope_unit = user["unit"] if user["role"] == "branch" else None
    items, summary = _match_phone_rows(conn, parsed["rows"], scope_unit)
    pending_sql = "SELECT COUNT(*) c FROM realname_cards WHERE status='待开卡'"
    pending_params = []
    if scope_unit:
        pending_sql += " AND manage_unit=?"
        pending_params.append(scope_unit)
    pending = conn.execute(pending_sql, pending_params).fetchone()["c"]
    conn.close()
    return {"sheet": parsed["sheet"], "columns": parsed["columns"],
            "phone_col": parsed["phone_col"], "phone_candidates": parsed["phone_candidates"],
            "pending_cards": pending, "count": len(items), "summary": summary, "items": items}


class CommitPhonesReq(BaseModel):
    assignments: Optional[list] = None     # [{card_id, phone, activated}]


@app.post("/api/realname/commit-phones")
def commit_phones(req: CommitPhonesReq, user=Depends(current_user)):
    """把确认后的 号码→待开卡 写入：只动待开卡且号码为空、且号码不与在用卡重复的。"""
    require_permission(user, "realname.apply")
    conn = get_conn()
    assignments = list(req.assignments or [])
    if len(assignments) > 500:
        raise HTTPException(status_code=400, detail="单次最多补填500个号码")
    written, skipped, seen_phones, seen_cards = 0, [], set(), set()
    for a in assignments:
        cid = a.get("card_id")
        phone = phone_import.clean_phone(a.get("phone"))
        tag = {"card_id": cid, "phone": a.get("phone"), "name": a.get("name")}
        if not cid:
            skipped.append({**tag, "reason": "缺少目标卡"}); continue
        if not phone:
            skipped.append({**tag, "reason": "手机号格式不正确（应为11位中国大陆手机号）"}); continue
        if phone in seen_phones:
            skipped.append({**tag, "reason": "手机号在本批次中重复"}); continue
        if cid in seen_cards:
            skipped.append({**tag, "reason": "同一张卡在本批次中被重复分配"}); continue
        seen_phones.add(phone); seen_cards.add(cid)
        card = conn.execute("SELECT * FROM realname_cards WHERE id=?", (cid,)).fetchone()
        if not card:
            skipped.append({**tag, "reason": "卡不存在"}); continue
        if user["role"] == "branch" and card["manage_unit"] != user["unit"]:
            skipped.append({**tag, "reason": "只能补填本单位的卡"}); continue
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
    require_permission(user, "realname.apply")
    phone = phone_import.clean_phone(req.phone)
    if not phone:
        raise HTTPException(status_code=400, detail="手机号格式不正确（应为11位中国大陆手机号）")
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
    ensure_permission_profiles()
    ensure_workflow_tables()


# 静态资源挂载在最后，避免遮蔽上面的 /api 路由
app.mount("/", NoCacheStatic(directory=FRONTEND_DIR, html=True), name="static")
