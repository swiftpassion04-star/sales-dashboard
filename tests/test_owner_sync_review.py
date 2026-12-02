"""Owner-sync preview and confirmation, with no live CRM or workbook on disk."""

from contextlib import ExitStack
from io import BytesIO
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import pandas as pd
from streamlit.testing.v1 import AppTest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ui import owner_sync_ui as ui


A, B, C, D = "0811111111", "0822222222", "0833333333", "0844444444"
NONE = "ไม่มีผู้ดูแล"
STAFF = {"นิด": "NID", "พร": "PORN"}
EDITOR = {"email": "editor@example.test", "role": "EDITOR"}


def excel(phone, owner, secondary="", team="CRM Team"):
    return {"เบอร์โทร": phone, "เบอร์สำรอง": secondary, "พนักงานดูแล": owner, "ทีม": team}


def crm(row_id, phone, owner="พร", code="PORN", **extra):
    return dict(id=row_id, phone1=phone, phone2="", owner=owner, staff_code=code,
                customer_name="มาลี", version="v" + row_id) | extra


def test_release_includes_indirect_group_rows_and_guards_even_unchanged_rows():
    db = [
        crm("1", C, owner="  Former  ", active_owner="", group_key="g", matched_phones=[A, B]),
        crm("2", D, owner=None, code=None, released=True, group_key="g"),
        crm("3", "", owner="  พร  ", group_key="g", active_owner="พร"),
        crm("4", "0855555555", group_key="unrelated"),
    ]
    rows = [excel(C, "พร", team="Upsell Team"), excel(A, " " + NONE + " "), excel(B, NONE)]
    plan = ui.plan_owner_sync(rows, STAFF, db + [db[0]])
    assert len(plan["updates"]) == 1
    update = plan["updates"][0]
    assert (update["action"], update["owner"], update["staff_code"]) == ("release", "", "")
    assert update["phones"] == [A, B] and update["phone"] in (A, B)
    assert update["row_ids"] == ["3"]
    assert {r["id"]: r["owner"] for r in update["previous"]} == {"3": "  พร  "}
    snap = {r["id"]: r for r in update["snapshot"]}
    assert len(update["snapshot"]) == 3
    assert {key: row["version"] for key, row in snap.items()} == {"1": "v1", "2": "v2", "3": "v3"}
    assert snap["1"]["owner"] == "  Former  " and snap["1"]["staff_code"] == "PORN"
    assert snap["2"]["released"] is True and snap["2"]["owner"] is None
    detail, = plan["details"]
    assert detail["excel_rows"] == [3, 4] and detail["changed_rows"] == 1 and detail["matched_rows"] == 3
    assert set(detail["old_owners"]) == {NONE, "พร"} and detail["new_owner"] == NONE


def test_only_the_exact_trimmed_release_marker_can_request_a_release():
    rows = [excel(A, "\t" + NONE + " "), excel(B, "  "), excel(C, "ไม่มี ผู้ดูแล"), excel(D, NONE + ".")]
    plan = ui.plan_owner_sync(rows, STAFF, [crm(str(i), p) for i, p in enumerate([A, B, C, D])])
    assert [(u["phone"], u["action"]) for u in plan["updates"]] == [(A, "release")]
    assert plan["skipped"][ui.SKIP_BLANK_OWNER] == [B]
    assert set(plan["skipped"][ui.SKIP_UNKNOWN_OWNER]) == {C, D}


def test_repeated_release_and_unchanged_assignment_are_not_writes():
    rows = [excel(A, NONE), excel(B, "นิด"), excel(C, "พร")]
    db = [crm("1", A, released=True), crm("2", B, "นิด", "NID", released=True), crm("3", C)]
    plan = ui.plan_owner_sync(rows, STAFF, db)
    assert plan["unchanged_customers"] == 2
    assert [(u["action"], u["row_ids"]) for u in plan["updates"]] == [("assign", ["2"])]
    assert plan["updates"][0]["staff_code"] == "NID"


