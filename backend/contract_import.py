# -*- coding: utf-8 -*-
"""《集团专线&通讯卡台账汇总》——「合同明细」sheet 解析与导入。

一行 = 一个合同 + 该合同当前正在办理的一笔核销/支付/预付批次
（表内「报销」措辞统一按「核销」类型入库）。
导入时：合同按（所属合同, 合同编号）upsert；批次按（合同, 类型, 费用期间）覆盖，
批次一律 applied=0（不改动合同累计数，累计数以表内「已付款/已核销」为准）。
"""
import io
import json
import re
import sqlite3
import sys

SHEET_NAME = "合同明细"

# 固定列号（0起），与《合同明细》页一致；有列名的同时按名字校正
COLS = {
    "project_no": 0, "contract_key": 1, "operator": 2, "contract_name": 3,
    "project_name": 4, "contract_no": 5, "amount": 6, "start_period": 7,
    "end_period": 8, "reimburse_period": 9, "prepay_period": 10,
    "paid_amount": 11,
    "inv_first": 15,                 # 发票1~发票6 连续6列
    "inv_total": 21, "bill_amount": 22, "written_off": 25, "txn_amount": 26,
    "amount2": 28,                   # 第二个「合同金额」列（24ZX014 等只填这里）
    "progress": 29, "cum_progress": 30,
    "period_text": 31, "note": 32,   # 这两列表头为空：费用期间 / 内部备注
    "calc_text": 33, "condition_text": 34, "remark_text": 35,
    "attach_count": 36, "invoice_no": 37, "summary_text": 40,
}

NAMED = {  # 表头名 -> 键（用于列顺序有变时校正）
    "所属合同": "contract_key", "运营商": "operator", "合同名称": "contract_name",
    "项目名称": "project_name", "合同编号": "contract_no", "合同金额": "amount",
    "起始日期": "start_period", "截止日期": "end_period", "报销账期": "reimburse_period",
    "预付账期": "prepay_period", "已付款金额": "paid_amount",
    "发票1": "inv_first", "发票金额": "inv_total",
    "账单金额": "bill_amount", "已核销金额": "written_off", "核销金额": "txn_amount",
    "本次进度": "progress", "累计进度": "cum_progress", "本次拨款额计算": "calc_text",
    "付款条件实际完成情况": "condition_text", "备注": "remark_text", "发票号": "invoice_no",
    "摘要": "summary_text",
}


def _num(v):
    if v in (None, ""):
        return None
    try:
        return round(float(v), 2)
    except (TypeError, ValueError):
        s = re.sub(r"[,，\s元]", "", str(v))
        try:
            return round(float(s), 2)
        except ValueError:
            return None


def _txt(v):
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def _period(v):
    """账期统一成 YYYYMM 文本（Excel 里可能是数字 202404.0）。"""
    n = _num(v)
    if n is not None and 190001 <= n <= 300012:
        return str(int(n))
    return _txt(v)


def txn_type_of(condition, summary):
    """从「付款条件/摘要」文本推断批次类型（报销与核销统一为「核销」）。"""
    for word, ttype in (("报销", "核销"), ("预付", "预付"), ("支付", "支付")):
        if condition and word in condition:
            return ttype
    if summary and "核销" in summary:
        return "核销"
    return None


def parse(content: bytes):
    """解析 xlsx 字节流，返回 {contracts:[{...合同字段, txn:{...}|None}], skipped:n}"""
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(content), data_only=True, read_only=True)
    ws = wb[SHEET_NAME] if SHEET_NAME in wb.sheetnames else wb.active
    rows = [[c.value for c in r] for r in ws.iter_rows()]
    wb.close()

    hdr = None
    for i, r in enumerate(rows[:10]):
        if r and _txt(r[0]) == "项目编号":
            hdr = i
            break
    if hdr is None:
        raise ValueError("未找到表头（第一列应为「项目编号」），请上传《合同明细》页格式的文件")

    cols = dict(COLS)
    for j, name in enumerate(rows[hdr]):
        key = NAMED.get(_txt(name) or "")
        if key and key not in ("amount",):        # 「合同金额」出现两次，保留固定列
            cols[key] = j

    def cell(row, key):
        j = cols[key]
        return row[j] if j < len(row) else None

    contracts, skipped = [], 0
    for row in rows[hdr + 1:]:
        if not any(v not in (None, "") for v in row):
            continue
        if not _txt(cell(row, "contract_key")):
            skipped += 1
            continue
        c = {
            "project_no": _txt(cell(row, "project_no")),
            "contract_key": _txt(cell(row, "contract_key")),
            "operator": _txt(cell(row, "operator")),
            "contract_name": _txt(cell(row, "contract_name")),
            "project_name": _txt(cell(row, "project_name")),
            "contract_no": _txt(cell(row, "contract_no")),
            "amount": _num(cell(row, "amount")) or _num(cell(row, "amount2")),
            "start_period": _period(cell(row, "start_period")),
            "end_period": _period(cell(row, "end_period")),
            "reimburse_period": _period(cell(row, "reimburse_period")),
            "prepay_period": _period(cell(row, "prepay_period")),
            "paid_amount": _num(cell(row, "paid_amount")) or 0,
            "written_off": _num(cell(row, "written_off")) or 0,
        }
        # 「已付款-未核销」不取表内数字，一律按 已付款-已核销 计算
        c["unwritten"] = round(c["paid_amount"] - c["written_off"], 2)
        # 当前批次
        condition = _txt(cell(row, "condition_text"))
        summary = _txt(cell(row, "summary_text"))
        ttype = txn_type_of(condition, summary)
        amount = _num(cell(row, "txn_amount")) or _num(cell(row, "inv_total")) \
            or _num(cell(row, "bill_amount"))
        if ttype and amount:
            j0 = cols["inv_first"]
            invoices = [x for x in (_num(v) for v in row[j0:j0 + 6]) if x]
            c["txn"] = {
                "txn_type": ttype,
                "period_text": _txt(cell(row, "period_text")),
                "amount": amount,
                "invoices": invoices,
                "invoice_total": _num(cell(row, "inv_total")),
                "bill_amount": _num(cell(row, "bill_amount")),
                "invoice_no": _txt(cell(row, "invoice_no")),
                "attach_count": int(_num(cell(row, "attach_count")) or 0) or None,
                "progress": None,
                "cum_progress": float(cell(row, "cum_progress")) if isinstance(cell(row, "cum_progress"), (int, float)) else None,
                "calc_text": _txt(cell(row, "calc_text")),
                "condition_text": condition,
                "remark_text": _txt(cell(row, "remark_text")),
                "summary_text": summary,
                "note": _txt(cell(row, "note")),
            }
            # progress 列是比例，保留原始精度
            p = cell(row, "progress")
            c["txn"]["progress"] = float(p) if isinstance(p, (int, float)) else None
        else:
            c["txn"] = None
        contracts.append(c)
    return {"contracts": contracts, "skipped": skipped}


