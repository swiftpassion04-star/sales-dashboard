"""Owner presentation and order attribution, without Streamlit page startup or a DB."""

import ast
import sys
from contextlib import nullcontext
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, call, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from openpyxl import load_workbook

import neon_utils as neon
from ui import customer_export_ui as export
from ui.owner_sync_ui import SKIP_BLANK_OWNER, plan_owner_sync, read_owner_sync_file


def _definitions(path, keep):
    tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
    tree.body = [node for node in tree.body if keep(node)]
    ns = {"__name__": path.stem}
    exec(compile(tree, str(path), "exec"), ns)
    return ns


# Keep real imports, constants and helpers, but never run main() or set_page_config().
def _page(name):
    return _definitions(ROOT / "pages" / name, lambda n: isinstance(
        n, (ast.Import, ast.ImportFrom, ast.Assign, ast.FunctionDef)
    ))


customers = _page("customers.py")
followup = _page("followup.py")
# The earlier workflow suite runs scenarios at import time. Reuse only its widget
# fixtures, not its admin-only dialog namespace or global session state.
widgets = _definitions(ROOT / "tests" / "test_order_dialog_workflows.py", lambda n: getattr(n, "name", "") in {
    "_FakeStreamlit", "_FakeSessionState", "_FakeRerun", "_valid_order_values", "_submit_click",
})
UNASSIGNED = "ไม่มีผู้ดูแล"
STAFF = {"email": "staff@example.test", "role": "พนักงาน", "staff_name": "Current Staff", "staff_code": "C01"}
OTHER = {"owner": "Other Staff", "staff_code": "C02"}
EDITOR = {"email": "editor@example.test", "role": "EDITOR"}


def _customer_widgets():
    st = MagicMock()
    st.columns.side_effect = lambda spec: [st] * (spec if isinstance(spec, int) else len(spec))
    st.form_submit_button.return_value = False
    st.session_state = widgets["_FakeSessionState"]()
    return st


def test_unassigned_is_selectable_even_without_owner_options():
    for names in ([], ["Real Staff"], [UNASSIGNED, "Real Staff"]):
        st = _customer_widgets()
        st.selectbox.side_effect = lambda _, options: UNASSIGNED if UNASSIGNED in options else options[0]
        with patch.dict(customers, st=st, fetch_filter_options=lambda: {"owners": names}):
            filters = customers["render_filters"](EDITOR)
        options = st.selectbox.call_args.args[1]
        assert filters["staff"] == UNASSIGNED
        assert options[0] == "ทั้งหมด" and options.count(UNASSIGNED) == 1
        assert set(names) <= set(options)


def test_unassigned_is_a_display_label_not_an_assignable_staff_member():
    for stored in ("", UNASSIGNED):
        st = _customer_widgets()
        st.session_state.customers_selected_id = "42"
        options = [{"staff_name": "Real Staff", "staff_code": "R1"},
                   {"staff_name": UNASSIGNED, "staff_code": "OLD"}]
        with patch.dict(customers, st=st, fetch_owner_user_options=lambda **_: options,
                        unique_order_history=lambda _: [], render_customer_editor_record_actions=Mock()):
            customers["render_customer_table"]([{"id": "42", "sales_staff": stored, "staff_code": "OLD"}], EDITOR)
        assert call(UNASSIGNED) in st.write.call_args_list
        st.metric.assert_any_call("ผู้ดูแล", UNASSIGNED)
        [choices] = [c.args[1] for c in st.selectbox.call_args_list if c.args[0] == "มอบหมายผู้ดูแล"]
        assert choices == ["Real Staff"]


RAW = {"พนักงานดูแล": "ชื่อเดิม", "จังหวัด": "เชียงใหม่", "ผู้ขาย": "Billing Staff"}


