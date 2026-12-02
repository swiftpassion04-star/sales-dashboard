"""Exercise the write path using two real connections to an empty local QA cluster.

Call verify(connect), or run this script with --local-port and a fresh database
owned by owner_qa. It never reads app secrets or uses the project's Neon DSN.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
import sys
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import neon_utils as n
from ui.customer_export_ui import customer_export_row
from ui.owner_sync_ui import OWNER_COLUMN, PHONE_COLUMN, TEAM_COLUMN, plan_owner_sync


FIRST, BACKUP, THIRD = "0100000001", "0100000002", "0100000003"
EDITOR = {"email": "review@example.invalid", "role": "EDITOR"}
STAFF = {"Alpha": "A", "Beta": "B", "Gamma": "C", "Open": "U"}


def verify(connect):
    with connect() as conn:
        safeguard = conn.execute(
            "select current_user = 'owner_qa' and inet_server_addr() = '127.0.0.1'::inet "
            "and to_regclass('public.crm_data_imports') is null as disposable"
        ).fetchone()
        assert safeguard["disposable"], "A fresh, explicitly provided local QA cluster is required"
        conn.execute("""
            create table crm_data_imports(id bigserial primary key, import_batch_id uuid,
              source_file_name text, sheet_name text, row_number int, uploaded_by text, uploaded_at timestamptz,
              raw_data jsonb not null default '{}', order_id text, url text, customer_name text, phone1 text,
              phone2 text, product_name text, sku text, order_date date, province text, city text, postal_code text,
              tracking_no text, carrier text, order_status text, total_amount numeric, owner text, staff_code text,
              source_type text, import_status text default 'valid', validation_error text, updated_by text,
              created_at timestamptz default now(), updated_at timestamptz default now());
            create table crm_user_roles(email text primary key, role text, staff_code text, staff_name text, is_active bool);
            create table crm_user_team_assignments(user_email text, team_code text, effective_from date, effective_to date);
            create table crm_staff_options(staff_code text, staff_name text, is_active bool);
            create table crm_lead_followups(id bigserial, customer_key text, crm_data_import_id bigint, phone1 text, phone2 text,
              followup_status text, follow_up_status text, followup_note text, follow_up_note text, priority text,
              next_followup_date date, follow_up_date date, created_at timestamptz, updated_at timestamptz);
            create table crm_data_audit_log(id bigserial, request_id text unique, action_type text, entity_type text,
              entity_key text, actor_email text, actor_role text, actor_name text, source_page text,
              before_snapshot jsonb, after_snapshot jsonb, metadata jsonb, created_at timestamptz default now());
        """)
        for name, code in STAFF.items():
            email = code.lower() + "@example.invalid"
            conn.execute("insert into crm_user_roles values (%s, 'พนักงาน', %s, %s, true)", [email, code, name])
            conn.execute("insert into crm_user_team_assignments values (%s,%s,current_date,null)",
                         [email, "UPSELL_TEAM" if code == "U" else "CRM_TEAM"])
        for order, first, second, owner, staff in [
            ("crm-one", FIRST, BACKUP, "Alpha", "A"),
            ("open-one", BACKUP, THIRD, "Open", "U"),
            ("crm-two", THIRD, "", "Alpha", "A"),
        ]:
            conn.execute("""insert into crm_data_imports(order_id,phone1,phone2,customer_name,owner,staff_code,
                uploaded_by,order_date,uploaded_at,raw_data) values(%s,%s,%s,'test',%s,%s,
                'u@example.invalid', '2026-12-01', now(), '{"พนักงานดูแล":"stale"}')""",
                         [order, first, second, owner, staff])

    def order(code, phone, order_id, other=""):
        name = next(k for k, v in STAFF.items() if v == code)
        payload = dict(customer_name="test", order_id=order_id, phone1=phone, phone2=other, staff_code=code,
                       owner=name, uploaded_by=code.lower()+"@example.invalid", order_date="2026-01-01")
        return n.upsert_manual_order_items(payload, [dict(sku="S", product_name="Product", qty=1, amount=20)])

    def review(target, phone=FIRST):
        rows = n.fetch_crm_side_rows_by_phones([phone])
        source = [{PHONE_COLUMN: phone, TEAM_COLUMN: "CRM Team", OWNER_COLUMN: target}]
        return plan_owner_sync(source, STAFF, rows)["updates"]

    def check_rejected(action):
        try:
            action()
        except ValueError:
            return
        raise AssertionError("operation should have been rejected")

    def visible(staff):
        rows, count = n.fetch_customer_page({"staff": staff}, 50, 1, enforce_user_scope=False)
        return [(r["sales_staff"] or "", r["team_side"]) for r in rows], count

    with ExitStack() as s:
        s.enter_context(patch.object(n, "neon_connection", connect))
        for name in ("ensure_crm_data_imports_schema", "ensure_crm_data_audit_log_schema",
                     "neon_table_exists", "neon_column_exists"):
            s.enter_context(patch.object(n, name, return_value=False))
        assert not review("")
        check_rejected(lambda: order("B", FIRST, "blocked"))
        request = uuid4().hex
        release = review("ไม่มีผู้ดูแล")
        assert len(release) == 1 and len(release[0]["row_ids"]) == 2
        result = n.apply_owner_sync_updates(release, EDITOR, request)
        assert result["updated_rows"] == 2
        assert not review("ไม่มีผู้ดูแล")
        assert visible("ไม่มีผู้ดูแล") == ([("", "CRM")], 1)
        assert visible("Alpha")[1] == 0 and visible("Open")[1] == 1
        released_exports = n.fetch_customer_export_rows({"staff":"ไม่มีผู้ดูแล"})
        assert len(released_exports) == 2
        for row in released_exports:
            assert customer_export_row(row)["พนักงานดูแล"] == "" and customer_export_row(row)["ทีม"] == "CRM Team"
        print("PASS: release by linked phone, CRM-side filter, unchanged Upsell and clean export", flush=True)

        stale = review("Alpha")
        gate = Barrier(2)
        original = n.check_crm_team_duplicate_phone_lock
        def both_saw_free(*args):
            decision = original(*args)
            assert decision["allowed"]
            gate.wait(timeout=12)
            return decision
        def compete(item):
            code, phone = item
            try:
                order(code, phone, "new-"+code)
                return code
            except ValueError as exc:
                assert "ทีม CRM" in str(exc), str(exc)
                return ""
        with patch.object(n, "check_crm_team_duplicate_phone_lock", both_saw_free):
            with ThreadPoolExecutor(2) as pool:
                winners = [code for code in pool.map(compete, [("B",FIRST),("C",THIRD)]) if code]
        assert len(winners) == 1, winners
        winner = winners[0]
        loser = "C" if winner == "B" else "B"
        assert visible("ไม่มีผู้ดูแล")[1] == 0
        order(winner, THIRD, "again")
        check_rejected(lambda: order(loser, BACKUP, "another"))
        check_rejected(lambda: n.apply_owner_sync_updates(stale, EDITOR, uuid4().hex))
        assert n.apply_owner_sync_updates(release, EDITOR, request)["updated_rows"] == 0
        order("U", FIRST, "open-new")
        check_rejected(lambda: order("U", FIRST, "again"))
        print("PASS: simultaneous claims through different linked phones, same owner can reorder, stale file refused", flush=True)
        n.apply_owner_sync_updates(review("Alpha"), EDITOR, uuid4().hex)
        assert visible("Alpha")[1] == 1 and not review("Alpha")
        order("A", FIRST, "after-transfer")
        check_rejected(lambda: order(winner, THIRD, "old-owner"))
        with connect() as conn:
            assert conn.execute("select count(*) as n from crm_data_audit_log").fetchone()["n"] == 2
            assert conn.execute("select owner from crm_data_imports where order_id='open-one'").fetchone()["owner"] == "Open"
        print("PASS: reassign, new owner allowed, former owner blocked, audit matches", flush=True)

        with connect() as conn:
            conn.execute("""insert into crm_data_imports(order_id,phone1,owner,staff_code,sku,order_date)
                         values('historic',%s,'Previous','A','OLD-SKU','2020-01-01')""", [FIRST])
        for name, expected in (("Alpha", 1), ("Previous", 0), ("ไม่มีผู้ดูแล", 0)):
            rows, count = n.fetch_customer_page({"staff": name, "keyword":"OLD-SKU"}, 10, 1, enforce_user_scope=False)
            assert count == len(rows) == expected
        print("PASS: a historic SKU never makes a former owner the current owner", flush=True)

        legacy = "0100000099"
        with connect() as conn:
            conn.execute("""insert into crm_data_imports(order_id,phone1,owner,staff_code,uploaded_by,order_date)
                         values('legacy',%s,'Alpha','','a@example.invalid',current_date)""", [legacy])
        assert n.find_duplicate_valid_order_by_phones(legacy, "", "Alpha", "A") is None
        with connect() as conn:
            conn.execute("insert into crm_staff_options values ('different','Alpha',true)")
        check_rejected(lambda: order("A", legacy, "ambiguous"))
        print("PASS: a unique legacy name is accepted but an ambiguous name releases nothing", flush=True)

        with connect() as conn:
            conn.execute("update crm_user_roles set role='ทั่วไป' where staff_code='C'")
        check_rejected(lambda: order("C", "0100000098", "view-only"))
        print("PASS: an unowned phone does not grant the right to create orders", flush=True)


if __name__ == "__main__":
    import argparse
    from getpass import getpass

    import psycopg
    from psycopg.rows import dict_row

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local-port", type=int, required=True)
    port = parser.parse_args().local_port
    password = getpass("Password for the disposable local owner_qa cluster: ")
    verify(lambda: psycopg.connect(host="127.0.0.1", port=port, dbname="postgres", user="owner_qa",
                                   password=password, connect_timeout=3, row_factory=dict_row))
