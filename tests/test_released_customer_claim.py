"""Ownership checks on local fixtures only; no Neon connection."""
import json
import sqlite3
from contextlib import contextmanager
from unittest.mock import patch

import neon_utils as neon


def test_matching_display_name_does_not_override_a_different_staff_code():
    row = {"owner": "Som", "staff_code": "A"}
    assert not neon._is_same_order_owner(row, "Som", "B")
    assert neon._is_same_order_owner(row, "New display name", "A")
    assert neon._is_same_order_owner({"owner": "Som"}, " Som ", "B")


def test_employee_code_uses_the_same_parenthesis_normalization_as_the_manual_form():
    assert neon._is_same_order_owner({"owner": "Old", "staff_code": "(CRM-A)"}, "New", "crm-a")
    assert not neon._is_same_order_owner({"owner": "Same", "staff_code": "(CRM-A)"}, "Same", "CRM-B")


def test_clearing_the_owner_does_not_move_crm_rows_to_the_uploaders_team():
    db = sqlite3.connect(":memory:")
    sql = f"""select {neon._ORDER_TEAM_CODE_SQL}
              from (select ? as raw_data, ? as staff_code, ? as owner) d
              cross join (select null as team_code) staff_team
              cross join (select 'UPSELL_TEAM' as team_code) uploaded_team"""
    tag = json.dumps({"_crm_owner_sync": {"side": "CRM", "staff_code": ""}})
    sql = sql.replace("btrim(", "trim(")
    assert db.execute(sql, [tag, "", ""]).fetchone()[0] == "CRM_TEAM"
    assert db.execute(sql, ["{}", "", ""]).fetchone()[0] == "UPSELL_TEAM"
    # A later explicit transfer is free to change the team again.
    assert db.execute(sql, [tag, "B", "B"]).fetchone()[0] == "UPSELL_TEAM"
    db.close()


def test_empty_owner_filter_is_not_a_literal_employee_name():
    where, params = neon.build_customer_where({"staff": "ไม่มีผู้ดูแล"}, enforce_user_scope=False)
    assert "ไม่มีผู้ดูแล" not in params
    assert "owner" in where


@contextmanager
def _using_cursor(cursor):
    yield cursor


def test_state_is_rechecked_after_acquiring_phone_locks_before_an_order_is_written():
    events = []

    class Cursor:
        def execute(self, statement, params=None):
            assert "for update of d" in statement

        def fetchall(self):
            return []

    class Connection:
        def cursor(self):
            return _using_cursor(Cursor())

        def rollback(self):
            events.append("rollback")

    actor = {"owner": "A", "staff_code": "A", "role": "พนักงาน", "team_code": "CRM_TEAM"}
    phone = "0810000001"
    with patch.object(neon, "ensure_crm_data_imports_schema"), \
         patch.object(neon, "neon_column_exists", return_value=False), \
         patch.object(neon, "neon_table_exists", return_value=False), \
         patch.object(neon, "neon_connection", return_value=_using_cursor(Connection())), \
         patch.object(neon, "check_crm_team_duplicate_phone_lock", return_value={"allowed": True, "team_code": "CRM_TEAM"}), \
         patch.object(neon, "_lock_owner_phones", side_effect=lambda cur, phones: events.append("lock") or [phone]), \
         patch.object(neon, "_order_actor", return_value=actor), \
         patch.object(neon, "find_duplicate_valid_order_by_phones", side_effect=lambda *a, **kw: events.append("recheck") or {"owner": "B"}):
        try:
            neon.upsert_manual_order_items(
                {"order_id": "test", "customer_name": "test", "phone1": phone, "owner": "A",
                 "staff_code": "A", "uploaded_by": "a@example.invalid"},
                [{"sku": "S", "product_name": "Sample", "qty": 1}],
            )
        except ValueError as exc:
            assert "B" in str(exc)
        else:
            raise AssertionError("a second employee must not claim the same customer")
    assert events == ["lock", "recheck", "rollback"]