def _check_export(builder, latest=False):
    # Input fields, editable owner cell, optional latest-owner cell.
    cases = [
        ({"owner": "", "latest_owner": ""}, None, None),
        ({"owner": None, "latest_owner": None}, None, None),
        ({"owner": "   "}, None, None),
        ({"owner": "Row Owner", "latest_owner": "Current Owner"}, "Row Owner", "Current Owner"),
        ({"owner": "Row Owner", "latest_owner": None}, "Row Owner", None),
        ({"latest_owner": None}, None, None),
        ({}, "ชื่อเดิม", "ชื่อเดิม"),
        ({"owner": UNASSIGNED}, None, None),
        ({"raw_data": {**RAW, "พนักงานดูแล": f" {UNASSIGNED} "}}, None, None),
    ]
    data = [{"raw_data": RAW, "province": "", **fields} for fields, _, _ in cases]
    content = builder(data, include_latest_owner=True) if latest else builder(data)
    book = load_workbook(BytesIO(content), read_only=True)
    try:
        headers, *cells = book["customers"].values
        rows = [dict(zip(headers, values)) for values in cells]
    finally:
        book.close()
    for row, (fields, owner, latest_owner) in zip(rows, cases, strict=True):
        assert row["พนักงานดูแล"] == owner, fields
        assert row["จังหวัด"] == "เชียงใหม่" and row["พนักงานเปิดบิล"] == "Billing Staff"
        if latest:
            assert row["ผู้ดูแลล่าสุด"] == latest_owner, fields


def test_customer_page_export_keeps_released_owner_blank():
    _check_export(customers["build_customer_export_xlsx"])


def test_shared_export_keeps_released_owner_blank_in_both_modes():
    _check_export(export.build_customer_export_xlsx)
    _check_export(export.build_customer_export_xlsx, latest=True)


def test_unedited_export_cannot_assign_the_old_raw_owner_on_reupload():
    phone = "0812345678"
    data = [{"phone1": phone, "owner": "", "team_code": "CRM_TEAM", "raw_data": RAW}]
    rows, error = read_owner_sync_file(export.build_customer_export_xlsx(data))
    assert not error
    plan = plan_owner_sync(rows, {"ชื่อเดิม": "OLD"}, [{"id": "42", "phone1": phone, "owner": "", "staff_code": ""}])
    assert not plan["updates"] and plan["skipped"][SKIP_BLANK_OWNER] == [phone]


def _submit(row_owner, user=STAFF, *, team="CRM_TEAM", conflict=None, save_error=None):
    row = {"crm_data_import_id": "42", "customer_name": "Customer", "phone1": "0812345678", **row_owner}
    prefix = "followup_order_42"
    result = SimpleNamespace(errors=[], reruns=0)
    st = widgets["_FakeStreamlit"](widgets["_FakeSessionState"](), widgets["_valid_order_values"](prefix),
                                  widgets["_submit_click"](prefix), result)
    st.text_input = Mock(wraps=st.text_input)
    result.check = Mock(return_value=conflict)
    result.team_lookup = Mock(side_effect=team) if isinstance(team, Exception) else Mock(return_value=team)
    directory = SimpleNamespace(clean=neon.clean, fetch_current_user_team_code=result.team_lookup,
                                should_enforce_duplicate_phone_lock=neon.should_enforce_duplicate_phone_lock,
                                find_duplicate_valid_order_by_phones=result.check)
    result.save = Mock(return_value={"ids": ["97"]}, side_effect=save_error)
    result.follow = Mock()
    with patch.dict(followup, st=st, neon=directory, fetch_popup_product_options=lambda: [],
                    perf_trace=lambda *a, **kw: nullcontext(), render_popup_product_picker=Mock(),
                    clear_cached_functions_safely=Mock(), upsert_manual_order_items=result.save,
                    upsert_lead_followup=result.follow):
        followup["prepare_popup_order_state"](prefix, row)
        st.session_state[f"{prefix}_items"] = [{"sku": "SKU1", "product_name": "Item", "qty": 1, "amount": "120"}]
        try:
            followup["_render_order_dialog"](row, user)
        except widgets["_FakeRerun"]:
            pass
    result.shown_owner = [c.kwargs["value"] for c in st.text_input.call_args_list if c.args[0] == "ผู้ดูแล"]
    return result


