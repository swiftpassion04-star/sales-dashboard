"""Collect actual sales queries for an offline PGlite compatibility run."""
import json
from datetime import date
from unittest.mock import patch

import neon_utils
from crm_data import dashboard
from test_dashboard_full_totals import Connection, Cursor

TEST_DATE = date(2026, 12, 16)
captured = {}
for case, user, owner, limit in (
    ("editor", {"role": "EDITOR"}, "ทั้งหมด", 1000),
    ("admin", {"role": "ADMIN"}, "ทั้งหมด", 1000),
    ("staff", {"role": "STAFF", "staff_code": "T01"}, "ทั้งหมด", 1000),
    ("editor_filtered", {"role": "EDITOR"}, "Alpha", 1),
):
    cursor = Cursor()
    with (
        patch.object(neon_utils, "ensure_crm_data_imports_schema"),
        patch.object(neon_utils, "neon_column_exists", return_value=False),
        patch.object(neon_utils, "neon_connection", return_value=Connection(cursor)),
        patch.object(dashboard, "crm_sales_report_ready", return_value=True),
    ):
        dashboard.fetch_sales_report_rows(user, TEST_DATE, TEST_DATE, owner, limit, include_summary=True)
    assert len(cursor.calls) == 1
    captured[case] = cursor.calls[0]
print(json.dumps(captured, default=str, ensure_ascii=False))
