"""Preview and apply CRM owner transfers using the caller's transaction."""

from collections import defaultdict
from dataclasses import dataclass

from crm_data.common import clean, collapse_whitespace, normalize_phone


_BATCH_SIZE = 500
_BEFORE_FIELDS = ("id", "group_key", "version", "owner", "staff_code", "active_owner", "released")


def read_owner_sync_rows(cur, phones, *, lock=False) -> list[dict]:
    """Return every valid CRM row in the groups reached by the requested aliases."""
    import neon_utils as neon

    wanted = sorted({phone for value in phones if (phone := normalize_phone(value))})
    if not wanted:
        return []
    cur.execute(
        f"""
        with recursive {neon._CUSTOMER_PHONE_GROUP_CTES},
        matches as (
          select g.group_key, array_agg(distinct k.phone order by k.phone) as matched_phones
          from key_phones k
          join customer_groups g on g.phone_key = k.phone_key
          where k.phone = any(%s)
          group by g.group_key
        )
        select m.group_key, m.matched_phones, d.id::text as id,
               d.phone1, d.phone2, d.customer_name, d.owner, d.staff_code,
               {neon._active_owner_sql("d.owner")} as active_owner,
               {neon._CRM_OWNER_RELEASED_SQL} as released, d.xmin::text as version
        from matches m
        join customer_groups g on g.group_key = m.group_key
        join customer_rows r on r.phone_key = g.phone_key
        join public.crm_data_imports d on d.id = r.id
        {neon._order_team_joins("d")}
        {neon._owner_activity_joins("d")}
        where d.import_status = 'valid' and {neon._ORDER_TEAM_SIDE_SQL} = %s
        order by d.id
        {"for update of d" if lock else ""}
        """,
        [wanted, neon.OWNERSHIP_SIDE_CRM],
    )
    return cur.fetchall()


def _target_key(owner, staff_code):
    return collapse_whitespace(owner).casefold(), clean(staff_code).upper()


def owner_sync_needs_change(row, action, owner, staff_code) -> bool:
    """Shared with the planner: a release only changes a visibly owned row."""
    if action == "release":
        return not row["released"] and bool(clean(row.get("active_owner", row.get("owner"))))
    if action == "assign":
        return row["released"] or _target_key(row["owner"], row["staff_code"]) != _target_key(owner, staff_code)
    raise ValueError("Owner sync requires an explicit release or assign action")


def _stale(detail):
    return ValueError(f"Owner-sync preview is stale or inconsistent ({detail}); preview the file again")


def _unique_ids(values):
    if not isinstance(values, (list, tuple)):
        raise _stale("missing row_ids")
    ids = {clean(value) for value in values}
    if "" in ids or len(ids) != len(values):
        raise _stale("empty or duplicate row id")
    return ids


@dataclass
class _Transfer:
    phones: set[str]
    group_key: str | None
    action: str
    target: tuple[str, str]
    row_ids: set[str]
    snapshot: list[dict]


def _transfer(item):
    if not isinstance(item, dict) or not {"action", "owner", "staff_code", "phone"} <= item.keys():
        raise ValueError("Missing owner-sync action, target, or phone")
    action, owner, code = item["action"], item["owner"], item["staff_code"]
    target = _target_key(owner, code)
    if action == "release":
        if any(v is not None and (not isinstance(v, str) or v.strip()) for v in (owner, code)):
            raise ValueError("Release requires a blank owner and staff code")
    elif action != "assign" or not all(target):
        raise ValueError("Assign requires an active owner and staff code; otherwise use an explicit release")
    aliases = item.get("phones", [])
    if not isinstance(aliases, (list, tuple)):
        raise _stale("invalid phone aliases")
    phones = {normalize_phone(value) for value in (item["phone"], *aliases)}
    if "" in phones:
        raise _stale("empty phone")
    snapshot = item.get("snapshot")
    if not isinstance(snapshot, list) or not snapshot:
        raise _stale("missing group snapshot")
    return _Transfer(phones, item.get("group_key"), action, target, _unique_ids(item.get("row_ids")), snapshot)


def _groups_for_transfers(cur, transfers):
    import neon_utils as neon

    seeds = set()
    for item in transfers:
        if seeds & item.phones:
            raise _stale("duplicate phone across transfers")
        seeds.update(item.phones)
    seeds = sorted(seeds)
    neon._lock_owner_phones(cur, seeds)

    rows_by_group = defaultdict(list)
    for row in read_owner_sync_rows(cur, seeds, lock=True):
        rows_by_group[row["group_key"]].append(row)
    group_by_phone = {phone: group for group, rows in rows_by_group.items() for phone in rows[0]["matched_phones"]}
    bound = {}
    for item in transfers:
        groups = {group_by_phone[p] for p in item.phones if p in group_by_phone}
        if len(groups) != 1:
            raise _stale("phones no longer resolve to one CRM group")
        group = groups.pop()
        if group in bound or (item.group_key is not None and item.group_key != group):
            raise _stale("duplicate or changed group")
        bound[group] = (item, rows_by_group[group])
    return bound