def _assert_saved(result, owner, code, email):
    assert not result.errors, result.errors
    assert result.shown_owner == [owner]
    result.save.assert_called_once()
    result.follow.assert_called_once()
    order, _items = result.save.call_args.args
    follow, = result.follow.call_args.args
    assert (order["owner"], order["staff_code"], order["uploaded_by"]) == (owner, code, email)
    assert (follow["owner"], follow["staff_code"], follow["updated_by"]) == (owner, code, email)
    assert follow["customer_key"] == "customer_id:97"
    assert order["force_owner_update"] is False


def test_staff_order_and_followup_use_the_same_actor_for_released_or_stale_rows():
    for row in ({"owner": None, "staff_code": "OLD"}, OTHER):
        result = _submit(row)
        _assert_saved(result, "Current Staff", "C01", STAFF["email"])
        result.check.assert_called_once_with("0899999999", "", "Current Staff", "C01")


def test_crm_conflict_is_checked_as_the_signed_in_staff():
    result = _submit(OTHER, conflict=OTHER)
    result.check.assert_called_once_with("0899999999", "", "Current Staff", "C01")
    result.save.assert_not_called()
    result.follow.assert_not_called()
    assert result.errors


def test_popup_uses_the_same_mapped_name_and_code_as_manual_entry():
    user = dict(STAFF, staff_name="  Real  Staff (C01) (C01) ", staff_code=" (C01) ")
    result = _submit(OTHER, user)
    _assert_saved(result, "Real Staff (C01)", "C01", STAFF["email"])
    result.check.assert_called_once_with("0899999999", "", "Real Staff (C01)", "C01")


def test_editor_can_still_order_on_behalf_of_an_existing_owner():
    result = _submit(OTHER, EDITOR)
    _assert_saved(result, "Other Staff", "C02", EDITOR["email"])
    result.check.assert_not_called()


def test_non_crm_staff_order_on_their_own_side_even_from_a_stale_crm_row():
    row = dict(OTHER, team_code="CRM_TEAM", uploaded_by="other@example.test")
    for team, code in (("UPSELL_TEAM", "UP01"), (None, "UT01")):
        user = dict(STAFF, staff_name="Open Side Staff", staff_code=code, email="open@example.test")
        result = _submit(row, user, team=team)
        _assert_saved(result, "Open Side Staff", code, "open@example.test")
        result.team_lookup.assert_called_once_with("open@example.test")
        result.check.assert_not_called()
        assert result.save.call_args.args[0].get("team_code") != "CRM_TEAM"


def test_incomplete_mapping_cannot_borrow_a_name_or_code_from_the_other_identity():
    for field in ("staff_name", "staff_code", "email"):
        result = _submit(OTHER, dict(STAFF, **{field: " "}))
        assert result.errors, field
        result.check.assert_not_called()
        result.save.assert_not_called()
        result.follow.assert_not_called()
    result = _submit(dict(OTHER, staff_code=""), dict(STAFF, role="EDITOR"))
    assert result.errors
    result.save.assert_not_called()


def test_failed_team_lookup_is_not_a_no_team_exemption():
    result = _submit(OTHER, team=RuntimeError("internal lookup detail"))
    assert result.errors and "internal lookup detail" not in str(result.errors)
    result.save.assert_not_called()
    result.follow.assert_not_called()


def test_transaction_rejection_after_precheck_never_writes_followup():
    result = _submit({"owner": "", "staff_code": "OLD"}, save_error=ValueError("owner changed"))
    result.save.assert_called_once()
    assert result.save.call_args.args[0]["staff_code"] == "C01"
    assert result.errors and result.reruns == 0
    result.follow.assert_not_called()
