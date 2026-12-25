from datetime import date, datetime
from uuid import uuid4

import streamlit as st

from crm_data.common import BANGKOK_TZ
from crm_data.team_sales import _date_bounds
from ui.perf import perf_trace


# Saving, importing or deleting an order clears these caches, so this only bounds
# how long a change made outside the app can stay unseen.
DASHBOARD_CACHE_TTL_SECONDS = 60

SALE_TYPES = ("NEW_ORDER", "⭐NEW_ORDER", "UPSELL", "⭐UPSELL")


@st.cache_data(ttl=DASHBOARD_CACHE_TTL_SECONDS, show_spinner=False)
def fetch_dashboard_kpis(user: dict | None = None) -> dict:
    with perf_trace("repo.dashboard.fetch_kpis", role=(user or {}).get("role")):
        return _fetch_dashboard_kpis(user)


def _fetch_dashboard_kpis(user: dict | None = None) -> dict:
    from neon_utils import clean, ensure_crm_data_imports_schema, neon_connection

    ensure_crm_data_imports_schema()
    where = ["d.import_status = 'valid'"]
    params: list = []
    role = clean((user or {}).get("role"))
    staff_code = clean((user or {}).get("staff_code"))
    if role not in {"ADMIN", "EDITOR"}:
        if staff_code:
            where.append("d.staff_code = %s")
            params.append(staff_code)
        else:
            where.append("1 = 0")
    where_sql = "where " + " and ".join(where)
    with neon_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                with latest_customers as (
                  select distinct on (
                    case
                      when nullif(phone1, '') is not null and nullif(phone2, '') is not null then least(phone1, phone2)
                      else coalesce(nullif(phone1, ''), nullif(phone2, ''), id::text)
                    end
                  )
                    id,
                    phone1,
                    phone2,
                    updated_at
                  from public.crm_data_imports d
                  {where_sql}
                  order by
                    case
                      when nullif(phone1, '') is not null and nullif(phone2, '') is not null then least(phone1, phone2)
                      else coalesce(nullif(phone1, ''), nullif(phone2, ''), id::text)
                    end,
                    order_date desc nulls last,
                    uploaded_at desc,
                    id desc
                ),
                -- One equality join per way a follow-up can belong to a customer.
                -- The same rule as a single OR condition cannot use a hash join and
                -- rescans every follow-up for every customer (50 s instead of 0.3 s).
                followup_matches as (
                  select d.id as customer_id, l.id as followup_id, l.updated_at
                  from latest_customers d
                  join public.crm_lead_followups l on l.crm_data_import_id = d.id
                  union all
                  select d.id, l.id, l.updated_at
                  from latest_customers d
                  join public.crm_lead_followups l on l.phone1 = d.phone1 where l.phone1 <> ''
                  union all
                  select d.id, l.id, l.updated_at
                  from latest_customers d
                  join public.crm_lead_followups l on l.phone1 = d.phone2 where l.phone1 <> ''
                  union all
                  select d.id, l.id, l.updated_at
                  from latest_customers d
                  join public.crm_lead_followups l on l.phone2 = d.phone1 where l.phone2 <> ''
                  union all
                  select d.id, l.id, l.updated_at
                  from latest_customers d
                  join public.crm_lead_followups l on l.phone2 = d.phone2 where l.phone2 <> ''
                ),
                latest_followups as (
                  select distinct on (customer_id) customer_id, followup_id
                  from followup_matches
                  order by customer_id, updated_at desc nulls last, followup_id desc
                )
                select
                  (select count(*) from latest_customers) as total_customers,
                  count(*) filter (where coalesce(l.next_followup_date, l.follow_up_date) = current_date and coalesce(l.followup_status, l.follow_up_status, 'none') <> 'done') as due_today,
                  count(*) filter (where coalesce(l.next_followup_date, l.follow_up_date) < current_date and coalesce(l.followup_status, l.follow_up_status, 'none') <> 'done') as overdue,
                  count(*) filter (where coalesce(l.lead_status, 'new') = 'interested') as interested,
                  count(*) filter (where coalesce(l.lead_status, 'new') = 'won') as won,
                  max(greatest(coalesce(l.updated_at, 'epoch'::timestamptz), coalesce(d.updated_at, 'epoch'::timestamptz))) as latest_update
                from latest_customers d
                left join latest_followups f on f.customer_id = d.id
                left join public.crm_lead_followups l on l.id = f.followup_id
                """,
                params,
            )
            row = cur.fetchone() or {}
            return {
                "total_customers": int(row.get("total_customers") or 0),
                "due_today": int(row.get("due_today") or 0),
                "overdue": int(row.get("overdue") or 0),
                "interested": int(row.get("interested") or 0),
                "won": int(row.get("won") or 0),
                "latest_update": clean(row.get("latest_update")),
            }


def crm_sales_report_ready() -> bool:
    from neon_utils import neon_column_exists

    return all(
        neon_column_exists("crm_data_imports", column)
        for column in ("sale_type", "amount", "address")
    )


def _can_view_all_sales(user: dict | None) -> bool:
    from neon_utils import clean

    return clean((user or {}).get("role")) in {"ADMIN", "EDITOR"}


@st.cache_data(ttl=300)
def fetch_sales_report_owner_options(user: dict | None = None) -> list[str]:
    from neon_utils import _normalized_text_sql, clean, ensure_crm_data_imports_schema, neon_connection

    ensure_crm_data_imports_schema()
    if not crm_sales_report_ready() or not _can_view_all_sales(user):
        return []
    owner_normalized_sql = _normalized_text_sql("owner")
    with neon_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                select distinct {owner_normalized_sql} as owner
                from public.crm_data_imports
                where import_status = 'valid'
                  and owner is not null
                  and owner <> ''
                  and amount is not null
                  and coalesce(nullif(sale_type, ''), 'NEW_ORDER') in ('NEW_ORDER', 'UPSELL', '⭐NEW_ORDER', '⭐UPSELL')
                order by owner
                """
            )
            return [row["owner"] for row in cur.fetchall() if clean(row.get("owner"))]


