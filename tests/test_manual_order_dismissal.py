import ast
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace


MANUAL_ORDER = Path(__file__).resolve().parents[1] / "ui" / "manual_order_ui.py"


def test_dismissed_manual_order_stays_closed_on_next_page_run():
    tree = ast.parse(MANUAL_ORDER.read_text(encoding="utf-8"))
    function_names = {
        "_render_manual_order_entry",
        "_dismiss_manual_order_dialog",
        "render_manual_order_dialog",
    }
    state = {"manual_order_dialog_open": True, "manual_product_selector_open": True}
    shown = []
    dismiss_callbacks = []

    def dialog(*args, on_dismiss="ignore", **kwargs):
        dismiss_callbacks.append(on_dismiss)
        return lambda render: render

    st = SimpleNamespace(
        session_state=state,
        dialog=dialog,
        container=lambda **kwargs: nullcontext(),
        columns=lambda _: (nullcontext(), nullcontext()),
        caption=lambda _: None,
        markdown=lambda _: None,
        button=lambda *args, **kwargs: False,
    )
    env = {
        "st": st,
        "perf_trace": lambda *args, **kwargs: nullcontext(),
        "render_manual_order_form": lambda *args: shown.append("order"),
    }
    selected = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in function_names]
    exec(compile(ast.Module(body=selected, type_ignores=[]), str(MANUAL_ORDER), "exec"), env)
    render_entry = env["_render_manual_order_entry"]
    render_entry({}, True)
    assert shown == ["order"]

    dismiss = dismiss_callbacks[0]
    if callable(dismiss):
        dismiss()
    render_entry({}, True)
    assert shown == ["order"], "The dismissed dialog reopened without clicking the Add Order button"
    assert not state["manual_product_selector_open"]
