"""Exercise owner sync against private, in-memory data. Never open a Neon connection."""

import json
import re
import sqlite3
import sys
import unittest
from contextlib import closing, contextmanager
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import neon_utils as neon


A, B, C, D, E = (f"081000000{i}" for i in range(1, 6))
USER = {"email": "editor@example.test", "role": "EDITOR", "staff_name": "Editor"}
ZERO = {"updated_rows": 0, "updated_customers": 0, "audit_logged": 0}
TX_TIME = "2026-06-16T08:31:00+00:00"


def _recordset(match):
    columns = [field.split()[0] for field in match["fields"].split(",")]
    projection = ", ".join(f"json_extract(value, '$.{key}') as {key}" for key in columns)
    return f"(select {projection} from json_each(%s)) as {match['alias']}"


class MemoryCursor:
    """Translate PostgreSQL syntax only. Joins, predicates and DML run in SQLite."""

    def __init__(self, db):
        self.db = db
        self.statements = []
        self.locks = []
        self.staff_locks = []
        self.result = None

    def execute(self, sql, params=()):
        self.statements.append(sql)
        if sql.strip().lower().startswith("lock table "):
            return  # Single connection; PostgreSQL lookup-table locks have no SQLite equivalent.
        sql = sql.replace("public.", "").replace("btrim(", "trim(")
        sql = sql.replace("least(", "min(").replace("bool_or(", "max(")
        sql = sql.replace("array_agg(", "json_group_array(")
        sql = re.sub(r"jsonb_to_recordset\(%s::jsonb\)\s+as\s+(?P<alias>\w+)\((?P<fields>[^)]+)\)",
                     _recordset, sql, flags=re.I)
        sql = sql.replace("'{}'::jsonb", "'{}'").replace("'{_crm_owner_sync}'", "'$._crm_owner_sync'")
        sql = sql.replace("jsonb_set(", "json_set(").replace("jsonb_build_object(", "json_object(")
        sql = sql.replace("jsonb_typeof(", "json_type(")
        sql = re.sub(r"=\s*any\(%s(?:::text\[\])?\)", "in (select value from json_each(%s))", sql)
        sql = re.sub(r"([\w.]+)::text\b", r"cast(\1 as text)", sql)
        sql = re.sub(r"returning cast\(\w+\.id as text\)", "returning cast(id as text)", sql)
        sql = re.sub(r"for update of d\b", "", sql, flags=re.I)
        locking_staff = bool(re.search(r"\bfor share\b", sql, re.I))
        sql = re.sub(r"\bfor share\b", "", sql, flags=re.I)
        args = [getattr(p, "obj", p) for p in params]
        args = [json.dumps(p) if isinstance(p, (dict, list)) else p for p in args]
        self.result = self.db.execute(sql.replace("%s", "?"), args)
        if locking_staff:
            self.staff_locks.extend(row["staff_code"] for row in self.result.fetchall())

    def fetchall(self):
        rows = [dict(r) for r in self.result.fetchall()]
        for row in rows:
            if "matched_phones" in row:
                row["matched_phones"] = json.loads(row["matched_phones"])
                row["released"] = bool(row["released"])
            for key in ("before_snapshot", "after_snapshot", "metadata"):
                if key in row:
                    row[key] = json.loads(row[key])
        return rows

    def preview(self, phones, **kwargs):
        from crm_data.owner_sync import read_owner_sync_rows

        return read_owner_sync_rows(self, phones, **kwargs)

    def apply(self, items, request_id="file-1"):
        from crm_data.owner_sync import apply_owner_sync

        return apply_owner_sync(self, items, USER, request_id)

    def order(self, row_id):
        return dict(self.db.execute("select * from crm_data_imports where id = ?", [row_id]).fetchone())

    def audits(self):
        self.execute("select * from crm_data_audit_log order by entity_key")
        return self.fetchall()


