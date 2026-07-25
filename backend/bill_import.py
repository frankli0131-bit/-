# -*- coding: utf-8 -*-
"""
运营商账单多模板导入引擎。

设计目标：各运营商导出的账单格式不一（表头名称、行位置、文件格式都可能不同），
导入时自动完成三件事：
  1. 识别文件格式：xlsx / 老版 xls（运营商常把 .xls 内容命名成 .xlsx）/ csv
  2. 在前若干行里定位表头行，用「别名词典」把各家表头映射到统一字段
  3. 按映射到的字段自动分类：
     - 号码账单（每号码每月一行，如实名卡账单）→ bills 表
     - 账户账单（每运营商账户每月一行，物联网卡平台导出）→ account_bills 表

新增运营商模板时，通常只需往 NUMBER_ALIASES / ACCOUNT_ALIASES 里补充表头别名。
"""
import csv
import io
import re

# ---------------------------------------------------------------- 别名词典
# 统一字段 -> 可能出现的表头写法（匹配时做了归一化：去空格、全角转半角、去括号内容）

NUMBER_ALIASES = {
    "phone":       ["服务号码", "电话号", "电话号码", "手机号", "手机号码", "号码", "MSISDN", "接入号"],
    "period":      ["账期", "计费周期", "账单月份", "账务月份", "月份", "账单周期"],
    "package_fee": ["套餐及固定费", "套餐及固定费用", "套餐费", "月租费", "月基本费", "基础费用", "固定费"],
    "voice_over":  ["套餐外语音通信费", "套餐外语音", "套餐外通话费", "语音通信费", "通话费", "语音费"],
    "data_over":   ["套餐外上网费", "套餐外流量费", "套餐外上网", "上网费", "流量费"],
    "sms_over":    ["套餐外短彩信费", "套餐外短信费", "短彩信费", "短信费", "短彩信"],
    "total":       ["合计", "总费用", "费用合计", "当月费用", "应收金额", "消费金额", "总计"],
    "over_fee":    ["超套费用", "超出费用", "套外费用合计"],
    "over_ratio":  ["超套比例", "超出比例"],
    "company":     ["公司", "单位", "归属单位", "使用单位"],
    "over_type":   ["超套类型", "超出类型"],
}

ACCOUNT_ALIASES = {
    "account_id":      ["账户ID", "账户编号"],
    "account_name":    ["账户名", "账户名称", "客户名称", "单位名称"],
    "carrier_account": ["运营商账户ID", "运营商账户", "集团账号"],
    "period":          ["计费周期", "账期", "账单月份", "月份"],
    "devices":         ["设备", "设备数", "设备数量", "卡数", "卡片数量", "号码数"],
    "total":           ["总费用", "合计", "费用合计", "应收金额"],
    "data_mb":         ["流量", "流量MB", "总流量", "使用流量"],
    "sms_count":       ["短信总量", "短信条数", "短信量"],
    "voice_dur":       ["通话时长"],
    "data_fee":        ["流量总费用", "流量费用", "流量费"],
    "sms_fee":         ["短信总费用", "短信费用", "短信费"],
    "voice_fee":       ["通话总费用", "通话费用", "语音费用"],
    "custom_fee":      ["行业定制服务费", "定制服务费"],
    "adjust_fee":      ["调账总费用", "调账费用", "调账"],
    "contract_fee":    ["签约总费用", "签约费用"],
    "conn_fee":        ["连接运营费", "连接费"],
    "other_fee":       ["其他费用", "其它费用"],
}

# 判定为账单表头行所需的最少命中字段数
MIN_HEADER_HITS = 3


def _norm(s):
    """表头归一化：去空白、全角转半角、去括号及其内容、统一大写。"""
    if s is None:
        return ""
    s = str(s).strip()
    table = str.maketrans("（）：；，０１２３４５６７８９ＭＢ", "():;,0123456789MB")
    s = s.translate(table)
    s = re.sub(r"[(（][^)）]*[)）]", "", s)      # 去括号注释，如 流量（MB）→ 流量
    s = re.sub(r"\s+", "", s)
    return s.upper()


def _build_lookup(aliases):
    lk = {}
    for field, names in aliases.items():
        for n in names:
            lk[_norm(n)] = field
    return lk

NUMBER_LOOKUP = _build_lookup(NUMBER_ALIASES)
ACCOUNT_LOOKUP = _build_lookup(ACCOUNT_ALIASES)


# ---------------------------------------------------------------- 读文件

