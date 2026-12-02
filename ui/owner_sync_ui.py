"""Update customer owners from an edited copy of the customer export.

The file is the export this app produces: edit "พนักงานดูแล", upload it back,
and the matching customers change hands. It never adds or removes an order --
only the owner of rows that already exist is rewritten, and only on the CRM
side, so the Upsell side of a shared customer is left alone.

Only an explicit "ไม่มีผู้ดูแล" releases ownership. Preview one decision per
linked CRM customer; ambiguous or conflicting instructions never become writes.
"""

from __future__ import annotations

from collections import defaultdict
from hashlib import sha256
from io import BytesIO
from uuid import uuid4

import pandas as pd
import streamlit as st

from crm_data.common import collapse_whitespace
from crm_data.owner_sync import owner_sync_needs_change
from neon_utils import (
    apply_owner_sync_updates,
    clean,
    fetch_crm_side_rows_by_phones,
    fetch_owner_user_options,
    normalize_phone,
)
from permissions import can_assign_customer_owner
from ui.pagination import get_pagination_state, render_pagination


PHONE_COLUMN = "เบอร์โทร"
SECONDARY_PHONE_COLUMN = "เบอร์สำรอง"
OWNER_COLUMN = "พนักงานดูแล"
TEAM_COLUMN = "ทีม"
CRM_TEAM_LABEL = "CRM Team"
REQUIRED_COLUMNS = (PHONE_COLUMN, OWNER_COLUMN, TEAM_COLUMN)
NO_OWNER = "ไม่มีผู้ดูแล"

SKIP_BLANK_OWNER = "ไม่ได้กรอกพนักงานดูแล"
SKIP_UNKNOWN_OWNER = "ไม่รู้จักชื่อพนักงานนี้ในระบบ"
SKIP_AMBIGUOUS_OWNER = "ชื่อหรือรหัสพนักงานตรงกับผู้ใช้งานมากกว่าหนึ่งคน"
SKIP_CONFLICT = "ไฟล์ระบุผู้ดูแลไม่ตรงกันสำหรับลูกค้ารายเดียวกัน"
SKIP_PHONE_CONFLICT = "เบอร์โทรในไฟล์ตรงกับลูกค้า CRM คนละกลุ่ม"
SKIP_MISSING_PHONE = "ไม่ได้ระบุเบอร์โทร"
SKIP_NO_MATCH = "ไม่พบเบอร์นี้ในฝั่ง CRM ของระบบ"
ACTION_LABELS = {"assign": "มอบหมาย", "release": "ปลดผู้ดูแล", "unchanged": "ไม่เปลี่ยน", "skipped": "ข้าม"}
REVIEW_VIEWS = {"รายการที่จะเปลี่ยน": ("assign", "release"), **{v: (k,) for k, v in ACTION_LABELS.items()}}
PAGE_SIZES = (100, 250, 500)


def normalize_name(value) -> str:
    return collapse_whitespace(value).casefold()


def read_owner_sync_file(data: bytes) -> tuple[list[dict], str]:
    """Rows of the uploaded sheet, or an error message."""
    try:
        frame = pd.read_excel(BytesIO(data), dtype=str, keep_default_na=False)
    except Exception:
        return [], "อ่านไฟล์ไม่สำเร็จ กรุณาตรวจสอบว่าเป็นไฟล์ .xlsx"
    missing = [column for column in REQUIRED_COLUMNS if column not in frame.columns]
    if missing:
        return [], f"ไฟล์ไม่มีคอลัมน์ที่ต้องใช้: {', '.join(missing)}"
    return frame.to_dict("records"), ""


def _file_phones(row):
    return {normalize_phone(row.get(col)) for col in (PHONE_COLUMN, SECONDARY_PHONE_COLUMN)} - {""}


def _file_owner(row):
    value = row.get(OWNER_COLUMN)
    return value.strip() if isinstance(value, str) else clean(value)


def _linked_groups(keys_by_row):
    """Group row indices sharing any key, transitively, without repeated scans."""
    parent = []
    first = {}

    def root(i):
        while i != parent[i]:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, keys in enumerate(keys_by_row):
        parent.append(i)
        for key in keys:
            parent[root(i)] = root(first.setdefault(key, i))
    groups = defaultdict(list)
    for i in range(len(parent)):
        groups[root(i)].append(i)
    return groups.values()