@contextmanager
def database():
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.create_function("transaction_timestamp", 0, lambda: TX_TIME)
        db.executescript("""
            create table crm_user_roles (email text, staff_name text, staff_code text, is_active boolean);
            create table crm_staff_options (staff_name text, staff_code text, is_active boolean);
            create table crm_user_team_assignments
                (user_email text, team_code text, effective_from int default 1, effective_to int);
            create table crm_data_imports (
                id integer primary key, phone1 text, phone2 text, customer_name text default 'Customer',
                owner text, staff_code text, uploaded_by text, import_status text default 'valid',
                raw_data text default '{"keep":{"source":7}}', xmin int default 10,
                updated_by text default 'original-editor', updated_at text default 'original-time'
            );
            create trigger bump_version after update on crm_data_imports begin
                update crm_data_imports set xmin = old.xmin + 1 where id = new.id;
            end;
            create table crm_data_audit_log (
                request_id text unique, entity_type text, entity_key text, action_type text,
                actor_email text, actor_name text, actor_role text, source_page text,
                before_snapshot text, after_snapshot text, metadata text
            );
            insert into crm_user_roles values
                ('old', 'Old Owner', 'OLD', true), ('desk', 'Desk', 'UP', true),
                ('new', 'New Owner', 'NEW', true);
            insert into crm_user_team_assignments (user_email, team_code) values
                ('old', 'CRM_TEAM'), ('desk', 'UPSELL_TEAM'), ('new', 'UPSELL_TEAM');
            insert into crm_staff_options values ('New   Owner', 'NEW', true);
        """)
        db.executemany("""
            insert into crm_data_imports (id, phone1, phone2, owner, staff_code, uploaded_by, import_status)
            values (?, ?, ?, ?, ?, ?, ?)
        """, [
            (1, A, None, "Old  Owner", "OLD", "desk", "valid"),
            (2, A, B, "Desk", "UP", "desk", "valid"),
            (3, B, C, "Desk", "UP", "desk", "valid"),
            (4, C, None, "Old Owner", "OLD", "desk", "valid"),
            (5, C, E, "Old Owner", "OLD", "desk", "invalid"),
            (6, D, None, None, None, "old", "valid"),
            (7, E, None, "Old Owner", "OLD", "desk", "valid"),
        ])
        db.commit()
        cur = MemoryCursor(db)

        def lock(cursor, phones):
            assert cursor is cur
            cur.locks.append((len(cur.statements), sorted(phones)))

        with patch.object(neon, "neon_connection", side_effect=AssertionError("live DB forbidden")), \
             patch.object(neon.psycopg, "connect", side_effect=AssertionError("live DB forbidden")), \
             patch.object(neon, "_lock_owner_phones", lock):
            yield cur


def test_preview_follows_open_side_bridges_but_only_returns_valid_crm_rows():
    with database() as cur:
        rows = cur.preview([B, B, C, ""])
        assert [(r["id"], r["group_key"], r["matched_phones"]) for r in rows] == [
            ("1", A, [B, C]), ("4", A, [B, C]),
        ]
        assert rows[0] == {
            "id": "1", "phone1": A, "phone2": None, "customer_name": "Customer",
            "owner": "Old  Owner", "active_owner": "Old  Owner", "staff_code": "OLD",
            "released": False, "version": "10", "group_key": A, "matched_phones": [B, C],
        }
        assert not cur.locks and "for update" not in cur.statements[-1].lower()
        cur.db.execute("update crm_user_roles set is_active = false where staff_code = 'OLD'")
        rows = cur.preview([B], lock=True)
        assert rows[0]["active_owner"] == "" and rows[0]["owner"] == "Old  Owner"
        assert re.search(r"order by d\.id(?: asc)?\s+for update of d", cur.statements[-1], re.I)
        assert cur.preview([]) == []


def plan(cur, phones=(B, C), ids=("1", "4"), *, assign=False):
    return {
        "action": "assign" if assign else "release", "phone": phones[0], "phones": list(phones),
        "owner": " new  OWNER " if assign else "", "staff_code": "new" if assign else "",
        "snapshot": cur.preview(phones), "row_ids": list(ids), "previous": [{"owner": "untrusted"}],
    }


