# -*- coding: utf-8 -*-
"""
从「集团通讯卡台账.xlsx」导入并清洗数据到 SQLite。
用法:
    python import_data.py [Excel路径]
默认读取桌面的 集团通讯卡台账.xlsx，生成 ../data/ledger.db
"""
import os
import re
import sys
import sqlite3
from datetime import datetime

try:
    import openpyxl
except ImportError:
    print("缺少 openpyxl，请先运行: pip install openpyxl")
    sys.exit(1)

HERE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(HERE, "..", "data", "ledger.db")

DEFAULT_XLSX = os.path.join(
    os.path.expanduser("~"), "Desktop", "集团通讯卡台账.xlsx"
)

# 各 Sheet 名（与源文件一致）
SHEET_REALNAME = "实名制卡台账"
SHEET_IOT = "物联网卡台账"
SHEET_BILL = "账单"
SHEET_CHANGE = "变更记录"


def s(v):
    """规整为字符串：去空白、把 #REF! / 空 视为 None，数字号码转为无小数字符串。"""
    if v is None:
        return None
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    text = str(v).strip()
    if text == "" or text.upper() == "#REF!":
        return None
    return text


def num(v):
    """规整为数值，失败返回 None。"""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return v
    text = str(v).strip().replace(",", "")
    if text == "" or text.upper() == "#REF!":
        return None
    try:
        return float(text)
    except ValueError:
        return None


def only_digits(v):
    """提取号码中的纯数字（去掉空格等），用于关联/校验。"""
    t = s(v)
    if t is None:
        return None
    d = re.sub(r"\D", "", t)
    return d or None


def create_schema(cur):
    cur.executescript(
        """
        DROP TABLE IF EXISTS realname_cards;
        CREATE TABLE realname_cards (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            operator      TEXT,                 -- 运营商
            phone         TEXT,                 -- 电话号
            user_name     TEXT,                 -- 使用人姓名
            id_card       TEXT,                 -- 使用人身份证号
            position      TEXT,                 -- 使用人岗位
            user_unit     TEXT,                 -- 使用人单位
            business_scene TEXT,                -- 业务场景
            access_system TEXT,                 -- 访问系统
            apn           TEXT,
            device_model  TEXT,                 -- 绑定设备名称及型号
            device_no     TEXT,                 -- 绑定设备编号
            device_location TEXT,               -- 绑定设备安装地点
            dual_sim      TEXT,                 -- 设备是否支持双卡双待
            continuity    TEXT,                 -- 对通信连续性要求
            package       TEXT,                 -- 固定套餐
            manage_unit   TEXT,                 -- 主管单位（分权维度）
            remark        TEXT,
            status        TEXT DEFAULT '正常',   -- 使用状态
            updated_at    TEXT
        );

        DROP TABLE IF EXISTS iot_cards;
        CREATE TABLE iot_cards (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            iccid       TEXT,
            msisdn      TEXT,
            apn         TEXT,
            sim_status  TEXT,                   -- SIM卡状态
            open_time   TEXT,                   -- 开卡时间
            project_no  TEXT,                   -- 项目编号
            usage_desc  TEXT,                   -- 用途
            package     TEXT,                   -- 套餐
            operator    TEXT,                   -- 运营商
            card_type   TEXT,                   -- 卡类型
            base_fee    REAL,                   -- 基础费用
            manage_unit TEXT,                   -- 主管单位（预留，源数据暂无）
            updated_at  TEXT
        );

        DROP TABLE IF EXISTS bills;
        CREATE TABLE bills (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            phone       TEXT,                   -- 服务号码
            period      TEXT,                   -- 账期
            package_fee REAL,                   -- 套餐及固定费
            voice_over  REAL,                   -- 套餐外语音
            data_over   REAL,                   -- 套餐外上网
            sms_over    REAL,                   -- 套餐外短彩信
            total       REAL,                   -- 合计
            over_fee    REAL,                   -- 超套费用
            over_ratio  REAL,                   -- 超套比例
            severe_over INTEGER,                -- 严重超套(0/1)
            company     TEXT,
            over_type   TEXT
        );

        DROP TABLE IF EXISTS change_records;
        CREATE TABLE change_records (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            phone         TEXT,
            cur_status    TEXT,                 -- 当前状态
            prev_status   TEXT,                 -- 变更前状态
            change_type   TEXT,                 -- 变更类型
            apply_date    TEXT,                 -- 变更申请日期
            apply_unit    TEXT,                 -- 申请人单位
            applicant     TEXT,                 -- 申请人
            applicant_id  TEXT,
            applicant_phone TEXT,
            apply_month   TEXT,
            last_bill_month TEXT,
            overdue       INTEGER
        );

        CREATE INDEX idx_rn_manage ON realname_cards(manage_unit);
        CREATE INDEX idx_rn_status ON realname_cards(status);
        CREATE INDEX idx_rn_phone  ON realname_cards(phone);
        CREATE INDEX idx_iot_status ON iot_cards(sim_status);
        CREATE INDEX idx_iot_operator ON iot_cards(operator);
        CREATE INDEX idx_iot_msisdn ON iot_cards(msisdn);
        CREATE INDEX idx_bill_phone ON bills(phone);
        """
    )


def cell(row, i):
    """从 values_only 的行元组安全取第 i 列（1 基）。"""
    idx = i - 1
    return row[idx] if idx < len(row) else None