def _index_crm_rows(rows, wanted):
    phones = [
        {normalize_phone(p) for p in (r.get("phone1"), r.get("phone2"), *(r.get("matched_phones") or []))} & wanted
        for r in rows
    ]
    keys = []
    for row, aliases in zip(rows, phones):
        row_id = clean(row["id"])
        if not row_id:
            raise ValueError("Missing CRM row id")
        row_keys = [("id", row_id)]
        if group_key := clean(row.get("group_key")):
            row_keys.append(("group", group_key))
        else:
            # Without a DB group key, merge only directly overlapping matches.
            row_keys.extend(("phone", p) for p in aliases)
        keys.append(row_keys)

    groups, groups_by_phone = [], defaultdict(set)
    for group, indices in enumerate(_linked_groups(keys)):
        snapshot = {}
        for i in indices:
            row = rows[i]
            row_id = clean(row["id"])
            snapshot[row_id] = {
                "released": False, "active_owner": row.get("owner"), "version": None, **row, "id": row_id,
            }
            for phone in phones[i]:
                groups_by_phone[phone].add(group)
        groups.append([snapshot[row_id] for row_id in sorted(snapshot)])
    return groups, groups_by_phone


def _customer_inputs(entries, db_groups, by_phone):
    def file_keys(phones):
        groups = {g for p in phones for g in by_phone[p]}
        # An unmatched instruction cannot acquire a customer via an alias typed in Excel.
        kind = "phone" if groups else "unmatched_phone"
        return [(kind, p) for p in phones] + [("db", g) for g in groups]

    for indices in _linked_groups(file_keys(phones) for _, _, phones in entries):
        items = [entries[i] for i in indices]
        phones = sorted({p for _, _, numbers in items for p in numbers})
        groups = {group for p in phones for group in by_phone[p]}
        if len(groups) <= 1:
            yield items, phones, db_groups[next(iter(groups))] if groups else [], ""
            continue

        # Excel can claim two customers share a number; only the DB may link them.
        affected, aliases = defaultdict(list), defaultdict(set)
        for item in items:
            numbers = item[2]
            hits = {g for p in numbers for g in by_phone[p]}
            for g in hits or {None}:
                affected[g].append(item)
                aliases[g].update(p for p in numbers if g is None or g in by_phone[p])
        for g, group_items in affected.items():
            yield group_items, sorted(aliases[g]), db_groups[g] if g is not None else [], SKIP_PHONE_CONFLICT


def _owner_directory(options):
    if isinstance(options, dict):
        pairs = options.items()
    else:
        pairs = ((r.get("staff_name"), r.get("staff_code")) for r in options if r.get("is_active", True))
    by_name, by_code = defaultdict(dict), defaultdict(set)
    for name, code in pairs:
        name, code = clean(name), clean(code)
        if name and code:
            key = normalize_name(name)
            by_name[key].setdefault(code.upper(), (name, code))
            by_code[code.upper()].add(key)
    directory = {}
    for key, candidates in by_name.items():
        code, target = next(iter(candidates.items()))
        directory[key] = target if len(candidates) == 1 and len(by_code[code]) == 1 else None
    return directory


def _resolve_request(requested, directory):
    requested = [value for value in requested if value]
    if not requested:
        return "skipped", "", "", SKIP_BLANK_OWNER
    if requested == [NO_OWNER]:
        return "release", "", "", ""
    names = {normalize_name(name) for name in requested}
    if len(names) != 1:
        return "skipped", "", "", SKIP_CONFLICT
    name = names.pop()
    if name not in directory:
        return "skipped", "", "", SKIP_UNKNOWN_OWNER
    if directory[name] is None:
        return "skipped", "", "", SKIP_AMBIGUOUS_OWNER
    owner, code = directory[name]
    return "assign", owner, code, ""


def _effective_owner(row):
    if row.get("released"):
        return ""
    return clean(row.get("active_owner", row.get("owner")))


