# -*- coding: utf-8 -*-
"""月度申报导出 —— 沿用 Excel《集团专线&通讯卡台账汇总》7月/8月 sheet 版式。

版式要点（与原表一致）：
- 单 sheet，标题「信息化专线项目」跨表头宽度合并、灰底加粗；
- 表头：项目编号 / 项目名称 / X月申请费用（若干个月列），宋体加粗、浅灰底；
- 金额单位万元（元 ÷ 10000，保留 2 位）；
- 每个项目的金额按其 apply_month 落到对应「X月申请费用」列。

原表把项目横向拆成 4 个列块只是为了排版塞下更多项目；这里改为单列块纵向列出，
功能等价、更清晰。
"""
import io


def _norm_period(p):
    s = "".join(ch for ch in str(p or "") if ch.isdigit())
    return int(s[:6]) if len(s) >= 6 else None


def _next_month(ym):
    y, m = ym // 100, ym % 100
    return (y + 1) * 100 + 1 if m == 12 else y * 100 + (m + 1)


def _month_columns(report_period, items):
    """确定月份子列：报账期起连续 3 个月，并入项目实际用到的月份，去重排序。"""
    base = _norm_period(report_period)
    months = set()
    if base:
        m = base
        for _ in range(3):
            months.add(m); m = _next_month(m)
    for it in items:
        mm = _norm_period(it.get("apply_month"))
        if mm:
            months.add(mm)
    if not months:
        months.add(base or 0)
    return sorted(months)


def build_workbook(report_period, items):
    """items: [{project_no, project_name, amount(元), apply_month(YYYYMM)}]. 返回 BytesIO。"""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter

    months = _month_columns(report_period, items)
    # 列布局：A=项目编号 B=项目名称 C..=各月申请费用
    headers = ["项目编号", "项目名称"] + [f"{m % 100}月申请费用" for m in months]
    ncol = len(headers)

    wb = Workbook()
    ws = wb.active
    ws.title = f"{_norm_period(report_period) % 100 if _norm_period(report_period) else ''}月"

    thin = Side(style="thin", color="BFBFBF")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    title_fill = PatternFill("solid", start_color="D9D9D9")
    head_fill = PatternFill("solid", start_color="D0CECE")
    bold = Font(name="宋体", size=11, bold=True)
    normal = Font(name="宋体", size=11)
    center = Alignment(horizontal="center", vertical="center", wrap_text=True)
    left = Alignment(horizontal="left", vertical="center", wrap_text=True)

    # 第1行：标题合并
    ws.cell(1, 1, "信息化专线项目")
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=ncol)
    for c in range(1, ncol + 1):
        cell = ws.cell(1, c)
        cell.font = bold; cell.fill = title_fill; cell.alignment = center
        cell.border = border

    # 第2行：表头
    for c, h in enumerate(headers, start=1):
        cell = ws.cell(2, c, h)
        cell.font = bold; cell.fill = head_fill; cell.alignment = center
        cell.border = border

    month_col = {m: 3 + i for i, m in enumerate(months)}
    r = 3
    for it in items:
        ws.cell(r, 1, it["project_no"]).alignment = center
        ws.cell(r, 2, it.get("project_name") or "").alignment = left
        mm = _norm_period(it.get("apply_month")) or months[0]
        col = month_col.get(mm, 3)
        wan = round((it.get("amount") or 0) / 10000, 2)
        ws.cell(r, col, wan).alignment = center
        for c in range(1, ncol + 1):
            cell = ws.cell(r, c)
            cell.font = normal
            cell.border = border
            if cell.alignment is None or not cell.alignment.horizontal:
                cell.alignment = center
        r += 1

    ws.column_dimensions["A"].width = 12
    ws.column_dimensions["B"].width = 42
    for i in range(len(months)):
        ws.column_dimensions[get_column_letter(3 + i)].width = 14
    ws.freeze_panes = "A3"

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf
