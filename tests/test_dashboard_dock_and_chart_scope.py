import ast
from pathlib import Path

from nav_utils import NAV_GROUPS


def test_sidebar_links_resolve_to_existing_pages():
    root = Path(__file__).resolve().parents[1]
    sidebar_targets = {page for _, links in NAV_GROUPS for _, page in links}
    # The floating dock is gone, so the sidebar is the only way to these pages.
    assert {
        "pages/dashboard.py",
        "pages/daily_matrix.py",
        "pages/customers.py",
        "pages/import_excel.py",
    } <= sidebar_targets
    for page in sidebar_targets:
        assert (root / page).is_file(), page


def test_dashboard_uses_table_only_without_chart_calls():
    root = Path(__file__).resolve().parents[1]
    nodes = ast.walk(ast.parse((root / "pages/dashboard.py").read_text(encoding="utf-8")))
    calls = [x for x in nodes if isinstance(x, ast.Call)]
    report = [c for c in calls if isinstance(c.func, ast.Name) and c.func.id == "fetch_sales_report"]
    assert len(report) == 1
    assert not any(isinstance(c.func, ast.Attribute) and c.func.attr in {"line_chart", "altair_chart", "plotly_chart"} for c in calls)