def test_release_and_reassign_preserve_crm_side_unrelated_data_and_actual_audit():
    with database() as cur:
        unchanged = {i: cur.order(i) for i in (2, 3, 5, 6, 7)}
        release = plan(cur)
        cur.statements.clear()
        assert cur.apply([release]) == {"updated_rows": 2, "updated_customers": 1, "audit_logged": 1}
        assert cur.locks == [(0, [B, C])]
        first_read = next(sql for sql in cur.statements if not sql.strip().lower().startswith("lock table "))
        assert "for update of d" in first_read.lower()
        for row in cur.preview([B]):
            assert (row["owner"], row["staff_code"], row["released"]) == ("", "", True)
            assert json.loads(cur.order(row["id"])["raw_data"]) == {
                "keep": {"source": 7}, "_crm_owner_sync": {"side": "CRM", "staff_code": ""},
            }
        [audit] = cur.audits()
        assert (audit["request_id"], audit["entity_key"], audit["action_type"]) == (
            f"file-1:{A}", A, "OWNER_SYNC_FROM_FILE",
        )
        assert (audit["actor_email"], audit["source_page"]) == (USER["email"], neon.OWNER_SYNC_SOURCE_PAGE)
        assert [(r["id"], r["owner"], r["version"]) for r in audit["before_snapshot"]] == [
            ("1", "Old  Owner", "10"), ("4", "Old Owner", "10"),
        ]
        assert audit["metadata"]["row_ids"] == ["1", "4"]
        assert cur.apply([release]) == ZERO
        assert cur.apply([plan(cur, ids=())], "fresh-no-op") == ZERO
        same_id_new_intent = {**release, "action": "assign", "owner": "New Owner", "staff_code": "NEW"}
        with unittest.TestCase().assertRaises(ValueError):
            cur.apply([same_id_new_intent])
        with unittest.TestCase().assertRaises(ValueError):
            cur.apply([release], "different-request")
        assert cur.apply([plan(cur, assign=True)], "file-2")["updated_rows"] == 2
        rows = cur.preview([B])
        assert [(r["id"], r["owner"], r["staff_code"], r["released"], r["version"]) for r in rows] == [
            ("1", "New Owner", "NEW", False, "12"), ("4", "New Owner", "NEW", False, "12"),
        ]
        assert json.loads(cur.order(1)["raw_data"])["_crm_owner_sync"] == {"side": "CRM", "staff_code": "NEW"}
        assert cur.apply([plan(cur, ids=(), assign=True)], "another-no-op") == ZERO
        assert len(cur.audits()) == 2
        assert unchanged == {i: cur.order(i) for i in unchanged}


def test_visible_blank_and_inactive_owners_are_noops_without_preventing_assignment_or_reactivation():
    with database() as cur:
        cur.db.execute("update crm_user_roles set is_active = false where staff_code = 'OLD'")
        before = {i: cur.order(i) for i in (1, 4, 6)}
        assert cur.apply([plan(cur, (D,), ()), plan(cur, ids=())]) == ZERO
        assert before == {i: cur.order(i) for i in before}
        assert not cur.audits()
        with unittest.TestCase().assertRaises(ValueError):
            cur.apply([plan(cur, (D,), ("6",))])
        cur.db.execute("update crm_user_roles set is_active = true where staff_code = 'OLD'")
        assert cur.preview([B])[0]["active_owner"] == "Old  Owner"
        # The primary number in the file need not be in the DB if the alternative resolves uniquely.
        assert cur.apply([plan(cur, ("0809999999", D), ("6",), assign=True)], "assign")["updated_rows"] == 1
        assert cur.order(6)["staff_code"] == "NEW"


def test_release_in_a_mixed_group_only_touches_visibly_owned_rows():
    with database() as cur:
        cur.db.execute("update crm_data_imports set owner='', staff_code='' where id=4")
        cur.db.execute("update crm_data_imports set uploaded_by='old' where id=4")
        cur.db.execute("insert into crm_data_imports (id, phone2, uploaded_by, owner, staff_code, raw_data) "
                       "values (8, ?, 'desk', '', '', ?)", [C, '{"_crm_owner_sync":{"side":"CRM","staff_code":""}}'])
        cur.db.execute("insert into crm_user_roles values ('off', 'Inactive', 'OFF', false)")
        cur.db.execute("insert into crm_data_imports (id, phone2, uploaded_by, owner, staff_code) "
                       "values (9, ?, 'old', 'Inactive', 'OFF')", [C])
        untouched = {i: cur.order(i) for i in (4, 8, 9)}
        assert cur.apply([plan(cur, ids=("1",))]) == {"updated_rows": 1, "updated_customers": 1, "audit_logged": 1}
        assert untouched == {i: cur.order(i) for i in untouched}
        assert cur.audits()[0]["metadata"]["row_ids"] == ["1"]


