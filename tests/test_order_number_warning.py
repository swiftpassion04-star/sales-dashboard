"""What staff see when an order cannot be saved yet: the message in the form and the pop-up."""
import sys
import unittest
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import neon_utils as neon
from crm_data.order_checks import find_order_number_conflicts
import ui.crm_manual_order_ui as crm_ui
import ui.manual_order_ui as manual_ui
from ui.order_alert_popup import show_order_alert
import ui.order_number_warning as warning_ui

USED = "900001"
FREE = "900002"
OTHER = {"phone_tail": "321", "owner": "ใจ", "staff_code": "JAI", "saved_at": datetime(2026, 1, 5, 9, 7)}
SAVED = {"item_count": 1, "actions": {"inserted": 1, "updated": 0}, "duplicate_lock_warning": ""}
STAFF = {"email": "staff@example.test", "role": "TELESELL", "staff_name": "ทดสอบ", "staff_code": "DEMO"}


class FindConflictsTest(unittest.TestCase):
    def run_query(self, *args, rows=()):
        seen = []

        class Cursor:
            def __enter__(self): return self
            def __exit__(self, *_): return False
            def execute(self, sql, params): seen.append((" ".join(sql.split()), params))
            def fetchall(self): return list(rows)

        class Connection:
            def cursor(self): return Cursor()

        @contextmanager
        def connect():
            yield Connection()

        with patch.object(neon, "neon_connection", connect):
            return find_order_number_conflicts(*args), seen

    def test_looks_for_rows_that_share_neither_phone(self):
        found, [(sql, params)] = self.run_query(f" {USED} ", "081-111-1111", "0822222222", rows=[OTHER])
        self.assertEqual(found, [OTHER])
        phones = ["0811111111", "0822222222"]
        self.assertEqual(params, [USED, phones, phones, 3])
        self.assertIn("coalesce(d.phone1, '') <> all(%s) and coalesce(d.phone2, '') <> all(%s)", sql)
        self.assertIn("d.import_status = 'valid'", sql)

    def test_only_the_last_digits_of_the_other_phone_are_read(self):
        _, [(sql, _)] = self.run_query(USED, "0811111111")
        self.assertTrue(sql.startswith("select right(phone, 3) as phone_tail, owner, staff_code, saved_at from ("))

    def test_a_deactivated_owner_is_not_named(self):
        # staff_code too: the warning falls back to it when the owner is empty.
        _, [(sql, _)] = self.run_query(USED, "0811111111")
        for column in ("owner", "staff_code"):
            self.assertIn(" ".join(f"{neon._active_owner_sql(f'd.{column}')} as {column}".split()), sql)
        self.assertIn(" ".join(neon._owner_activity_joins("d").split()), sql)

    def test_nothing_to_compare_means_no_query(self):
        for args in (("", "0811111111"), ("  ", "0811111111"), (USED, "", "")):
            self.assertEqual(self.run_query(*args), ([], []))


class DescribeTest(unittest.TestCase):
    def test_line_has_owner_and_thai_date_but_no_full_phone(self):
        self.assertEqual(warning_ui._describe(OTHER),
                         "เบอร์ลงท้าย 321 · ผู้ดูแล ใจ · บันทึกเมื่อ 05/01/2569 09:07 น.")

    def test_missing_details_do_not_break_the_line(self):
        self.assertEqual(warning_ui._describe({"phone_tail": None, "owner": "", "staff_code": None, "saved_at": None}),
                         "เบอร์ลงท้าย - · ไม่มีผู้ดูแล")


def popups(app):
    return [element.proto.body for element in app.get("html") if "order-alert" in element.proto.body]


class PopupTest(unittest.TestCase):
    def show(self, *args, **kwargs):
        with patch("ui.order_alert_popup.st.html") as html:
            show_order_alert(*args, **kwargs)
        return html.call_args.args[0]

    def test_names_from_the_database_cannot_add_markup(self):
        body = self.show("<b>หัวข้อ</b>", ["<img src=x onerror=alert(1)>"], "<i>")
        for raw in ("<b>", "<img", "<i>"):
            self.assertNotIn(raw, body)

    def test_the_same_message_opens_again_next_time(self):
        self.assertNotEqual(self.show("ก", ["ข"]), self.show("ก", ["ข"]))

    def test_every_popup_has_a_button_that_closes_it(self):
        body = self.show("ก", ["ข"])
        box = body.split(' id="', 1)[1].split('"', 1)[0]
        self.assertIn(f'<label class="order-alert-ok" for="{box}">ตกลง</label>', body)
        self.assertIn(f'getElementById("{box}")', body)


