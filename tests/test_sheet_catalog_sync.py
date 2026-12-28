import io
import unittest
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

from openpyxl import Workbook

import neon_utils
from crm_data import sheet_catalog
from crm_data.drive_images import drive_file_id, picture_url
from crm_data.sheet_catalog import SheetError, apply, parse_sheet, plan_sync, preview, read_sheet, sheet_id

FILE = "FakeDriveFile123"
SHARE = f"https://drive.google.com/file/d/{FILE}/view"
THUMB = f"https://drive.google.com/thumbnail?id={FILE}&sz=w500"
SHEET = "FakeSheetId_1234567890-abcdef"
EDITOR = {"role": "EDITOR", "email": "editor@example.invalid", "is_active": True}


def row(sku, name, image="", number=2):
    return {"row": number, "sku": sku, "product_name": name, "image_url": image}


def product(ident, sku, name, image=None, active=True, archived=None, group="ของใช้"):
    return {"id": ident, "sku": sku, "product_name": name, "product_group": group,
            "image_url": image, "is_active": active, "archived_at": archived}


def actions(rows, products):
    return [(p["product_name"], p["action"]) for p in plan_sync(rows, products)]


def workbook(lines, tab=sheet_catalog.TAB):
    book = Workbook()
    book.active.title = "อื่น"
    sheet = book.create_sheet(tab)
    for line in lines:
        sheet.append(line)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


class PictureLinkTest(unittest.TestCase):
    def test_share_links_become_picture_links(self):
        for link in (SHARE, SHARE + "?usp=sharing", f"https://drive.google.com/file/d/{FILE}", f" {SHARE} ",
                     f"https://drive.google.com/open?id={FILE}", f"https://drive.google.com/uc?export=view&id={FILE}",
                     f"https://drive.google.com/file/u/0/d/{FILE}/view", f"https://docs.google.com/uc?id={FILE}"):
            self.assertEqual(picture_url(link), THUMB, link)

    def test_other_links_are_left_alone(self):
        larger = f"https://drive.google.com/thumbnail?id={FILE}&sz=w1000"
        for link in (larger, "https://example.com/a.png", "", f"https://drive.google.com/drive/folders/{FILE}",
                     f"https://drive.google.com.evil.invalid/file/d/{FILE}/view", f"https://evil.invalid/?u={SHARE}",
                     f"https://drive.google.com/file/d/{FILE}%2Fother/view"):
            self.assertEqual(picture_url(link), link)
        self.assertEqual(drive_file_id(larger), FILE)
        self.assertEqual(picture_url(None), "")

    def test_the_order_forms_use_the_converted_link(self):
        self.assertEqual(neon_utils.product_image_preview_url({"image_url": SHARE}), THUMB)
        self.assertEqual(neon_utils.product_image_preview_url({"image_url": "javascript:alert(1)"}), "")