def _sales_report_where(user: dict | None, owner_filter: str) -> tuple[list[str], list]:
    from crm_data.common import collapse_whitespace
    from neon_utils import _normalized_text_sql, clean

    clauses = [
        "d.import_status = 'valid'",
        "d.created_at >= %s",
        "d.created_at < %s",
        "d.amount is not null",
        "coalesce(nullif(d.sale_type, ''), 'NEW_ORDER') in ('NEW_ORDER', 'UPSELL', '⭐NEW_ORDER', '⭐UPSELL')",
    ]
    params: list = []
    if _can_view_all_sales(user):
        owner = collapse_whitespace(clean(owner_filter))
        if owner and owner != "ทั้งหมด":
            clauses.append(f"{_normalized_text_sql('d.owner')} = %s")
            params.append(owner)
    else:
        staff_code = clean((user or {}).get("staff_code"))
        if staff_code:
            clauses.append("d.staff_code = %s")
            params.append(staff_code)
        else:
            clauses.append("1 = 0")
    return clauses, params


def summarize_sales_report_rows(rows: list[dict]) -> dict:
    from neon_utils import clean

    summary = {
        "NEW_ORDER": {"sales_amount": 0.0, "order_count": 0, "aov": 0.0},
        "UPSELL": {"sales_amount": 0.0, "order_count": 0, "aov": 0.0},
    }
    order_ids: dict[str, set[str]] = {"NEW_ORDER": set(), "UPSELL": set()}
    for row in rows or []:
        sale_type = clean(row.get("sale_type")) or "NEW_ORDER"
        if sale_type not in summary:
            summary[sale_type] = {"sales_amount": 0.0, "order_count": 0, "aov": 0.0}
            order_ids[sale_type] = set()
        summary[sale_type]["sales_amount"] += float(row.get("amount") or 0)
        order_id = clean(row.get("order_id"))
        if order_id:
            order_ids[sale_type].add(order_id)

    for sale_type, values in summary.items():
        count = len(order_ids.get(sale_type, set()))
        values["order_count"] = count
        values["aov"] = values["sales_amount"] / count if count else 0.0

    total_amount = sum(value["sales_amount"] for value in summary.values())
    total_count = sum(value["order_count"] for value in summary.values())
    summary["TOTAL"] = {
        "sales_amount": total_amount,
        "order_count": total_count,
        "aov": total_amount / total_count if total_count else 0.0,
    }
    return summary


def _summarize_sales_totals(totals: list[dict] | None) -> dict:
    """Format all-range counts without folding starred sales into plain types."""
    summary = {
        "NEW_ORDER": {"sales_amount": 0.0, "order_count": 0, "aov": 0.0},
        "UPSELL": {"sales_amount": 0.0, "order_count": 0, "aov": 0.0},
    }
    for row in totals or []:
        amount = float(row.get("sales_amount") or 0)
        count = int(row.get("order_count") or 0)
        summary[row["sale_type"]] = {
            "sales_amount": amount, "order_count": count, "aov": amount / count if count else 0.0
        }
    amount = sum(row["sales_amount"] for row in summary.values())
    count = sum(row["order_count"] for row in summary.values())
    summary["TOTAL"] = {
        "sales_amount": amount, "order_count": count, "aov": amount / count if count else 0.0
    }
    return summary