class FormCase(unittest.TestCase):
    """Runs the real form against a fake lookup and a fake save."""

    def setUp(self):
        self.saved, self.lookups = [], []
        self.used_numbers = {USED: [OTHER]}
        fakes = {
            "find_order_number_conflicts": self.lookup,
            "upsert_manual_order_items": self.save,
            "clear_cached_data_functions": lambda *_: None,
            "fetch_order_product_options": lambda: [],
            "fetch_current_user_team_code": lambda *_: "",
        }
        for name, fake in fakes.items():
            patcher = patch.object(neon, name, fake)
            patcher.start()
            self.addCleanup(patcher.stop)

    def lookup(self, order_id, phone1, phone2=""):
        self.lookups.append((order_id, phone1, phone2))
        return self.used_numbers.get(neon.clean(order_id), [])

    def save(self, payload, items, **_):
        self.saved.append(payload["order_id"])
        return SAVED

    def assert_popup(self, app, *texts):
        [popup] = popups(app)
        for text in texts:
            self.assertIn(text, popup)
        self.assertFalse(app.exception)

    def assert_asked(self, app, number=USED):
        self.assert_popup(app, "เลขคำสั่งซื้อซ้ำ", f"<li>เลขคำสั่งซื้อ {number} มีลูกค้าคนอื่นใช้อยู่แล้ว</li>",
                          "<li>เบอร์ลงท้าย 321", "ออเดอร์นี้ยังไม่ถูกบันทึก", f'".st-key-{app.checkbox[0].key}"')
        [warning] = [w.value for w in app.warning]
        self.assertIn(f"เลขคำสั่งซื้อ {number} มีลูกค้าคนอื่นใช้อยู่แล้ว", warning)
        self.assertIn("เบอร์ลงท้าย 321", warning)
        self.assertEqual([box.value for box in app.checkbox], [False])