def test_an_explicit_release_of_naturally_blank_or_inactive_owners_is_unchanged():
    rows = [excel(A, NONE), excel(B, NONE), excel(C, NONE), excel(D, NONE)]
    db = [crm("1", A, owner=None, code=""), crm("2", B, active_owner=""),
          crm("3", C, active_owner=None), crm("4", D, owner="พร")]
    plan = ui.plan_owner_sync(rows, STAFF, db)
    assert plan["counts"] == {"assign": 0, "release": 1, "unchanged": 3, "skipped": 0}
    assert [(u["phone"], u["row_ids"]) for u in plan["updates"]] == [(D, ["4"])]
    for detail in plan["details"][:3]:
        assert detail["action"] == "unchanged" and detail["changed_rows"] == 0
        assert detail["old_owners"] == [NONE] and detail["new_owner"] == NONE


def test_disagreeing_primary_and_indirect_alias_skip_the_entire_group():
    rows = [excel(A, "นิด"), excel("", NONE, secondary=B)]
    db = [crm("1", A, group_key="linked"), crm("2", C, group_key="linked", matched_phones=[B])]
    plan = ui.plan_owner_sync(rows, STAFF, db)
    assert not plan["updates"] and set(plan["skipped"][ui.SKIP_CONFLICT]) == {A, B}
    detail, = plan["details"]
    assert detail["excel_rows"] == [2, 3] and detail["reason"] == ui.SKIP_CONFLICT


def test_blanks_abstain_in_a_confirmed_group_and_only_nonblank_instructions_vote():
    db = [crm("1", A, group_key="g", matched_phones=[A, B]), crm("2", C, group_key="g")]
    for value, action in ((NONE, "release"), ("นิด", "assign"), (" ", "skipped")):
        rows = [excel(A, ""), excel(B, value), excel(C, None)]
        plan = ui.plan_owner_sync(rows, STAFF, db)
        detail, = plan["details"]
        assert detail["action"] == action and detail["excel_rows"] == [2, 3, 4]
        if action == "skipped":
            assert not plan["updates"] and detail["reason"] == ui.SKIP_BLANK_OWNER
            assert plan["blank_rows_in_file"] == 3
        else:
            assert detail["blank_excel_rows"] == [2, 4] and plan["blank_rows_in_file"] == 2
            assert plan["updates"][0]["phones"] == [A, B, C]
            assert plan["updates"][0]["row_ids"] == ["1", "2"]
        conflict = ui.plan_owner_sync(rows + [excel(A, "พร"), excel(B, "นิด")], STAFF, db)
        assert not conflict["updates"] and conflict["details"][0]["reason"] == ui.SKIP_CONFLICT


def test_an_unmatched_directive_cannot_reach_a_db_group_through_a_blank_spreadsheet_row():
    plan = ui.plan_owner_sync([excel(A, "", secondary=B), excel(B, NONE)], STAFF, [crm("1", A)])
    assert not plan["updates"] and plan["counts"]["skipped"] == 2
    assert plan["skipped"][ui.SKIP_NO_MATCH] == [B]


def test_directly_overlapping_ids_without_group_keys_are_never_written_twice():
    db = [crm("1", A, phone2=B), crm("2", B), crm("1", A, phone2=B)]
    plan = ui.plan_owner_sync([excel(A, "นิด"), excel(B, "นิด")], STAFF, db)
    assert len(plan["updates"]) == 1
    update = plan["updates"][0]
    assert sorted(update["row_ids"]) == ["1", "2"] and update["phones"] == [A, B]
    assert len(update["snapshot"]) == 2
    assert not ui.plan_owner_sync([excel(A, NONE), excel(B, "นิด")], STAFF, db)["updates"]


def test_an_uploaded_secondary_cannot_merge_two_separate_db_customers():
    rows = [excel(A, "นิด", secondary=B), excel(B, "นิด")]
    db = [crm("1", A, group_key="customer-a"), crm("2", B, group_key="customer-b")]
    plan = ui.plan_owner_sync(rows, STAFF, db)
    assert not plan["updates"] and plan["counts"]["skipped"] == 2
    assert [(d["phones"], d["excel_rows"]) for d in plan["details"]] == [([A], [2]), ([B], [2, 3])]


def test_active_options_with_ambiguous_names_cannot_be_chosen():
    staff = [
        {"staff_name": "Nid Dee", "staff_code": "A", "is_active": True},
        {"staff_name": "Nid Dee", "staff_code": "B", "is_active": True},
        {"staff_name": "พร", "staff_code": "P", "is_active": False},
    ]
    plan = ui.plan_owner_sync([excel(A, " nid   DEE "), excel(B, "พร")], staff, [crm("1", A), crm("2", B)])
    assert not plan["updates"]
    assert plan["skipped"][ui.SKIP_AMBIGUOUS_OWNER] == [A]
    assert plan["skipped"][ui.SKIP_UNKNOWN_OWNER] == [B]


