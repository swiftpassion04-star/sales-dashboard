from io import BytesIO

import openpyxl

from ui.sales_export_ui import SALES_EXPORT_HEADERS, build_sales_export_xlsx


def test_editor_workbook_appends_first_phone_as_text_without_a_formula():
    inputs = [
        {"order_id": "321", "order_phone": "0810000001"},
        {"order_id": "321", "order_phone": "0810000001"},
        {"order_id": "346", "order_phone": " 0920000001 "},
        {"order_id": "322", "order_phone": None},
        {"order_id": "323", "order_phone": "=1+1"},
    ]
    data = build_sales_export_xlsx(inputs, include_phone=True)
    tab = openpyxl.load_workbook(BytesIO(data)).active
    assert [c.value for c in tab[1]] == [*SALES_EXPORT_HEADERS, "เบอร์โทร"]
    assert [tab[f"I{i}"].value for i in range(2, 7)] == [
        "0810000001", "0810000001", "0920000001", None, None,
    ]
    assert tab["I2"].data_type == "s"
    assert tab["I2"].number_format == "@"


def test_standard_workbook_does_not_export_phone_even_if_row_has_it():
    data = build_sales_export_xlsx([{"order_id": "321", "order_phone": "0810000001"}])
    tab = openpyxl.load_workbook(BytesIO(data)).active
    assert [c.value for c in tab[1]] == SALES_EXPORT_HEADERS
    assert tab.max_column == 8


def test_dashboard_button_keeps_current_slice_and_observes_customer_export_permission(monkeypatch):
    from pathlib import Path

    import auth_utils
    import nav_utils
    import neon_utils
    import streamlit as st
    from streamlit.testing.v1 import AppTest

    user = {"role": "EDITOR", "staff_code": "T01", "is_active": True}
    captured = []
    rows = [{"order_id": str(i), "order_phone": "0810000001"} for i in range(201)]
    monkeypatch.setattr(auth_utils, "require_login", lambda: user)
    monkeypatch.setattr(auth_utils, "current_user", lambda: user)
    monkeypatch.setattr(nav_utils, "render_sidebar_nav", lambda: None)
    monkeypatch.setattr(neon_utils, "fetch_sales_report_owner_options", lambda *_: [])
    monkeypatch.setattr(neon_utils, "fetch_dashboard_kpis", lambda *_: {
        "total_customers": 0, "due_today": 0, "overdue": 0,
        "interested": 0, "won": 0, "latest_update": "",
    })
    def fixture_report(*_, include_daily=True):
        assert include_daily is False
        return {"ready": True, "rows": rows, "summary": {}, "daily": []}
    monkeypatch.setattr(neon_utils, "fetch_sales_report", fixture_report)
    original = st.download_button

    def capture(*args, **kwargs):
        captured.append(kwargs["data"])
        return original(*args, **kwargs)

    monkeypatch.setattr(st, "download_button", capture)
    target = Path(__file__).resolve().parents[1] / "pages" / "dashboard.py"
    for role, width in (("EDITOR", 9), ("STAFF", 8)):
        user["role"] = role
        at = AppTest.from_file(str(target)).run()
        assert not at.exception
        assert len(at.get("download_button")) == 1
        assert all("0810000001" not in e.value for e in at.markdown)
        data = captured[-1]
        tab = openpyxl.load_workbook(BytesIO(data() if callable(data) else data)).active
        assert tab.max_row == 201  # Header + the default visible 200 rows, not all 201.
        assert tab.max_column == width
        assert tab.cell(201, 4).value == "199"