class RegularOrderFormTest(FormCase):
    def open(self, number):
        app = AppTest.from_string(
            "import streamlit as st\n"
            "from ui.manual_order_ui import render_manual_order_form\n"
            "st.session_state.setdefault('manual_order_items',"
            " [{'sku': 'SP687', 'product_name': 'Card', 'qty': 1, 'amount': '145'}])\n"
            f"render_manual_order_form({STAFF!r}, False)\n", default_timeout=20).run()
        app.text_input(key="manual_order_id").input(number)
        app.text_input(key="manual_customer_name").input("ลูกค้าทดสอบ")
        app.text_input(key="manual_phone1").input("0811111111")
        return app

    def press_save(self, app):
        return next(b for b in app.button if b.label == "บันทึกคำสั่งซื้อ").click().run()

    def test_a_free_number_saves_at_once(self):
        app = self.press_save(self.open(FREE))
        self.assertEqual((self.saved, len(app.checkbox), popups(app)), ([FREE], 0, []))
        self.assertFalse(app.exception)

    def test_a_used_number_is_not_saved_until_ticked(self):
        app = self.press_save(self.open(USED))
        self.assert_asked(app)
        self.assertEqual(self.saved, [])
        # Everything typed is still there.
        self.assertEqual(app.text_input(key="manual_customer_name").value, "ลูกค้าทดสอบ")
        self.assertEqual(len(app.session_state["manual_order_items"]), 1)
        first_box = app.checkbox[0].key

        app = self.press_save(app)
        self.assert_asked(app)
        self.assertNotEqual(app.checkbox[0].key, first_box, "each warning needs its own box")
        self.assertEqual(self.saved, [], "pressing save twice must not count as a confirmation")

        app.checkbox[0].check()
        app = self.press_save(app)
        self.assertEqual(self.saved, [USED])
        self.assertFalse(app.exception)

    def test_correcting_the_number_saves_without_a_tick(self):
        app = self.press_save(self.open(USED))
        app.text_input(key="manual_order_id").input(FREE)
        app = self.press_save(app)
        self.assertEqual((self.saved, len(app.checkbox)), ([FREE], 0))

    def test_a_tick_does_not_carry_over_to_another_number_or_phone(self):
        self.used_numbers["900003"] = [OTHER]
        app = self.press_save(self.open(USED))
        app.checkbox[0].check()
        app.text_input(key="manual_order_id").input("900003")
        app = self.press_save(app)
        self.assert_asked(app, "900003")
        app.checkbox[0].check()
        app.text_input(key="manual_phone1").input("0833333333")
        app = self.press_save(app)
        self.assert_asked(app, "900003")
        self.assertEqual(self.saved, [])

    def test_missing_fields_are_reported_before_any_lookup(self):
        app = self.open("")
        app.text_input(key="manual_customer_name").input("")
        app.text_input(key="manual_phone1").input("081")
        app = self.press_save(app)
        self.assertEqual((self.saved, self.lookups), ([], []))
        messages = app.error[0].value.split(" / ")
        self.assertEqual(len(messages), 3)
        self.assert_popup(app, *(f"<li>{message}</li>" for message in messages))

    def test_another_owner_is_shown_in_the_popup(self):
        with patch.object(manual_ui, "should_check_manual_owner_conflict", lambda _: True), \
                patch.object(neon, "find_duplicate_valid_order_by_phones", lambda *_: {"owner": "ใจ", "staff_code": "JAI"}):
            app = self.press_save(self.open(FREE))
        self.assertEqual((self.saved, app.error[0].value), ([], "มีผู้ดูแลแล้ว: ใจ"))
        self.assert_popup(app, "ลูกค้ามีพนักงานอื่นดูแล", "<li>มีผู้ดูแลแล้ว: ใจ</li>", "ออเดอร์นี้ยังไม่ถูกบันทึก")

    def test_a_failed_save_is_shown_without_claiming_nothing_was_saved(self):
        def broken(*_, **__):
            raise RuntimeError("database is away")

        with patch.object(neon, "upsert_manual_order_items", broken), \
                patch.object(manual_ui, "log_exception", lambda *_, **__: "REF-1"):
            app = self.press_save(self.open(FREE))
        self.assert_popup(app, "บันทึกไม่สำเร็จ", "REF-1")
        self.assertNotIn("ยังไม่ถูกบันทึก", popups(app)[0])

    def test_the_popup_is_not_repeated_by_the_next_action(self):
        app = self.press_save(self.open(""))
        self.assertEqual(len(popups(app)), 1)
        self.assertEqual(popups(app.run()), [])

    def test_a_failed_lookup_does_not_stop_the_sale(self):
        def broken(*_):
            raise RuntimeError("database is away")

        with patch.object(neon, "find_order_number_conflicts", broken), \
                patch.object(warning_ui, "log_exception") as log:
            app = self.press_save(self.open(USED))
        self.assertEqual(self.saved, [USED])
        self.assertEqual(log.call_args.args[0], "order_number_check_failed")
        self.assertFalse(app.exception)


