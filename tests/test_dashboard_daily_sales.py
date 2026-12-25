"""Dashboard: no customer KPIs, a daily sales table with its file, and multi-row delete."""
from contextlib import contextmanager
from datetime import date, datetime, timezone
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import openpyxl
from streamlit.testing.v1 import AppTest

import auth_utils
import nav_utils
import neon_utils
from crm_data import common, dashboard
from ui import sales_export_ui

ROOT = Path(__file__).resolve().parents[1]


def _day(day, new=0.0, star_up=0.0, orders=1):
    return {
        "sales_date": day, "NEW_ORDER": new, "⭐NEW_ORDER": 0.0, "UPSELL": 0.0, "⭐UPSELL": star_up,
        "order_count": orders, "sales_amount": new + star_up,
    }


DAILY = [_day(date(2026, 12, 25), 300.0, 50.0, 3), _day(date(2026, 12, 24), 100.0)]
TOTAL = {"sales_amount": 450.0, "order_count": 4, "aov": 112.5}


def _row(number, *, can_delete=True):
    return {
        "order_id": f"A{number}", "sale_time": "09:00", "sale_type": "NEW_ORDER", "sku": "SP1", "product_name": "ของ",
        "quantity": 1, "amount": 100.0 * number, "created_staff": "ทดสอบ", "record_ids": [f"id{number}"],
        "can_delete": can_delete,
    }


@contextmanager
def _page(*, role="EDITOR", rows=None, selected=()):
    """The real page with a fake report. `selected` stands in for the ticked rows."""
    user = {"role": role, "staff_code": "T01", "is_active": True}
    deleted, tables = [], []
    state = SimpleNamespace(rows=rows if rows is not None else [_row(1), _row(2, can_delete=False), _row(3)], selected=selected)

    def report(*_):
        return {
            "ready": True, "rows": state.rows, "daily": DAILY, "summary": {"TOTAL": TOTAL},
            "fetched_at": datetime(2026, 12, 25, 7, 8, 9, tzinfo=common.BANGKOK_TZ),
        }

    def no_kpis(*_):
        raise AssertionError("the dashboard must not load customer KPIs")

    def dataframe(data, **kwargs):
        tables.append((data, kwargs))
        return SimpleNamespace(selection=SimpleNamespace(rows=list(state.selected)))

    def delete(ids, _user):
        deleted.append(ids)
        return len(ids)

    with (
        patch.object(auth_utils, "require_login", lambda: user),
        patch.object(auth_utils, "current_user", lambda: user),
        patch.object(nav_utils, "render_sidebar_nav", lambda: None),
        patch.object(neon_utils, "fetch_sales_report_owner_options", lambda *_: []),
        patch.object(neon_utils, "fetch_dashboard_kpis", no_kpis),
        patch.object(neon_utils, "fetch_sales_report", report),
        patch.object(neon_utils, "delete_sales_report_records", delete),
        patch("streamlit.dataframe", dataframe),
    ):
        app = AppTest.from_file(str(ROOT / "pages" / "dashboard.py"), default_timeout=20)
        yield SimpleNamespace(app=app, state=state, deleted=deleted, tables=tables)


def test_page_has_no_customer_kpis_and_shows_the_daily_table():
    with _page() as page:
        app = page.app.run()
        assert not app.exception
        labels = [metric.label for metric in app.metric]
        assert "ลูกค้าทั้งหมด" not in labels and "ต้องติดตามวันนี้" not in labels
        assert "ยอดขายรวม" in labels
        table = next(m.value for m in app.markdown if 'class="sales-sheet-grid daily-sales-grid"' in m.value)
        assert table.index("ศ. 25/12/2569") < table.index("พฤ. 24/12/2569") < table.index(">รวม<")
        assert table.count("450.00") == 1 and ">4<" in table
        assert any("07:08:09" in caption.value for caption in app.caption)
        assert len(app.get("download_button")) == 2
        app.toggle[0].set_value(True).run()
        assert not app.exception and any("ทุก 15 วินาที" in caption.value for caption in app.caption)


def test_daily_file_matches_the_table():
    sheet = openpyxl.load_workbook(BytesIO(sales_export_ui.build_daily_sales_xlsx(DAILY, {**_day(None, 400.0, 50.0, 4)}))).active
    rows = list(sheet.iter_rows(values_only=True))
    assert rows[0] == ("วันที่", "NEW ORDER", "⭐NEW ORDER", "UPSELL", "⭐UPSELL", "จำนวนออเดอร์", "ยอดขายรวม")
    assert rows[1] == ("25/12/2569", 300, 0, 0, 50, 3, 350)
    assert rows[-1] == ("รวม", 400, 0, 0, 50, 4, 450)