def plan_owner_sync(rows: list[dict], staff_code_by_name: dict[str, str] | list[dict], current_rows: list[dict]) -> dict:
    """Review each linked CRM customer once. Never use Excel as the prior state."""
    directory = _owner_directory(staff_code_by_name)
    entries = [(n, row, _file_phones(row)) for n, row in enumerate(rows or [], start=2)
               if clean(row.get(TEAM_COLUMN)) == CRM_TEAM_LABEL]
    wanted = {p for _, _, phones in entries for p in phones}
    db_groups, by_phone = _index_crm_rows(current_rows or [], wanted)
    updates, details, skipped = [], [], defaultdict(list)
    counts = dict.fromkeys(ACTION_LABELS, 0)
    for items, phones, matched, match_error in _customer_inputs(entries, db_groups, by_phone):
        requested = sorted({_file_owner(row) for _, row, _ in items})
        action, owner, code, reason = _resolve_request(requested, directory)
        if match_error:
            reason = match_error
        elif not phones:
            reason = SKIP_MISSING_PHONE
        elif not matched and not reason:
            reason = SKIP_NO_MATCH

        changing = []
        new_owner = ""
        if reason:
            action = "skipped"
            skipped[reason].extend(phones)
        else:
            new_owner = owner if action == "assign" else NO_OWNER
            changing = [r for r in matched if owner_sync_needs_change(r, action, owner, code)]
            if changing:
                update = {
                    "action": action, "phone": phones[0], "phones": phones, "owner": owner, "staff_code": code,
                    "row_ids": [r["id"] for r in changing],
                    "previous": [{k: r.get(k) for k in ("id", "owner", "staff_code")} for r in changing],
                    "snapshot": matched,
                }
                if group_key := matched[0].get("group_key"):
                    update["group_key"] = group_key
                updates.append(update)
            else:
                action = "unchanged"
        counts[action] += 1
        names = {clean(r.get("customer_name")) for r in matched} - {""}
        if not names:
            names = {clean(r.get("ชื่อลูกค้า")) for _, r, _ in items} - {""}
        details.append({
            "customer_name": ", ".join(sorted(names)),
            "phones": phones, "excel_rows": [n for n, _, _ in items],
            "blank_excel_rows": [n for n, row, _ in items if not _file_owner(row)],
            "old_owners": sorted({_effective_owner(r) or NO_OWNER for r in matched}), "new_owner": new_owner,
            "requested": requested, "action": action, "matched_rows": len(matched),
            "changed_rows": len(changing), "reason": reason,
        })
    return {
        "updates": updates, "details": details, "counts": counts, "skipped": dict(skipped),
        "unchanged_customers": counts["unchanged"], "crm_rows_in_file": len(entries), "phones_in_file": len(wanted),
        "blank_rows_in_file": sum(not _file_owner(row) for _, row, _ in entries),
    }


def summarize_moves(updates: list[dict]) -> pd.DataFrame:
    moves: dict[tuple[str, str], int] = {}
    for update in updates:
        before = {r["id"]: r for r in update.get("snapshot", [])}
        for previous in update["previous"]:
            key = (_effective_owner(before.get(previous["id"], previous)) or NO_OWNER, update["owner"] or NO_OWNER)
            moves[key] = moves.get(key, 0) + 1
    rows = [{"จากผู้ดูแล": a, "เป็นผู้ดูแล": b, "จำนวนออเดอร์": n} for (a, b), n in sorted(moves.items(), key=lambda i: -i[1])]
    return pd.DataFrame(rows)


def _visible_details(details, widget_key):
    label = st.selectbox("แสดงรายการ", REVIEW_VIEWS.keys(), key=f"{widget_key}_view")
    actions = REVIEW_VIEWS[label]
    visible = [d for d in details if d["action"] in actions]
    if len(visible) > PAGE_SIZES[0]:
        prefix = f"{widget_key}_{'_'.join(actions)}"
        size, page = get_pagination_state(key_prefix=prefix, page_size_options=PAGE_SIZES)
        size, page = render_pagination(
            total_rows=len(visible), page_size=size, current_page=page, key_prefix=prefix, page_size_options=PAGE_SIZES,
        )
        visible = visible[(page - 1) * size:page * size]
    return visible


def _render_review(plan, widget_key):
    cols = st.columns(4)
    for col, (action, label) in zip(cols, ACTION_LABELS.items()):
        col.metric(f"{label} (ราย)", f"{plan['counts'][action]:,}")

    if plan["blank_rows_in_file"]:
        st.caption(f"ช่องผู้ดูแลว่าง: ข้าม {plan['blank_rows_in_file']:,} แถว Excel")
    visible = _visible_details(plan["details"], widget_key) if plan["details"] else []
    if visible:
        st.dataframe(
            pd.DataFrame([{
                "ลูกค้า": d["customer_name"], "เบอร์โทร": ", ".join(d["phones"]),
                "แถว Excel": ", ".join(map(str, d["excel_rows"])),
                "ผู้ดูแลเดิม (CRM)": ", ".join(d["old_owners"]) or "-",
                "ผู้ดูแลใหม่": d["new_owner"] or "-",
                "การดำเนินการ": ACTION_LABELS[d["action"]], "แถว CRM ที่จะแก้": d["changed_rows"],
                "แถว CRM ที่พบ": d["matched_rows"], "ค่าในไฟล์": ", ".join(n or "(ว่าง)" for n in d["requested"]),
                "เหตุผลที่ข้าม": d["reason"],
                **({"แถว Excel ที่เว้นว่าง": ", ".join(map(str, d["blank_excel_rows"]))} if plan["blank_rows_in_file"] else {}),
            } for d in visible]), hide_index=True,
        )
    elif plan["updates"]:
        st.caption("ไม่พบลูกค้าในรายการที่เลือก")
    if not plan["updates"]:
        st.info("ไม่มีอะไรต้องอัปเดตจากไฟล์นี้")
        return False

    rows_to_change = sum(len(u["row_ids"]) for u in plan["updates"])
    transfers = f"มอบหมาย {plan['counts']['assign']:,} ราย / ปลด {plan['counts']['release']:,} ราย"
    confirmed = st.checkbox(
        f"ยืนยันทั้งไฟล์: {transfers} ({rows_to_change:,} แถว CRM)",
        key=f"{widget_key}_confirm",
    )
    clicked = st.button(f"อัปเดตทั้งไฟล์: {transfers}", disabled=not confirmed, key=f"{widget_key}_apply")
    return clicked and confirmed