def test_only_changed_ids_are_written_but_unchanged_siblings_are_version_checked():
    with database() as cur:
        cur.db.execute("update crm_data_imports set owner='New Owner', staff_code='NEW', "
                       "raw_data=? where id=4", [json.dumps({"_crm_owner_sync": {"side": "CRM", "staff_code": "NEW"}})])
        assign = plan(cur, ids=("1",), assign=True)
        cur.db.execute("update crm_data_imports set customer_name='Renamed' where id=4")
        with unittest.TestCase().assertRaises(ValueError):
            cur.apply([assign])
        before = cur.order(4)
        assert cur.apply([plan(cur, ids=("1",), assign=True)])["updated_rows"] == 1
        assert cur.order(4) == before
        assert cur.audits()[0]["metadata"]["row_ids"] == ["1"]


def test_reject_stale_membership_team_version_group_or_forged_preview_before_writing():
    for change in ("new_order", "changed_team", "version", "group_key", "group_in_snapshot", "missing_version",
                   "missing_row", "duplicate_snapshot", "duplicate_id", "wrong_id", "omitted_id", "extra_open_id",
                   "raw_owner", "code", "release_state", "lost_alias", "empty_snapshot"):
        with database() as cur:
            first, bad = plan(cur, (D,), ("6",), assign=True), plan(cur)
            snap = bad["snapshot"][0]
            if change == "new_order":
                cur.db.execute("insert into crm_data_imports(id, phone2, uploaded_by) values (8, ?, 'old')", [C])
            elif change == "changed_team":
                cur.db.execute("update crm_user_team_assignments set team_code='UPSELL_TEAM' where user_email='old'")
            elif change == "version":
                cur.db.execute("update crm_data_imports set customer_name='New' where id=4")
            elif change == "group_key":
                bad["group_key"] = E
            elif change == "group_in_snapshot":
                snap["group_key"] = E
            elif change == "missing_version":
                del snap["version"]
            elif change == "missing_row":
                bad["snapshot"].pop()
            elif change == "duplicate_snapshot":
                bad["snapshot"].append(snap)
            elif change == "raw_owner":
                snap["owner"] = "forged"
            elif change == "code":
                snap["staff_code"] = "forged"
            elif change == "release_state":
                snap["released"] = True
            elif change == "lost_alias":
                cur.db.execute("update crm_data_imports set phone2=? where id=2", [C])
                cur.db.execute("update crm_data_imports set phone1=? where id=3", [C])
            elif change == "empty_snapshot":
                bad["snapshot"] = []
            else:
                bad["row_ids"] = {"duplicate_id": ["1", "1", "4"], "wrong_id": ["6", "4"],
                                  "omitted_id": ["1"], "extra_open_id": ["1", "4", "2"]}[change]
            with unittest.TestCase().assertRaises(ValueError, msg=change):
                cur.apply([first, bad])
            assert cur.order(1)["xmin"] == cur.order(6)["xmin"] == 10, change
            assert not cur.audits(), change


def test_duplicate_or_conflicting_groups_cannot_change_each_other_or_cross_sides():
    with database() as cur:
        for items in ([plan(cur), plan(cur)], [plan(cur, (A,)), plan(cur, (C,), assign=True)],
                      [plan(cur, (B, D))], [{**plan(cur), "phones": [B, E]}]):
            with unittest.TestCase().assertRaises(ValueError):
                cur.apply(items)
        assert not cur.audits()
        assert cur.order(1)["xmin"] == 10


def test_assign_rechecks_both_active_catalog_sources_and_rejects_ambiguous_identity():
    for sql in (
        "update crm_user_roles set is_active=false where staff_code='NEW'; update crm_staff_options set is_active=false",
        "insert into crm_staff_options values (' New  Owner ', 'OTHER', true)",
        "insert into crm_user_roles values ('someone', 'Other Name', ' new ', true)",
        "update crm_user_roles set staff_code='MOVED' where staff_code='NEW'; update crm_staff_options set staff_code='MOVED'",
    ):
        with database() as cur:
            assign = plan(cur, assign=True)
            cur.db.executescript(sql)
            with unittest.TestCase().assertRaises(ValueError):
                cur.apply([assign])
            assert not cur.audits() and cur.order(1)["xmin"] == 10
    with database() as cur:
        cur.db.execute("delete from crm_user_roles where staff_code='NEW'")
        cur.db.execute("insert into crm_staff_options values ('New Owner', 'IGNORE', false)")
        assert cur.apply([plan(cur, assign=True)])["updated_rows"] == 2


