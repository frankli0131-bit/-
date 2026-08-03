import io
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import app  # noqa: E402
import phone_import  # noqa: E402
from openpyxl import Workbook  # noqa: E402


class ApplicantValidationTests(unittest.TestCase):
    def test_person_name_accepts_names_and_rejects_numbers(self):
        self.assertIsNone(app._validate_person_name("张三"))
        self.assertIsNone(app._validate_person_name("Anne-Marie O'Neil"))
        self.assertIn("不能填写纯数字", app._validate_person_name("12345"))
        self.assertIn("不能包含数字", app._validate_person_name("张三3"))

    def test_mobile_normalization_and_boundaries(self):
        self.assertEqual(app._normalize_mobile("+86 138-0013-8000"), "13800138000")
        self.assertIsNotNone(app._validate_mobile("1380013800"))
        self.assertIsNotNone(app._validate_mobile("22800138000"))

    def test_identity_format_date_and_checksum(self):
        self.assertIsNone(app._validate_id_card("11010519491231002X"))
        self.assertIn("校验码", app._validate_id_card("110105194912310021"))
        self.assertIn("出生日期", app._validate_id_card("110105202302300021"))

    def test_payload_limits(self):
        payload = {
            "user_name": "张三",
            "id_card": "11010519491231002X",
            "user_unit": "测试部门",
            "business_scene": "巡检" * 300,
            "continuity": "高",
            "is_unit_device": "否",
        }
        errors = app._validate_application_payload("new", payload, "13800138000")
        self.assertTrue(any("业务场景不能超过500" in error for error in errors))

    def test_change_payload_rejects_short_card_phone(self):
        errors = app._validate_application_payload(
            "change",
            {"phone": "1380013800", "app_category": "变更",
             "apply_dept": "一分公司", "submit_applicant": "经办人"},
            require_admin=True,
        )
        self.assertTrue(any("电话号格式不正确" in error for error in errors))


class PhoneWorkbookTests(unittest.TestCase):
    @staticmethod
    def workbook_bytes(rows):
        wb = Workbook()
        ws = wb.active
        ws.append(["使用人姓名", "身份证号", "手机号"])
        for row in rows:
            ws.append(row)
        data = io.BytesIO()
        wb.save(data)
        return data.getvalue()

    def test_invalid_phone_row_is_retained_for_error_display(self):
        parsed = phone_import.parse(self.workbook_bytes([
            ["张三", "11010519491231002X", "1380013800"],
        ]))
        self.assertEqual(len(parsed["rows"]), 1)
        self.assertIsNone(parsed["rows"][0]["phone"])
        self.assertIn("11位", parsed["rows"][0]["phone_error"])

    def test_country_prefix_is_normalized(self):
        parsed = phone_import.parse(self.workbook_bytes([
            ["张三", "11010519491231002X", "+86 138-0013-8000"],
        ]))
        self.assertEqual(parsed["rows"][0]["phone"], "13800138000")


if __name__ == "__main__":
    unittest.main()