class CrmOrderFormTest(FormCase):
    def find_customer(self, phone, lookup):
        script = ("from ui.crm_manual_order_ui import render_crm_manual_order_dialog\n"
                  f"render_crm_manual_order_dialog({STAFF!r})\n")
        with patch.object(neon, "lookup_crm_order_customer", lookup), \
                patch.object(crm_ui, "log_exception", lambda *_, **__: "REF-1"):
            app = AppTest.from_string(script, default_timeout=20).run()
            app.text_input(key="crm_new_order_lookup_phone").input(phone)
            return next(b for b in app.button if b.label == "ค้นหาลูกค้า").click().run()

    def save_with(self, error):
        def broken(*_, **__):
            raise error

        with patch.object(neon, "upsert_manual_order_items", broken), \
                patch.object(crm_ui, "log_exception", lambda *_, **__: "REF-1"):
            return self.press_save(self.open(FREE))

    def open(self, number):
        contact = {"id": "1", "customer_name": "ลูกค้าทดสอบ", "phone1": "0811111111", "phone2": "", "url": "",
                   "address": "", "lookup_phone": "0811111111"}
        app = AppTest.from_string(
            "import streamlit as st\n"
            "from ui.crm_manual_order_ui import render_crm_manual_order_dialog\n"
            "if not st.session_state.get('seeded'):\n"
            "    st.session_state.update({'seeded': True, 'crm_manual_order_dialog_open': True,"
            f" 'crm_new_order_selected': {contact!r},"
            " 'crm_new_order_sale_items': [{'sku': 'SP687', 'product_name': 'Card'}]})\n"
            "if st.session_state['crm_manual_order_dialog_open']:\n"
            f"    render_crm_manual_order_dialog({STAFF!r})\n", default_timeout=20).run()
        app.text_input(key="crm_new_order_sale_order_number").input(number)
        app.selectbox(key="crm_new_order_sale_type").select("UPSELL")
        app.text_input(key="crm_new_order_sale_amount_SP687").input("145")
        return app.run()

    def press_save(self, app):
        return app.button(key="crm_new_order_sale_submit").click().run()

    def test_a_free_number_saves_at_once(self):
        self.press_save(self.open(FREE))
        self.assertEqual(self.saved, [FREE])

    def test_a_used_number_is_not_saved_until_ticked(self):
        app = self.press_save(self.open(USED))
        self.assert_asked(app)
        app = self.press_save(app)
        self.assert_asked(app)
        self.assertEqual(self.saved, [])
        self.assertIn("crm_new_order_sale_order_number_warning", app.session_state)
        app = app.checkbox[0].check().run()
        self.assertEqual(popups(app), [], "ticking must not open the pop-up again")
        app = self.press_save(app)
        self.assertEqual(self.saved, [USED])
        self.assertNotIn("crm_new_order_sale_order_number_warning", app.session_state)

    def test_the_warning_hides_as_soon_as_the_number_changes(self):
        app = self.press_save(self.open(USED))
        app.text_input(key="crm_new_order_sale_order_number").input(FREE).run()
        self.assertEqual((len(app.warning), len(app.checkbox)), (0, 0))
        self.press_save(app)
        self.assertEqual(self.saved, [FREE])

    def test_the_popup_lists_only_what_is_missing(self):
        app = self.open("")
        app.text_input(key="crm_new_order_sale_amount_SP687").input("")
        app = self.press_save(app)
        self.assert_popup(app, "<li>กรุณากรอกหมายเลขคำสั่งซื้อ</li>", "<li>กรุณาใส่ราคาเป็นตัวเลขให้ครบทุกรายการ</li>")
        self.assertEqual(popups(app)[0].count("<li>"), 2)
        self.assertEqual((self.saved, len(app.error)), ([], 1))

    def test_a_phone_that_cannot_be_used_is_shown_once(self):
        app = self.find_customer("0811111111", lambda *_: {})
        self.assert_popup(app, crm_ui.NO_CUSTOMER, "มีพนักงานอื่นดูแลอยู่")
        self.assertEqual(popups(app.run()), [])

    def test_a_short_phone_and_a_failed_lookup_are_shown(self):
        self.assert_popup(self.find_customer("081", lambda *_: self.fail("no lookup")), "10 หลัก")

        def broken(*_):
            raise RuntimeError("database is away")

        self.assert_popup(self.find_customer("0811111111", broken), "ค้นหาลูกค้าไม่สำเร็จ", "REF-1")

    def test_refusals_from_the_database_are_shown(self):
        self.assert_popup(self.save_with(neon.CRMOrderNumberExists()), "เลขคำสั่งซื้อซ้ำ", "เลขออเดอร์นี้มีอยู่แล้ว")
        self.assert_popup(self.save_with(neon.CRMOrderCustomerUnavailable()), "ผู้ดูแลเปลี่ยนไป", "ยังไม่ถูกบันทึก")
        self.assert_popup(self.save_with(RuntimeError("database is away")), "บันทึกไม่สำเร็จ", "REF-1")


if __name__ == "__main__":
    unittest.main()