def test_several_ticked_rows_are_deleted_only_after_confirming():
    with _page(selected=(0, 1)) as page:
        app = page.app.run()
        # Only deletable rows are offered, numbered as in the table above them.
        assert list(page.tables[-1][0]["ลำดับ"]) == [1, 3]
        assert page.tables[-1][1]["selection_mode"] == "multi-row"
        assert "A1, A3" in app.warning[0].value and "400.00" in app.warning[0].value
        button = next(b for b in app.button if b.label == "ลบ 2 รายการ")
        assert button.disabled and page.deleted == []
        app.checkbox[0].check().run()
        next(b for b in app.button if b.label == "ลบ 2 รายการ").click().run()
        assert page.deleted == [["id1", "id3"]]
        assert any("ลบแล้ว 2 รายการ" in message.value for message in app.toast)


def test_changing_the_selection_or_the_rows_asks_again():
    with _page(selected=(0,)) as page:
        app = page.app.run()
        app.checkbox[0].check().run()
        assert app.checkbox[0].value is True
        page.state.selected = (0, 1)
        app.run()
        assert app.checkbox[0].value is False
        before = page.tables[-1][1]["key"]
        page.state.rows = page.state.rows[1:]
        app.run()
        assert page.tables[-1][1]["key"] != before


def test_a_role_that_may_not_delete_sees_no_delete_section():
    with _page(role="ทั่วไป", selected=(0,)) as page:
        app = page.app.run()
        assert not app.exception and page.tables == [] and not app.checkbox


def test_a_failed_delete_hides_the_raw_error():
    with _page(selected=(0,)) as page, patch.object(
        neon_utils, "delete_sales_report_records", side_effect=RuntimeError("secret detail")
    ):
        app = page.app.run()
        app.checkbox[0].check().run()
        next(b for b in app.button if b.label == "ลบ 1 รายการ").click().run()
        assert "รหัสอ้างอิง" in app.error[0].value and "secret detail" not in app.error[0].value


def test_today_is_the_thai_day_before_seven_in_the_morning():
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 24, 20, 0, tzinfo=timezone.utc).astimezone(tz)

    with patch.object(common, "datetime", Clock):
        assert common.bangkok_today() == date(2026, 12, 25)
    source = (ROOT / "pages" / "dashboard.py").read_text(encoding="utf-8")
    assert "date.today()" not in source and "datetime.now()" not in source


class _Cursor:
    def __init__(self, rows):
        self.rows, self.calls = rows, []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def cursor(self):
        return self

    def execute(self, sql, params=None):
        self.calls.append((" ".join(sql.split()), params))

    def fetchall(self):
        return self.rows

    def fetchone(self):
        return self.rows[0]


def test_column_checks_share_one_query():
    cursor = _Cursor([{"column_name": "amount"}, {"column_name": "quantity"}])
    neon_utils._neon_table_columns.clear()
    with (
        patch.object(neon_utils, "ensure_crm_data_imports_schema"),
        patch.object(neon_utils, "neon_connection", return_value=cursor),
    ):
        found = [neon_utils.neon_column_exists("crm_data_imports", c) for c in ("amount", "quantity", "missing")]
    neon_utils._neon_table_columns.clear()
    assert found == [True, True, False] and len(cursor.calls) == 1


def test_kpi_query_matches_followups_with_equality_joins():
    cursor = _Cursor([{"total_customers": 5}])
    dashboard.fetch_dashboard_kpis.clear()
    with (
        patch.object(neon_utils, "ensure_crm_data_imports_schema"),
        patch.object(neon_utils, "neon_connection", return_value=cursor),
    ):
        assert dashboard.fetch_dashboard_kpis({"role": "EDITOR"})["total_customers"] == 5
    dashboard.fetch_dashboard_kpis.clear()
    sql = cursor.calls[0][0]
    # An OR across phone columns is what made this take most of a minute.
    assert "lateral" not in sql
    for match in ("l.crm_data_import_id = d.id", "l.phone1 = d.phone1", "l.phone1 = d.phone2", "l.phone2 = d.phone1", "l.phone2 = d.phone2"):
        assert match in sql


def test_saving_an_order_clears_the_cached_report():
    for name in ("ui/crm_manual_order_ui.py", "ui/manual_order_ui.py"):
        source = (ROOT / name).read_text(encoding="utf-8")
        cleared = source.split("neon.clear_cached_data_functions(", 1)[1].split(")", 1)[0]
        assert "neon.fetch_sales_report," in cleared and "neon.fetch_dashboard_kpis," in cleared, name
    followup = (ROOT / "pages/followup.py").read_text(encoding="utf-8")
    assert 'getattr(neon, "fetch_sales_report", None)' in followup