class ReadSheetTest(unittest.TestCase):
    def test_columns_are_found_by_name(self):
        content = workbook([["สต็อก", "ลิงก์รูป", "SKU", "ชื่อสินค้า"],
                            [5, SHARE, " SP001 ", "กล่อง  สีขาว"], [None] * 4, [1, "ไม่มี", 77.0, "เลขล้วน"]])
        self.assertEqual(parse_sheet(content), [
            row("SP001", "กล่อง สีขาว", THUMB, 2), row("77", "เลขล้วน", "", 4)])

    def test_missing_tab_or_column_is_explained(self):
        with self.assertRaisesRegex(SheetError, "ไม่พบแท็บ"):
            parse_sheet(workbook([["SKU"]], tab="แท็บอื่น"))
        with self.assertRaisesRegex(SheetError, "ไม่มีคอลัมน์ ลิงก์รูป"):
            parse_sheet(workbook([["SKU", "ชื่อสินค้า"]]))

    def test_only_a_google_sheet_can_be_opened(self):
        link = f"https://docs.google.com/spreadsheets/d/{SHEET}/edit?gid=0#gid=0"
        self.assertEqual(sheet_id(link), SHEET)
        self.assertEqual(sheet_id(SHEET), SHEET)
        with patch.object(sheet_catalog.requests, "get") as get:
            for bad in ("", "https://evil.invalid/spreadsheets/d/" + SHEET, "http://127.0.0.1/", link.replace("google.com", "google.com.evil")):
                with self.assertRaisesRegex(SheetError, "ลิงก์ชีทไม่ถูกต้อง"):
                    read_sheet(bad)
            get.assert_not_called()

    def test_a_sheet_that_is_not_shared_is_explained(self):
        for status, kind in ((401, "text/html"), (200, "text/html; charset=utf-8")):
            with patch.object(sheet_catalog.requests, "get") as get:
                get.return_value.__enter__.return_value = MagicMock(status_code=status, headers={"Content-Type": kind})
                with self.assertRaisesRegex(SheetError, "ทุกคนที่มีลิงก์"):
                    read_sheet(SHEET)

    def test_download_is_read_and_limited(self):
        content = workbook([list(sheet_catalog.COLUMNS), ["SP1", "ก", SHARE]])
        kind = {"Content-Type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}
        with patch.object(sheet_catalog.requests, "get") as get:
            get.return_value.__enter__.return_value = MagicMock(
                status_code=200, headers=kind, iter_content=lambda size: [content[:100], content[100:]])
            self.assertEqual(read_sheet(SHEET), [row("SP1", "ก", THUMB)])
            self.assertEqual(get.call_args.args[0], f"https://docs.google.com/spreadsheets/d/{SHEET}/export?format=xlsx")
            with patch.object(sheet_catalog, "MAX_BYTES", 50), self.assertRaisesRegex(SheetError, "ใหญ่เกินไป"):
                read_sheet(SHEET)


class PlanTest(unittest.TestCase):
    def test_new_sku_brings_every_colour(self):
        plan = plan_sync([row("SP9", "ก สีขาว"), row("SP9", "ก สีดำ")], [])
        self.assertEqual([(p["action"], p["product_group"]) for p in plan], [("add", "ทั่วไป")] * 2)

    def test_extra_colour_is_new_when_the_other_names_match(self):
        plan = plan_sync([row("SP1", "ก สีขาว"), row("SP1", "ก สีดำ")], [product(1, "sp1", "ก  สีขาว")])
        self.assertEqual([(p["product_name"], p["action"], p["product_group"]) for p in plan], [("ก สีดำ", "add", "ของใช้")])

    def test_a_general_name_is_kept_and_its_colours_are_only_listed(self):
        plan = plan_sync([row("SP1", "ตู้ สีชมพู"), row("SP1", "ตู้ สีฟ้า")], [product(1, "SP1", "ตู้")])
        self.assertEqual([(p["action"], p["web_name"], p["ids"]) for p in plan], [("variant", "ตู้", [])] * 2)
        mixed = [product(1, "SP1", "ตู้"), product(2, "SP1", "ตู้ สีฟ้า")]
        self.assertEqual(actions([row("SP1", "ตู้ สีชมพู"), row("SP1", "ตู้ สีฟ้า")], mixed), [("ตู้ สีชมพู", "variant")])
        self.assertEqual(actions([row("SP1", "ตู้ สีชมพู")], mixed), [("ตู้ สีชมพู", "variant")])

    def test_one_name_on_each_side_is_a_rename(self):
        plan = plan_sync([row("SP1", "ชื่อใหม่", THUMB)], [product(4, "SP1", "ชื่อเก่า")])
        self.assertEqual([(p["action"], p["ids"], p["web_name"]) for p in plan], [("rename", [4], "ชื่อเก่า")])

    def test_pictures(self):
        items = [row("SP1", "ก", THUMB)]
        other = "https://drive.google.com/thumbnail?id=AnotherFile123&sz=w500"
        plan = plan_sync(items, [product(1, "SP1", "ก"), product(2, "SP1", "ก", other, group="อื่น"), product(3, "SP1", "ก", SHARE, group="สาม")])
        self.assertEqual([(p["action"], p["ids"], p["had_picture"]) for p in plan], [("picture", [1, 2], True)])
        self.assertFalse(plan_sync(items, [product(1, "SP1", "ก")])[0]["had_picture"])
        self.assertEqual(plan_sync(items, [product(1, "SP1", "ก", SHARE)]), [])
        self.assertEqual(plan_sync([row("SP1", "ก")], [product(1, "SP1", "ก", other)]), [])

    def test_switched_off_products_stay_off(self):
        rows = [row("SP1", "ก"), row("SP2", "ข สีดำ"), row("SP3", "ค"), row("SP3", "ง")]
        products = [product(1, "SP1", "ก", active=False), product(2, "SP2", "ข", active=False, archived="2026-01-01"),
                    product(3, "SP3", "ค"), product(4, "SP3", "ง", active=False)]
        self.assertEqual(actions(rows, products), [("ก", "skip"), ("ข สีดำ", "skip"), ("ง", "skip")])

    def test_incomplete_and_repeated_rows_are_skipped(self):
        plan = plan_sync([row("SP1", "", number=2), row("", "ก", number=3), row("SP2", "ข", number=4), row("sp2", "ข ", number=5)], [])
        self.assertEqual([p["action"] for p in plan], ["skip", "skip", "add", "skip"])
        self.assertTrue(all(p["reason"] for p in plan if p["action"] == "skip"))


class ApplyTest(unittest.TestCase):
    def connection(self, products):
        conn = MagicMock()
        cur = conn.cursor.return_value.__enter__.return_value
        cur.fetchall.return_value = products

        @contextmanager
        def connect():
            yield conn
        return conn, cur, patch.object(neon_utils, "neon_connection", connect)

    def test_only_an_active_editor(self):
        for who in (None, {}, {"role": "ADMIN"}, {"role": "TELESELL"}, {"role": "EDITOR", "is_active": False}):
            with patch.object(neon_utils, "neon_connection", side_effect=AssertionError):
                with self.assertRaises(PermissionError):
                    preview([], who)
                with self.assertRaises(PermissionError):
                    apply([], [], who)

    def test_nothing_is_written_when_the_products_changed(self):
        rows = [row("SP1", "ก", THUMB)]
        expected = plan_sync(rows, [product(1, "SP1", "ก")])
        conn, cur, patched = self.connection([product(1, "SP1", "ก", "https://example.com/new.png")])
        with patched, self.assertRaisesRegex(SheetError, "เปลี่ยนไประหว่างนี้"):
            apply(rows, expected, EDITOR)
        conn.commit.assert_not_called()
        self.assertFalse([c for c in cur.execute.call_args_list if "insert" in c.args[0] or "update public" in c.args[0]])

    def test_listed_colours_are_not_written(self):
        rows = [row("SP1", "ตู้ สีชมพู"), row("SP1", "ตู้ สีฟ้า"), row("SP2", "ใหม่", THUMB)]
        products = [product(1, "SP1", "ตู้")]
        conn, cur, patched = self.connection(products)
        with patched:
            self.assertEqual(apply(rows, plan_sync(rows, products), EDITOR), 1)
        writes = [c for c in cur.execute.call_args_list if "insert" in c.args[0] or "update public" in c.args[0]]
        self.assertEqual(len(writes), 1)
        self.assertEqual(writes[0].args[1], [EDITOR["email"]] * 2 + [["SP2"], ["ทั่วไป"], ["ใหม่"], [THUMB]])
        conn.commit.assert_called_once()


if __name__ == "__main__":
    unittest.main()
