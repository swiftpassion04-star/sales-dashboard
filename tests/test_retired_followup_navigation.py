import ast
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import nav_utils


ROOT = Path(__file__).resolve().parents[1]


def test_default_keeps_search_and_orders_but_hides_followup(monkeypatch):
    monkeypatch.delenv("SALES_DASHBOARD_ENABLE_LEGACY_FOLLOWUP", raising=False)
    pages = [page for _, links in nav_utils.visible_nav_groups() for _, page in links]
    assert "pages/customers.py" in pages
    assert "pages/import_excel.py" in pages
    assert "pages/followup.py" not in pages


def test_rollback_can_restore_navigation(monkeypatch):
    monkeypatch.setenv("SALES_DASHBOARD_ENABLE_LEGACY_FOLLOWUP", "1")
    assert "pages/followup.py" in [
        page for _, links in nav_utils.visible_nav_groups() for _, page in links
    ]


def test_old_link_redirects_after_auth_without_rendering_old_queue():
    parsed = ast.parse((ROOT / "pages" / "followup.py").read_text())
    main = next(n for n in parsed.body if isinstance(n, ast.FunctionDef) and n.name == "main")
    calls = []
    ns = {
        "legacy_followup_enabled": lambda: False,
        "require_login": lambda: calls.append("auth"),
        "st": SimpleNamespace(switch_page=lambda page: calls.append(page)),
        "CUSTOMERS_PAGE": "pages/customers.py",
        "perf_trace": lambda *a: nullcontext(),
        "_render_followup_page": lambda: calls.append("obsolete queue"),
    }
    exec(compile(ast.Module(body=[main], type_ignores=[]), "followup_page", "exec"), ns)
    ns["main"]()
    assert calls == ["auth", "pages/customers.py"]


def test_search_customer_form_still_offers_original_marker_values():
    parsed = ast.parse((ROOT / "pages" / "customers.py").read_text())
    render = next(n for n in parsed.body if isinstance(n, ast.FunctionDef) and n.name == "render_customer_actions")
    options = next(
        n.value for n in ast.walk(render) if isinstance(n, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "marker_options" for t in n.targets)
    )
    assert ast.literal_eval(options) == ["0", "1", "2", "3", "RESET"]