def _check_snapshot(expected, actual, group, matched_phones):
    if not isinstance(actual, list) or len(expected) != len(actual):
        raise _stale("CRM row membership changed")
    by_id = {row["id"]: row for row in actual}
    seen = set()
    for snap in expected:
        if not isinstance(snap, dict) or not {"id", "version", "owner", "staff_code", "released"} <= snap.keys():
            raise _stale("incomplete snapshot")
        row_id = clean(snap["id"])
        row = by_id.get(row_id)
        if not row or row_id in seen or snap.get("group_key", group) != group:
            raise _stale("duplicate, foreign, or missing CRM row")
        seen.add(row_id)
        if (not snap["version"] or snap["version"] != row.get("version")
                or type(snap["released"]) is not bool or snap["released"] != row.get("released")
                or snap["owner"] != row["owner"] or snap["staff_code"] != row["staff_code"]
                or ("active_owner" in snap and snap["active_owner"] != row.get("active_owner"))):
            raise _stale("row version or owner changed")
        if "matched_phones" in snap and set(snap["matched_phones"]) != matched_phones:
            raise _stale("matched aliases changed")


def _active_targets(cur, codes):
    # Same two active sources as fetch_owner_user_options(active_only=True),
    # on this cursor. Hold only the selected staff records; read the catalog
    # *after* acquiring them so a rename/deactivation while waiting is visible.
    if not codes:
        return {}
    for table, order_key in (("crm_user_roles", "email"), ("crm_staff_options", "staff_name")):
        cur.execute(f"""
            select staff_code from public.{table}
            where is_active = true and upper(btrim(staff_code)) = any(%s)
            order by {order_key} for share
        """, [sorted(codes)])
    cur.execute("""
        select staff_name, staff_code from public.crm_user_roles where is_active = true
        union
        select staff_name, staff_code from public.crm_staff_options where is_active = true
        order by staff_name, staff_code
    """)
    by_name, by_code, pairs = defaultdict(set), defaultdict(set), {}
    for row in cur.fetchall():
        name, code = collapse_whitespace(row["staff_name"]), clean(row["staff_code"])
        key = _target_key(name, code)
        if all(key):
            by_name[key[0]].add(key[1])
            by_code[key[1]].add(key[0])
            pairs.setdefault(key, (name, code))
    return {key: pair for key, pair in pairs.items() if len(by_name[key[0]]) == len(by_code[key[1]]) == 1}


def _existing_audits(cur, keys):
    cur.execute("""
        select request_id, entity_type, entity_key, action_type, source_page,
               before_snapshot, after_snapshot, metadata
        from public.crm_data_audit_log where request_id = any(%s)
    """, [keys])
    return {row["request_id"]: row for row in cur.fetchall()}


def _check_replay(receipt, item, group, source_page, matched):
    after, meta = receipt["after_snapshot"], receipt["metadata"]
    if (receipt["entity_type"] != "customer_phone" or receipt["entity_key"] != group
            or receipt["action_type"] != "OWNER_SYNC_FROM_FILE" or receipt["source_page"] != source_page
            or not isinstance(after, dict) or not isinstance(meta, dict) or meta.get("action") != item.action
            or _target_key(after.get("owner"), after.get("staff_code")) != item.target
            or _unique_ids(meta.get("row_ids")) != item.row_ids or set(meta.get("matched_phones", [])) != matched):
        raise _stale("request_id already used for another transfer")
    # An exact retry has the *pre*-write versions. Compare those to the durable
    # receipt, never reapply them (even if the customer has since changed hands).
    _check_snapshot(item.snapshot, receipt["before_snapshot"], group, matched)


def _claim_audits(cur, audits, actor):
    import neon_utils as neon

    logged = 0
    for start in range(0, len(audits), _BATCH_SIZE):
        batch = audits[start:start + _BATCH_SIZE]
        cur.execute("""
            insert into public.crm_data_audit_log (
                request_id, action_type, entity_type, entity_key, actor_email, actor_role,
                actor_name, source_page, before_snapshot, after_snapshot, metadata
            )
            select a.request_id, 'OWNER_SYNC_FROM_FILE', 'customer_phone', a.entity_key, %s, %s,
                   %s, %s, a.before_snapshot, a.after_snapshot, a.metadata
            from jsonb_to_recordset(%s::jsonb) as a(
                request_id text, entity_key text, before_snapshot jsonb, after_snapshot jsonb, metadata jsonb
            )
            order by a.request_id
            on conflict (request_id) do nothing
            returning request_id
        """, [actor["email"], actor["role"], actor["name"], neon.OWNER_SYNC_SOURCE_PAGE, neon._jsonb(batch)])
        claimed = {row["request_id"] for row in cur.fetchall()}
        if claimed != {entry["request_id"] for entry in batch}:
            raise _stale("audit claim conflict")
        logged += len(claimed)
    return logged


