# -*- coding: utf-8 -*-
"""
OA 申请单 PDF 识别导入。

支持集团 OA（致远）打印输出的两种申请单（文字层 PDF，非扫描件）：
  - 燃气集团实名通讯卡申请单：新增 / 销号
  - 燃气集团物联网卡申请单：已报计划新装 / 未报计划新装

识别要点：
  - OA 打印的单选框：选中 = ，未选中 = （私有区字符）
  - 表格单元格内跨行文本（号码/身份证被拆成两行）需去空白拼接
  - 销号明细表可能跨页续表且不带表头，用「身份证号」正则做行锚点
"""
import io
import re

CHECKED = ""
UNCHECKED = ""

ID_RE = re.compile(r"^\d{17}[\dXx]$|^\d{15}$")
PHONE_RE = re.compile(r"^\d{8,13}$")

# 表单里的字段标签（标签单元格 → 取下一个非空单元格为值）
LABELS = ["申请单位", "申请部门", "申请人", "联系电话", "运营商", "资费套餐",
          "网络制式", "APN", "项目编号", "业务场景", "卡数量"]
# 这些标签的值是「注：…」提示行 + 真实内容，需要去掉提示行
BLOCK_LABELS = ["申请事由", "访问系统"]

RN_CATEGORIES = ["新增", "变更", "停机保号", "恢复使用", "销号"]
IOT_CATEGORIES = ["已报计划新装", "未报计划新装", "变更", "停机保号", "恢复使用", "销号"]


def _clean(v):
    if v is None:
        return None
    t = str(v).replace("\n", "").strip()
    return t or None


def _joined(v):
    """跨行数字类字段：去掉所有空白后拼接。"""
    if v is None:
        return None
    t = re.sub(r"\s+", "", str(v))
    return t or None


def _pick_checked(text, options):
    """从含 / 的文本中找出选中的选项。"""
    if not text:
        return None
    flat = re.sub(r"\s+", "", text)
    for i, ch in enumerate(flat):
        if ch == CHECKED:
            rest = flat[i + 1:]
            best = None
            for op in options:
                if rest.startswith(op) and (best is None or len(op) > len(best)):
                    best = op
            if best:
                return best
    return None


def _strip_note(text):
    """去掉「注：…」提示行和勾选行，保留真实填写内容。"""
    if not text:
        return None
    lines = []
    for ln in str(text).split("\n"):
        ln = ln.strip()
        if not ln or ln.startswith("注：") or ln.startswith("注:"):
            continue
        if CHECKED in ln or UNCHECKED in ln:
            continue
        lines.append(ln)
    return "\n".join(lines) or None


