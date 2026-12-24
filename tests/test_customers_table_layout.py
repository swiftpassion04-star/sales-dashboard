"""The customers list stays on the light panel and renders as one table."""

import ast
import re
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

SOURCE = (ROOT / "pages" / "customers.py").read_text(encoding="utf-8")
CSS = (ROOT / "ui" / "clay_theme.css").read_text(encoding="utf-8")


def _page():
    """Real helpers from the page, without running main() or set_page_config()."""
    tree = ast.parse(SOURCE)
    tree.body = [n for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom, ast.Assign, ast.FunctionDef))]
    ns = {"__name__": "customers"}
    exec(compile(tree, "customers.py", "exec"), ns)
    return ns


page = _page()


def _widgets(selected=""):
    st = MagicMock()
    st.columns.side_effect = lambda spec: [st] * (spec if isinstance(spec, int) else len(spec))
    st.session_state = {"customers_selected_id": selected}
    return st


def _markdown(st):
    return [c.args[0] for c in st.markdown.call_args_list]


def test_work_panel_cannot_shrink_below_its_content():
    rule = re.search(r"\.stApp:has\(\.crm-clay-v20\) \.block-container\{(.*?)\}", CSS, re.S).group(1)
    assert "min-height:calc(100dvh - 52px)" in rule
    assert "flex:none" in rule


def test_follow_status_is_worded_for_people_but_the_stored_marker_is_untouched():
    for stored, shown in (("scheduled", "นัดติดตาม"), ("done", "ติดตามแล้ว"), ("missed", "เลยกำหนด")):
        assert f">{shown}<" in page["follow_status_html"](stored)
        # The edit form preselects its dropdown from this value.
        assert page["follow_marker_display"](stored) == stored
    for marker in ("0", "1", "2", "3", "RESET"):
        assert f">{marker}<" in page["follow_status_html"](marker)


def test_unknown_follow_status_is_escaped():
    assert "<script" not in page["follow_status_html"]("<script>x</script>")


def test_list_never_emits_a_dangling_div_or_a_markdown_bullet():
    st = _widgets()
    rows = [{"id": 1, "customer": "", "product_url": ""}, {"id": 2, "customer": "A", "product_url": "https://example.test"}]
    with patch.dict(page, st=st, can_assign_customer_owner=lambda user: False):
        page["render_customer_table"](rows, {})
    for text in _markdown(st):
        assert text.count("<div") == text.count("</div>"), text
    shown = _markdown(st) + [c.args[0] for c in st.write.call_args_list]
    assert "-" not in shown
    st.container.assert_any_call(key="customers_table")


def test_order_history_is_a_single_table():
    st = _widgets()
    rows = [{"order_id": str(n), "product_name": "<b>x</b>"} for n in range(3)]
    with patch.dict(page, st=st):
        page["render_order_history"](rows)
    tables = [text for text in _markdown(st) if "crm-table" in text]
    assert len(tables) == 1
    assert tables[0].count('class="crm-table-row"') == 3
    assert tables[0].count("<div") == tables[0].count("</div>")
    assert "<b>x</b>" not in tables[0]
