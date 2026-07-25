# -*- coding: utf-8 -*-
"""《集团专线&通讯卡台账汇总》——「资产统计」sheet 解析与导入。

一行 = 一条资产明细（某合同下某类别的一种规格）。用于按「所属合同 + 类别」
汇总出续建项目的月费用 O = Σ 数量 × (实际单价 若空则基础单价)。

导入语义：整表替换——先删掉本次文件里出现过的所有 contract_key 的旧 assets，
再插入新行（重复导入同一文件不会翻倍），并按 project_no/contract_key upsert
projects / contracts 壳记录（不覆盖已有的年度预算、合同金额等人工值）。
"""
import io
import re

SHEET_NAME = "资产统计"

# 固定列号（0 起）与《资产统计》页一致；有列名时按名字校正
COLS = {
    "operator": 0, "project_no": 1, "contract_key": 2, "category": 3,
    "spec": 4, "qty": 5, "base_price": 6, "actual_price": 7,
    "apply_unit": 10, "usage": 11, "device": 12, "system": 13, "remark": 14,
}
NAMED = {
    "运营商": "operator", "项目编号": "project_no", "所属合同": "contract_key",
    "类别": "category", "数量": "qty", "申请单位": "apply_unit", "用途": "usage",
    "使用设备/人员": "device", "所属系统名称": "system", "备注": "remark",
}


def _num(v):
    if v in (None, ""):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        s = re.sub(r"[,，\s]", "", str(v))
        try:
            return float(s)
        except ValueError:
            return None


def _txt(v):
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def _resolve_cols(header):
    cols = dict(COLS)
    for idx, name in enumerate(header):
        key = NAMED.get(str(name).strip() if name is not None else "")
        if key:
            cols[key] = idx
    # 基础/实际单价按表头名单独校正（列名带单位）
    for idx, name in enumerate(header):
        n = str(name or "")
        if "基础单价" in n:
            cols["base_price"] = idx
        elif "实际单价" in n:
            cols["actual_price"] = idx
    return cols


def parse(content: bytes) -> dict:
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(content), data_only=True, read_only=True)
    if SHEET_NAME not in wb.sheetnames:
        raise ValueError(f"未找到「{SHEET_NAME}」页；请上传含该页的 xlsx")
    ws = wb[SHEET_NAME]
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        raise ValueError("「资产统计」页为空")
    header = rows[0]
    cols = _resolve_cols(header)

    def cell(row, key):
        i = cols.get(key)
        return row[i] if i is not None and i < len(row) else None

    assets = []
    for row in rows[1:]:
        ck = _txt(cell(row, "contract_key"))
        cat = _txt(cell(row, "category"))
        if not ck or not cat:
            continue
        qty = _num(cell(row, "qty"))
        base = _num(cell(row, "base_price"))
        actual = _num(cell(row, "actual_price"))
        unit = actual if actual is not None else base
        line_fee = round((qty or 0) * (unit or 0), 2)
        assets.append({
            "operator": _txt(cell(row, "operator")),
            "project_no": _txt(cell(row, "project_no")),
            "contract_key": ck, "category": cat,
            "spec": _txt(cell(row, "spec")), "qty": qty,
            "base_price": base, "actual_price": actual, "line_fee": line_fee,
            "apply_unit": _txt(cell(row, "apply_unit")), "usage": _txt(cell(row, "usage")),
            "device": _txt(cell(row, "device")), "system": _txt(cell(row, "system")),
            "remark": _txt(cell(row, "remark")),
        })
    wb.close()
    if not assets:
        raise ValueError("「资产统计」页未解析到任何资产明细行")
    return {"assets": assets, "count": len(assets)}


def import_into(conn, parsed, now):
    """整表替换导入，返回 (插入行数, 覆盖的合同数, 新建 projects 数)。"""
    assets = parsed["assets"]
    keys = sorted({a["contract_key"] for a in assets})
    # 先删这些合同的旧资产
    conn.executemany("DELETE FROM assets WHERE contract_key=?", [(k,) for k in keys])
    conn.executemany(
        """INSERT INTO assets
           (operator, project_no, contract_key, category, spec, qty, base_price,
            actual_price, line_fee, apply_unit, usage, device, system, remark, imported_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        [(a["operator"], a["project_no"], a["contract_key"], a["category"], a["spec"],
          a["qty"], a["base_price"], a["actual_price"], a["line_fee"], a["apply_unit"],
          a["usage"], a["device"], a["system"], a["remark"], now) for a in assets])
    # upsert projects 壳（不覆盖已有年度预算等）
    new_proj = 0
    for pno in sorted({a["project_no"] for a in assets if a["project_no"]}):
        cur = conn.execute("SELECT 1 FROM projects WHERE project_no=?", (pno,)).fetchone()
        if not cur:
            conn.execute(
                "INSERT INTO projects (project_no, updated_at) VALUES (?,?)", (pno, now))
            new_proj += 1
    return len(assets), len(keys), new_proj