def parse_pdf(content: bytes):
    """解析申请单 PDF。返回：
    {doc_type: 'realname'|'iot', category, fields{label:value},
     access_selected, access_text, reason, rows[{...}] }
    """
    try:
        import pdfplumber
    except ImportError:
        raise ValueError("服务器缺少 pdfplumber 库：pip install pdfplumber")

    with pdfplumber.open(io.BytesIO(content)) as pdf:
        full_text = pdf.pages[0].extract_text() or ""
        all_tables = []
        for page in pdf.pages:
            for tb in (page.extract_tables() or []):
                all_tables.append(tb)

    if "实名通讯卡申请单" in full_text:
        doc_type, categories = "realname", RN_CATEGORIES
    elif "物联网卡申请单" in full_text:
        doc_type, categories = "iot", IOT_CATEGORIES
    else:
        raise ValueError("无法识别该 PDF：不是「实名通讯卡申请单」或「物联网卡申请单」的 OA 打印件。"
                         "若是扫描件（图片型 PDF）暂不支持，请上传 OA 直接打印/导出的 PDF。")

    # ---------- 1. 标签-值扫描（扁平化所有单元格） ----------
    fields, reason, access_text, access_sel, category = {}, None, None, None, None
    for tb in all_tables:
        for row in tb:
            cells = [c for c in row if c is not None]
            for i, c in enumerate(cells):
                key = _clean(c)
                if key in LABELS and key not in fields:
                    for nxt in cells[i + 1:]:
                        v = _clean(nxt)
                        if v and v not in LABELS:
                            fields[key] = v
                            break
                        if v in LABELS:
                            break
                elif key == "申请类别" or (key and "申请类别" in key):
                    for nxt in cells[i:]:
                        if nxt and (CHECKED in str(nxt) or UNCHECKED in str(nxt)):
                            category = category or _pick_checked(str(nxt), categories)
                            break
                elif key and key.startswith("申请事由") is False and "申请事由" in (key or ""):
                    pass
            # 申请事由 / 访问系统（值可能和标签同格或在后格）
            for i, c in enumerate(cells):
                key = _clean(c)
                if key == "申请事由" and reason is None:
                    for nxt in cells[i + 1:]:
                        t = _strip_note(nxt)
                        if t:
                            reason = t
                            break
                if key == "访问系统" and access_text is None:
                    for nxt in cells[i + 1:]:
                        if nxt and (CHECKED in str(nxt) or UNCHECKED in str(nxt)):
                            access_sel = _pick_checked(str(nxt),
                                ["客户服务类+生产运营类", "客户服务类", "生产运营类", "不访问内网系统"])
                            access_text = _strip_note(nxt)
                            break

    # ---------- 2. 实名卡明细行（身份证号做锚点，兼容跨页续表） ----------
    rows = []
    if doc_type == "realname":
        for tb in all_tables:
            for row in tb:
                cells = [_clean(c) for c in row if _clean(c)]
                if not cells:
                    continue
                anchor = next((i for i, c in enumerate(cells) if ID_RE.match(_joined(c) or "")), None)
                if anchor is None:
                    continue
                rec = {"id_card": _joined(cells[anchor])}
                before = cells[:anchor]
                # 身份证之前：[卡号?, 使用人]
                if len(before) >= 2 and PHONE_RE.match(_joined(before[-2]) or ""):
                    rec["phone"] = _joined(before[-2])
                    rec["user_name"] = before[-1]
                elif before:
                    rec["user_name"] = before[-1]
                after = cells[anchor + 1:]
                # 之后依次：现单位/部门, 职务, 业务场景, 是否配发(是/否), [设备型号, 设备编号, 设备地点]?, 连续性(高/中/低)
                if after and after[-1] in ("高", "中", "低"):
                    rec["continuity"] = after.pop()
                if after:
                    rec["user_unit"] = after.pop(0)
                if after:
                    rec["position"] = after.pop(0)
                if after:
                    rec["business_scene"] = after.pop(0)
                if after and after[0] in ("是", "否"):
                    after.pop(0)
                # 剩余 0~3 个：依次为 绑定设备型号 / 编号 / 地点
                if after:
                    rec["device_model"] = after.pop(0)
                if after:
                    rec["device_no"] = _joined(after.pop(0))
                if after:
                    rec["device_location"] = after.pop(0)
                rows.append(rec)

    return {"doc_type": doc_type, "category": category, "fields": fields,
            "reason": reason, "access_selected": access_sel,
            "access_text": access_text, "rows": rows}


def map_unit(pdf_unit, known_units):
    """把 PDF 里的申请单位（如「第一分公司」）映射到台账主管单位（如「一分公司」）。"""
    if not pdf_unit:
        return None
    core = re.sub(r"^(北京)?(市)?(燃气)?(集团)?第?", "", pdf_unit)
    core = re.sub(r"(分)?公司$", "", core)
    best = None
    for u in known_units:
        ucore = re.sub(r"^第?", "", u)
        ucore = re.sub(r"(分)?公司$", "", ucore)
        if ucore and (ucore == core or ucore in pdf_unit or core == ucore):
            if best is None or len(ucore) > len(best[1]):
                best = (u, ucore)
    return best[0] if best else pdf_unit