def test_explicit_actions_and_blank_release_targets_are_required():
    with database() as cur:
        original = plan(cur)
        for action, owner, code in ((None, "", ""), ("", "", ""), ("unknown", "", ""), ("release", "NONE", ""),
                                    ("release", "Old", ""), ("release", "", "OLD"), ("assign", "", "NEW"),
                                    ("assign", "New Owner", ""), ("assign", "Unknown", "NEW")):
            bad = {**original, "action": action, "owner": owner, "staff_code": code}
            with unittest.TestCase().assertRaises(ValueError):
                cur.apply([bad])
        with unittest.TestCase().assertRaises(ValueError):
            cur.apply([original], "")
        assert cur.apply([]) == ZERO and not cur.audits()


def test_no_table_wide_locks_or_unrelated_staff_row_locks():
    with database() as cur:
        cur.apply([plan(cur), plan(cur, (D,), ("6",), assign=True)])
        assert not any(re.search(r"^\s*lock\b", sql, re.I) for sql in cur.statements), "table-wide lock"
        assert set(cur.staff_locks) <= {"NEW"}, cur.staff_locks


def test_bulk_writes_stamp_only_changed_orders_with_the_actual_editor_and_transaction_time():
    with database() as cur:
        release = {**plan(cur), "updated_by": "forged-editor", "updated_at": "forged-time"}
        assign = plan(cur, (D,), ("6",), assign=True)
        cur.apply([release, assign])
        for i in (1, 4, 6):
            row = cur.order(i)
            assert (row["updated_by"], row["updated_at"]) == (USER["email"], TX_TIME)
        for i in (2, 3, 5, 7):
            row = cur.order(i)
            assert (row["updated_by"], row["updated_at"]) == ("original-editor", "original-time")
        before = cur.order(6)
        assert cur.apply([release, assign]) == ZERO
        assert cur.order(6) == before


def test_guard_rejects_team_or_effective_owner_change_even_without_an_order_version_change():
    for edit in ("update crm_user_roles set is_active=false where staff_code='OLD'",
                 "update crm_user_team_assignments set team_code='UPSELL_TEAM' where user_email='old'"):
        with database() as cur:
            reviewed = plan(cur)
            cur.db.execute(f"create trigger edit_lookup after insert on crm_data_audit_log begin {edit}; end")
            with unittest.TestCase().assertRaises(ValueError):
                with cur.db:
                    cur.apply([reviewed])
            assert cur.order(1)["xmin"] == 10 and not cur.audits()


def test_short_write_or_audit_conflict_rolls_back_the_callers_entire_transaction():
    for table, condition, event in (("crm_data_imports", "new.id=6", "update"),
                                    ("crm_data_audit_log", f"new.entity_key='{D}'", "insert")):
        with database() as cur:
            cur.db.execute(f"create trigger omit_one before {event} on {table} when {condition} "
                           "begin select raise(ignore); end")
            with unittest.TestCase().assertRaises(ValueError):
                with cur.db:
                    cur.apply([plan(cur), plan(cur, (D,), ("6",), assign=True)])
            assert not cur.audits()
            assert cur.order(1)["owner"] == "Old  Owner" and cur.order(6)["xmin"] == 10


def test_thousands_of_customers_are_read_written_and_audited_in_batches():
    with database() as cur:
        phones = [f"090{i:07}" for i in range(2500)]
        cur.db.executemany("insert into crm_data_imports(id, phone1, uploaded_by) values (?,?, 'old')",
                           enumerate(phones, start=100))
        preview = cur.preview(phones)
        items = [{"action": "assign", "phone": r["phone1"], "phones": [r["phone1"]],
                  "owner": "New Owner", "staff_code": "NEW", "row_ids": [r["id"]], "snapshot": [r], "previous": []}
                 for r in preview]
        cur.statements.clear()
        assert cur.apply(items) == {"updated_rows": 2500, "updated_customers": 2500, "audit_logged": 2500}
        assert len(cur.statements) < 40
        assert cur.db.execute("select count(*) from crm_data_imports where staff_code='NEW'").fetchone()[0] == 2500


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(unittest.FunctionTestCase(test) for name, test in sorted(globals().items())
                              if name.startswith("test_"))


if __name__ == "__main__":
    unittest.main()