def _daily_sales(totals: list[dict] | None) -> list[dict]:
    """One row per day that has sales, newest first, with a column per sale type."""
    days: dict[date, dict] = {}
    for row in totals or []:
        sales_date = date.fromisoformat(str(row["sales_date"])[:10])
        day = days.setdefault(
            sales_date,
            {"sales_date": sales_date, **dict.fromkeys(SALE_TYPES, 0.0), "order_count": 0, "sales_amount": 0.0},
        )
        amount = float(row.get("sales_amount") or 0)
        day[row["sale_type"]] += amount
        day["sales_amount"] += amount
        day["order_count"] += int(row.get("order_count") or 0)
    return [days[key] for key in sorted(days, reverse=True)]


@st.cache_data(ttl=DASHBOARD_CACHE_TTL_SECONDS, show_spinner=False)
def fetch_sales_report(
    user: dict | None,
    start_date: date,
    end_date: date,
    owner_filter: str = "ทั้งหมด",
) -> dict:
    with perf_trace("repo.dashboard.fetch_sales_report", role=(user or {}).get("role")):
        return _fetch_sales_report(user, start_date, end_date, owner_filter)


def _fetch_sales_report(
    user: dict | None,
    start_date: date,
    end_date: date,
    owner_filter: str = "ทั้งหมด",
) -> dict:
    from neon_utils import ensure_crm_data_imports_schema

    ensure_crm_data_imports_schema()
    if not crm_sales_report_ready():
        return {"ready": False, "summary": {}, "daily": [], "rows": []}

    rows = fetch_sales_report_rows(
        user, start_date, end_date, owner_filter, include_summary=True
    )
    first = rows[0] if rows else {}
    return {
        "ready": True,
        "summary": _summarize_sales_totals(first.get("report_totals")),
        "daily": _daily_sales(first.get("report_daily")),
        # Keep the existing detail schema for exports and deletion controls.
        "rows": [
            {key: value for key, value in row.items() if key not in {"report_totals", "report_daily"}}
            for row in rows
        ],
        "fetched_at": datetime.now(BANGKOK_TZ),
    }


def fetch_sales_report_rows(
    user: dict | None,
    start_date: date,
    end_date: date,
    owner_filter: str = "ทั้งหมด",
    limit: int = 1000,
    *,
    include_summary: bool = False,
) -> list[dict]:
    with perf_trace(
        "repo.dashboard.fetch_sales_report_rows",
        count=int(limit),
        role=(user or {}).get("role"),
    ):
        return _fetch_sales_report_rows(
            user, start_date, end_date, owner_filter, limit, include_summary=include_summary
        )


