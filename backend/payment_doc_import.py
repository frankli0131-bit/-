# -*- coding: utf-8 -*-
"""《付款说明》Word 文档（.docx）识别。

报账材料里的付款说明是固定格式的短文，例如：
    为满足集团业务需求，租用中国移动北京分公司互联网业务。合同于2025年6月签订，
    总价432922元，现需要按照合同要求报销2026年3月-2026年6月费用，费用为101864元。
    费用列支于“2024-2026集团总部互联网”，项目编号：24ZX010。

从中提取：项目编号、付款类型（报销/核销 统一为「核销」）、费用期间、本次金额，
以及项目名称、合同总价（用于与台账合同核对）。

docx 本质是 zip 包，这里直接读 word/document.xml 抽取段落文本，不依赖 python-docx。
"""
import html
import io
import re
import zipfile

# 文档用词 -> 系统付款类型（报销与核销统一为「核销」）
TYPE_MAP = {"报销": "核销", "核销": "核销", "预付": "预付", "支付": "支付"}


def docx_text(content: bytes) -> str:
    """抽取 docx 正文的段落文本。"""
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as zf:
            xml = zf.read("word/document.xml").decode("utf-8", "ignore")
    except (zipfile.BadZipFile, KeyError):
        raise ValueError("无法读取该文件：请上传 .docx 格式的付款说明"
                         "（.doc 老格式请先在 Word 里另存为 .docx）")
    paras = []
    for p in xml.split("</w:p>"):
        runs = re.findall(r"<w:t[^>]*>([^<]*)</w:t>", p)
        if runs:
            paras.append(html.unescape("".join(runs)))
    text = "\n".join(paras).strip()
    if not text:
        raise ValueError("文档没有可识别的文字内容")
    return text


def _amount(s):
    if not s:
        return None
    try:
        return round(float(re.sub(r"[,，\s]", "", s)), 2)
    except ValueError:
        return None


def parse(content: bytes) -> dict:
    """解析付款说明，返回识别结果 dict（缺失字段为 None，由调用方提示补填）。"""
    text = docx_text(content)
    # 压平空白、统一各种连接符，便于正则匹配
    flat = re.sub(r"\s+", "", text)
    flat = re.sub(r"[—–－−~～至到]", "-", flat)

    d = {"raw_text": text, "project_no": None, "project_name": None,
         "txn_type": None, "type_word": None, "period_text": None,
         "amount": None, "contract_total": None, "doc_date": None,
         "sentence": None}

    m = re.search(r"项目编号[：:]?\s*([0-9A-Za-z][0-9A-Za-z\-]+)", flat)
    if m:
        d["project_no"] = m.group(1)

    m = re.search(r"费用列支于[“\"‘']?([^”\"’'，。、]+)", flat)
    if m:
        d["project_name"] = m.group(1)

    # 关键句：现需要按照合同要求报销2026年3月-2026年6月费用，费用为101864元
    m = re.search(r"现?需要?按照合同要求(报销|核销|预付|支付)"
                  r"([0-9年月\-]*?)(?:的)?费用[，,]?费用为([\d,，.]+)元", flat)
    if m:
        d["type_word"], period, amt = m.group(1), m.group(2), m.group(3)
        d["txn_type"] = TYPE_MAP[d["type_word"]]
        d["period_text"] = period or None
        d["amount"] = _amount(amt)
        d["sentence"] = m.group(0)
    else:
        # 兜底：分别找类型、金额
        m = re.search(r"(一次性)?(报销|核销|预付|支付)", flat)
        if m:
            d["type_word"] = m.group(2)
            d["txn_type"] = TYPE_MAP[m.group(2)]
        m = re.search(r"费用为([\d,，.]+)元", flat) or re.search(r"金额[为：:]?([\d,，.]+)元", flat)
        if m:
            d["amount"] = _amount(m.group(1))

    if not d["period_text"]:
        m = re.search(r"\d{4}年\d{1,2}月-\d{4}年\d{1,2}月", flat) \
            or re.search(r"(?:报销|核销|预付|支付)(\d{4}年(?:\d{1,2}月)?)", flat)
        if m:
            d["period_text"] = m.group(1) if m.lastindex else m.group(0)

    m = re.search(r"总价(?:款)?为?([\d,，.]+)(万)?元", flat)
    if m:
        total = _amount(m.group(1))
        if total is not None and m.group(2):
            total = round(total * 10000, 2)
        d["contract_total"] = total

    # 落款日期（取最后一个 xxxx年xx月xx日）
    dates = re.findall(r"(\d{4})年(\d{1,2})月(\d{1,2})日", flat)
    if dates:
        y, mo, day = dates[-1]
        d["doc_date"] = f"{y}-{int(mo):02d}-{int(day):02d}"
    return d


if __name__ == "__main__":
    # 命令行：python payment_doc_import.py <付款说明.docx> [--commit]
    # 默认只打印识别结果；--commit 时匹配合同、登记批次并入账（更新合同进度）。
    import json
    import sys
    if len(sys.argv) < 2:
        print("用法: python payment_doc_import.py <付款说明.docx> [--commit]")
        sys.exit(1)
    with open(sys.argv[1], "rb") as f:
        parsed = parse(f.read())
    print(json.dumps({k: v for k, v in parsed.items() if k != "raw_text"},
                     ensure_ascii=False, indent=2))
    if "--commit" in sys.argv:
        import app as app_mod
        app_mod.ensure_contract_tables()
        conn = app_mod.get_conn()
        cands = conn.execute("SELECT * FROM contracts WHERE project_no=? ORDER BY id",
                             (parsed["project_no"],)).fetchall()
        if len(cands) > 1:
            cands = sorted(cands, key=lambda c: -sum(
                (2 if c["operator"] and c["operator"] in parsed["raw_text"] else 0,
                 1 if c["project_name"] and c["project_name"] in parsed["raw_text"] else 0)))
        if not cands:
            print(f"未找到项目编号 {parsed['project_no']} 对应的合同")
            sys.exit(2)
        c = cands[0]
        user = {"username": "cli", "unit": None}
        tid = app_mod._ct_register_txn(
            conn, user, c, parsed["txn_type"], parsed["period_text"],
            parsed["amount"], note=f"识别自付款说明《{sys.argv[1].split('/')[-1]}》",
            apply_now=True, source="docx", dedupe=True)
        conn.commit()
        t = conn.execute("SELECT * FROM contract_txns WHERE id=?", (tid,)).fetchone()
        conn.close()
        print(f"已登记并入账：{c['contract_key']} {t['txn_type']} "
              f"{t['period_text']} {t['amount']}元")
        for k in ("condition_text", "summary_text", "remark_text", "calc_text"):
            print(f"  {k}: {t[k]}")
