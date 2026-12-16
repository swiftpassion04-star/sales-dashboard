import ast
from datetime import date
from pathlib import Path
from unittest.mock import patch

import neon_utils
from crm_data import dashboard
from nav_utils import CLAY_DOCK_LINKS, NAV_GROUPS
from test_dashboard_full_totals import Connection, Cursor


def test_exact_dock_links_resolve_to_existing_canonical_pages():
    root = Path(__file__).resolve().parents[1]
    assert CLAY_DOCK_LINKS == (
        ("Dashboard", "pages/dashboard.py"),
        ("ตารางยอดขายรายวัน", "pages/daily_matrix.py"),
        ("ค้นหาลูกค้า", "pages/customers.py"),
        ("เพิ่มคำสั่งซื้อ", "pages/import_excel.py"),
    )
    sidebar_targets = {page for _, links in NAV_GROUPS for _, page in links}
    for _, page in CLAY_DOCK_LINKS:
        assert page in sidebar_targets and (root / page).is_file()


def test_dashboard_uses_table_only_without_chart_calls():
    root = Path(__file__).resolve().parents[1]
    nodes = ast.walk(ast.parse((root / "pages/dashboard.py").read_text()))
    calls = [x for x in nodes if isinstance(x, ast.Call)]
    report = [c for c in calls if isinstance(c.func, ast.Name) and c.func.id == "fetch_sales_report"]
    assert len(report) == 1
    assert any(k.arg == "include_daily" and isinstance(k.value, ast.Constant) and k.value.value is False for k in report[0].keywords)
    assert not any(isinstance(c.func, ast.Attribute) and c.func.attr in {"line_chart", "altair_chart", "plotly_chart"} for c in calls)


def test_table_only_report_keeps_full_totals_and_existing_details_and_skips_daily_sql():
    cursor = Cursor()
    d = date(2026, 12, 16)
    user = {"role": "STAFF", "staff_code": "OP01"}
    with (
        patch.object(neon_utils, "ensure_crm_data_imports_schema"),
        patch.object(neon_utils, "neon_column_exists", return_value=False),
        patch.object(neon_utils, "neon_connection", return_value=Connection(cursor)),
        patch.object(dashboard, "crm_sales_report_ready", return_value=True),
    ):
        full = dashboard.fetch_sales_report(user, d, d)
        assert len(cursor.calls) == 2 and full["daily"]
        cursor.calls.clear()
        lite = dashboard.fetch_sales_report(user, d, d, include_daily=False)
        assert lite == {**full, "daily": []}
        assert len(cursor.calls) == 1
        assert "as sales_date" not in cursor.calls[0][0]
        assert "OP01" in cursor.calls[0][1]