CONTRACT_FIELDS = ["project_no", "contract_key", "operator", "contract_name",
                   "project_name", "contract_no", "amount", "start_period",
                   "end_period", "reimburse_period", "prepay_period",
                   "paid_amount", "written_off", "unwritten", "remark"]


def import_into(conn, parsed, now, source="import"):
    """把 parse() 结果写入库。返回 (合同新增, 合同更新, 批次写入)。"""
    ins = upd = txns = 0
    for c in parsed["contracts"]:
        row = conn.execute(
            "SELECT id FROM contracts WHERE contract_key=? AND COALESCE(contract_no,'')=?",
            (c["contract_key"], c["contract_no"] or "")).fetchone()
        vals = {k: c.get(k) for k in CONTRACT_FIELDS}
        if row:
            cid = row["id"] if isinstance(row, sqlite3.Row) else row[0]
            sets = ",".join(f"{k}=?" for k in CONTRACT_FIELDS if k != "remark")
            conn.execute(
                f"UPDATE contracts SET {sets},updated_at=? WHERE id=?",
                [vals[k] for k in CONTRACT_FIELDS if k != "remark"] + [now, cid])
            # 累计数已被表内数字覆盖，旧批次的「已入账」标记随之失效，
            # 一并重置为未入账（否则冲销会把累计数减成错误值）
            conn.execute("UPDATE contract_txns SET applied=0 WHERE contract_id=? AND applied=1",
                         (cid,))
            upd += 1
        else:
            cols = ",".join(CONTRACT_FIELDS)
            ph = ",".join("?" * (len(CONTRACT_FIELDS) + 1))
            cur = conn.execute(
                f"INSERT INTO contracts ({cols},updated_at) VALUES ({ph})",
                [vals[k] for k in CONTRACT_FIELDS] + [now])
            cid = cur.lastrowid
            ins += 1
        t = c.get("txn")
        if t:
            conn.execute(
                """DELETE FROM contract_txns WHERE contract_id=? AND source=?
                   AND txn_type=? AND COALESCE(period_text,'')=?""",
                (cid, source, t["txn_type"], t["period_text"] or ""))
            conn.execute(
                """INSERT INTO contract_txns
                   (contract_id,txn_type,period_text,amount,invoices,invoice_total,
                    bill_amount,invoice_no,attach_count,progress,cum_progress,
                    calc_text,condition_text,remark_text,summary_text,note,
                    applied,source,created_by,created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,?,?,?)""",
                (cid, t["txn_type"], t["period_text"], t["amount"],
                 json.dumps(t["invoices"]), t["invoice_total"], t["bill_amount"],
                 t["invoice_no"], t["attach_count"], t["progress"],
                 t["cum_progress"], t["calc_text"], t["condition_text"],
                 t["remark_text"], t["summary_text"], t["note"],
                 source, source, now))
            txns += 1
    return ins, upd, txns


if __name__ == "__main__":
    # 命令行：python contract_import.py <台账xlsx路径>
    import os
    from datetime import datetime
    if len(sys.argv) < 2:
        print("用法: python contract_import.py <集团专线&通讯卡台账汇总.xlsx>")
        sys.exit(1)
    here = os.path.dirname(os.path.abspath(__file__))
    db = os.path.join(here, "..", "data", "ledger.db")
    with open(sys.argv[1], "rb") as f:
        parsed = parse(f.read())
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    # 建表交给 app.py 的 ensure_contract_tables；这里独立跑时同样建一次
    from app import ensure_contract_tables  # noqa
    ensure_contract_tables()
    ins, upd, txns = import_into(conn, parsed,
                                 datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    conn.commit()
    conn.close()
    print(f"导入完成：合同新增 {ins}、更新 {upd}，批次 {txns}（跳过 {parsed['skipped']} 行）")