def load_rows(filename, content: bytes, max_rows=200000):
    """按真实格式读出二维数组。返回 (rows, format_name)。"""
    head = content[:8]
    # xlsx（zip 头）
    if head[:4] == b"PK\x03\x04":
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(content), data_only=True, read_only=True)
        ws = wb.worksheets[0]
        rows = []
        for i, row in enumerate(ws.iter_rows(values_only=True)):
            rows.append(list(row))
            if i >= max_rows:
                break
        wb.close()
        return rows, "xlsx"
    # 老版 xls（OLE2 头）—— 运营商平台常见，即使扩展名是 .xlsx
    if head[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        try:
            import xlrd
        except ImportError:
            raise ValueError("该文件是老版 xls 格式，服务器缺少 xlrd 库：pip install xlrd")
        wb = xlrd.open_workbook(file_contents=content)
        ws = wb.sheets()[0]
        return [[ws.cell_value(r, c) for c in range(ws.ncols)]
                for r in range(min(ws.nrows, max_rows))], "xls"
    # 其余按文本 csv 处理（含制表符分隔）
    text = None
    for enc in ("utf-8-sig", "gbk", "utf-8"):
        try:
            text = content.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise ValueError("无法识别的文件格式（支持 xlsx / xls / csv）")
    delim = "\t" if text.count("\t") > text.count(",") else ","
    return [row for row in csv.reader(io.StringIO(text), delimiter=delim)], "csv"


# ---------------------------------------------------------------- 表头定位与映射

def detect(rows):
    """在前 20 行内找表头行并映射字段。
    返回 dict: kind(number/account), header_row, mapping{col_idx:field},
               header_names{col_idx:原表头}, unmapped[原表头]
    """
    best = None
    for ridx in range(min(20, len(rows))):
        row = rows[ridx]
        for kind, lookup in (("number", NUMBER_LOOKUP), ("account", ACCOUNT_LOOKUP)):
            mapping, names = {}, {}
            for c, cell in enumerate(row):
                key = _norm(cell)
                if not key:
                    continue
                names[c] = str(cell).strip()
                if key in lookup and lookup[key] not in mapping.values():
                    mapping[c] = lookup[key]
            # 主键字段必须在场
            need = "phone" if kind == "number" else "period"
            hits = len(mapping)
            if hits >= MIN_HEADER_HITS and need in mapping.values():
                score = hits + (ridx == 0) * 0.5
                if best is None or score > best["score"]:
                    best = {"kind": kind, "header_row": ridx, "mapping": mapping,
                            "names": names, "score": score}
        if best and best["score"] >= 6:
            break
    if not best:
        raise ValueError("未能识别账单表头。请确认文件里含有「服务号码/账期」或「账户ID/计费周期」等列，"
                         "或联系管理员补充模板别名。")
    unmapped = [v for c, v in best["names"].items() if c not in best["mapping"]]
    return {"kind": best["kind"], "header_row": best["header_row"],
            "mapping": best["mapping"], "unmapped": unmapped,
            "mapped_names": {best["mapping"][c]: best["names"].get(c, "")
                             for c in best["mapping"]}}


# ---------------------------------------------------------------- 数据行解析

def _num(v):
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    t = str(v).strip().replace(",", "").replace("￥", "").replace("元", "")
    if t in ("", "-", "—"):
        return None
    try:
        return float(t)
    except ValueError:
        return None


def _period(v):
    """账期归一化为 YYYYMM 字符串。兼容 202606 / 202606.0 / 2026-06 / 2026年6月。"""
    if v is None:
        return None
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    t = str(v).strip()
    m = re.search(r"(20\d{2})[-年/.]?(\d{1,2})", t)
    if m:
        return f"{m.group(1)}{int(m.group(2)):02d}"
    d = re.sub(r"\D", "", t)
    return d[:6] if len(d) >= 6 else None


def _phone(v):
    if v is None:
        return None
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    d = re.sub(r"\D", "", str(v))
    return d or None


def parse(filename, content):
    """完整解析。返回 {kind, format, mapping, unmapped, rows, periods, skipped}"""
    raw, fmt = load_rows(filename, content)
    det = detect(raw)
    mapping = det["mapping"]
    out, skipped, periods = [], 0, set()
    for row in raw[det["header_row"] + 1:]:
        rec = {}
        for c, field in mapping.items():
            rec[field] = row[c] if c < len(row) else None
        if det["kind"] == "number":
            rec["phone"] = _phone(rec.get("phone"))
            rec["period"] = _period(rec.get("period"))
            if not rec["phone"] or not rec["period"]:
                skipped += 1
                continue
            for f in ("package_fee", "voice_over", "data_over", "sms_over",
                      "total", "over_fee", "over_ratio"):
                rec[f] = _num(rec.get(f))
            # 派生：合计/超套费用/比例/严重超套/超套类型
            parts = [rec.get("voice_over"), rec.get("data_over"), rec.get("sms_over")]
            if rec.get("total") is None:
                rec["total"] = sum(x for x in ([rec.get("package_fee")] + parts) if x)
            if rec.get("over_fee") is None:
                rec["over_fee"] = round(sum(x for x in parts if x), 2)
            pf = rec.get("package_fee")
            if rec.get("over_ratio") is None:
                rec["over_ratio"] = round(rec["over_fee"] / pf, 4) if pf else None
            rec["severe_over"] = 1 if (rec["over_ratio"] or 0) >= 1 else 0
            if not rec.get("over_type"):
                t = [cn for v, cn in zip(parts, ("通话", "流量", "短信")) if (v or 0) > 0]
                rec["over_type"] = "+".join(t) if t else None
        else:
            rec["period"] = _period(rec.get("period"))
            if not rec["period"]:
                skipped += 1
                continue
            for f in ("devices", "total", "data_mb", "sms_count", "data_fee", "sms_fee",
                      "voice_fee", "custom_fee", "adjust_fee", "contract_fee",
                      "conn_fee", "other_fee"):
                rec[f] = _num(rec.get(f))
            for f in ("account_id", "account_name", "carrier_account", "voice_dur"):
                v = rec.get(f)
                rec[f] = str(v).strip() if v not in (None, "") else None
            if not (rec.get("account_id") or rec.get("carrier_account")):
                skipped += 1
                continue
        periods.add(rec["period"])
        out.append(rec)
    return {"kind": det["kind"], "format": fmt, "mapping": det["mapped_names"],
            "unmapped": det["unmapped"], "rows": out,
            "periods": sorted(periods), "skipped": skipped}