def _update_rows(cur, targets, updated_by):
    import neon_utils as neon

    updated = 0
    for start in range(0, len(targets), _BATCH_SIZE):
        batch = targets[start:start + _BATCH_SIZE]
        cur.execute(f"""
            update public.crm_data_imports as dest
            set owner = t.owner, staff_code = t.staff_code,
                updated_by = %s, updated_at = transaction_timestamp(),
                raw_data = jsonb_set(coalesce(dest.raw_data, '{{}}'::jsonb), '{{_crm_owner_sync}}',
                                     jsonb_build_object('side', 'CRM', 'staff_code', t.staff_code))
            from jsonb_to_recordset(%s::jsonb) as t(id bigint, version text, active_owner text, owner text, staff_code text)
            join public.crm_data_imports d on d.id = t.id
            {neon._order_team_joins("d")}
            {neon._owner_activity_joins("d")}
            where dest.id = d.id and dest.xmin::text = t.version
              and d.import_status = 'valid' and {neon._ORDER_TEAM_SIDE_SQL} = %s
              and ({neon._active_owner_sql("d.owner")}) is not distinct from t.active_owner
              and (dest.raw_data is null or jsonb_typeof(dest.raw_data) = 'object')
            returning dest.id::text as id
        """, [updated_by, neon._jsonb(batch), neon.OWNERSHIP_SIDE_CRM])
        written = {row["id"] for row in cur.fetchall()}
        if written != {target["id"] for target in batch}:
            raise _stale("guarded update did not return every approved row")
        updated += len(written)
    return updated


def apply_owner_sync(cur, updates, user, request_id) -> dict:
    """Apply approved changes atomically. The caller must roll back on any exception.

    Never open a connection, authorize, commit, or invalidate a cache here.
    A successful replay or a verified no-op reports zero writes and zero audits.
    """
    import neon_utils as neon

    request_id = clean(request_id)
    if not request_id:
        raise ValueError("request_id is required")
    transfers = [_transfer(item) for item in updates or []]
    if not transfers:
        return {"updated_rows": 0, "updated_customers": 0, "audit_logged": 0}
    groups = _groups_for_transfers(cur, transfers)
    keys = {group: f"{request_id}:{group}" for group in groups}
    existing = _existing_audits(cur, list(keys.values()))
    catalog = _active_targets(cur, {
        item.target[1] for group, (item, _) in groups.items() if item.action == "assign" and keys[group] not in existing
    })
    audits, targets = [], []
    for group, (item, rows) in groups.items():
        key = keys[group]
        matched = set(rows[0]["matched_phones"])
        if key in existing:
            _check_replay(existing[key], item, group, neon.OWNER_SYNC_SOURCE_PAGE, matched)
            continue
        _check_snapshot(item.snapshot, rows, group, matched)
        owner, code = "", ""
        if item.action == "assign":
            if item.target not in catalog:
                raise _stale("staff name/code is inactive, unknown, or ambiguous")
            owner, code = catalog[item.target]
        changing = [r for r in rows if owner_sync_needs_change(r, item.action, owner, code)]
        row_ids = [r["id"] for r in changing]
        if set(row_ids) != item.row_ids:
            raise _stale("approved row_ids do not match the actual change set")
        if not changing:
            continue
        target = {"owner": owner, "staff_code": code}
        targets.extend({"id": r["id"], "version": r["version"], "active_owner": r["active_owner"], **target}
                       for r in changing)
        audits.append({
            "request_id": key, "entity_key": group,
            "before_snapshot": [{field: r[field] for field in _BEFORE_FIELDS} for r in rows],
            "after_snapshot": target,
            "metadata": {"row_ids": row_ids, "side": neon.OWNERSHIP_SIDE_CRM,
                         "action": item.action, "matched_phones": sorted(matched)},
        })

    actor = neon._actor_snapshot(user)
    logged = _claim_audits(cur, audits, actor)
    updated = _update_rows(cur, targets, actor["email"])
    return {"updated_rows": updated, "updated_customers": len(audits), "audit_logged": logged}
