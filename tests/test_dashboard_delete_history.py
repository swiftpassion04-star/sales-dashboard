"""A dashboard delete keeps a full copy of what it removes, and the page can show it."""
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import neon_utils
from crm_data import dashboard
from tests.test_dashboard_daily_sales import _page

EDITOR = {"role": "EDITOR", "email": "editor@example.invalid", "staff_name": "ผู้ดูแลระบบ"}
STAFF = {"role": "พนักงาน", "staff_code": "T01"}
ROWS = [
    {"id": 11, "order_id": "A1", "phone1": "0800000001", "amount": Decimal("150.50"), "staff_code": "T01", "raw_data": {"note": "x"}, "created_at": datetime(2026, 12, 3, 9, 40)},
    {"id": 12, "order_id": "A1", "phone1": "0800000001", "amount": Decimal("0"), "staff_code": "T01", "raw_data": None, "created_at": datetime(2026, 12, 3, 9, 40)},
]


class _Database:
    """Records what is run, in order, and answers like the live one."""

    def __init__(self, rows=(), *, audit_error=None):
        self.rows, self.audit_error = list(rows), audit_error
        self.log, self.params, self.rowcount = [], {}, 0

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def cursor(self):
        return self

    def execute(self, sql, params=None):
        sql = " ".join(sql.split())
        step = next(
            (
                name
                for start, name in (
                    ("select * from public.crm_data_imports", "lock"),
                    ("insert into public.crm_data_audit_log", "audit"),
                    ("delete from public.crm_data_imports", "delete"),
                    ("select a.created_at", "history"),
                )
                if sql.startswith(start)
            ),
            sql,
        )
        self.log.append(step)
        self.params[step] = (sql, params)
        if step == "audit" and self.audit_error:
            raise self.audit_error
        self.rowcount = len(self.rows) if step == "delete" else 0

    def fetchall(self):
        return self.rows

    def fetchone(self):
        return {"id": 1}

    def commit(self):
        self.log.append("commit")

    def rollback(self):
        self.log.append("rollback")


@contextmanager
def _connected(database, tables=("crm_data_audit_log",)):
    with (
        patch.object(neon_utils, "ensure_crm_data_imports_schema", lambda: True),
        patch.object(neon_utils, "ensure_crm_data_audit_log_schema", lambda: True),
        patch.object(neon_utils, "neon_table_exists", lambda name: name in tables),
        patch.object(neon_utils, "neon_connection", lambda: database),
    ):
        yield database


def _raises(error, call):
    try:
        call()
    except error as exc:
        return str(exc)
    raise AssertionError(f"{error.__name__} was not raised")


def test_a_full_copy_is_logged_before_the_rows_go():
    with _connected(_Database(ROWS)) as db:
        # 99 is not a manual order, so the lock query does not return it.
        assert dashboard.delete_sales_report_records(["11", "12", "99"], EDITOR) == 2
    assert db.log == ["lock", "audit", "delete", "commit"]
    lock_sql, _ = db.params["lock"]
    assert lock_sql.endswith("for update") and "'manual_order'" in lock_sql
    assert db.params["delete"][1] == [["11", "12"]]
    request_id, action, entity, key, email, role, name, page, before, after, metadata = db.params["audit"][1]
    assert (action, entity, key, page) == ("DELETE_ORDER", "crm_data_imports", "11", "pages/dashboard.py")
    assert (email, role, name) == ("editor@example.invalid", "EDITOR", "ผู้ดูแลระบบ") and request_id
    copies = before.obj["rows"]
    assert [set(copy) for copy in copies] == [set(row) for row in ROWS]
    assert copies[0]["amount"] == "150.50" and copies[0]["phone1"] == "0800000001" and copies[0]["raw_data"] == {"note": "x"}
    assert after.obj["deleted_record_ids"] == ["11", "12"] and metadata.obj == {"order_ids": ["A1"]}