def render_owner_sync_panel(user: dict | None, *, key_prefix: str = "owner_sync") -> None:
    review_key = f"{key_prefix}_review"
    if not can_assign_customer_owner(user):
        st.session_state.pop(review_key, None)
        return

    st.markdown("#### อัปเดตผู้ดูแลจากไฟล์ (.xlsx)")
    st.caption(
        "เฉพาะแถว CRM Team: กรอกชื่อพนักงานที่ใช้งานเพื่อกำหนดผู้ดูแล "
        f"หรือระบุ “{NO_OWNER}” เพื่อปลดผู้ดูแล เว้นว่างเพื่อข้ามเฉพาะแถวนั้น "
        "หากลูกค้าซ้ำ ระบบใช้เฉพาะคำสั่งที่ไม่ว่างและตรงกัน"
    )
    uploaded = st.file_uploader("เลือกไฟล์ .xlsx", type=["xlsx"], key=f"{key_prefix}_file")
    if uploaded is None:
        st.session_state.pop(review_key, None)
        return
    data = uploaded.getvalue()
    file_key = (uploaded.name, getattr(uploaded, "file_id", None), sha256(data).digest(), clean(user.get("email")))
    review = st.session_state.get(review_key)
    if review and review["file_key"] != file_key:
        st.session_state.pop(review_key)
        review = None

    if st.button("ตรวจสอบไฟล์", key=f"{key_prefix}_preview"):
        st.session_state.pop(review_key, None)
        rows, error = read_owner_sync_file(data)
        if error:
            st.error(error)
            return
        try:
            phones = sorted({p for r in rows if clean(r.get(TEAM_COLUMN)) == CRM_TEAM_LABEL for p in _file_phones(r)})
            staff = fetch_owner_user_options(active_only=True) if phones else []
            current = fetch_crm_side_rows_by_phones(phones) if phones else []
            plan = plan_owner_sync(rows, staff, current)
        except Exception:
            st.error("ตรวจสอบข้อมูล CRM ไม่สำเร็จ กรุณาตรวจสอบไฟล์อีกครั้ง")
            return
        if any(not clean(row["version"]) for update in plan["updates"] for row in update["snapshot"]):
            st.error("ข้อมูลเวอร์ชันของแถว CRM ไม่ครบ กรุณาตรวจสอบใหม่ก่อนยืนยัน")
            return
        review = {"file_key": file_key, "id": str(uuid4()), "plan": plan}
        st.session_state[review_key] = review

    if review is None:
        return
    slot = st.empty()
    with slot.container():
        submit = _render_review(review["plan"], f"{key_prefix}_{review['id']}")
    if not submit:
        return
    # Consume before I/O: neither a double click nor a failed write may reuse a review.
    approved = st.session_state.pop(review_key, None)
    slot.empty()
    if not approved or approved["id"] != review["id"] or approved["file_key"] != file_key:
        return
    try:
        result = apply_owner_sync_updates(approved["plan"]["updates"], user, approved["id"])
    except Exception:
        st.error("อัปเดตไม่สำเร็จ ข้อมูล CRM อาจเปลี่ยนไป กรุณาตรวจสอบไฟล์อีกครั้งก่อนยืนยัน")
        return
    st.success(
        f"อัปเดตแล้ว {result['updated_customers']:,} ลูกค้า "
        f"({result['updated_rows']:,} แถว CRM) · บันทึกประวัติ {result['audit_logged']:,} รายการ"
    )