def _fetch_sales_report_rows(
    user: dict | None,
    start_date: date,
    end_date: date,
    owner_filter: str = "ทั้งหมด",
    limit: int = 1000,
    *,
    include_summary: bool = False,
) -> list[dict]:
    from neon_utils import (
        ensure_crm_data_imports_schema,
        neon_column_exists,
        neon_connection,
    )

    from permissions import can_export_customers

    ensure_crm_data_imports_schema()
    if not crm_sales_report_ready():
        return []

    start_ts, end_ts = _date_bounds(start_date, end_date)
    clauses, extra_params = _sales_report_where(user, owner_filter)
    params = [start_ts, end_ts, *extra_params, int(limit)]
    where_sql = "where " + " and ".join(clauses)
    raw_qty_expr = (
        "case when nullif(d.raw_data->>'qty', '') ~ '^[0-9]+(\\.[0-9]+)?$' "
        "then (d.raw_data->>'qty')::numeric end"
    )
    raw_thai_qty_expr = (
        "case when nullif(d.raw_data->>'จำนวน', '') ~ '^[0-9]+(\\.[0-9]+)?$' "
        "then (d.raw_data->>'จำนวน')::numeric end"
    )
    if neon_column_exists("crm_data_imports", "quantity"):
        qty_expr = f"coalesce(d.quantity, {raw_qty_expr}, {raw_thai_qty_expr}, 1)"
    else:
        qty_expr = f"coalesce({raw_qty_expr}, {raw_thai_qty_expr}, 1)"
    creator_sources = []
    if neon_column_exists("crm_data_imports", "created_by"):
        creator_sources.append("nullif(d.created_by, '')")
    if neon_column_exists("crm_data_imports", "uploaded_by"):
        creator_sources.append("nullif(d.uploaded_by, '')")
    creator_expr = f"coalesce({', '.join(creator_sources)}, '')" if creator_sources else "''"

    # Fetch at most one phone from the exact source row, after limiting
    # the displayed details. Do not add it to the aggregate or role scope.
    phone_select = ""
    if can_export_customers(user):
        phone_select = """
                  , (
                    select coalesce(
                      nullif(btrim(phone_source.phone1), ''),
                      nullif(btrim(phone_source.phone2), '')
                    )
                    from public.crm_data_imports phone_source
                    where phone_source.id = detail.first_id
                  ) as order_phone
        """

    # Use the same deduplicated line-item relation for every view: totals and
    # per-day totals over every match, and the small chronological slice for the
    # table. One query, so the three always agree and cost one round trip.
    summary_cte = ""
    summary_select = ""
    if include_summary:
        order_count = """count(distinct normalized_order_id) filter (
                      where upper(normalized_order_id) not in ('', 'NULL', 'NONE', 'NAN', 'NAT')
                    ) as order_count"""
        summary_cte = f"""
                , normalized as (
                  select sale_type, amount,
                    (created_at at time zone 'Asia/Bangkok')::date as sales_date,
                    regexp_replace(
                      order_id, '^[[:space:]]+|[[:space:]]+$', '', 'g'
                    ) as normalized_order_id
                  from base
                )
                , full_totals as (
                  select sale_type, sum(amount) as sales_amount, {order_count}
                  from normalized
                  group by sale_type
                )
                , daily_totals as (
                  select sales_date, sale_type, sum(amount) as sales_amount, {order_count}
                  from normalized
                  group by sales_date, sale_type
                )
        """
        summary_select = """
                  , case when row_number() over (order by created_at asc, first_id asc) = 1
                    then (select jsonb_agg(to_jsonb(t)) from full_totals t)
                   end as report_totals
                  , case when row_number() over (order by created_at asc, first_id asc) = 1
                    then (select jsonb_agg(to_jsonb(t)) from daily_totals t)
                   end as report_daily
        """

    with neon_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                with base as (
                  select
                    min(d.created_at) as created_at,
                    coalesce(nullif(d.sale_type, ''), 'NEW_ORDER') as sale_type,
                    coalesce(nullif(d.order_id, ''), d.id::text) as order_id,
                    coalesce(nullif(d.sku, ''), '-') as sku,
                    coalesce(nullif(d.product_name, ''), '-') as product_name,
                    {qty_expr} as quantity,
                    coalesce(d.amount, 0) as amount,
                    coalesce(nullif(creator.staff_name, ''), {creator_expr}) as created_staff,
                    min(d.id) as first_id,
                    array_agg(d.id::text order by d.id) as record_ids,
                    bool_and(
                      coalesce(nullif(d.source_type, ''), '') = 'manual'
                      or coalesce(nullif(d.source_file_name, ''), '') = 'manual_order'
                      or coalesce(nullif(d.raw_data->>'source', ''), '') = 'manual_order'
                    ) as can_delete
                  from public.crm_data_imports d
                  left join public.crm_user_roles creator
                    on lower(creator.email) = lower({creator_expr})
                  {where_sql}
                  group by
                    coalesce(nullif(d.sale_type, ''), 'NEW_ORDER'),
                    coalesce(nullif(d.order_id, ''), d.id::text),
                    coalesce(nullif(d.sku, ''), '-'),
                    coalesce(nullif(d.product_name, ''), '-'),
                    {qty_expr},
                    coalesce(d.amount, 0),
                    coalesce(nullif(creator.staff_name, ''), {creator_expr})
                )
                {summary_cte}
                , detail as (
                  select * from base
                  order by created_at asc, first_id asc
                  limit %s
                )
                select
                  to_char(created_at at time zone 'Asia/Bangkok', 'HH24:MI') as sale_time,
                  sale_type,
                  order_id,
                  sku,
                  product_name,
                  quantity,
                  amount,
                  created_staff,
                  record_ids,
                  can_delete
                  {summary_select}
                  {phone_select}
                from detail
                order by created_at asc, first_id asc
                """,
                params,
            )
            return cur.fetchall()


def fetch_delete_history(user: dict | None, limit: int = 100) -> list[dict]:
    """The latest deleted order lines, read from the copies the audit log keeps.

    Covers deletes from every page. Staff see their own orders only, the same
    scope as their report.
    """
    from neon_utils import clean, neon_connection, neon_table_exists
    from permissions import can_delete_order

    if not can_delete_order(user):
        raise PermissionError("User cannot view the delete history")
    # The table is created by the first delete, not by looking at the history.
    if not neon_table_exists("crm_data_audit_log"):
        return []

    params: list = []
    scope_sql = ""
    if not _can_view_all_sales(user):
        staff_code = clean((user or {}).get("staff_code"))
        if not staff_code:
            return []
        scope_sql = "and line->>'staff_code' = %s"
        params.append(staff_code)
    params.append(int(limit))
    with perf_trace("repo.dashboard.fetch_delete_history", role=(user or {}).get("role")):
        with neon_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    select
                      a.created_at at time zone 'Asia/Bangkok' as deleted_at,
                      coalesce(nullif(btrim(a.actor_name), ''), a.actor_role) as deleted_by,
                      a.source_page,
                      line->>'order_id' as order_id,
                      line->>'sku' as sku,
                      line->>'product_name' as product_name,
                      line->>'quantity' as quantity,
                      line->>'amount' as amount,
                      line->>'owner' as owner
                    from public.crm_data_audit_log a
                    cross join lateral jsonb_array_elements(a.before_snapshot->'rows') as line
                    where a.action_type = 'DELETE_ORDER'
                      {scope_sql}
                    order by a.created_at desc, a.id desc, line->>'id'
                    limit %s
                    """,
                    params,
                )
                return cur.fetchall()