def test_nothing_is_deleted_when_the_copy_cannot_be_saved():
    with _connected(_Database(ROWS, audit_error=RuntimeError("log is down"))) as db:
        assert _raises(RuntimeError, lambda: dashboard.delete_sales_report_records(["11"], EDITOR)) == "log is down"
    assert db.log == ["lock", "audit", "rollback"]


def test_rows_already_gone_leave_no_entry():
    with _connected(_Database()) as db:
        assert dashboard.delete_sales_report_records(["11"], EDITOR) == 0
    assert db.log == ["lock", "rollback"]


def test_each_delete_gets_its_own_entry():
    seen = set()
    for _ in range(2):
        with _connected(_Database(ROWS)) as db:
            dashboard.delete_sales_report_records(["11"], EDITOR)
        seen.add(db.params["audit"][1][0])
    assert len(seen) == 2


def test_history_scope_follows_the_report():
    with _connected(_Database()) as db:
        dashboard.fetch_delete_history(EDITOR, 5)
        sql, params = db.params["history"]
        assert params == [5] and "staff_code" not in sql and "a.action_type = 'DELETE_ORDER'" in sql
        dashboard.fetch_delete_history(STAFF, 5)
        sql, params = db.params["history"]
        assert params == ["T01", 5] and "line->>'staff_code' = %s" in sql
        db.log.clear()
        assert dashboard.fetch_delete_history({"role": "พนักงาน", "staff_code": ""}) == []
        _raises(PermissionError, lambda: dashboard.fetch_delete_history({"role": "ทั่วไป"}))
        assert db.log == []


def test_history_is_empty_before_the_log_exists():
    with _connected(_Database(), tables=()) as db:
        assert dashboard.fetch_delete_history(EDITOR) == [] and db.log == []


def _line(**changes):
    return {
        "deleted_at": datetime(2026, 12, 25, 9, 36, 52), "deleted_by": "EDITOR", "source_page": "pages/dashboard.py", "order_id": "A1",
        "sku": "SP1", "product_name": "ของ", "quantity": "2", "amount": "100.00", "owner": "ทดสอบ", **changes,
    }


def _history_toggle(app):
    return next((toggle for toggle in app.toggle if "ประวัติการลบ" in toggle.label), None)


def test_page_loads_the_history_only_when_asked():
    calls = []

    def history(_user, limit):
        calls.append(limit)
        return [_line(), _line(source_page="pages/customers.py", order_id=None, quantity=None, amount=None), _line(source_page="other")]

    with _page() as page, patch.object(neon_utils, "fetch_delete_history", history):
        app = page.app.run()
        assert not app.exception and calls == []
        _history_toggle(app).set_value(True).run()
        assert not app.exception and calls == [100]
        table = page.tables[-1][0]
        assert list(table.iloc[0]) == ["25/12/2569 09:36", "EDITOR", "A1", "SP1 ของ", 2.0, 100.0, "ทดสอบ", "Dashboard"]
        assert list(table["ลบจาก"]) == ["Dashboard", "หน้าลูกค้า", "ฐานข้อมูล"]
        assert list(table["เลขคำสั่งซื้อ"]) == ["A1", "-", "A1"]


def test_page_shows_the_history_on_a_day_without_orders():
    with _page(rows=[]) as page, patch.object(neon_utils, "fetch_delete_history", lambda *_: []):
        app = page.app.run()
        _history_toggle(app).set_value(True).run()
        assert any("ยังไม่มีประวัติการลบ" in info.value for info in app.info)


def test_page_hides_the_history_from_roles_that_may_not_delete():
    with _page(role="ทั่วไป") as page:
        app = page.app.run()
        assert not app.exception and _history_toggle(app) is None


def test_page_hides_the_raw_error():
    with _page() as page, patch.object(neon_utils, "fetch_delete_history", side_effect=RuntimeError("secret detail")):
        app = page.app.run()
        _history_toggle(app).set_value(True).run()
        assert "รหัสอ้างอิง" in app.error[0].value and "secret detail" not in app.error[0].value