def import_realname(ws, cur, now):
    rows = []
    it = ws.iter_rows(min_row=2, values_only=True)
    for row in it:
        name = s(cell(row, 4))
        phone = s(cell(row, 3))
        if name is None and phone is None:
            continue
        rows.append((
            s(cell(row, 2)),   # operator
            phone,             # phone
            name,              # user_name
            s(cell(row, 5)),   # id_card
            s(cell(row, 6)),   # position
            s(cell(row, 7)),   # user_unit
            s(cell(row, 8)),   # business_scene
            s(cell(row, 9)),   # access_system
            s(cell(row, 10)),  # apn
            s(cell(row, 11)),  # device_model
            s(cell(row, 12)),  # device_no
            s(cell(row, 13)),  # device_location
            s(cell(row, 14)),  # dual_sim
            s(cell(row, 15)),  # continuity
            s(cell(row, 16)),  # package
            s(cell(row, 17)),  # manage_unit
            s(cell(row, 18)),  # remark
            s(cell(row, 19)) or "正常",  # status
            now,
        ))
    cur.executemany(
        """INSERT INTO realname_cards
           (operator,phone,user_name,id_card,position,user_unit,business_scene,
            access_system,apn,device_model,device_no,device_location,dual_sim,
            continuity,package,manage_unit,remark,status,updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        rows,
    )
    return len(rows)


def import_iot(ws, cur, now):
    batch = []
    total = 0
    for row in ws.iter_rows(min_row=2, values_only=True):
        iccid = s(cell(row, 2))
        msisdn = s(cell(row, 3))
        if iccid is None and msisdn is None:
            continue
        batch.append((
            iccid,
            msisdn,
            s(cell(row, 4)),   # apn
            s(cell(row, 5)),   # sim_status
            s(cell(row, 6)),   # open_time
            s(cell(row, 7)),   # project_no
            s(cell(row, 8)),   # usage_desc
            s(cell(row, 9)),   # package
            s(cell(row, 10)),  # operator
            s(cell(row, 11)),  # card_type
            num(cell(row, 12)),# base_fee
            None,               # manage_unit
            now,
        ))
        if len(batch) >= 5000:
            cur.executemany(
                """INSERT INTO iot_cards
                   (iccid,msisdn,apn,sim_status,open_time,project_no,usage_desc,
                    package,operator,card_type,base_fee,manage_unit,updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                batch,
            )
            total += len(batch)
            batch = []
    if batch:
        cur.executemany(
            """INSERT INTO iot_cards
               (iccid,msisdn,apn,sim_status,open_time,project_no,usage_desc,
                package,operator,card_type,base_fee,manage_unit,updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            batch,
        )
        total += len(batch)
    return total


def import_bills(ws, cur):
    rows = []
    for row in ws.iter_rows(min_row=2, values_only=True):
        phone = s(cell(row, 2))
        if phone is None:
            continue
        rows.append((
            phone,
            s(cell(row, 3)),   # period
            num(cell(row, 4)),
            num(cell(row, 5)),
            num(cell(row, 6)),
            num(cell(row, 7)),
            num(cell(row, 8)),
            num(cell(row, 9)),
            num(cell(row, 10)),
            int(num(cell(row, 11)) or 0),
            s(cell(row, 12)),
            s(cell(row, 13)),
        ))
    cur.executemany(
        """INSERT INTO bills
           (phone,period,package_fee,voice_over,data_over,sms_over,total,
            over_fee,over_ratio,severe_over,company,over_type)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        rows,
    )
    return len(rows)


def import_changes(ws, cur):
    rows = []
    for row in ws.iter_rows(min_row=2, values_only=True):
        phone = s(cell(row, 1))
        if phone is None:
            continue
        rows.append((
            phone,
            s(cell(row, 2)),
            s(cell(row, 3)),
            s(cell(row, 4)),
            s(cell(row, 5)),
            s(cell(row, 6)),
            s(cell(row, 7)),
            s(cell(row, 8)),
            s(cell(row, 9)),
            s(cell(row, 10)),
            s(cell(row, 11)),
            int(num(cell(row, 12)) or 0),
        ))
    cur.executemany(
        """INSERT INTO change_records
           (phone,cur_status,prev_status,change_type,apply_date,apply_unit,
            applicant,applicant_id,applicant_phone,apply_month,last_bill_month,overdue)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        rows,
    )
    return len(rows)


def main():
    xlsx = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_XLSX
    if not os.path.exists(xlsx):
        print("找不到 Excel 文件:", xlsx)
        sys.exit(1)

    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    print("正在读取 Excel（大文件，请稍候）...", xlsx)
    wb = openpyxl.load_workbook(xlsx, data_only=True, read_only=True)

    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    create_schema(cur)

    n_rn = import_realname(wb[SHEET_REALNAME], cur, now)
    print("  实名制卡:", n_rn)
    n_iot = import_iot(wb[SHEET_IOT], cur, now)
    print("  物联网卡:", n_iot)
    n_bill = import_bills(wb[SHEET_BILL], cur)
    print("  账单:", n_bill)
    n_chg = import_changes(wb[SHEET_CHANGE], cur)
    print("  变更记录:", n_chg)

    conn.commit()
    conn.close()
    wb.close()
    print("完成 ->", os.path.abspath(DB_PATH))


if __name__ == "__main__":
    main()