def test_two_active_names_for_one_code_are_ambiguous_but_equivalent_spellings_are_not():
    staff = [
        {"staff_name": "Pat Dee", "staff_code": "P"}, {"staff_name": "Pam", "staff_code": " p "},
        {"staff_name": "Aun Dee", "staff_code": "A"}, {"staff_name": "Aun   Dee", "staff_code": "a"},
    ]
    plan = ui.plan_owner_sync([excel(A, "Pat Dee"), excel(B, "AUN  DEE")], staff, [crm("1", A), crm("2", B)])
    assert [u["phone"] for u in plan["updates"]] == [B]
    assert plan["skipped"][ui.SKIP_AMBIGUOUS_OWNER] == [A]


def test_no_phone_unmatched_and_unknown_values_are_visible_without_any_write():
    rows = [excel("", "นิด"), excel(A, "นิด"), excel(B, "None")]
    plan = ui.plan_owner_sync(rows, STAFF, [crm("1", B)])
    assert not plan["updates"] and plan["counts"]["skipped"] == 3
    assert [d["reason"] for d in plan["details"]] == [
        ui.SKIP_MISSING_PHONE, ui.SKIP_NO_MATCH, ui.SKIP_UNKNOWN_OWNER,
    ]


def workbook(*rows):
    data = BytesIO()
    pd.DataFrame(rows).to_excel(data, index=False)
    return ("owners.xlsx", data.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


def panel(stack, db, *, user=EDITOR):
    staff = [{"staff_name": name, "staff_code": code} for name, code in STAFF.items()]
    stack.enter_context(patch.object(ui, "fetch_owner_user_options", return_value=staff))
    fetch = stack.enter_context(patch.object(ui, "fetch_crm_side_rows_by_phones", return_value=db))
    write = stack.enter_context(patch.object(ui, "apply_owner_sync_updates", return_value={
        "updated_rows": 1, "updated_customers": 1, "audit_logged": 1,
    }))
    app = AppTest.from_string("from ui.owner_sync_ui import render_owner_sync_panel\n"
                              f"render_owner_sync_panel({user!r})", default_timeout=30).run()
    return app, fetch, write


def preview(app):
    app.button(key="owner_sync_preview").click().run()
    assert not app.exception


def test_review_displays_db_owners_excel_rows_counts_and_uses_only_crm_phones():
    with ExitStack() as stack:
        app, fetch, write = panel(stack, [crm("1", A, active_owner=""), crm("2", B), crm("3", C), crm("4", D)])
        app.file_uploader[0].set_value(workbook(
            excel("0899999999", NONE, team="Upsell Team"), excel("", "นิด", A),
            excel(B, NONE), excel(C, "พร"), excel(D, ""),
        )).run()
        preview(app)
        assert set(fetch.call_args.args[0]) == {A, B, C, D}
        assert [metric.value for metric in app.metric] == ["1", "1", "1", "1"]
        frame = app.dataframe[0].value.set_index("เบอร์โทร")
        assert set(frame.index) == {A, B}
        assert frame.loc[A, "ผู้ดูแลเดิม (CRM)"] == NONE and frame.loc[A, "ผู้ดูแลใหม่"] == "นิด"
        assert str(frame.loc[A, "แถว Excel"]) == "3" and frame.loc[A, "แถว CRM ที่จะแก้"] == 1
        assert frame.loc[A, "ลูกค้า"] == "มาลี" and frame.loc[B, "ผู้ดูแลใหม่"] == NONE
        for widget in (app.checkbox[0], app.button[-1]):
            assert "มอบหมาย 1 ราย / ปลด 1 ราย" in widget.label
        app.selectbox[0].select("ข้าม").run()
        frame = app.dataframe[0].value.set_index("เบอร์โทร")
        assert set(frame.index) == {D}
        assert frame.loc[D, "แถว CRM ที่จะแก้"] == 0 and frame.loc[D, "เหตุผลที่ข้าม"]
        for view, phone in (("ไม่เปลี่ยน", C), ("มอบหมาย", A), ("ปลดผู้ดูแล", B)):
            app.selectbox[0].select(view).run()
            assert app.dataframe[0].value["เบอร์โทร"].tolist() == [phone]
        assert not app.checkbox[0].value and app.button[-1].disabled
        write.assert_not_called()


def test_large_upload_shows_only_changes_by_default_and_pages_the_unchanged_view():
    phones = [f"09{i:08d}" for i in range(26_000)]
    rows = [excel(p, "พร") for p in phones[:-1]] + [excel(phones[-1], NONE)]
    with ExitStack() as stack:
        app, _, write = panel(stack, [crm(str(i), p) for i, p in enumerate(phones)])
        app.file_uploader[0].set_value(workbook(*rows)).run()
        preview(app)
        assert app.dataframe[0].value["เบอร์โทร"].tolist() == [phones[-1]]
        assert "มอบหมาย 0 ราย / ปลด 1 ราย" in app.checkbox[0].label
        app.selectbox[0].select("ไม่เปลี่ยน").run()
        first_page = app.dataframe[0].value
        assert 0 < len(first_page) <= 100 and first_page.iloc[0]["เบอร์โทร"] == phones[0]
        next(b for b in app.button if b.label == ">").click().run()
        assert app.dataframe[0].value.iloc[0]["เบอร์โทร"] == phones[len(first_page)]
        assert not app.exception
        write.assert_not_called()


def test_same_filename_replacement_and_each_new_preview_require_a_fresh_tick():
    with ExitStack() as stack:
        app, _, write = panel(stack, [crm("1", A)])
        app.file_uploader[0].set_value(workbook(excel(A, "นิด"))).run()
        preview(app)
        app.checkbox[0].check().run()
        old_key = app.checkbox[0].key
        preview(app)
        assert app.checkbox[0].key != old_key and not app.checkbox[0].value
        app.checkbox[0].check().run()
        app.file_uploader[0].set_value(workbook(excel(A, NONE))).run()
        assert not app.checkbox and len(app.button) == 1
        preview(app)
        assert not app.checkbox[0].value and app.button[-1].disabled
        app.file_uploader[0].clear().run()
        assert not app.checkbox and not app.button
        write.assert_not_called()


def test_stale_write_consumes_confirmation_then_only_a_new_approved_snapshot_writes():
    db = [crm("1", A)]
    with ExitStack() as stack:
        app, _, write = panel(stack, db)
        app.file_uploader[0].set_value(workbook(excel(A, "นิด"))).run()
        preview(app)
        app.checkbox[0].check().run()
        write.side_effect = ValueError("preview changed")
        app.button[-1].click().run()
        assert app.error and not app.exception and not app.checkbox
        app.run()
        assert len(app.button) == 1 and write.call_count == 1
        first_id = write.call_args.args[2]
        db[0] = crm("1", A, version="v2")
        write.side_effect = None
        preview(app)
        assert not app.checkbox[0].value
        app.checkbox[0].check().run()
        app.button[-1].click().run()
        assert app.success and not app.exception and not app.checkbox
        app.run()
        assert len(app.button) == 1 and write.call_count == 2
        updates, actor, second_id = write.call_args.args
        assert updates[0]["snapshot"][0]["version"] == "v2" and actor == EDITOR
        assert first_id and second_id and first_id != second_id


def test_unversioned_unchanged_sibling_invalidates_the_whole_preview():
    db = [crm("1", A), crm("2", A, owner="นิด", code="NID")]
    with ExitStack() as stack:
        app, _, write = panel(stack, db)
        app.file_uploader[0].set_value(workbook(excel(A, "นิด"))).run()
        preview(app)
        app.checkbox[0].check().run()
        del db[1]["version"]
        preview(app)
        assert app.error and not app.checkbox
        app.run()
        assert len(app.button) == 1
        write.assert_not_called()


def test_non_editor_cannot_preview_or_apply():
    with ExitStack() as stack:
        app, fetch, write = panel(stack, [], user={"role": "ADMIN"})
        assert not app.file_uploader and not app.button
        fetch.assert_not_called()
        write.assert_not_called()


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(unittest.FunctionTestCase(fn) for name, fn in sorted(globals().items())
                              if name.startswith("test_"))
