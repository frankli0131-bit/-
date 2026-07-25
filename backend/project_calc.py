# -*- coding: utf-8 -*-
"""续建项目预算台账 —— 纯计算逻辑（无数据库副作用）。

完全照搬 Excel《集团专线&通讯卡台账汇总》续建项目页的列公式：

  月费用 O        = Σ 资产统计(数量 × 实际单价?:基础单价) 按 所属合同+类别
  剩余付款月份 G   = 合同截止月份 − 预付账期
  剩余待核销月份 I = 预付账期 − 报销账期
  未核销 H        = 已付款 − 已核销（合同派生值）
  剩余待核销金额 Q = H − O × I
  预计剩余付款总额 R = G × O + 付款总额修正P − Q

项目级（按 project_no 汇总名下所有合同行）：
  月费用 W = Σ O   预计剩余付款总额 Z = Σ R
  年度预算剩余 AD = 年度预算 − 年度已付款
  预算差额 AE = AD − Z
"""
import re

CATEGORIES = ["专线", "物联网卡", "实名制卡", "服务类", "其他"]


def _norm_period(p):
    """把 202608 / '202608' / '2026-08' 之类统一成 int YYYYMM；无效返回 None。"""
    if p is None:
        return None
    s = re.sub(r"\D", "", str(p))
    if len(s) < 6:
        return None
    try:
        v = int(s[:6])
    except ValueError:
        return None
    return v if 1 <= v % 100 <= 12 else None


def period_diff(a, b):
    """YYYYMM 相差月数 a−b；任一无效返回 None。"""
    a, b = _norm_period(a), _norm_period(b)
    if a is None or b is None:
        return None
    return (a // 100 - b // 100) * 12 + (a % 100 - b % 100)


def parse_end_period(text):
    """从费用期间文本解析末月 → YYYYMM(int)。

    支持 '2026年5月-2026年8月'、'2026年8月'、'2026.5-2026.8'、'202605-202608' 等，
    取文本里出现的最后一个「年月」。解析不出返回 None。
    """
    if not text:
        return None
    s = str(text)
    # 优先匹配 YYYY年M月
    ym = re.findall(r"(\d{4})\s*年\s*(\d{1,2})\s*月", s)
    if ym:
        y, m = ym[-1]
        return _norm_period(f"{int(y):04d}{int(m):02d}")
    # 其次 YYYY.M / YYYY-MM / YYYYMM
    ym = re.findall(r"(\d{4})[.\-/]?(\d{1,2})(?!\d)", s)
    if ym:
        y, m = ym[-1]
        return _norm_period(f"{int(y):04d}{int(m):02d}")
    return None


def line_metrics(contract, monthly_fee):
    """单条合同行的续建项目指标。

    contract: dict/Row，需含 end_period, prepay_period, reimburse_period,
              unwritten, payment_adjust。
    monthly_fee: 该合同月费用 O（元）。
    返回 dict：O, G, I, H, Q, R, missing_period。
    """
    O = round(float(monthly_fee or 0), 2)
    G = period_diff(contract["end_period"], contract["prepay_period"])
    I = period_diff(contract["prepay_period"], contract["reimburse_period"])
    H = round(float(contract["unwritten"] or 0), 2)
    P = round(float((contract["payment_adjust"] if "payment_adjust" in contract.keys()
                     else 0) or 0), 2)
    missing = G is None or I is None
    g, i = (G or 0), (I or 0)
    Q = round(H - O * i, 2)
    R = round(g * O + P - Q, 2)
    # 剩余应付款：按预付进度还需付的钱 = 剩余付款月份×月费用 + 修正（不掺核销时序修正 −Q）。
    # 预付账期到达合同截止(G<=0) → 剩余应付=0 → 该合同已付清。用于月度申报是否还需申报。
    payable = round(max(0.0, g * O + P), 2)
    return {"O": O, "G": G, "I": I, "H": H, "P": P, "Q": Q, "R": R,
            "payable": payable, "missing_period": missing}


def project_metrics(lines, annual_budget=None, year_paid=0):
    """项目级汇总。lines: line_metrics 结果列表。

    payable（剩余应付款）为主口径：Σ max(0, G×O+P)，用于页面展示与月度申报默认值；
    fully_paid 为 True 表示预付账期均已到合同截止（剩余应付=0）→ 月度申报可移出。
    Z 保留 Excel 原口径（含 −Q）备用。
    """
    W = round(sum(l["O"] for l in lines), 2)
    Z = round(sum(l["R"] for l in lines), 2)
    payable = round(sum(l["payable"] for l in lines), 2)
    missing = any(l["missing_period"] for l in lines)
    fully_paid = bool(lines) and payable <= 0.005 and not missing
    AD = None
    AE = None
    if annual_budget is not None:
        AD = round(float(annual_budget) - float(year_paid or 0), 2)
        AE = round(AD - payable, 2)
    return {"W": W, "Z": Z, "payable": payable, "fully_paid": fully_paid,
            "AD": AD, "AE": AE, "missing_period": missing}


# --------------------------------------------------------------- 自测（金标准回归）
if __name__ == "__main__":
    def C(end, prepay, reimb, unwritten, adjust=0):
        return {"end_period": end, "prepay_period": prepay, "reimburse_period": reimb,
                "unwritten": unwritten, "payment_adjust": adjust,
                # 让 "payment_adjust" in x.keys() 成立
                "keys": lambda: ["payment_adjust"]}

    class D(dict):
        def keys(self):
            return super().keys()

    cases = [
        ("24ZX008", D(end_period="202608", prepay_period="202604", reimburse_period="202602",
                      unwritten=68321.70, payment_adjust=0), 33807.4,
         {"G": 4, "I": 2, "Q": 706.90, "R": 134522.70}),
        ("24ZX009", D(end_period="202608", prepay_period="202605", reimburse_period="202601",
                      unwritten=807720, payment_adjust=0), 201930,
         {"G": 3, "I": 4, "Q": 0, "R": 605790}),
        ("24ZX011", D(end_period="202608", prepay_period="202604", reimburse_period="202602",
                      unwritten=95100, payment_adjust=0), 47550,
         {"G": 4, "I": 2, "Q": 0, "R": 190200}),
        ("24ZX013", D(end_period="202608", prepay_period="202511", reimburse_period="202511",
                      unwritten=0, payment_adjust=-137549.5), 33522.24,
         {"G": 9, "I": 0, "Q": 0, "R": 164150.66}),
    ]
    ok = True
    for name, c, o, exp in cases:
        m = line_metrics(c, o)
        for k, v in exp.items():
            got = m[k]
            flag = "OK" if abs((got or 0) - v) < 0.01 else "FAIL"
            if flag == "FAIL":
                ok = False
            print(f"{name} {k}: got={got} expect={v} {flag}")
    # parse_end_period
    for text, exp in [("2026年5月-2026年8月", 202608), ("2026年3月-2026年6月", 202606),
                      ("2026年8月", 202608), ("2026.5-2026.8", 202608),
                      ("202605-202608", 202608), ("无期间", None)]:
        got = parse_end_period(text)
        flag = "OK" if got == exp else "FAIL"
        if flag == "FAIL":
            ok = False
        print(f"parse_end_period({text!r})={got} expect={exp} {flag}")
    print("ALL OK" if ok else "SOME FAILED")