def delete_sales_report_records(record_ids: list[str], user: dict | None) -> int:
    with perf_trace(
        "repo.dashboard.delete_sales_report_records",
        action="delete",
        count=len(record_ids or []),
        role=(user or {}).get("role"),
    ):
        return _delete_sales_report_records(record_ids, user)


def _delete_sales_report_records(record_ids: list[str], user: dict | None) -> int:
    from neon_utils import (
        _insert_crm_audit_log,
        clean,
        ensure_crm_data_audit_log_schema,
        ensure_crm_data_imports_schema,
        neon_column_exists,
        neon_connection,
        neon_table_exists,
    )
    from permissions import can_delete_order

    if not can_delete_order(user):
        raise PermissionError("User cannot delete sales report records")

    clean_ids = [clean(record_id) for record_id in (record_ids or []) if clean(record_id)]
    if not clean_ids:
        return 0

    ensure_crm_data_imports_schema()
    ensure_crm_data_audit_log_schema()
    has_order_items = neon_table_exists("crm_order_items")
    has_order_item_import_id = has_order_items and neon_column_exists("crm_order_items", "crm_data_import_id")
    has_orders = neon_table_exists("crm_orders")
    with neon_connection() as conn:
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    select *
                    from public.crm_data_imports
                    where id::text = any(%s)
                      and (
                        coalesce(nullif(source_type, ''), '') = 'manual'
                        or coalesce(nullif(source_file_name, ''), '') = 'manual_order'
                        or coalesce(nullif(raw_data->>'source', ''), '') = 'manual_order'
                      )
                    order by id
                    for update
                    """,
                    [clean_ids],
                )
                rows = [dict(row) for row in cur.fetchall()]
                if not rows:
                    conn.rollback()
                    return 0
                ids = [clean(row["id"]) for row in rows]
                order_ids = sorted({clean(row.get("order_id")) for row in rows if clean(row.get("order_id"))})
                # Same transaction as the delete: no copy in the log, no delete.
                _insert_crm_audit_log(
                    cur,
                    request_id=str(uuid4()),
                    action_type="DELETE_ORDER",
                    entity_type="crm_data_imports",
                    entity_key=ids[0],
                    actor=user,
                    source_page="pages/dashboard.py",
                    before_snapshot={"rows": rows},
                    after_snapshot={"deleted_record_ids": ids, "followups_deleted": 0},
                    metadata={"order_ids": order_ids},
                )

                if has_order_item_import_id:
                    cur.execute(
                        """
                        delete from public.crm_order_items
                        where crm_data_import_id::text = any(%s)
                        """,
                        [ids],
                    )

                cur.execute(
                    """
                    delete from public.crm_data_imports
                    where id::text = any(%s)
                    """,
                    [ids],
                )
                deleted = int(cur.rowcount or 0)

                if has_orders and order_ids:
                    cur.execute(
                        """
                        delete from public.crm_orders o
                        where o.order_id = any(%s)
                          and not exists (
                            select 1
                            from public.crm_order_items i
                            where i.crm_order_id = o.id
                          )
                          and not exists (
                            select 1
                            from public.crm_data_imports d
                            where d.order_id = o.order_id
                              and d.import_status = 'valid'
                          )
                        """,
                        [order_ids],
                    )
            conn.commit()
            return deleted
        except Exception:
            conn.rollback()
            raise
