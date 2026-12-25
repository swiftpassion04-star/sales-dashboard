"""Regression checks: bounded detail does not truncate report totals."""
from datetime import date
from unittest.mock import patch

from crm_data import dashboard
import neon_utils


class Cursor:
    def __init__(self):
        self.result = []
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def execute(self, sql, params):
        self.calls.append((sql, params))
        if "as report_totals" in sql:
            self.result = [
                dict(sale_type="NEW_ORDER", amount=1, order_id="visible",
                     report_totals=[
                         dict(sale_type="NEW_ORDER", sales_amount=1990, order_count=1001),
                         dict(sale_type="⭐UPSELL", sales_amount=10, order_count=1),
                     ],
                     # jsonb hands dates over as text.
                     report_daily=[
                         dict(sales_date="2026-12-15", sale_type="NEW_ORDER", sales_amount=990, order_count=1),
                         dict(sales_date="2026-12-16", sale_type="NEW_ORDER", sales_amount=1000, order_count=1000),
                         dict(sales_date="2026-12-16", sale_type="⭐UPSELL", sales_amount=10, order_count=1),
                     ])
            ]
        else:
            raise AssertionError(sql)

    def fetchall(self):
        return self.result


class Connection:
    def __init__(self, cursor):
        self.cursor_instance = cursor

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def cursor(self):
        return self.cursor_instance


def test_summary_uses_full_db_totals_but_returns_only_bounded_detail():
    c = Cursor()
    run_date = date(2026, 12, 16)
    dashboard.fetch_sales_report.clear()
    with (
        patch.object(neon_utils, "ensure_crm_data_imports_schema"),
        patch.object(neon_utils, "neon_column_exists", return_value=False),
        patch.object(neon_utils, "neon_connection", return_value=Connection(c)),
        patch.object(dashboard, "crm_sales_report_ready", return_value=True),
    ):
        user = {"role": "STAFF", "staff_code": "OP01"}
        result = dashboard.fetch_sales_report(user, run_date, run_date)
        assert dashboard.fetch_sales_report(user, run_date, run_date) == result
    assert result["summary"]["NEW_ORDER"]["order_count"] == 1001
    assert result["summary"]["NEW_ORDER"]["sales_amount"] == 1990
    assert result["summary"]["TOTAL"]["order_count"] == 1002
    assert result["summary"]["TOTAL"]["sales_amount"] == 2000
    assert result["summary"]["UPSELL"]["order_count"] == 0
    assert len(result["rows"]) == 1
    assert not {"report_totals", "report_daily"} & set(result["rows"][0])
    # Totals, days and rows come from one query, and the repeat from the cache.
    assert len(c.calls) == 1
    newest, oldest = result["daily"]
    assert (newest["sales_date"], oldest["sales_date"]) == (date(2026, 12, 16), date(2026, 12, 15))
    assert (newest["NEW_ORDER"], newest["⭐UPSELL"], newest["UPSELL"]) == (1000, 10, 0)
    assert (newest["sales_amount"], newest["order_count"]) == (1010, 1001)
    assert sum(day["sales_amount"] for day in result["daily"]) == result["summary"]["TOTAL"]["sales_amount"]
    for sql, params in c.calls:
        assert "d.staff_code = %s" in sql and "OP01" in params
        assert "d.created_at >= %s" in sql and "d.created_at < %s" in sql
    sql, params = c.calls[0]
    assert "count(distinct" in sql.lower()
    assert "from base" in sql.lower()
    assert params[-1] == 1000
