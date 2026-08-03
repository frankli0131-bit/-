# -*- coding: utf-8 -*-
"""开卡后「手机号明细表」解析——用于给"待开卡"实名卡批量补号。

表格式不固定（各运营商/各批次列不一样），因此按「表头别名」定位列，并对
"要写入的号码列"做智能识别（可能存在 旧号/新号 两列 11 位号码，默认选新号、
前端可改）。解析结果交给匹配逻辑（app.py）去对应"待开卡"的卡。

只解析、不落库；不猜"哪张卡"——匹配与人工确认在上层完成。
"""
import io
import re

# 字段 -> 表头关键词（按顺序优先匹配）
ALIASES = {
    "name": ["使用人", "姓名", "用户名", "使用人员", "持卡人"],
    "id_card": ["身份证号", "身份证", "证件号"],
    "unit": ["单位部门", "使用单位", "所属单位", "单位", "部门"],
    "business_scene": ["业务场景", "使用场景", "申请事由", "用途"],
    "device_model": ["绑定设备型号", "设备型号", "型号"],
    "device_no": ["绑定身背编号", "绑定设备编号", "设备编号", "身背编号", "设备sn", "sn"],
    "activated": ["是否激活", "激活状态", "开卡状态"],
}
# 号码列候选的表头关键词（用于识别/排序，真正判定还看值是否 11 位手机号）
PHONE_HEADER = ["手机号", "号码", "新号码", "联通卡号", "移动卡号", "电信卡号", "卡号", "msisdn", "服务号码"]
MOBILE_RE = re.compile(r"^1[3-9]\d{9}$")
FULLWIDTH_DIGITS = str.maketrans("０１２３４５６７８９＋", "0123456789+")


def _txt(v):
    if v is None:
        return None
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    s = str(v).strip()
    return s or None


def clean_phone(v):
    s = _txt(v)
    if not s:
        return None
    s = s.translate(FULLWIDTH_DIGITS)
    s = re.sub(r"[\s\-（）()]", "", s)
    if s.startswith("+86"):
        s = s[3:]
    elif s.startswith("0086"):
        s = s[4:]
    elif s.startswith("86") and len(s) == 13:
        s = s[2:]
    return s if MOBILE_RE.match(s) else None


def phone_error(v):
    raw = _txt(v)
    if not raw:
        return None
    return None if clean_phone(raw) else "手机号格式不正确（应为11位且以1开头）"


def clean_id(v):
    s = _txt(v)
    if not s:
        return None
    s = re.sub(r"\s", "", s).upper()
    return s or None


def _norm_header(v):
    return re.sub(r"[\s（）()]", "", str(v or "")).lower()


def _phone_rank(header):
    """号码列表头优先级：手机号/新号码 > 联通/移动卡号 > 卡号 > 电信卡号。"""
    h = _norm_header(header)
    if "手机" in h or "新号" in h or ("号码" in h and "卡号" not in h):
        return 100
    if "联通卡号" in h or "移动卡号" in h:
        return 60
    if "卡号" in h and "电信" not in h:
        return 40
    if "电信" in h:
        return 10
    return 20


def _find_header_row(rows):
    """在前若干行里找表头行：能同时定位到 使用人 和 身份证 的那一行。"""
    for i, row in enumerate(rows[:6]):
        norm = [_norm_header(c) for c in row]
        has_name = any(any(k in n for k in map(_norm_header, ALIASES["name"])) for n in norm)
        has_id = any("身份证" in n for n in norm)
        if has_name and has_id:
            return i
    return 0


def parse(content: bytes, phone_col=None) -> dict:
    """phone_col 传入有效列号时，强制用该列作为"要写入的号码列"（覆盖智能识别）。"""
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(content), data_only=True)
    # 选数据最多的那张 sheet
    ws = max(wb.worksheets, key=lambda s: s.max_row * s.max_column)
    grid = [[c for c in r] for r in ws.iter_rows(values_only=True)]
    if not grid:
        raise ValueError("表格为空")
    hr = _find_header_row(grid)
    header = grid[hr]
    ncol = len(header)

    # 按别名定位列
    colmap = {}
    for key, kws in ALIASES.items():
        for ci in range(ncol):
            h = _norm_header(header[ci])
            if h and any(_norm_header(kw) in h for kw in kws):
                colmap[key] = ci
                break

    data = grid[hr + 1:]

    # 号码候选列：优先识别明确的号码表头，同时保留“多数值为手机号”的兼容识别。
    header_cands = []
    for ci in range(ncol):
        h = _norm_header(header[ci])
        if h and any(_norm_header(key) in h for key in PHONE_HEADER):
            header_cands.append(ci)
    phone_cands = list(header_cands)
    for ci in range(ncol):
        vals = [clean_phone(r[ci]) for r in data if ci < len(r)]
        good = [v for v in vals if v]
        nonempty = [r[ci] for r in data if ci < len(r) and r[ci] not in (None, "")]
        if good and len(good) >= max(1, len(nonempty) * 0.5):
            if ci not in phone_cands:
                phone_cands.append(ci)
    if not phone_cands:
        raise ValueError("未找到任何「手机号/卡号」列（11 位号码）")
    if isinstance(phone_col, int) and 0 <= phone_col < ncol:
        chosen_col = phone_col
    else:
        chosen_col = max(phone_cands, key=lambda ci: _phone_rank(header[ci]))
    phone_col = chosen_col

    def cell(r, ci):
        return r[ci] if ci is not None and ci < len(r) else None

    rows = []
    for excel_row, r in enumerate(data, hr + 2):
        name = _txt(cell(r, colmap.get("name")))
        phone_raw = _txt(cell(r, phone_col))
        phone = clean_phone(phone_raw)
        idc = clean_id(cell(r, colmap.get("id_card")))
        # 整行皆空跳过
        if not any([name, phone_raw, idc]):
            continue
        act = _txt(cell(r, colmap.get("activated")))
        rows.append({
            "row": excel_row, "name": name, "phone": phone, "phone_raw": phone_raw,
            "phone_error": phone_error(phone_raw), "id_card": idc,
            "unit": _txt(cell(r, colmap.get("unit"))),
            "business_scene": _txt(cell(r, colmap.get("business_scene"))),
            "device_model": _txt(cell(r, colmap.get("device_model"))),
            "device_no": _txt(cell(r, colmap.get("device_no"))),
            "activated": bool(act and ("已激活" in act or act in ("是", "已开卡", "已激活"))),
        })
    wb.close()
    return {
        "sheet": ws.title,
        "columns": [_txt(h) for h in header],
        "phone_col": phone_col,
        "phone_candidates": phone_cands,
        "colmap": colmap,
        "rows": rows,
    }
