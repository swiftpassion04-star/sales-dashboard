import json
import os
from contextlib import contextmanager, nullcontext
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from uuid import UUID
from zlib import crc32

import pandas as pd
import streamlit as st

from crm_data.cache import clear_cached_data_functions
from crm_data.common import (
    BANGKOK_TZ,
    PHONE_RULE_MESSAGE,
    clean,
    collapse_whitespace,
    make_dedupe_key,
    new_batch_id,
    normalize_phone,
    now_iso,
    parse_date,
    to_number,
    validate_phone_pair,
    validate_phone_value,
)
from crm_data.connection_reuse import ConnectionReuse
from crm_data.drive_images import picture_url
from crm_data.order_checks import find_order_number_conflicts
from crm_data.products import (
    delete_product_option,
    fetch_product_options,
    insert_product_options,
    update_product_option,
    upsert_product_options,
)

FOLLOWUP_PRIORITY_OPTIONS = (
    "Super VIP",
    "VIP",
    "Premium",
    "Economy",
    "NEW",
    "Upsell",
    "\u0e42\u0e2d\u0e19\u0e0a\u0e33\u0e23\u0e30",
    "Dismiss",
)
DEFAULT_FOLLOWUP_PRIORITY = "NEW"
LEGACY_FOLLOWUP_PRIORITY_MAP = {
    "urgent": "Super VIP",
    "\u0e14\u0e48\u0e27\u0e19\u0e21\u0e32\u0e01": "Super VIP",
    "high": "VIP",
    "\u0e2a\u0e39\u0e07": "VIP",
    "normal": "NEW",
    "\u0e1b\u0e01\u0e15\u0e34": "NEW",
    "low": "Economy",
    "\u0e15\u0e48\u0e33": "Economy",
    "Upsell \u0e42\u0e2d\u0e19\u0e0a\u0e33\u0e23\u0e30": "\u0e42\u0e2d\u0e19\u0e0a\u0e33\u0e23\u0e30",
}
FOLLOWUP_PRIORITY_FILTER_ALIASES = {
    "Super VIP": ("Super VIP", "urgent", "\u0e14\u0e48\u0e27\u0e19\u0e21\u0e32\u0e01"),
    "VIP": ("VIP", "high", "\u0e2a\u0e39\u0e07"),
    "Premium": ("Premium",),
    "Economy": ("Economy", "low", "\u0e15\u0e48\u0e33"),
    "NEW": ("NEW", "normal", "\u0e1b\u0e01\u0e15\u0e34"),
    "Upsell": ("Upsell",),
    "\u0e42\u0e2d\u0e19\u0e0a\u0e33\u0e23\u0e30": (
        "\u0e42\u0e2d\u0e19\u0e0a\u0e33\u0e23\u0e30",
        "Upsell \u0e42\u0e2d\u0e19\u0e0a\u0e33\u0e23\u0e30",
    ),
    "Dismiss": ("Dismiss",),
}

try:
    import psycopg
    from psycopg.rows import dict_row
    from psycopg.types.json import Jsonb
except ImportError:  # pragma: no cover - shown in the UI when dependency is missing.
    psycopg = None
    dict_row = None
    Jsonb = None


def normalize_followup_priority(value: str | None) -> str:
    text = clean(value)
    if text in FOLLOWUP_PRIORITY_OPTIONS:
        return text
    return LEGACY_FOLLOWUP_PRIORITY_MAP.get(text, DEFAULT_FOLLOWUP_PRIORITY)


def followup_priority_filter_values(value: str | None) -> list[str]:
    priority = normalize_followup_priority(value)
    return list(FOLLOWUP_PRIORITY_FILTER_ALIASES.get(priority, (priority,)))

CRM_DATA_IMPORTS_DDL = """
create table if not exists public.crm_data_imports (
  id bigserial primary key,
  import_batch_id uuid not null,
  source_file_name text,
  sheet_name text,
  row_number integer,
  uploaded_by text,
  uploaded_at timestamptz not null default now(),
  raw_data jsonb not null default '{}'::jsonb,
  order_id text,
  url text,
  customer_name text,
  phone1 text,
  phone2 text,
  product_name text,
  sku text,
  order_date date,
  province text,
  city text,
  postal_code text,
  tracking_no text,
  carrier text,
  order_status text,
  total_amount numeric,
  owner text,
  import_status text not null default 'valid',
  validation_error text,
  dedupe_key text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

alter table public.crm_data_imports
  add column if not exists order_id text,
  add column if not exists url text,
  add column if not exists source_type text,
  add column if not exists updated_by text,
  add column if not exists quantity numeric;

create index if not exists idx_crm_data_imports_phone1
  on public.crm_data_imports (phone1);
create index if not exists idx_crm_data_imports_phone2
  on public.crm_data_imports (phone2);
create index if not exists idx_crm_data_imports_sku
  on public.crm_data_imports (sku);
create index if not exists idx_crm_data_imports_order_id
  on public.crm_data_imports (order_id);
create index if not exists idx_crm_data_imports_order_date
  on public.crm_data_imports (order_date);
create index if not exists idx_crm_data_imports_uploaded_at
  on public.crm_data_imports (uploaded_at desc);
create index if not exists idx_crm_data_imports_import_batch_id
  on public.crm_data_imports (import_batch_id);
create index if not exists idx_crm_data_imports_owner
  on public.crm_data_imports (owner);
create index if not exists idx_crm_data_imports_tracking_no
  on public.crm_data_imports (tracking_no);
create index if not exists idx_crm_data_imports_customer_phone_latest
  on public.crm_data_imports (
    (
      case
        when nullif(phone1, '') is not null and nullif(phone2, '') is not null then least(phone1, phone2)
        else coalesce(nullif(phone1, ''), nullif(phone2, ''), id::text)
      end
    ),
    order_date desc,
    uploaded_at desc
  )
  where import_status = 'valid';

create table if not exists public.crm_owner_assignments (
  phone_key text primary key,
  owner text not null,
  updated_by text,
  updated_at timestamptz not null default now()
);

create index if not exists idx_crm_owner_assignments_owner
  on public.crm_owner_assignments (owner);

create table if not exists public.crm_lead_followups (
  id bigserial,
  customer_key text primary key,
  crm_data_import_id bigint,
  order_id text,
  customer_id text,
  customer_name text,
  phone_key text,
  phone1 text,
  phone2 text,
  product_group text,
  product_name text,
  sku text,
  staff_code text,
  owner text,
  lead_status text,
  followup_status text,
  next_followup_date date,
  followup_note text,
  priority text,
  updated_by text,
  updated_at timestamptz not null default now(),
  created_at timestamptz not null default now()
);

alter table public.crm_lead_followups
  add column if not exists id bigserial,
  add column if not exists crm_data_import_id bigint,
  add column if not exists order_id text,
  add column if not exists product_name text,
  add column if not exists sku text,
  add column if not exists staff_code text,
  add column if not exists owner text,
  add column if not exists followup_status text,
  add column if not exists next_followup_date date,
  add column if not exists followup_note text;

alter table public.crm_lead_followups
  add column if not exists follow_up_status text,
  add column if not exists follow_up_date date,
  add column if not exists follow_up_note text;

update public.crm_lead_followups
set followup_status = coalesce(nullif(followup_status, ''), follow_up_status),
    next_followup_date = coalesce(next_followup_date, follow_up_date),
    followup_note = coalesce(nullif(followup_note, ''), follow_up_note)
where follow_up_status is not null
   or follow_up_date is not null
   or follow_up_note is not null;

create index if not exists idx_crm_lead_followups_phone_key
  on public.crm_lead_followups (phone_key);
create index if not exists idx_crm_lead_followups_updated_at
  on public.crm_lead_followups (updated_at desc);
create index if not exists idx_crm_lead_followups_staff_next
  on public.crm_lead_followups (staff_code, next_followup_date, priority, updated_at desc);
create index if not exists idx_crm_lead_followups_status
  on public.crm_lead_followups (lead_status, followup_status, priority);

create table if not exists public.crm_product_options (
  id bigserial primary key,
  sku text,
  product_group text not null,
  product_name text not null,
  sort_order integer not null default 0,
  is_active boolean not null default true,
  created_by text,
  updated_by text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (sku, product_group, product_name)
);

create index if not exists idx_crm_product_options_active_sort
  on public.crm_product_options (is_active, sku, sort_order, product_group, product_name);

create table if not exists public.crm_user_roles (
  email text primary key,
  role text not null default 'ทั่วไป',
  staff_code text,
  staff_name text,
  is_active boolean not null default true,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create index if not exists idx_crm_user_roles_active_email
  on public.crm_user_roles (is_active, email);

create table if not exists public.crm_staff_options (
  id bigserial primary key,
  staff_code text,
  staff_name text not null unique,
  is_active boolean not null default true,
  sort_order integer not null default 0,
  created_by text,
  updated_by text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create index if not exists idx_crm_staff_options_active_sort
  on public.crm_staff_options (is_active, sort_order, staff_name);

alter table public.crm_user_roles
  add column if not exists staff_code text;

alter table public.crm_staff_options
  add column if not exists staff_code text;

alter table public.crm_data_imports
  add column if not exists staff_code text;

create index if not exists idx_crm_data_imports_staff_code
  on public.crm_data_imports (staff_code);

create index if not exists idx_crm_user_roles_staff_code
  on public.crm_user_roles (staff_code);
"""

CRM_TEAM_CODE = "CRM_TEAM"
UPSELL_TEAM_CODE = "UPSELL_TEAM"

# Ownership runs on two sides that never overwrite each other: the CRM team, and
# everyone else (Upsell team plus users with no team yet). A customer reached by
# both sides has one owner per side, not one shared owner.
OWNERSHIP_SIDE_CRM = "CRM"
OWNERSHIP_SIDE_OPEN = "OPEN"


# Which crm_data_imports row represents a customer right now. The customer
# directory and the duplicate-phone lock must both order by this helper, or the
# lock blocks on an owner the directory never shows.
# The alias is required, not cosmetic: these queries expose "id::text as id", and
# an unqualified "id" in ORDER BY binds to that text output column, which sorts
# "9" after "10". Qualifying it keeps the bigint input column.
# alias is always an internal, static table alias -- never user input.
def _current_customer_row_order(alias: str = "") -> str:
    prefix = f"{alias}." if alias else ""
    return (
        f"{prefix}order_date desc nulls last, "
        f"{prefix}uploaded_at desc, "
        f"{prefix}id desc"
    )

CRM_TEAM_DUPLICATE_PHONE_LOCK_MESSAGE = (
    "เบอร์นี้มีอยู่ในระบบแล้ว ทีม CRM ไม่สามารถเพิ่มคำสั่งซื้อซ้ำได้ "
    "หากต้องการดำเนินการต่อ กรุณาให้หัวหน้าทีมหรือผู้มีสิทธิ์ตรวจสอบ"
)


CRM_COLUMNS = [
    "id",
    "import_batch_id",
    "source_file_name",
    "sheet_name",
    "row_number",
    "uploaded_by",
    "uploaded_at",
    "raw_data",
    "order_id",
    "url",
    "customer_name",
    "phone1",
    "phone2",
    "product_name",
    "sku",
    "order_date",
    "province",
    "city",
    "postal_code",
    "tracking_no",
    "carrier",
    "order_status",
    "total_amount",
    "owner",
    "staff_code",
    "source_type",
    "import_status",
    "validation_error",
    "updated_by",
    "created_at",
    "updated_at",
]


def get_neon_database_url() -> str:
    value = ""
    try:
        value = str(st.secrets.get("NEON_DATABASE_URL", "")).strip()
    except Exception:
        value = ""
    return value or os.getenv("NEON_DATABASE_URL", "").strip()


def require_neon_config() -> None:
    if psycopg is None:
        st.error("ยังไม่ได้ติดตั้ง dependency `psycopg[binary]` สำหรับเชื่อม Neon PostgreSQL")
        st.stop()
    if not get_neon_database_url():
        st.error("ยังไม่ได้ตั้งค่า `NEON_DATABASE_URL` ใน Streamlit Secrets")
        st.stop()


_connection_reuse = ConnectionReuse()


@contextmanager
def neon_connection():
    """A connection for one block. Commit inside it: the rest is rolled back."""
    require_neon_config()
    dsn = get_neon_database_url()
    conn = _connection_reuse.take(dsn)
    if conn is None:
        # Prepared statements belong to one connection; keep them off so a
        # reused connection behaves like a new one, also behind Neon's pooler.
        conn = psycopg.connect(dsn, row_factory=dict_row, prepare_threshold=None)
    try:
        yield conn
    finally:
        _connection_reuse.give_back(dsn, conn)


@st.cache_resource(show_spinner=False)
def ensure_crm_data_imports_schema() -> bool:
    with neon_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(CRM_DATA_IMPORTS_DDL)
        conn.commit()
    return True


def _order_product_options_from_rows(rows: list[dict]) -> list[dict]:
    options = []
    for row in rows:
        sku = clean(row.get("sku"))
        product_name = clean(row.get("product_name"))
        if (
            not sku
            or not product_name
            or not bool(row.get("is_active"))
            or row.get("archived_at") is not None
        ):
            continue
        options.append(
            {
                "sku": sku,
                "product_name": product_name,
                "product_group": clean(row.get("product_group")),
                "image_url": clean(row.get("image_url")),
            }
        )
    return options


def product_image_preview_url(product: dict) -> str:
    if not isinstance(product, dict):
        return ""
    image_url = clean(product.get("image_url"))
    if image_url.lower().startswith(("http://", "https://")):
        return picture_url(image_url)
    return ""


@st.cache_data(ttl=60, show_spinner=False)
def fetch_order_product_options() -> list[dict]:
    ensure_crm_data_imports_schema()
    with neon_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select
                  sku,
                  product_group,
                  product_name,
                  image_url,
                  is_active,
                  archived_at
                from public.crm_product_options
                where is_active = true
                  and archived_at is null
                order by sku asc nulls last, sort_order asc, product_group asc, product_name asc
                """
            )
            return _order_product_options_from_rows(cur.fetchall())


def owner_to_staff_code(value) -> str:
    # Legacy/display-only helper. Never use this to write canonical staff_code.
    # Canonical staff_code must come from crm_user_roles/crm_staff_options.
    text = clean(value)
    if not text:
        return ""
    if "(" in text and ")" in text:
        inner = text.rsplit("(", 1)[-1].split(")", 1)[0].strip()
        if inner:
            return inner
    return text


@st.cache_data(ttl=300, show_spinner=False)
def neon_table_exists(table_name: str) -> bool:
    ensure_crm_data_imports_schema()
    with neon_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select exists (
                  select 1
                  from information_schema.tables
                  where table_schema = 'public'
                    and table_name = %s
                ) as exists
                """,
                [clean(table_name)],
            )
            row = cur.fetchone()
            return bool(row.get("exists")) if row else False


@st.cache_data(ttl=300, show_spinner=False)
def _neon_table_columns(table_name: str) -> frozenset[str]:
    """Every column of a table, so checking six columns is one query, not six."""
    ensure_crm_data_imports_schema()
    with neon_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select column_name::text as column_name
                from information_schema.columns
                where table_schema = 'public' and table_name = %s
                """,
                [table_name],
            )
            return frozenset(row["column_name"] for row in cur.fetchall())


def neon_column_exists(table_name: str, column_name: str) -> bool:
    return clean(column_name) in _neon_table_columns(clean(table_name))


@st.cache_data(ttl=300, show_spinner=False)
def _manual_order_schema_capabilities() -> tuple[frozenset[str], frozenset[str]]:
    """Read optional column/table availability in one database round trip."""
    with neon_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select array(
                    select column_name::text
                    from information_schema.columns
                    where table_schema = 'public' and table_name = 'crm_data_imports'
                      and column_name in ('quantity', 'amount', 'sale_type', 'address')
                ) as import_columns,
                array(
                    select table_name::text
                    from information_schema.tables
                    where table_schema = 'public'
                      and table_name in ('crm_orders', 'crm_order_items')
                ) as order_tables
                """
            )
            row = cur.fetchone() or {}
            return frozenset(row.get("import_columns") or ()), frozenset(row.get("order_tables") or ())


def build_record_from_mapping(
    row: dict,
    mapping: dict[str, str],
    batch_id: str,
    filename: str,
    sheet_name: str,
    row_number: int,
    uploaded_by: str,
) -> dict:
    def pick(field: str) -> str:
        column = mapping.get(field, "")
        return clean(row.get(column)) if column else ""

    customer_name = pick("customer_name")
    phone1 = pick("phone1")
    phone2 = pick("phone2")
    tracking_no = pick("tracking_no")
    order_id = pick("order_id")
    errors = []
    if not customer_name:
        errors.append("customer_name ว่าง")
    errors.extend(validate_phone_pair(phone1, phone2))

    raw_data = {str(key): clean(value) for key, value in row.items()}
    owner = pick("owner")
    return {
        "import_batch_id": batch_id,
        "source_file_name": filename,
        "sheet_name": sheet_name,
        "row_number": row_number,
        "uploaded_by": uploaded_by,
        "uploaded_at": now_iso(),
        "raw_data": raw_data,
        "order_id": order_id,
        "url": pick("url"),
        "customer_name": customer_name,
        "phone1": normalize_phone(phone1),
        "phone2": normalize_phone(phone2),
        "product_name": pick("product_name"),
        "sku": pick("sku"),
        "order_date": parse_date(pick("order_date")),
        "province": pick("province"),
        "city": pick("city"),
        "postal_code": pick("postal_code"),
        "tracking_no": tracking_no,
        "carrier": pick("carrier"),
        "order_status": pick("order_status"),
        "total_amount": to_number(pick("total_amount")),
        "owner": owner,
        "staff_code": "",
        "import_status": "invalid" if errors else "valid",
        "validation_error": "; ".join(errors),
        "dedupe_key": make_dedupe_key(order_id, phone1, phone2, tracking_no),
        "created_at": now_iso(),
        "updated_at": now_iso(),
    }


def insert_import_records(records: list[dict], batch_size: int = 500) -> None:
    if not records:
        return
    ensure_crm_data_imports_schema()
    columns = [
        "import_batch_id",
        "source_file_name",
        "sheet_name",
        "row_number",
        "uploaded_by",
        "uploaded_at",
        "raw_data",
        "order_id",
        "url",
        "customer_name",
        "phone1",
        "phone2",
        "product_name",
        "sku",
        "order_date",
        "province",
        "city",
        "postal_code",
        "tracking_no",
        "carrier",
        "order_status",
        "total_amount",
        "owner",
        "import_status",
        "validation_error",
        "dedupe_key",
        "created_at",
        "updated_at",
    ]
    placeholders = ", ".join(["%s"] * len(columns))
    sql = f"insert into public.crm_data_imports ({', '.join(columns)}) values ({placeholders})"

    with neon_connection() as conn:
        try:
            with conn.cursor() as cur:
                insert_records = prepare_import_records(cur, records)
                for start in range(0, len(insert_records), batch_size):
                    chunk = insert_records[start : start + batch_size]
                    values = []
                    for record in chunk:
                        row_values = []
                        for column in columns:
                            value = record.get(column)
                            row_values.append(Jsonb(value) if column == "raw_data" else value)
                        values.append(tuple(row_values))
                    cur.executemany(sql, values)
            conn.commit()
        except Exception:
            conn.rollback()
            raise


def upsert_manual_order(payload: dict) -> dict:
    ensure_crm_data_imports_schema()
    order_id = clean(payload.get("order_id"))
    customer_name = clean(payload.get("customer_name"))
    phone_errors = validate_phone_pair(payload.get("phone1"), payload.get("phone2"))
    phone1 = normalize_phone(payload.get("phone1"))
    phone2 = normalize_phone(payload.get("phone2"))
    product_name = clean(payload.get("product_name"))
    url = clean(payload.get("url"))
    order_date = parse_date(payload.get("order_date")) or datetime.now(timezone.utc).date().isoformat()
    owner = clean(payload.get("owner"))
    staff_code = clean(payload.get("staff_code"))
    uploaded_by = clean(payload.get("uploaded_by"))
    updated_by = clean(payload.get("updated_by")) or uploaded_by
    now = now_iso()
    raw_data = {
        "source": "manual_order",
        "order_id": order_id,
        "customer_name": customer_name,
        "phone1": phone1,
        "phone2": phone2,
        "product_name": product_name,
        "url": url,
        "order_date": order_date,
        "owner": owner,
        "staff_code": staff_code,
        "uploaded_by": uploaded_by,
        "updated_by": updated_by,
    }
    errors = []
    if not order_id:
        errors.append("order_id ว่าง")
    if not customer_name:
        errors.append("customer_name ว่าง")
    errors.extend(phone_errors)
    if not product_name:
        errors.append("product_name ว่าง")
    if not owner:
        errors.append("owner ว่าง")
    if errors:
        raise ValueError("; ".join(errors))

    update_columns = [
        "order_id",
        "customer_name",
        "phone1",
        "phone2",
        "product_name",
        "url",
        "order_date",
        "owner",
        "staff_code",
        "source_type",
        "updated_by",
        "import_status",
        "validation_error",
        "updated_at",
    ]
    update_values = [
        order_id,
        customer_name,
        phone1,
        phone2,
        product_name,
        url,
        order_date,
        owner,
        staff_code,
        "manual",
        updated_by,
        "valid",
        "",
        now,
    ]
    with neon_connection() as conn:
        try:
            with conn.cursor() as cur:
                target_id = ""
                match_count = 0
                if phone1 or phone2:
                    phones = [phone for phone in (phone1, phone2) if phone]
                    cur.execute(
                        """
                        select count(*) as match_count
                        from public.crm_data_imports
                        where import_status = 'valid'
                          and (phone1 = any(%s) or phone2 = any(%s))
                        """,
                        [phones, phones],
                    )
                    row = cur.fetchone()
                    match_count = int(row.get("match_count") or 0) if row else 0
                    cur.execute(
                        """
                        select id::text as id
                        from public.crm_data_imports
                        where import_status = 'valid'
                          and (phone1 = any(%s) or phone2 = any(%s))
                        order by order_date desc nulls last, updated_at desc nulls last, uploaded_at desc, id desc
                        limit 1
                        """,
                        [phones, phones],
                    )
                    row = cur.fetchone()
                    target_id = clean(row.get("id")) if row else ""

                if target_id:
                    set_sql = ", ".join(
                        [
                            f"{column} = coalesce(nullif(%s, ''), {column})"
                            if column not in {"import_status", "validation_error", "updated_at", "order_date", "source_type", "updated_by"}
                            else f"{column} = %s"
                            for column in update_columns
                        ]
                    )
                    cur.execute(
                        f"""
                        update public.crm_data_imports
                        set {set_sql}
                        where id = %s
                        """,
                        [*update_values, target_id],
                    )
                    action = "updated"
                    record_id = target_id
                else:
                    columns = [
                        "import_batch_id",
                        "source_file_name",
                        "sheet_name",
                        "row_number",
                        "uploaded_by",
                        "uploaded_at",
                        "raw_data",
                        "order_id",
                        "url",
                        "customer_name",
                        "phone1",
                        "phone2",
                        "product_name",
                        "sku",
                        "order_date",
                        "province",
                        "city",
                        "postal_code",
                        "tracking_no",
                        "carrier",
                        "order_status",
                        "total_amount",
                        "owner",
                        "staff_code",
                        "source_type",
                        "import_status",
                        "validation_error",
                        "updated_by",
                        "created_at",
                        "updated_at",
                    ]
                    values = {
                        "import_batch_id": new_batch_id(),
                        "source_file_name": "manual_order",
                        "sheet_name": "manual_form",
                        "row_number": 1,
                        "uploaded_by": uploaded_by,
                        "uploaded_at": now,
                        "raw_data": raw_data,
                        "order_id": order_id,
                        "url": url,
                        "customer_name": customer_name,
                        "phone1": phone1,
                        "phone2": phone2,
                        "product_name": product_name,
                        "sku": "",
                        "order_date": order_date,
                        "province": "",
                        "city": "",
                        "postal_code": "",
                        "tracking_no": "",
                        "carrier": "",
                        "order_status": "",
                        "total_amount": None,
                        "owner": owner,
                        "staff_code": staff_code,
                        "source_type": "manual",
                        "import_status": "valid",
                        "validation_error": "",
                        "updated_by": updated_by,
                        "created_at": now,
                        "updated_at": now,
                    }
                    cur.execute(
                        f"""
                        insert into public.crm_data_imports ({', '.join(columns)})
                        values ({', '.join(['%s'] * len(columns))})
                        returning id::text as id
                        """,
                        [Jsonb(values[column]) if column == "raw_data" else values[column] for column in columns],
                    )
                    inserted = cur.fetchone()
                    action = "inserted"
                    record_id = clean(inserted.get("id")) if inserted else ""
            conn.commit()
            return {"action": action, "id": record_id, "match_count": match_count}
        except Exception:
            conn.rollback()
            raise


def fetch_existing_owner_rows_by_phones(phone1, phone2, limit: int = 20) -> list[dict]:
    phones = [phone for phone in (normalize_phone(phone1), normalize_phone(phone2)) if phone]
    if not phones:
        return []
    ensure_crm_data_imports_schema()
    with neon_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select
                  id::text as id,
                  order_id,
                  customer_name,
                  phone1,
                  phone2,
                  owner,
                  staff_code,
                  updated_at
                from public.crm_data_imports
                where import_status = 'valid'
                  and (phone1 = any(%s) or phone2 = any(%s))
                  and (
                    nullif(trim(coalesce(owner, '')), '') is not null
                    or nullif(trim(coalesce(staff_code, '')), '') is not null
                  )
                order by updated_at desc nulls last, uploaded_at desc nulls last, id desc
                limit %s
                """,
                [phones, phones, int(limit)],
            )
            return cur.fetchall()


def fetch_current_owner_row_by_phones(phone1, phone2) -> dict | None:
    rows = fetch_existing_owner_rows_by_phones(phone1, phone2, limit=1)
    return dict(rows[0]) if rows else None


def fetch_current_user_team_code(user_email: str) -> str | None:
    email = clean(user_email).lower()
    if not email:
        return None
    with neon_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select team_code
                from public.crm_user_team_assignments
                where lower(btrim(user_email)) = lower(btrim(%s))
                  and effective_to is null
                order by effective_from desc
                limit 1
                """,
                [email],
            )
            row = cur.fetchone()
            return clean(row.get("team_code")).upper() if row else None


def normalize_team_code(value: str | None) -> str:
    return clean(value).upper().replace(" ", "_")


def should_enforce_duplicate_phone_lock(team_code: str | None) -> bool:
    return normalize_team_code(team_code) == CRM_TEAM_CODE


# How a team reads for a person: the same three choices the team dropdown
# offers. An unrecognised code is shown as stored rather than being called
# "no team", which would hide a real assignment.
TEAM_DISPLAY_LABELS = {
    CRM_TEAM_CODE: "CRM Team",
    UPSELL_TEAM_CODE: "Upsell Team",
}
NO_TEAM_DISPLAY_LABEL = "ยังไม่เลือกทีม"


def team_display_label(team_code: str | None) -> str:
    code = normalize_team_code(team_code)
    if not code:
        return NO_TEAM_DISPLAY_LABEL
    return TEAM_DISPLAY_LABELS.get(code, code)


def ownership_side_for_team(team_code: str | None) -> str:
    """CRM team on one side, Upsell team and "no team yet" on the other."""
    if normalize_team_code(team_code) == CRM_TEAM_CODE:
        return OWNERSHIP_SIDE_CRM
    return OWNERSHIP_SIDE_OPEN


def ownership_side_for_user_email(user_email: str | None) -> str:
    try:
        return ownership_side_for_team(fetch_current_user_team_code(user_email))
    except Exception:
        # Unknown team is the open side: it must never silently gain CRM rights.
        return OWNERSHIP_SIDE_OPEN


# The team that owns an order row: the row's staff_code resolved through
# crm_user_roles, else whoever uploaded it. Aliases are fixed, so a query may
# use these joins once per crm_data_imports alias.
def _order_team_joins(alias: str = "d") -> str:
    # One small lookup per user, hash-joined once -- a lateral per row turned
    # the customer directory's count query into a per-row scan.
    # row_number() keeps the newest active assignment, like the per-row
    # "order by effective_from desc limit 1" it replaces. Plain window
    # functions rather than "distinct on", so the same SQL also runs under the
    # tests' SQLite harness.
    return f"""
        left join (
          select team_email_key, team_code
          from (
            select
              lower(btrim(a.user_email)) as team_email_key,
              a.team_code,
              row_number() over (
                partition by lower(btrim(a.user_email))
                order by a.effective_from desc
              ) as rn
            from public.crm_user_team_assignments a
            where a.effective_to is null
          ) ranked_email_team
          where rn = 1
        ) uploaded_team on uploaded_team.team_email_key = lower(btrim({alias}.uploaded_by))
        left join (
          select team_staff_key, team_code
          from (
            select
              upper(btrim(r.staff_code)) as team_staff_key,
              a.team_code,
              row_number() over (
                partition by upper(btrim(r.staff_code))
                order by a.effective_from desc
              ) as rn
            from public.crm_user_roles r
            join public.crm_user_team_assignments a
              on a.user_email = lower(btrim(r.email))
             and a.effective_to is null
            where nullif(btrim(coalesce(r.staff_code, '')), '') is not null
          ) ranked_staff_team
          where rn = 1
        ) staff_team
          on staff_team.team_staff_key = upper(btrim({alias}.staff_code))
         and nullif(btrim(coalesce({alias}.staff_code, '')), '') is not null
    """


# Whether the person who owns an order row is still an active user, resolved
# the way the owning team is: by the row's staff_code, falling back to whoever
# uploaded it. Aliases are fixed, so a query uses these joins once per
# crm_data_imports alias.
def _owner_activity_joins(alias: str = "d") -> str:
    return f"""
        left join (
          select upper(btrim(r.staff_code)) as owner_staff_key, bool_or(r.is_active) as owner_active
          from public.crm_user_roles r
          where nullif(btrim(coalesce(r.staff_code, '')), '') is not null
          group by upper(btrim(r.staff_code))
        ) owner_by_staff
          on owner_by_staff.owner_staff_key = upper(btrim({alias}.staff_code))
         and nullif(btrim(coalesce({alias}.staff_code, '')), '') is not null
        left join (
          select lower(btrim(r.email)) as owner_email_key, bool_or(r.is_active) as owner_active
          from public.crm_user_roles r
          group by lower(btrim(r.email))
        ) owner_by_email
          on owner_by_email.owner_email_key = lower(btrim({alias}.uploaded_by))
    """


# Deactivating a user releases their customers: the owner reads as empty and
# the duplicate-phone lock stops holding the customer, so whoever adds the next
# order takes over. Nothing is written -- staff_code stays on the row, so the
# sales reports keep counting that person's past orders, and reactivating the
# user brings their customers back on its own.
#
# Only a positively inactive user counts. An owner who is not a user at all
# (imported names, staff who never had a login) keeps their ownership, which is
# why the staff_code verdict wins and uploaded_by is consulted only when the
# row carries no staff_code of a known user.
_OWNER_IS_INACTIVE_SQL = """
  coalesce(
    owner_by_staff.owner_active,
    case when owner_by_staff.owner_staff_key is null then owner_by_email.owner_active end,
    true
  ) = false
"""


def _active_owner_sql(column: str) -> str:
    """The owner as it should read: empty once that user is deactivated."""
    return f"case when {_OWNER_IS_INACTIVE_SQL} then '' else {column} end"


# A released CRM row cannot derive its side from the employee: it no longer
# has one. A later explicit reassignment to another code invalidates the pin.
_SYNC_CRM_SIDE_SQL = """(
    d.raw_data->'_crm_owner_sync'->>'side' = 'CRM'
    and coalesce(d.staff_code, '') = d.raw_data->'_crm_owner_sync'->>'staff_code'
)"""
_CRM_OWNER_RELEASED_SQL = f"""coalesce(({_SYNC_CRM_SIDE_SQL}
    and nullif(btrim(coalesce(d.owner, '')), '') is null
    and nullif(btrim(coalesce(d.staff_code, '')), '') is null), false)"""
_ORDER_TEAM_CODE_SQL = (
    f"case when {_SYNC_CRM_SIDE_SQL} then '{CRM_TEAM_CODE}' "
    "else coalesce(staff_team.team_code, uploaded_team.team_code) end"
)
_ORDER_TEAM_SIDE_SQL = (
    f"case when upper(btrim(coalesce({_ORDER_TEAM_CODE_SQL}, ''))) = '{CRM_TEAM_CODE}'"
    f" then '{OWNERSHIP_SIDE_CRM}' else '{OWNERSHIP_SIDE_OPEN}' end"
)


# Every phone reachable from the given ones through valid orders: an order that
# carries two phones links them, so A-B plus B-C makes one customer group. The
# lock reads the whole group, otherwise a CRM-owned customer stays open through
# a second phone number.
_LINKED_PHONES_SQL = """
  with recursive linked_phones as (
    select unnest(%s::text[]) as phone
    union
    select linked.phone
    from linked_phones
    join public.crm_data_imports d
      on d.import_status = 'valid'
     and (d.phone1 = linked_phones.phone or d.phone2 = linked_phones.phone)
    cross join lateral (values (d.phone1), (d.phone2)) as linked(phone)
    where nullif(linked.phone, '') is not null
  )
"""


def _valid_duplicate_lock_phones(phone1: str | None, phone2: str | None) -> list[str]:
    phones: list[str] = []
    for value in (phone1, phone2):
        phone = normalize_phone(value)
        if phone and len(phone) == 10 and phone.startswith("0") and phone not in phones:
            phones.append(phone)
    return phones


def _normalize_owner_name(value: object) -> str:
    return " ".join(clean(value).split()).casefold()


def _normalize_owner_compare(value: str | None) -> str:
    code = _normalize_owner_name(value)
    # Older account mappings carry the parentheses that the manual form removes.
    return code[1:-1].strip() if len(code) > 2 and code.startswith("(") and code.endswith(")") else code


def _is_same_order_owner(row: dict, owner: str | None, staff_code: str | None) -> bool:
    current_staff_code = _normalize_owner_compare(staff_code)
    existing_staff_code = _normalize_owner_compare(row.get("staff_code"))
    if current_staff_code and existing_staff_code:
        return current_staff_code == existing_staff_code

    current_owner = _normalize_owner_name(owner)
    existing_owner = _normalize_owner_name(row.get("owner"))
    if current_owner and existing_owner:
        return current_owner == existing_owner

    return False


def _legacy_owner_matches_employee(cur, name: str, code: str | None) -> bool:
    if not clean(code):
        return False
    normalized = _normalized_text_sql("staff_name")
    cur.execute(
        f"""
        select staff_code from public.crm_user_roles
        where is_active and lower({normalized}) = lower(%s)
        union select staff_code from public.crm_staff_options
        where is_active and lower({normalized}) = lower(%s)
        """,
        [collapse_whitespace(name)] * 2,
    )
    return {_normalize_owner_compare(r["staff_code"]) for r in cur.fetchall()} == {_normalize_owner_compare(code)}


def find_duplicate_valid_order_by_phones(
    phone1: str | None,
    phone2: str | None,
    owner: str | None = None,
    staff_code: str | None = None,
    *,
    connection=None,
) -> dict | None:
    phones = _valid_duplicate_lock_phones(phone1, phone2)
    if not phones:
        return None
    if connection is None:
        ensure_crm_data_imports_schema()
    with (neon_connection() if connection is None else nullcontext(connection)) as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                {_LINKED_PHONES_SQL}
                select
                  d.id::text as id,
                  d.order_id,
                  d.owner,
                  d.staff_code,
                  d.uploaded_by,
                  not ({_OWNER_IS_INACTIVE_SQL}) as owner_active,
                  {_ORDER_TEAM_CODE_SQL} as current_team_code,
                  case
                    when d.phone1 in (select phone from linked_phones) then d.phone1
                    when d.phone2 in (select phone from linked_phones) then d.phone2
                    else ''
                  end as matched_phone
                from public.crm_data_imports d
                {_order_team_joins("d")}
                {_owner_activity_joins("d")}
                where d.import_status = 'valid'
                  and (
                    d.phone1 in (select phone from linked_phones)
                    or d.phone2 in (select phone from linked_phones)
                  )
                  and {_ORDER_TEAM_SIDE_SQL} = %s
                order by {_current_customer_row_order("d")}
                limit 1
                """,
                [phones, OWNERSHIP_SIDE_CRM],
            )
            # The newest CRM-side row in the linked phone group is the CRM owner.
            # Reading only the newest row of any team would hand the customer
            # over as soon as Upsell adds a newer order, and reading older CRM
            # rows would block a customer CRM has since reassigned.
            row = cur.fetchone()
            if not row:
                return None
            current_row = dict(row)
            # Decide *after* picking the current row. Skipping an empty or
            # inactive owner in SQL would revive an older assignment.
            if not current_row.get("owner_active", True) or not clean(current_row.get("owner")):
                return None
            if (owner or staff_code) and _is_same_order_owner(current_row, owner, staff_code):
                if clean(current_row.get("staff_code")) or _legacy_owner_matches_employee(cur, current_row["owner"], staff_code):
                    return None
            if not should_enforce_duplicate_phone_lock(current_row.get("current_team_code")):
                return None
            return current_row


def _lock_owner_phones(cur, phones: list[str]) -> list[str]:
    """Serialize competing claims, including new numbers which have no row to lock."""
    seeds = sorted({normalize_phone(p) for p in phones if normalize_phone(p)})
    if not seeds:
        raise ValueError("ไม่พบเบอร์โทรสำหรับตรวจผู้ดูแล")

    def linked():
        cur.execute(f"{_LINKED_PHONES_SQL} select phone from linked_phones", [seeds])
        return sorted({row["phone"] for row in cur.fetchall()})

    def stripes(numbers):
        # Bound advisory locks even for an entire customer export.
        return {crc32(n.encode("utf-8")) % 256 for n in numbers}

    keys = stripes(linked())
    cur.execute(
        "select pg_advisory_xact_lock(1129467215, k) "
        "from unnest(%s::int[]) as locks(k) order by k",
        [sorted(keys)],
    )
    current = linked()
    if not stripes(current).issubset(keys):
        raise ValueError("เบอร์ที่เชื่อมกับลูกค้าเปลี่ยนไป กรุณาตรวจสอบใหม่")
    return current


def _order_actor(cur, email: str) -> dict:
    # Resolve the employee saving the order, not the owner on an old popup row.
    cur.execute(
        """
        select r.staff_code, r.staff_name as owner, r.role,
               (select a.team_code from public.crm_user_team_assignments a
                where a.user_email = lower(btrim(r.email)) and a.effective_to is null
                order by a.effective_from desc limit 1) as team_code
        from public.crm_user_roles r
        where lower(btrim(r.email)) = lower(btrim(%s)) and r.is_active = true
        """,
        [email],
    )
    row = cur.fetchone()
    if not row:
        raise ValueError("ตรวจสอบพนักงานผู้บันทึกไม่ได้ กรุณาโหลดหน้าใหม่")
    return row


def check_crm_team_duplicate_phone_lock(
    user_email: str,
    phone1: str | None,
    phone2: str | None,
    owner: str | None = None,
    staff_code: str | None = None,
) -> dict:
    try:
        team_code = fetch_current_user_team_code(user_email)
    except Exception as exc:
        return {
            "allowed": True,
            "team_code": None,
            "duplicate": None,
            "warning": f"ตรวจสอบทีมไม่สำเร็จ จึงข้าม duplicate phone lock: {exc}",
        }
    if not should_enforce_duplicate_phone_lock(team_code):
        return {
            "allowed": True,
            "team_code": team_code,
            "duplicate": None,
            "warning": "",
        }
    duplicate = find_duplicate_valid_order_by_phones(phone1, phone2, owner, staff_code)
    return {
        "allowed": duplicate is None,
        "team_code": team_code,
        "duplicate": duplicate,
        "warning": "",
    }


def format_duplicate_phone_lock_error(duplicate: dict | None) -> str:
    if not duplicate:
        return CRM_TEAM_DUPLICATE_PHONE_LOCK_MESSAGE
    details = []
    order_id = clean(duplicate.get("order_id"))
    owner = clean(duplicate.get("owner")) or clean(duplicate.get("staff_code")) or clean(duplicate.get("uploaded_by"))
    matched_phone = clean(duplicate.get("matched_phone"))
    if matched_phone:
        details.append(f"เบอร์ที่พบ: {matched_phone}")
    if order_id:
        details.append(f"คำสั่งซื้อเดิม: {order_id}")
    if owner:
        details.append(f"ผู้ดูแลเดิม: {owner}")
    if not details:
        return CRM_TEAM_DUPLICATE_PHONE_LOCK_MESSAGE
    return f"{CRM_TEAM_DUPLICATE_PHONE_LOCK_MESSAGE} ({' / '.join(details)})"


CRM_ORDER_CUSTOMER_FIELDS = ("customer_name", "phone1", "phone2", "url", "address")


def _crm_order_actor_is_eligible(actor: dict) -> bool:
    from permissions import can_add_manual_order

    return (
        can_add_manual_order(actor)
        and bool(clean(actor.get("staff_code")))
        and bool(clean(actor.get("owner")))
    )


def _crm_order_customer_for_phone(cur, phone: str, actor: dict) -> dict:
    if not _crm_order_actor_is_eligible(actor):
        return {}
    if not phone or not phone.isascii() or validate_phone_pair(phone, ""):
        return {}

    actor_side = ownership_side_for_team(actor.get("team_code"))

    # The contact and latest owners come from one snapshot. Follow linked
    # numbers before checking ownership; an old row must not bypass a reassignment.
    cur.execute(
        f"""
        {_LINKED_PHONES_SQL},
        latest_owners as (
            select distinct on ({_ORDER_TEAM_SIDE_SQL})
                {_ORDER_TEAM_SIDE_SQL} as side,
                d.owner, d.staff_code, not ({_OWNER_IS_INACTIVE_SQL}) as owner_active
            from public.crm_data_imports d
            {_order_team_joins("d")}
            {_owner_activity_joins("d")}
            where d.import_status = 'valid'
              and (d.phone1 in (select phone from linked_phones)
                or d.phone2 in (select phone from linked_phones))
            order by {_ORDER_TEAM_SIDE_SQL}, {_current_customer_row_order("d")}
        )
        select d.id::text as id, d.customer_name, d.phone1, d.phone2, d.url,
             {_ORDER_TEAM_SIDE_SQL} as contact_side,
             coalesce(nullif(to_jsonb(d)->>'address', ''),
                      nullif(d.raw_data->>'address', ''),
                      nullif(d.raw_data->>'ที่อยู่', ''), '') as address,
             (select jsonb_agg(latest_owners) from latest_owners) as owners
        from public.crm_data_imports d
        {_order_team_joins("d")}
        where d.import_status = 'valid' and (d.phone1 = %s or d.phone2 = %s)
        order by ({_ORDER_TEAM_SIDE_SQL} = %s) desc, {_current_customer_row_order("d")}
        limit 1
        """,
        [[phone], phone, phone, actor_side],
    )
    row = cur.fetchone() or {}
    owners = row.get("owners")
    if not owners:
        return {}
    # CRM and Upsell are independently owned. Another side cannot veto use of
    # this side's authorized contact, and its link/address must never be used.
    local_owner = next((entry for entry in owners if entry.get("side") == actor_side), None)
    if local_owner is not None:
        if row.get("contact_side") != actor_side:
            return {}
        owners = [local_owner]
    for entry in owners:
        code, name = clean(entry.get("staff_code")), clean(entry.get("owner"))
        if not entry.get("owner_active") or not (code or name):
            continue
        if local_owner is None:
            # With no record on this side, only a genuinely unassigned contact
            # can be used as the starting point for a new order.
            return {}
        if code and _normalize_owner_compare(code) == _normalize_owner_compare(actor["staff_code"]):
            continue
        if not code and name and _legacy_owner_matches_employee(cur, name, actor["staff_code"]):
            continue
        return {}

    if not clean(row.get("customer_name")) or validate_phone_pair(row.get("phone1"), row.get("phone2")):
        return {}
    return {field: clean(row.get(field)) for field in ("id", *CRM_ORDER_CUSTOMER_FIELDS)}


def lookup_crm_order_customer(phone: str, user: dict) -> dict:
    from permissions import can_add_manual_order

    phone = normalize_phone(phone)
    email = clean((user or {}).get("email"))
    if not email or not can_add_manual_order(user) or not phone.isascii() or validate_phone_pair(phone, ""):
        return {}
    # Do not cache contact data, and do not perform lookups until explicitly requested.
    with neon_connection() as conn:
        with conn.cursor() as cur:
            actor = _order_actor(cur, email)
            return _crm_order_customer_for_phone(cur, phone, actor)



class CRMOrderCustomerUnavailable(ValueError):
    """A CRM order must use a current, visible, unchanged contact."""


class CRMOrderNumberExists(ValueError):
    """Do not overwrite an existing order from the add CRM order form."""


def upsert_manual_order_items(payload: dict, items: list[dict], *, crm_customer: dict | None = None) -> dict:
    ensure_crm_data_imports_schema()
    order_id = clean(payload.get("order_id"))
    customer_name = clean(payload.get("customer_name"))
    phone_errors = validate_phone_pair(payload.get("phone1"), payload.get("phone2"))
    phone1 = normalize_phone(payload.get("phone1"))
    phone2 = normalize_phone(payload.get("phone2"))
    url = clean(payload.get("url"))
    address = clean(payload.get("address"))
    sale_type = clean(payload.get("sale_type")) or "NEW_ORDER"
    order_date = parse_date(payload.get("order_date")) or datetime.now(timezone.utc).date().isoformat()
    owner = clean(payload.get("owner"))
    staff_code = clean(payload.get("staff_code"))
    force_owner_update = bool(payload.get("force_owner_update"))
    uploaded_by = clean(payload.get("uploaded_by"))
    updated_by = clean(payload.get("updated_by")) or uploaded_by
    now = now_iso()

    errors = []
    if not order_id:
        errors.append("order_id ว่าง")
    if not customer_name:
        errors.append("customer_name ว่าง")
    errors.extend(phone_errors)
    if not owner:
        errors.append("owner ว่าง")
    if not staff_code:
        errors.append("staff_code เธงเนเธฒเธ")
    normalized_items = []
    for item in items or []:
        sku = clean(item.get("sku"))
        product_name = clean(item.get("product_name"))
        try:
            qty = int(item.get("qty") or 0)
        except (TypeError, ValueError):
            qty = 0
        if sku and product_name and qty > 0:
            amount = 0 if sale_type == "FOLLOW" else to_number(item.get("amount"))
            normalized_items.append(
                {
                    "sku": sku,
                    "product_name": product_name,
                    "qty": qty,
                    "amount": amount,
                }
            )
    if not normalized_items:
        errors.append("items ว่าง")
    if errors:
        raise ValueError("; ".join(errors))

    duplicate_lock_warning = ""
    if crm_customer is None:
        lock_result = check_crm_team_duplicate_phone_lock(uploaded_by or updated_by, phone1, phone2, owner, staff_code)
        if not lock_result.get("allowed", True):
            raise ValueError(format_duplicate_phone_lock_error(lock_result.get("duplicate")))
        duplicate_lock_warning = clean(lock_result.get("warning"))

    import_columns, order_tables = _manual_order_schema_capabilities()
    has_quantity = "quantity" in import_columns
    has_amount = "amount" in import_columns
    has_sale_type = "sale_type" in import_columns
    has_address = "address" in import_columns
    has_orders = "crm_orders" in order_tables
    has_order_items = "crm_order_items" in order_tables
    phones = [phone for phone in (phone1, phone2) if phone]
    actions = {"inserted": 0, "updated": 0}
    record_ids: list[str] = []
    raw_qty_match_expr = (
        "case when nullif(raw_data->>'qty', '') ~ '^[0-9]+(\\.[0-9]+)?$' "
        "then (raw_data->>'qty')::numeric end"
    )
    raw_amount_match_expr = (
        "case when nullif(raw_data->>'amount', '') ~ '^[0-9]+(\\.[0-9]+)?$' "
        "then (raw_data->>'amount')::numeric end"
    )
    qty_match_expr = f"coalesce(quantity, {raw_qty_match_expr}, 0)" if has_quantity else f"coalesce({raw_qty_match_expr}, 0)"
    amount_match_expr = f"coalesce(amount, {raw_amount_match_expr}, 0)" if has_amount else f"coalesce({raw_amount_match_expr}, 0)"

    with neon_connection() as conn:
        try:
            with conn.cursor() as cur:
                from permissions import can_add_manual_order, can_manage_all

                actor = _order_actor(cur, uploaded_by or updated_by)
                if not can_add_manual_order(actor):
                    raise ValueError("บัญชีนี้ไม่มีสิทธิ์เพิ่มคำสั่งซื้อ")
                actor_side = ownership_side_for_team(actor["team_code"])
                linked_phones = _lock_owner_phones(cur, phones)
                # Coordinate with existing editor actions that take row locks
                # but do not participate in the advisory-lock protocol.
                cur.execute(
                    f"""select d.order_id, {_ORDER_TEAM_SIDE_SQL} as side,
                            nullif(btrim({_active_owner_sql("d.owner")}), '') is null as available
                        from public.crm_data_imports d {_order_team_joins("d")}
                        {_owner_activity_joins("d")}
                        where d.import_status = 'valid'
                          and (d.phone1 = any(%s) or d.phone2 = any(%s))
                        order by d.id for update of d""",
                    [linked_phones, linked_phones],
                )
                locked_rows = cur.fetchall()
                if crm_customer is not None:
                    lookup_phone = clean(crm_customer.get("lookup_phone"))
                    if (
                        not _crm_order_actor_is_eligible(actor)
                        or lookup_phone not in phones
                        or _normalize_owner_compare(actor.get("staff_code")) != _normalize_owner_compare(staff_code)
                        or clean(actor.get("owner")) != owner
                    ):
                        raise CRMOrderCustomerUnavailable()
                    current = _crm_order_customer_for_phone(cur, lookup_phone, actor)
                    if (
                        not current
                        or current["id"] != clean(crm_customer.get("id"))
                        or any(current[key] != clean(payload.get(key)) for key in CRM_ORDER_CUSTOMER_FIELDS)
                    ):
                        raise CRMOrderCustomerUnavailable()
                    if any(clean(r["order_id"]) == order_id for r in locked_rows):
                        raise CRMOrderNumberExists()
                if any(clean(r["order_id"]) == order_id and r["side"] != actor_side for r in locked_rows):
                    raise ValueError("เลขคำสั่งซื้อนี้อยู่กับลูกค้าฝั่งอีกทีม กรุณาใช้เลขคำสั่งซื้อใหม่")
                if not can_manage_all(actor) and (
                    not clean(actor.get("staff_code"))
                    or _normalize_owner_compare(actor["staff_code"]) != _normalize_owner_compare(staff_code)
                ):
                    raise ValueError("พนักงานบันทึกคำสั่งซื้อได้เฉพาะในชื่อของตนเอง")
                if actor_side == OWNERSHIP_SIDE_CRM:
                    target_name = owner if can_manage_all(actor) else clean(actor.get("owner")) or owner
                    # The submitted phones can still belong to *two* different
                    # customers before this order links them. Neither may be stolen.
                    for phone in dict.fromkeys(phones):
                        conflict = find_duplicate_valid_order_by_phones(
                            phone, "", target_name, staff_code, connection=conn,
                        )
                        if conflict:
                            if crm_customer is not None:
                                raise CRMOrderCustomerUnavailable()
                            raise ValueError(format_duplicate_phone_lock_error(conflict))

                force = crm_customer is None and force_owner_update and can_manage_all(actor)
                crm = actor_side == OWNERSHIP_SIDE_CRM
                if locked_rows and (force or (crm and any(r["available"] and r["side"] == actor_side for r in locked_rows))):
                    # Keep an editor's direct-phone assignment; additionally bind
                    # free CRM rows across all aliases, even for a backdated order.
                    cur.execute(
                        f"""
                        update public.crm_data_imports set owner = %s, staff_code = %s,
                            updated_by = %s, updated_at = %s,
                            raw_data = case when %s then
                                jsonb_set(coalesce(raw_data, '{{}}'::jsonb), '{{_crm_owner_sync}}',
                                    jsonb_build_object('side', 'CRM', 'staff_code', %s::text))
                                else raw_data end
                        where id in (
                          select d.id from public.crm_data_imports d
                          {_order_team_joins("d")}
                          {_owner_activity_joins("d")}
                          where d.import_status = 'valid'
                            and (d.phone1 = any(%s) or d.phone2 = any(%s))
                            and ((%s and (d.phone1 = any(%s) or d.phone2 = any(%s)))
                                 or (%s and nullif(btrim({_active_owner_sql("d.owner")}), '') is null))
                            and {_ORDER_TEAM_SIDE_SQL} = %s
                        )
                        """,
                        [owner, staff_code, updated_by, now, crm, staff_code, linked_phones, linked_phones,
                         force, phones, phones, crm, actor_side],
                    )

                crm_order_id = None
                if has_orders:
                    cur.execute(
                        """
                        select id
                        from public.crm_orders
                        where order_id = %s
                          and (phone1 = any(%s) or phone2 = any(%s))
                        order by updated_at desc nulls last, created_at desc nulls last, id desc
                        limit 1
                        """,
                        [order_id, phones, phones],
                    )
                    row = cur.fetchone()
                    crm_order_id = row.get("id") if row else None
                    if crm_order_id:
                        cur.execute(
                            """
                            update public.crm_orders
                            set customer_name = coalesce(nullif(%s, ''), customer_name),
                                url = coalesce(nullif(%s, ''), url),
                                owner = coalesce(nullif(%s, ''), owner),
                                staff_code = coalesce(nullif(%s, ''), staff_code),
                                updated_by = %s,
                                updated_at = %s
                            where id = %s
                            """,
                            [customer_name, url, owner, staff_code, updated_by, now, crm_order_id],
                        )
                    else:
                        cur.execute(
                            """
                            insert into public.crm_orders (
                              order_id, customer_name, phone1, phone2, url, owner, staff_code,
                              source_type, created_by, updated_by, created_at, updated_at
                            )
                            values (%s, %s, %s, %s, %s, %s, %s, 'manual', %s, %s, %s, %s)
                            returning id
                            """,
                            [order_id, customer_name, phone1, phone2, url, owner, staff_code, uploaded_by, updated_by, now, now],
                        )
                        row = cur.fetchone()
                        crm_order_id = row.get("id") if row else None

                for item in normalized_items:
                    raw_data = {
                        "source": "manual_order",
                        "order_id": order_id,
                        "customer_name": customer_name,
                        "phone1": phone1,
                        "phone2": phone2,
                        "product_name": item["product_name"],
                        "sku": item["sku"],
                        "qty": item["qty"],
                        "amount": item.get("amount"),
                        "url": url,
                        "address": address,
                        "sale_type": sale_type,
                        "order_date": order_date,
                        "owner": owner,
                        "staff_code": staff_code,
                        "uploaded_by": uploaded_by,
                        "updated_by": updated_by,
                    }
                    cur.execute(
                        f"""
                        select id::text as id
                        from public.crm_data_imports
                        where import_status = 'valid'
                          and order_id = %s
                          and sku = %s
                          and coalesce(nullif(trim(product_name), ''), '') = %s
                          and {qty_match_expr} = %s
                          and {amount_match_expr} = %s
                          and (phone1 = any(%s) or phone2 = any(%s))
                        order by order_date desc nulls last, updated_at desc nulls last, uploaded_at desc, id desc
                        limit 1
                        """,
                        [
                            order_id,
                            item["sku"],
                            item["product_name"],
                            item["qty"],
                            item.get("amount") or 0,
                            phones,
                            phones,
                        ],
                    )
                    row = cur.fetchone()
                    target_id = clean(row.get("id")) if row else ""
                    if target_id:
                        set_parts = [
                            "customer_name = coalesce(nullif(%s, ''), customer_name)",
                            "phone1 = coalesce(nullif(%s, ''), phone1)",
                            "phone2 = coalesce(nullif(%s, ''), phone2)",
                            "product_name = coalesce(nullif(%s, ''), product_name)",
                            "sku = coalesce(nullif(%s, ''), sku)",
                            "url = coalesce(nullif(%s, ''), url)",
                            "order_date = %s",
                            "owner = coalesce(nullif(%s, ''), owner)",
                            "staff_code = coalesce(nullif(%s, ''), staff_code)",
                            "source_type = 'manual'",
                            "updated_by = %s",
                            "updated_at = %s",
                            "raw_data = %s",
                        ]
                        values = [
                            customer_name,
                            phone1,
                            phone2,
                            item["product_name"],
                            item["sku"],
                            url,
                            order_date,
                            owner,
                            staff_code,
                            updated_by,
                            now,
                            Jsonb(raw_data),
                        ]
                        if has_quantity:
                            set_parts.insert(-3, "quantity = %s")
                            values.insert(-3, item["qty"])
                        if has_amount:
                            set_parts.insert(-3, "amount = coalesce(%s, amount)")
                            values.insert(-3, item.get("amount"))
                        if has_sale_type:
                            set_parts.insert(-3, "sale_type = coalesce(nullif(%s, ''), sale_type)")
                            values.insert(-3, sale_type)
                        if has_address:
                            set_parts.insert(-3, "address = coalesce(nullif(%s, ''), address)")
                            values.insert(-3, address)
                        cur.execute(
                            f"""
                            update public.crm_data_imports
                            set {', '.join(set_parts)}
                            where id = %s
                            returning id::text as id
                            """,
                            [*values, target_id],
                        )
                        updated = cur.fetchone()
                        record_id = clean(updated.get("id")) if updated else target_id
                        actions["updated"] += 1
                    else:
                        columns = [
                            "import_batch_id",
                            "source_file_name",
                            "sheet_name",
                            "row_number",
                            "uploaded_by",
                            "uploaded_at",
                            "raw_data",
                            "order_id",
                            "url",
                            "customer_name",
                            "phone1",
                            "phone2",
                            "product_name",
                            "sku",
                            "order_date",
                            "province",
                            "city",
                            "postal_code",
                            "tracking_no",
                            "carrier",
                            "order_status",
                            "total_amount",
                            "owner",
                            "staff_code",
                            "source_type",
                            "import_status",
                            "validation_error",
                            "updated_by",
                            "created_at",
                            "updated_at",
                        ]
                        values_map = {
                            "import_batch_id": new_batch_id(),
                            "source_file_name": "manual_order",
                            "sheet_name": "manual_form",
                            "row_number": 1,
                            "uploaded_by": uploaded_by,
                            "uploaded_at": now,
                            "raw_data": raw_data,
                            "order_id": order_id,
                            "url": url,
                            "customer_name": customer_name,
                            "phone1": phone1,
                            "phone2": phone2,
                            "product_name": item["product_name"],
                            "sku": item["sku"],
                            "order_date": order_date,
                            "province": "",
                            "city": "",
                            "postal_code": "",
                            "tracking_no": "",
                            "carrier": "",
                            "order_status": "",
                            "total_amount": None,
                            "owner": owner,
                            "staff_code": staff_code,
                            "source_type": "manual",
                            "import_status": "valid",
                            "validation_error": "",
                            "updated_by": updated_by,
                            "created_at": now,
                            "updated_at": now,
                        }
                        if has_quantity:
                            columns.append("quantity")
                            values_map["quantity"] = item["qty"]
                        if has_amount:
                            columns.append("amount")
                            values_map["amount"] = item.get("amount")
                        if has_sale_type:
                            columns.append("sale_type")
                            values_map["sale_type"] = sale_type
                        if has_address:
                            columns.append("address")
                            values_map["address"] = address
                        cur.execute(
                            f"""
                            insert into public.crm_data_imports ({', '.join(columns)})
                            values ({', '.join(['%s'] * len(columns))})
                            returning id::text as id
                            """,
                            [Jsonb(values_map[column]) if column == "raw_data" else values_map[column] for column in columns],
                        )
                        inserted = cur.fetchone()
                        record_id = clean(inserted.get("id")) if inserted else ""
                        actions["inserted"] += 1
                    if record_id:
                        record_ids.append(record_id)

                    if has_order_items and crm_order_id:
                        cur.execute(
                            """
                            insert into public.crm_order_items (
                              crm_order_id, crm_data_import_id, order_id, sku, product_name, qty, created_at, updated_at
                            )
                            values (%s, %s, %s, %s, %s, %s, %s, %s)
                            on conflict (crm_order_id, sku) do update
                            set crm_data_import_id = excluded.crm_data_import_id,
                                product_name = excluded.product_name,
                                qty = excluded.qty,
                                updated_at = excluded.updated_at
                            """,
                            [
                                crm_order_id,
                                int(record_id) if str(record_id).isdigit() else None,
                                order_id,
                                item["sku"],
                                item["product_name"],
                                item["qty"],
                                now,
                                now,
                            ],
                        )
            conn.commit()
            return {
                "actions": actions,
                "ids": record_ids,
                "item_count": len(normalized_items),
                "duplicate_lock_warning": duplicate_lock_warning,
            }
        except Exception:
            conn.rollback()
            raise


def analyze_import_records(records: list[dict]) -> dict:
    if not records:
        return {
            "insert_records": [],
            "skipped_records": [],
            "phone_duplicate_records": [],
            "summary": {"insert": 0, "skip": 0, "phone_duplicate": 0},
        }
    ensure_crm_data_imports_schema()
    with neon_connection() as conn:
        with conn.cursor() as cur:
            return build_import_plan(cur, records, mutate_records=False)


def prepare_import_records(cur, records: list[dict]) -> list[dict]:
    plan = build_import_plan(cur, records, mutate_records=True)
    return plan["insert_records"]


def build_import_plan(cur, records: list[dict], mutate_records: bool) -> dict:
    apply_owner_assignments(cur, records)
    existing_order_ids = fetch_existing_order_ids(cur, records)
    latest_by_phone = fetch_latest_customer_rows_by_phone(cur, records)
    seen_order_ids: set[str] = set()
    insert_records: list[dict] = []
    skipped_records: list[dict] = []
    phone_duplicate_records: list[dict] = []
    latest_updates: dict[str, dict] = {}

    for record in records:
        row_number = record.get("row_number")
        phone1 = normalize_phone(record.get("phone1"))
        phone2 = normalize_phone(record.get("phone2"))
        phones = [phone for phone in (phone1, phone2) if phone]
        order_id = clean(record.get("order_id"))

        if record.get("import_status") == "invalid" or not phones:
            skipped_records.append(skip_preview(record, clean(record.get("validation_error")) or "ไม่มีเบอร์โทร"))
            continue
        if order_id and order_id in existing_order_ids:
            skipped_records.append(skip_preview(record, "ซ้ำเลขออเดอร์ในฐานข้อมูล"))
            continue
        if order_id and order_id in seen_order_ids:
            skipped_records.append(skip_preview(record, "ซ้ำเลขออเดอร์ในไฟล์"))
            continue

        latest_matches = unique_latest_matches(latest_by_phone, phones)
        if latest_matches:
            phone_duplicate_records.append(
                {
                    "row_number": row_number,
                    "customer_name": clean(record.get("customer_name")),
                    "phone1": phone1,
                    "phone2": phone2,
                    "order_id": order_id,
                    "matched_rows": len(latest_matches),
                    "latest_customer_id": latest_matches[0]["id"],
                }
            )
            update = latest_updates.setdefault(
                latest_matches[0]["id"],
                {"id": latest_matches[0]["id"], "url": "", "owner": ""},
            )
            if clean(record.get("url")):
                update["url"] = clean(record.get("url"))
            if clean(record.get("owner")):
                update["owner"] = clean(record.get("owner"))

        insert_records.append(record)
        if order_id:
            seen_order_ids.add(order_id)

    if mutate_records:
        apply_latest_customer_updates(cur, latest_updates.values())

    return {
        "insert_records": insert_records,
        "skipped_records": skipped_records,
        "phone_duplicate_records": phone_duplicate_records,
        "summary": {
            "insert": len(insert_records),
            "skip": len(skipped_records),
            "phone_duplicate": len(phone_duplicate_records),
        },
    }


def fetch_existing_order_ids(cur, records: list[dict]) -> set[str]:
    order_ids = sorted({clean(record.get("order_id")) for record in records if clean(record.get("order_id"))})
    if not order_ids:
        return set()
    cur.execute(
        """
        select order_id
        from public.crm_data_imports
        where order_id = any(%s)
          and import_status = 'valid'
        """,
        [order_ids],
    )
    return {clean(row["order_id"]) for row in cur.fetchall()}


def fetch_latest_customer_rows_by_phone(cur, records: list[dict]) -> dict[str, list[dict]]:
    phones = sorted(
        {
            normalize_phone(record.get(name))
            for record in records
            for name in ("phone1", "phone2")
            if normalize_phone(record.get(name))
        }
    )
    if not phones:
        return {}
    cur.execute(
        """
        with matched as (
          select
            id,
            phone1,
            phone2,
            row_number() over (
              partition by matched_phone
              order by order_date desc nulls last, uploaded_at desc, id desc
            ) as rn,
            matched_phone
          from (
            select id, phone1, phone2, order_date, uploaded_at, phone1 as matched_phone
            from public.crm_data_imports
            where import_status = 'valid' and phone1 = any(%s)
            union all
            select id, phone1, phone2, order_date, uploaded_at, phone2 as matched_phone
            from public.crm_data_imports
            where import_status = 'valid' and phone2 = any(%s)
          ) src
        )
        select id::text, phone1, phone2, matched_phone
        from matched
        where rn = 1
        """,
        [phones, phones],
    )
    by_phone: dict[str, list[dict]] = {}
    for row in cur.fetchall():
        by_phone.setdefault(clean(row["matched_phone"]), []).append(row)
    return by_phone


def unique_latest_matches(latest_by_phone: dict[str, list[dict]], phones: list[str]) -> list[dict]:
    matches: list[dict] = []
    seen: set[str] = set()
    for phone in phones:
        for row in latest_by_phone.get(phone, []):
            row_id = clean(row.get("id"))
            if row_id and row_id not in seen:
                seen.add(row_id)
                matches.append(row)
    return matches


def apply_latest_customer_updates(cur, updates) -> None:
    for update in updates:
        row_id = clean(update.get("id"))
        url = clean(update.get("url"))
        owner = clean(update.get("owner"))
        if not row_id or (not url and not owner):
            continue
        cur.execute(
            """
            update public.crm_data_imports
            set url = coalesce(nullif(%s, ''), url),
                owner = coalesce(nullif(%s, ''), owner),
                updated_at = now()
            where id = %s
            """,
            [url, owner, row_id],
        )


def skip_preview(record: dict, reason: str) -> dict:
    return {
        "row_number": record.get("row_number"),
        "reason": reason,
        "customer_name": clean(record.get("customer_name")),
        "order_id": clean(record.get("order_id")),
        "phone1": clean(record.get("phone1")),
        "phone2": clean(record.get("phone2")),
        "tracking_no": clean(record.get("tracking_no")),
    }


def apply_owner_assignments(cur, records: list[dict]) -> None:
    phones = sorted(
        {
            normalize_phone(record.get(name))
            for record in records
            for name in ("phone1", "phone2")
            if normalize_phone(record.get(name))
        }
    )
    if not phones:
        return
    cur.execute(
        """
        select phone_key, owner
        from public.crm_owner_assignments
        where phone_key = any(%s)
        """,
        [phones],
    )
    owner_by_phone = {row["phone_key"]: clean(row["owner"]) for row in cur.fetchall()}
    for record in records:
        if clean(record.get("owner")):
            continue
        for name in ("phone1", "phone2"):
            owner = owner_by_phone.get(normalize_phone(record.get(name)))
            if owner:
                record["owner"] = owner
                break


def fetch_customer_page(
    filters: dict[str, str],
    page_size: int,
    page: int,
    user: dict | None = None,
    enforce_user_scope: bool = True,
) -> tuple[list[dict], int]:
    ensure_crm_data_imports_schema()
    # Ownership is a property of the current customer on a side, not a
    # license to resurrect an older order which happened to have this owner.
    staff = clean(filters.get("staff"))
    owner_clause, owner_args = _customer_owner_filter("ranked.active_owner", staff)
    predicate, search_args = _customer_search_filter("keyed", filters)
    row_filters = {**filters, "staff": ""}
    match_column = ""
    if owner_clause and predicate:
        # Match a historic SKU/backup phone, but test ownership on the current
        # row of that side. The count and the displayed page must agree.
        for key in (*CUSTOMER_SEARCH_FIELDS, "keyword"):
            row_filters.pop(key, None)
        match_column = f", bool_or({predicate}) over (partition by customer_groups.group_key, keyed.team_side) as matches_search"
        owner_clause += " and ranked.matches_search"
    else:
        search_args = []
    where, params = build_customer_where(row_filters, user, enforce_user_scope=enforce_user_scope)
    params = params + search_args
    limit = int(page_size)
    offset = (max(int(page), 1) - 1) * limit
    select_cols = customer_select_columns()
    source_sql = f"""
      from (
        select
          id,
          customer_name,
          owner,
          {_active_owner_sql("d.owner")} as active_owner,
          staff_code,
          order_id,
          url,
          product_name,
          phone1,
          phone2,
          sku,
          province,
          city,
          postal_code,
          tracking_no,
          carrier,
          order_status,
          total_amount,
          order_date,
          raw_data,
          uploaded_at,
          updated_at,
          case
            when nullif(d.phone1, '') is not null and nullif(d.phone2, '') is not null then least(d.phone1, d.phone2)
            else coalesce(nullif(d.phone1, ''), nullif(d.phone2, ''), d.id::text)
          end as phone_key,
          {_ORDER_TEAM_SIDE_SQL} as team_side
        from public.crm_data_imports d
        {_order_team_joins("d")}
        {_owner_activity_joins("d")}
        {where}
      ) keyed
    """
    ranked_sql = f"""
        with recursive {_CUSTOMER_PHONE_GROUP_CTES}, keyed as (select * {source_sql}),
        ranked as (
          select keyed.*, row_number() over (
            partition by customer_groups.group_key, keyed.team_side
            order by {_current_customer_row_order("keyed")}
          ) as rn {match_column}
          from keyed join customer_groups on customer_groups.phone_key = keyed.phone_key
        )
    """
    # Reuse the same group calculation for the count and page, in one
    # statement/snapshot, without changing phone, team, owner or search rules.
    # Keep the no-owner count on distinct keys rather than ranking every row.
    if owner_clause:
        counted_sql = f"select count(*) as total from ranked where rn = 1 and {owner_clause}"
    else:
        counted_sql = """
            select count(*) as total from (
              select distinct customer_groups.group_key, keyed.team_side
              from keyed
              join customer_groups on customer_groups.phone_key = keyed.phone_key
            ) entries
        """
    with neon_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                {ranked_sql},
                counted as ({counted_sql}),
                page as (
                  select *
                  from ranked
                  where rn = 1 {f"and {owner_clause}" if owner_clause else ""}
                  order by {_current_customer_row_order("ranked")}
                  limit %s offset %s
                ),
                followup as (
                  -- Only the rows this page shows: this lookup has no index to
                  -- use (it matches an id OR either phone column), so running
                  -- it before the limit meant one scan of crm_lead_followups
                  -- per customer in the whole directory.
                  select
                    page.id as followup_page_id,
                    (
                      select coalesce(l.followup_status, l.follow_up_status)
                      from public.crm_lead_followups l
                      where l.crm_data_import_id = page.id
                         or (
                           nullif(l.phone1, '') is not null
                           and (l.phone1 = page.phone1 or l.phone1 = page.phone2)
                         )
                         or (
                           nullif(l.phone2, '') is not null
                           and (l.phone2 = page.phone1 or l.phone2 = page.phone2)
                         )
                      order by l.updated_at desc nulls last, l.created_at desc nulls last
                      limit 1
                    ) as followup_status
                  from page
                )
                select
                  {select_cols},
                  page.team_side,
                  coalesce(followup.followup_status, '0') as followup_status,
                  counted.total as customer_result_total
                from counted
                left join page on true
                left join followup on followup.followup_page_id = page.id
                order by {_current_customer_row_order("page")}
                """,
                params + owner_args + owner_args + [limit, offset],
            )
            rows = cur.fetchall()
            total = int(rows[0]["customer_result_total"]) if rows else 0
            # COUNT produces one row even when the page is empty; remove
            # that sentinel and the private count column from the response.
            return [
                {k: v for k, v in row.items() if k != "customer_result_total"}
                for row in rows if row["id"] is not None
            ], total


# Customer-level priority levels for the export, highest first. A customer's
# priority is the highest of these found anywhere in their follow-up history,
# so a new order without a follow-up never drops them back to NEW. With none of
# these it is NEW. Upsell / โอนชำระ / Dismiss are not levels here.
CUSTOMER_PRIORITY_LEVELS = ("Super VIP", "VIP", "Premium", "Economy")


def _customer_priority_rank_sql(column: str) -> str:
    # Every stored spelling -- canonical and legacy -- ranked by the level
    # normalize_followup_priority maps it to (e.g. "urgent" -> Super VIP), so
    # SQL compares exactly the values the follow-up page displays. Else 0.
    whens = []
    for raw in sorted({*FOLLOWUP_PRIORITY_OPTIONS, *LEGACY_FOLLOWUP_PRIORITY_MAP}):
        level = normalize_followup_priority(raw)
        if level in CUSTOMER_PRIORITY_LEVELS:
            rank = len(CUSTOMER_PRIORITY_LEVELS) - CUSTOMER_PRIORITY_LEVELS.index(level)
            literal = raw.replace("'", "''")
            whens.append(f"when '{literal}' then {rank}")
    return f"case btrim({column}) {' '.join(whens)} else 0 end"


def _customer_priority_level_sql(rank: str) -> str:
    whens = [
        f"when {len(CUSTOMER_PRIORITY_LEVELS) - index} then '{level}'"
        for index, level in enumerate(CUSTOMER_PRIORITY_LEVELS)
    ]
    return f"case {rank} {' '.join(whens)} else '{DEFAULT_FOLLOWUP_PRIORITY}' end"


# One row per customer phone_key (the identity every customer query uses, over
# valid rows) -> the highest priority level in the follow-up history of every
# phone_key linked to it by a shared phone number.
#
# phone_key = least(phone1, phone2) can put one phone number under two keys: an
# order that also carries a lower-numbered backup phone keys on the backup,
# while orders with the phone alone key on the phone itself. Keys sharing any
# phone -- directly or through a chain (linked_keys is the transitive closure)
# -- form one group, and every key in the group gets the group's level, so all
# orders of a phone number read the same value. Rows are still keyed by
# phone_key, so the export's row identity does not change.
#
# A key's history: follow-up records keyed to any of its valid orders
# ("customer_id:<id>") plus ones keyed by the bare phone_key, which
# pages/customers.py writes and merge_customer_phone_collision updates.
# Records of deleted orders match no row and are ignored. A key whose group has
# no record has no row here; the export's left join gives null, which
# normalize_followup_priority turns into "NEW".
# phone_key -> group_key over valid rows: one customer, however many keys their
# orders ended up under. Written once here and used by every query that has to
# treat a customer as one person; the caller supplies "with recursive" because
# linked_keys is the transitive closure of keys sharing a phone number.
_CUSTOMER_PHONE_GROUP_CTES = """
  customer_rows as (
    select
      id,
      phone1,
      phone2,
      case
        when nullif(phone1, '') is not null and nullif(phone2, '') is not null then least(phone1, phone2)
        else coalesce(nullif(phone1, ''), nullif(phone2, ''), id::text)
      end as phone_key
    from public.crm_data_imports
    where import_status = 'valid'
  ),
  key_phones as (
    select phone_key, phone1 as phone from customer_rows where nullif(phone1, '') is not null
    union
    select phone_key, phone2 as phone from customer_rows where nullif(phone2, '') is not null
  ),
  key_links as (
    select distinct a.phone_key as from_key, b.phone_key as to_key
    from key_phones a
    join key_phones b on b.phone = a.phone and b.phone_key <> a.phone_key
  ),
  linked_keys as (
    select distinct phone_key, phone_key as linked_key from customer_rows
    union
    select linked_keys.phone_key, key_links.to_key
    from linked_keys
    join key_links on key_links.from_key = linked_keys.linked_key
  ),
  customer_groups as (
    select phone_key, min(linked_key) as group_key
    from linked_keys
    group by phone_key
  )
"""

_CUSTOMER_CURRENT_PRIORITY_SQL = f"""
  with recursive {_CUSTOMER_PHONE_GROUP_CTES},
  priority_history as (
    select customer_rows.phone_key, {_customer_priority_rank_sql("fu.priority")} as priority_rank
    from customer_rows
    join public.crm_lead_followups fu
      on fu.customer_key = concat('customer_id:', customer_rows.id::text)
    union all
    select customer_rows.phone_key, {_customer_priority_rank_sql("fu.priority")} as priority_rank
    from customer_rows
    join public.crm_lead_followups fu
      on fu.customer_key = customer_rows.phone_key
  ),
  group_priority as (
    select customer_groups.group_key, max(priority_history.priority_rank) as priority_rank
    from priority_history
    join customer_groups on customer_groups.phone_key = priority_history.phone_key
    group by customer_groups.group_key
  )
  select customer_groups.phone_key, {_customer_priority_level_sql("group_priority.priority_rank")} as priority
  from customer_groups
  join group_priority on group_priority.group_key = customer_groups.group_key
"""


# One row per customer phone_key -> the appointment date and note from that
# customer's most recently updated follow-up record. The customer is the phone
# group and the history is the same one the priority column reads, so both
# columns describe the same person. The newest record is taken as it stands:
# if whoever updated it last cleared the date, the export shows it cleared,
# which is what the follow-up page shows too.
_CUSTOMER_LATEST_FOLLOWUP_SQL = f"""
  with recursive {_CUSTOMER_PHONE_GROUP_CTES},
  followup_history as (
    select
      customer_rows.phone_key,
      coalesce(fu.next_followup_date, fu.follow_up_date) as followup_date,
      coalesce(nullif(btrim(fu.followup_note), ''), nullif(btrim(fu.follow_up_note), '')) as followup_note,
      coalesce(fu.updated_at, fu.created_at) as touched_at
    from customer_rows
    join public.crm_lead_followups fu
      on fu.customer_key = concat('customer_id:', customer_rows.id::text)
    union all
    select
      customer_rows.phone_key,
      coalesce(fu.next_followup_date, fu.follow_up_date) as followup_date,
      coalesce(nullif(btrim(fu.followup_note), ''), nullif(btrim(fu.follow_up_note), '')) as followup_note,
      coalesce(fu.updated_at, fu.created_at) as touched_at
    from customer_rows
    join public.crm_lead_followups fu
      on fu.customer_key = customer_rows.phone_key
  ),
  group_followup as (
    select
      customer_groups.group_key,
      followup_history.followup_date,
      followup_history.followup_note,
      row_number() over (
        partition by customer_groups.group_key
        order by followup_history.touched_at desc nulls last
      ) as rn
    from followup_history
    join customer_groups on customer_groups.phone_key = followup_history.phone_key
  )
  select
    customer_groups.phone_key,
    group_followup.followup_date,
    group_followup.followup_note
  from customer_groups
  join group_followup
    on group_followup.group_key = customer_groups.group_key
   and group_followup.rn = 1
"""


def fetch_customer_export_rows(
    filters: dict[str, str],
    user: dict | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    latest_owner_only: bool = False,
) -> list[dict]:
    ensure_crm_data_imports_schema()
    where, params = build_customer_where(filters, user, enforce_user_scope=False)
    clauses = [where.replace("where ", "", 1)]
    if start_date and end_date:
        start_ts = datetime.combine(start_date, datetime.min.time(), tzinfo=BANGKOK_TZ).astimezone(timezone.utc)
        end_ts = datetime.combine(end_date + timedelta(days=1), datetime.min.time(), tzinfo=BANGKOK_TZ).astimezone(timezone.utc)
        clauses.append("d.created_at >= %s")
        clauses.append("d.created_at < %s")
        params.extend([start_ts, end_ts])
    where_sql = "where " + " and ".join(clauses)

    has_quantity = neon_column_exists("crm_data_imports", "quantity")
    has_amount = neon_column_exists("crm_data_imports", "amount")
    has_address = neon_column_exists("crm_data_imports", "address")
    quantity_expr = "d.quantity" if has_quantity else "null::numeric as quantity"
    amount_expr = "d.amount" if has_amount else "null::numeric as amount"
    address_expr = "d.address" if has_address else "null::text as address"

    with neon_connection() as conn:
        with conn.cursor() as cur:
            if latest_owner_only:
                cur.execute(
                    f"""
                    with current_priority as ({_CUSTOMER_CURRENT_PRIORITY_SQL}),
                    latest_followup as ({_CUSTOMER_LATEST_FOLLOWUP_SQL}),
                    keyed as (
                      select
                        d.id::text as id,
                        d.order_date,
                        d.order_id,
                        d.sku,
                        d.product_name,
                        {quantity_expr},
                        d.total_amount,
                        {amount_expr},
                        d.carrier,
                        d.tracking_no,
                        d.url,
                        d.customer_name,
                        d.phone1,
                        d.phone2,
                        {address_expr},
                        d.city,
                        d.province,
                        d.postal_code,
                        {_active_owner_sql("d.owner")} as owner,
                        {_active_owner_sql("d.owner")} as latest_owner,
                        d.order_status,
                        d.raw_data,
                        d.uploaded_at,
                        d.created_at,
                        d.updated_at,
                        {_ORDER_TEAM_CODE_SQL} as team_code,
                        case
                          when nullif(d.phone1, '') is not null and nullif(d.phone2, '') is not null then least(d.phone1, d.phone2)
                          else coalesce(nullif(d.phone1, ''), nullif(d.phone2, ''), d.id::text)
                        end as phone_key
                      from public.crm_data_imports d
                      {_order_team_joins("d")}
                      {_owner_activity_joins("d")}
                      {where_sql}
                    ),
                    ranked as (
                      select
                        keyed.*,
                        row_number() over (
                          partition by phone_key
                          order by order_date desc nulls last, uploaded_at desc, id desc
                        ) as rn
                      from keyed
                    )
                    select
                      id,
                      order_date,
                      order_id,
                      sku,
                      product_name,
                      quantity,
                      total_amount,
                      amount,
                      carrier,
                      tracking_no,
                      url,
                      customer_name,
                      phone1,
                      phone2,
                      address,
                      city,
                      province,
                      postal_code,
                      owner,
                      latest_owner,
                      order_status,
                      raw_data,
                      created_at,
                      updated_at,
                      team_code,
                      cp.priority as priority,
                      lf.followup_date as followup_date,
                      lf.followup_note as followup_note
                    from ranked
                    left join current_priority cp
                      on cp.phone_key = ranked.phone_key
                    left join latest_followup lf
                      on lf.phone_key = ranked.phone_key
                    where rn = 1
                    order by order_date desc nulls last, uploaded_at desc, id desc
                    """,
                    params,
                )
                return cur.fetchall()
            cur.execute(
                f"""
                with current_priority as ({_CUSTOMER_CURRENT_PRIORITY_SQL}),
                     latest_followup as ({_CUSTOMER_LATEST_FOLLOWUP_SQL})
                select
                  d.id::text as id,
                  d.order_date,
                  d.order_id,
                  d.sku,
                  d.product_name,
                  {quantity_expr},
                  d.total_amount,
                  {amount_expr},
                  d.carrier,
                  d.tracking_no,
                  d.url,
                  d.customer_name,
                  d.phone1,
                  d.phone2,
                  {address_expr},
                  d.city,
                  d.province,
                  d.postal_code,
                  {_active_owner_sql("d.owner")} as owner,
                  d.order_status,
                  d.raw_data,
                  d.created_at,
                  d.updated_at,
                  cp.priority as priority,
                  lf.followup_date as followup_date,
                  lf.followup_note as followup_note,
                  {_ORDER_TEAM_CODE_SQL} as team_code
                from public.crm_data_imports d
                {_order_team_joins("d")}
                {_owner_activity_joins("d")}
                left join current_priority cp
                  on cp.phone_key = case
                    when nullif(d.phone1, '') is not null and nullif(d.phone2, '') is not null then least(d.phone1, d.phone2)
                    else coalesce(nullif(d.phone1, ''), nullif(d.phone2, ''), d.id::text)
                  end
                left join latest_followup lf
                  on lf.phone_key = case
                    when nullif(d.phone1, '') is not null and nullif(d.phone2, '') is not null then least(d.phone1, d.phone2)
                    else coalesce(nullif(d.phone1, ''), nullif(d.phone2, ''), d.id::text)
                  end
                {where_sql}
                order by d.created_at desc nulls last, d.order_date desc nulls last, d.id desc
                """,
                params,
            )
            return cur.fetchall()


from crm_data.dashboard import (
    _can_view_all_sales,
    _sales_report_where,
    crm_sales_report_ready,
    delete_sales_report_records,
    fetch_dashboard_kpis,
    fetch_delete_history,
    fetch_sales_report,
    fetch_sales_report_owner_options,
    fetch_sales_report_rows,
)


def _customer_owner_filter(column: str, staff: str) -> tuple[str, list]:
    if staff == "ไม่มีผู้ดูแล":
        return f"nullif(btrim({column}), '') is null", []
    if staff and staff != "ทั้งหมด":
        return f"{column} = %s", [staff]
    return "", []


def _customer_keyword_filter(alias: str, keyword: str) -> tuple[str, list]:
    fields = ("customer_name", "phone1", "phone2", "postal_code", "tracking_no", "sku", "order_id",
              "raw_data->>'เลขคำสั่งซื้อ'")
    return "(" + " or ".join(f"{alias}.{field} ilike %s" for field in fields) + ")", [f"%{keyword}%"] * len(fields)


CUSTOMER_SEARCH_FIELDS = {
    "search_phone": ("phone1", "phone2"),
    "search_order": ("order_id", "raw_data->>'เลขคำสั่งซื้อ'"),
    "search_name": ("customer_name",),
}


def _customer_search_filter(alias: str, filters: dict[str, str]) -> tuple[str, list]:
    # Phone and order IDs use exact predicates for indexed lookup; explicitly
    # opting into fragments preserves legacy partial ID searches.
    partial_ids = filters.get("search_partial_ids") == "1"
    keyword = clean(filters.get("keyword"))
    clauses, params = [], []
    if keyword:
        clause, args = _customer_keyword_filter(alias, keyword)
        clauses.append(clause)
        params.extend(args)
    for key, fields in CUSTOMER_SEARCH_FIELDS.items():
        value = clean(filters.get(key))
        if not value:
            continue
        if key == "search_phone" and not partial_ids:
            value = value.translate(str.maketrans("", "", " -()."))
        if not value:
            continue
        if key == "search_name" or partial_ids:
            clauses.append("(" + " or ".join(f"{alias}.{field} ilike %s" for field in fields) + ")")
            params.extend([f"%{value}%"] * len(fields))
        elif key == "search_order":
            # Case-insensitive order IDs, retaining historical import aliases.
            clauses.append("(" + " or ".join(f"lower({alias}.{field}) = lower(%s)" for field in fields) + ")")
            params.extend([value] * len(fields))
        else:
            clauses.append("(" + " or ".join(f"{alias}.{field} = %s" for field in fields) + ")")
            params.extend([value] * len(fields))
    return " and ".join(clauses), params


def build_customer_where(
    filters: dict[str, str],
    user: dict | None = None,
    enforce_user_scope: bool = True,
) -> tuple[str, list]:
    clauses = ["d.import_status = 'valid'"]
    params: list = []
    if enforce_user_scope:
        scope_clause, scope_params = _followup_staff_scope(user or {}, "d")
        if scope_clause:
            clauses.append(scope_clause)
            params.extend(scope_params)
    keyword_clause, keyword_args = _customer_search_filter("d", filters)
    owner_clause, owner_args = _customer_owner_filter(_active_owner_sql("d.owner"), clean(filters.get("staff")))
    if owner_clause:
        clauses.append(owner_clause)
        params.extend(owner_args)
    if keyword_clause:
        clauses.append(keyword_clause)
        params.extend(keyword_args)
    return "where " + " and ".join(clauses), params


def customer_select_columns() -> str:
    return """
      id::text as id,
      id::text as customer_id,
      customer_name as customer,
      active_owner as sales_staff,
      staff_code,
      order_id,
      url as product_url,
      url as channel_url,
      product_name,
      phone1,
      phone2,
      sku,
      province,
      city,
      postal_code as postcode,
      tracking_no,
      carrier,
      order_status,
      total_amount,
      order_date,
      order_date::text as order_date_text,
      raw_data,
      updated_at
    """


def fetch_customer_by_id(customer_id: str) -> list[dict]:
    ensure_crm_data_imports_schema()
    with neon_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select
                  """ + customer_select_columns() + f"""
                from (
                  select d.*, {_active_owner_sql("d.owner")} as active_owner
                  from public.crm_data_imports d
                  {_owner_activity_joins("d")}
                  where d.id = %s
                  limit 1
                ) owned
                """,
                [customer_id],
            )
            return cur.fetchall()


def fetch_customer_360_base(customer_id: str) -> list[dict]:
    customer_id = clean(customer_id)
    if not customer_id:
        return []
    ensure_crm_data_imports_schema()
    with neon_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select
                  """ + customer_select_columns() + f"""
                from (
                  select d.*, {_active_owner_sql("d.owner")} as active_owner
                  from public.crm_data_imports d
                  {_owner_activity_joins("d")}
                  where d.id = %s
                  limit 1
                ) owned
                """,
                [customer_id],
            )
            return cur.fetchall()


def fetch_customer_360_orders(phone1: str, phone2: str, limit: int = 20) -> list[dict]:
    clean_phones = sorted(
        {normalize_phone(phone) for phone in (phone1, phone2) if normalize_phone(phone)}
    )
    if not clean_phones:
        return []
    ensure_crm_data_imports_schema()
    raw_qty_expr = (
        "case when nullif(raw_data->>'qty', '') ~ '^[0-9]+(\\.[0-9]+)?$' "
        "then (raw_data->>'qty')::numeric end"
    )
    raw_thai_qty_expr = (
        "case when nullif(raw_data->>'จำนวน', '') ~ '^[0-9]+(\\.[0-9]+)?$' "
        "then (raw_data->>'จำนวน')::numeric end"
    )
    if neon_column_exists("crm_data_imports", "quantity"):
        quantity_expr = f"coalesce(quantity, {raw_qty_expr}, {raw_thai_qty_expr})"
    else:
        quantity_expr = f"coalesce({raw_qty_expr}, {raw_thai_qty_expr})"
    with neon_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                select
                  id::text as source_key,
                  order_id,
                  order_date::text as date_text,
                  order_date,
                  customer_name as customer,
                  phone1,
                  phone2,
                  sku,
                  product_name,
                  owner as care_staff,
                  staff_code,
                  {quantity_expr} as quantity,
                  total_amount as total_sales,
                  amount,
                  sale_type,
                  carrier as shipping,
                  tracking_no,
                  order_status,
                  url as channel_url,
                  province,
                  city,
                  postal_code as postcode,
                  updated_at
                from public.crm_data_imports
                where import_status = 'valid'
                  and (phone1 = any(%s) or phone2 = any(%s))
                order by order_date desc nulls last, uploaded_at desc nulls last, id desc
                limit %s
                """,
                [clean_phones, clean_phones, int(limit)],
            )
            return cur.fetchall()


def fetch_customer_360_products(phone1: str, phone2: str, limit: int = 50) -> list[dict]:
    clean_phones = sorted(
        {normalize_phone(phone) for phone in (phone1, phone2) if normalize_phone(phone)}
    )
    if not clean_phones:
        return []
    ensure_crm_data_imports_schema()
    with neon_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select
                  coalesce(nullif(trim(sku), ''), '-') as sku,
                  coalesce(nullif(trim(product_name), ''), '-') as product_name,
                  count(*)::int as purchase_count,
                  max(order_date)::text as latest_order_date,
                  max(updated_at)::text as latest_updated_at
                from public.crm_data_imports
                where import_status = 'valid'
                  and (phone1 = any(%s) or phone2 = any(%s))
                group by
                  coalesce(nullif(trim(sku), ''), '-'),
                  coalesce(nullif(trim(product_name), ''), '-')
                order by purchase_count desc, latest_order_date desc nulls last
                limit %s
                """,
                [clean_phones, clean_phones, int(limit)],
            )
            return cur.fetchall()


def assign_owner_to_phones(
    phones: tuple[str, ...],
    owner: str,
    updated_by: str,
    staff_code: str = "",
    allow_owner_only: bool = False,
) -> int:
    clean_phones = sorted({normalize_phone(phone) for phone in phones if normalize_phone(phone)})
    owner = clean(owner)
    staff_code = clean(staff_code)
    if not clean_phones or not owner:
        return 0
    if not staff_code and not allow_owner_only:
        raise ValueError("staff_code is required when assigning an owner")
    ensure_crm_data_imports_schema()
    with neon_connection() as conn:
        try:
            with conn.cursor() as cur:
                if staff_code:
                    cur.execute(
                        """
                        update public.crm_data_imports
                        set owner = %s,
                            staff_code = %s,
                            updated_at = now()
                        where phone1 = any(%s) or phone2 = any(%s)
                        """,
                        [owner, staff_code, clean_phones, clean_phones],
                    )
                else:
                    cur.execute(
                        """
                        update public.crm_data_imports
                        set owner = %s,
                            updated_at = now()
                        where phone1 = any(%s) or phone2 = any(%s)
                        """,
                        [owner, clean_phones, clean_phones],
                    )
                updated = int(cur.rowcount or 0)
                cur.executemany(
                    """
                    insert into public.crm_owner_assignments (phone_key, owner, updated_by, updated_at)
                    values (%s, %s, %s, now())
                    on conflict (phone_key) do update
                    set owner = excluded.owner,
                        updated_by = excluded.updated_by,
                        updated_at = now()
                    """,
                    [(phone, owner, clean(updated_by)) for phone in clean_phones],
                )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    return updated


def assign_url_to_phones(phones: tuple[str, ...], url: str, updated_by: str) -> int:
    clean_phones = sorted({normalize_phone(phone) for phone in phones if normalize_phone(phone)})
    url = clean(url)
    if not clean_phones or not url:
        return 0
    ensure_crm_data_imports_schema()
    with neon_connection() as conn:
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    update public.crm_data_imports
                    set url = %s,
                        updated_by = %s,
                        updated_at = now()
                    where import_status = 'valid'
                      and (phone1 = any(%s) or phone2 = any(%s))
                    """,
                    [url, clean(updated_by), clean_phones, clean_phones],
                )
                updated = int(cur.rowcount or 0)
            conn.commit()
            return updated
        except Exception:
            conn.rollback()
            raise


CRM_DATA_AUDIT_LOG_DDL = """
create table if not exists public.crm_data_audit_log (
  id bigserial primary key,
  request_id text not null unique,
  action_type text not null,
  entity_type text not null,
  entity_key text not null,
  actor_email text,
  actor_role text,
  actor_name text,
  source_page text,
  before_snapshot jsonb not null default '{}'::jsonb,
  after_snapshot jsonb not null default '{}'::jsonb,
  metadata jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now()
);

create index if not exists idx_crm_data_audit_log_entity
  on public.crm_data_audit_log (entity_type, entity_key, created_at desc);

create index if not exists idx_crm_data_audit_log_action
  on public.crm_data_audit_log (action_type, created_at desc);
"""


@st.cache_resource(show_spinner=False)
def ensure_crm_data_audit_log_schema() -> bool:
    with neon_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(CRM_DATA_AUDIT_LOG_DDL)
        conn.commit()
    return True


def _to_json_safe(value):
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {str(_to_json_safe(key)): _to_json_safe(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_to_json_safe(item) for item in value]
    if isinstance(value, tuple):
        return [_to_json_safe(item) for item in value]
    if isinstance(value, (set, frozenset)):
        safe_items = [_to_json_safe(item) for item in value]
        return sorted(
            safe_items,
            key=lambda item: json.dumps(item, ensure_ascii=False, sort_keys=True, allow_nan=False),
        )
    return str(value)


def _jsonb(value):
    safe_value = _to_json_safe(value)
    json_text = json.dumps(safe_value, ensure_ascii=False, allow_nan=False)
    return Jsonb(safe_value) if Jsonb is not None else json_text


def _assert_editor_customer_record_action(user: dict | None) -> None:
    from permissions import can_manage_customer_records

    if not can_manage_customer_records(user):
        raise PermissionError("Only EDITOR can manage customer records")


def _actor_snapshot(actor: dict | None) -> dict:
    actor = actor or {}
    return {
        "email": clean(actor.get("email")),
        "role": clean(actor.get("role")),
        "name": clean(actor.get("staff_name")) or clean(actor.get("name")),
        "staff_code": clean(actor.get("staff_code")),
    }


def _insert_crm_audit_log(
    cursor,
    *,
    request_id: str,
    action_type: str,
    entity_type: str,
    entity_key: str,
    actor: dict | None,
    source_page: str,
    before_snapshot: dict | list,
    after_snapshot: dict | list,
    metadata: dict,
) -> bool:
    actor_data = _actor_snapshot(actor)
    cursor.execute(
        """
        insert into public.crm_data_audit_log (
          request_id,
          action_type,
          entity_type,
          entity_key,
          actor_email,
          actor_role,
          actor_name,
          source_page,
          before_snapshot,
          after_snapshot,
          metadata
        )
        values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        on conflict (request_id) do nothing
        returning id
        """,
        [
            clean(request_id),
            clean(action_type),
            clean(entity_type),
            clean(entity_key),
            actor_data["email"],
            actor_data["role"],
            actor_data["name"],
            clean(source_page),
            _jsonb(before_snapshot),
            _jsonb(after_snapshot),
            _jsonb(metadata),
        ],
    )
    return cursor.fetchone() is not None


def _safe_record_dict(row) -> dict:
    return dict(row or {})


def _record_phones(row: dict) -> list[str]:
    return sorted(
        {phone for phone in (normalize_phone(row.get("phone1")), normalize_phone(row.get("phone2"))) if phone}
    )


def _is_manual_order_row(row: dict) -> bool:
    raw_data = row.get("raw_data") or {}
    if not isinstance(raw_data, dict):
        raw_data = {}
    return (
        clean(row.get("source_type")) == "manual"
        or clean(row.get("source_file_name")) == "manual_order"
        or clean(raw_data.get("source")) == "manual_order"
    )


def _logical_order_where_from_anchor(anchor: dict) -> tuple[str, list, str]:
    order_id = clean(anchor.get("order_id"))
    if _is_manual_order_row(anchor):
        if order_id:
            return (
                """
                import_status = 'valid'
                  and order_id = %s
                  and (
                    coalesce(nullif(source_type, ''), '') = 'manual'
                    or coalesce(nullif(source_file_name, ''), '') = 'manual_order'
                    or coalesce(nullif(raw_data->>'source', ''), '') = 'manual_order'
                  )
                """,
                [order_id],
                "manual_order_id",
            )
        return "id::text = %s and import_status = 'valid'", [clean(anchor.get("id"))], "manual_anchor_id"

    import_batch_id = clean(anchor.get("import_batch_id"))
    source_file_name = clean(anchor.get("source_file_name"))
    sheet_name = clean(anchor.get("sheet_name"))
    if not order_id or not import_batch_id:
        raise ValueError(
            "Cannot safely identify imported logical order group without order_id and import_batch_id"
        )
    return (
        """
        import_status = 'valid'
          and order_id = %s
          and import_batch_id::text = %s
          and coalesce(source_file_name, '') = %s
          and coalesce(sheet_name, '') = %s
          and not (
            coalesce(nullif(source_type, ''), '') = 'manual'
            or coalesce(nullif(source_file_name, ''), '') = 'manual_order'
            or coalesce(nullif(raw_data->>'source', ''), '') = 'manual_order'
          )
        """,
        [order_id, import_batch_id, source_file_name, sheet_name],
        "import_batch_order_id",
    )


def _fetch_customer_anchor_row(cursor, anchor_record_id: str, lock: bool = False) -> dict:
    anchor_record_id = clean(anchor_record_id)
    if not anchor_record_id:
        raise ValueError("anchor_record_id is required")
    cursor.execute(
        f"""
        select *
        from public.crm_data_imports
        where id::text = %s
          and import_status = 'valid'
        limit 1
        {'for update' if lock else ''}
        """,
        [anchor_record_id],
    )
    row = cursor.fetchone()
    if not row:
        raise ValueError("Customer order record was not found")
    return _safe_record_dict(row)


def _fetch_logical_order_rows(cursor, anchor: dict, lock: bool = False) -> tuple[list[dict], str]:
    where_sql, params, group_strategy = _logical_order_where_from_anchor(anchor)
    cursor.execute(
        f"""
        select *
        from public.crm_data_imports
        where {where_sql}
        order by id asc
        {'for update' if lock else ''}
        """,
        params,
    )
    rows = [_safe_record_dict(row) for row in cursor.fetchall()]
    if not rows:
        raise ValueError("No logical order rows were found")
    return rows, group_strategy


def _count_followups_for_order(cursor, rows: list[dict]) -> int:
    ids = [clean(row.get("id")) for row in rows if clean(row.get("id"))]
    order_ids = sorted({clean(row.get("order_id")) for row in rows if clean(row.get("order_id"))})
    phones = sorted({phone for row in rows for phone in _record_phones(row)})
    cursor.execute(
        """
        select count(*)::int as count
        from public.crm_lead_followups
        where crm_data_import_id::text = any(%s)
           or order_id = any(%s)
           or phone1 = any(%s)
           or phone2 = any(%s)
        """,
        [ids or [""], order_ids or [""], phones or [""], phones or [""]],
    )
    row = cursor.fetchone() or {}
    return int(row.get("count") or 0)


def preview_customer_order_delete(anchor_record_id: str, user: dict | None) -> dict:
    _assert_editor_customer_record_action(user)
    ensure_crm_data_imports_schema()
    with neon_connection() as conn:
        with conn.cursor() as cur:
            anchor = _fetch_customer_anchor_row(cur, anchor_record_id)
            rows, group_strategy = _fetch_logical_order_rows(cur, anchor)
            followup_count = _count_followups_for_order(cur, rows)
    ids = [clean(row.get("id")) for row in rows if clean(row.get("id"))]
    return {
        "anchor_id": clean(anchor_record_id),
        "group_strategy": group_strategy,
        "record_ids": ids,
        "order_ids": sorted({clean(row.get("order_id")) for row in rows if clean(row.get("order_id"))}),
        "row_count": len(rows),
        "followup_count": followup_count,
        "rows": rows,
    }


def delete_customer_order_records(anchor_record_id: str, user: dict | None, request_id: str) -> dict:
    _assert_editor_customer_record_action(user)
    request_id = clean(request_id)
    if not request_id:
        raise ValueError("request_id is required")
    ensure_crm_data_imports_schema()
    ensure_crm_data_audit_log_schema()
    has_order_items = neon_table_exists("crm_order_items")
    has_order_item_import_id = has_order_items and neon_column_exists("crm_order_items", "crm_data_import_id")
    with neon_connection() as conn:
        try:
            with conn.cursor() as cur:
                anchor = _fetch_customer_anchor_row(cur, anchor_record_id, lock=True)
                rows, group_strategy = _fetch_logical_order_rows(cur, anchor, lock=True)
                ids = [clean(row.get("id")) for row in rows if clean(row.get("id"))]
                order_ids = sorted({clean(row.get("order_id")) for row in rows if clean(row.get("order_id"))})
                inserted_audit = _insert_crm_audit_log(
                    cur,
                    request_id=request_id,
                    action_type="DELETE_ORDER",
                    entity_type="crm_data_imports",
                    entity_key=clean(anchor_record_id),
                    actor=user,
                    source_page="pages/customers.py",
                    before_snapshot={"rows": rows},
                    after_snapshot={"deleted_record_ids": ids, "followups_deleted": 0},
                    metadata={"group_strategy": group_strategy, "order_ids": order_ids},
                )
                if not inserted_audit:
                    conn.rollback()
                    return {"deleted": 0, "duplicate_request": True, "record_ids": ids}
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
            conn.commit()
            return {"deleted": deleted, "duplicate_request": False, "record_ids": ids}
        except Exception:
            conn.rollback()
            raise


def _fetch_customer_rows_by_phones(cursor, phones: list[str], lock: bool = False) -> list[dict]:
    if not phones:
        return []
    cursor.execute(
        f"""
        select *
        from public.crm_data_imports
        where import_status = 'valid'
          and (phone1 = any(%s) or phone2 = any(%s))
        order by order_date desc nulls last, updated_at desc nulls last, uploaded_at desc, id desc
        {'for update' if lock else ''}
        """,
        [phones, phones],
    )
    return [_safe_record_dict(row) for row in cursor.fetchall()]


def _fetch_followups_by_phones(cursor, phones: list[str], lock: bool = False) -> list[dict]:
    if not phones:
        return []
    cursor.execute(
        f"""
        select *
        from public.crm_lead_followups
        where phone1 = any(%s) or phone2 = any(%s)
        order by updated_at desc nulls last, created_at desc nulls last, id desc
        {'for update' if lock else ''}
        """,
        [phones, phones],
    )
    return [_safe_record_dict(row) for row in cursor.fetchall()]


def _validate_customer_phone_inputs(phone1, phone2) -> tuple[str, str]:
    errors = validate_phone_pair(phone1, phone2)
    first = normalize_phone(phone1)
    second = normalize_phone(phone2)
    if first and second and first == second:
        errors.append("phone1 and phone2 must be different")
    if errors:
        raise ValueError("; ".join(errors))
    return first, second


def preview_customer_phone_update(
    anchor_record_id: str,
    new_phone1,
    new_phone2,
    user: dict | None,
) -> dict:
    _assert_editor_customer_record_action(user)
    first, second = _validate_customer_phone_inputs(new_phone1, new_phone2)
    ensure_crm_data_imports_schema()
    new_phones = [phone for phone in (first, second) if phone]
    with neon_connection() as conn:
        with conn.cursor() as cur:
            anchor = _fetch_customer_anchor_row(cur, anchor_record_id)
            old_phones = _record_phones(anchor)
            source_rows = _fetch_customer_rows_by_phones(cur, old_phones)
            source_ids = {clean(row.get("id")) for row in source_rows}
            target_rows = [
                row for row in _fetch_customer_rows_by_phones(cur, new_phones)
                if clean(row.get("id")) not in source_ids
            ]
            source_followups = _fetch_followups_by_phones(cur, old_phones)
            target_followups = _fetch_followups_by_phones(cur, new_phones) if target_rows else []
    return {
        "anchor_id": clean(anchor_record_id),
        "old_phones": old_phones,
        "new_phone1": first,
        "new_phone2": second,
        "source_row_count": len(source_rows),
        "source_followup_count": len(source_followups),
        "collision": bool(target_rows),
        "target_anchor_id": clean(target_rows[0].get("id")) if target_rows else "",
        "target_row_count": len(target_rows),
        "target_followup_count": len(target_followups),
        "source_rows": source_rows,
        "target_rows": target_rows,
        "source_followups": source_followups,
        "target_followups": target_followups,
    }


def update_customer_phones(
    anchor_record_id: str,
    new_phone1,
    new_phone2,
    user: dict | None,
    request_id: str,
) -> dict:
    _assert_editor_customer_record_action(user)
    first, second = _validate_customer_phone_inputs(new_phone1, new_phone2)
    request_id = clean(request_id)
    if not request_id:
        raise ValueError("request_id is required")
    ensure_crm_data_imports_schema()
    ensure_crm_data_audit_log_schema()
    new_phones = [phone for phone in (first, second) if phone]
    with neon_connection() as conn:
        try:
            with conn.cursor() as cur:
                anchor = _fetch_customer_anchor_row(cur, anchor_record_id, lock=True)
                old_phones = _record_phones(anchor)
                source_rows = _fetch_customer_rows_by_phones(cur, old_phones, lock=True)
                source_ids = {clean(row.get("id")) for row in source_rows}
                collision_rows = [
                    row for row in _fetch_customer_rows_by_phones(cur, new_phones, lock=True)
                    if clean(row.get("id")) not in source_ids
                ]
                if collision_rows:
                    raise ValueError("Phone collision detected; merge confirmation is required")
                followups = _fetch_followups_by_phones(cur, old_phones, lock=True)
                inserted_audit = _insert_crm_audit_log(
                    cur,
                    request_id=request_id,
                    action_type="UPDATE_CUSTOMER_PHONE",
                    entity_type="customer_phone",
                    entity_key=clean(anchor_record_id),
                    actor=user,
                    source_page="pages/customers.py",
                    before_snapshot={"rows": source_rows, "followups": followups},
                    after_snapshot={"phone1": first, "phone2": second},
                    metadata={"old_phones": old_phones, "new_phones": new_phones},
                )
                if not inserted_audit:
                    conn.rollback()
                    return {"updated_orders": 0, "updated_followups": 0, "duplicate_request": True}
                cur.execute(
                    """
                    update public.crm_data_imports
                    set phone1 = %s,
                        phone2 = %s,
                        updated_by = %s,
                        updated_at = now()
                    where import_status = 'valid'
                      and (phone1 = any(%s) or phone2 = any(%s))
                    """,
                    [first, second, clean((user or {}).get("email")), old_phones, old_phones],
                )
                updated_orders = int(cur.rowcount or 0)
                cur.execute(
                    """
                    update public.crm_lead_followups
                    set phone1 = %s,
                        phone2 = %s,
                        phone_key = %s,
                        updated_by = %s,
                        updated_at = now()
                    where phone1 = any(%s) or phone2 = any(%s)
                    """,
                    [first, second, first or second, clean((user or {}).get("email")), old_phones, old_phones],
                )
                updated_followups = int(cur.rowcount or 0)
            conn.commit()
            return {
                "updated_orders": updated_orders,
                "updated_followups": updated_followups,
                "duplicate_request": False,
            }
        except Exception:
            conn.rollback()
            raise


PRIORITY_PRECEDENCE = {
    "Super VIP": 5,
    "VIP": 4,
    "Premium": 3,
    "Economy": 2,
    "Upsell": 2,
    "\u0e42\u0e2d\u0e19\u0e0a\u0e33\u0e23\u0e30": 2,
    "NEW": 1,
}


def _merge_priority(rows: list[dict]) -> str:
    priorities = [normalize_followup_priority(row.get("priority")) for row in rows]
    priorities = [priority for priority in priorities if priority != "Dismiss"]
    if not priorities:
        return DEFAULT_FOLLOWUP_PRIORITY
    return max(priorities, key=lambda value: PRIORITY_PRECEDENCE.get(value, 0))


def _parse_optional_date(value):
    parsed = parse_date(value)
    if not parsed:
        return None
    if isinstance(parsed, str):
        try:
            return date.fromisoformat(parsed[:10])
        except ValueError:
            return None
    return parsed


def _merge_followup_date(rows: list[dict]):
    today = datetime.now(BANGKOK_TZ).date()
    dated_rows = []
    for row in rows:
        value = row.get("next_followup_date") or row.get("follow_up_date")
        parsed = _parse_optional_date(value)
        if parsed:
            dated_rows.append((parsed, row))
    future = sorted([item for item in dated_rows if item[0] >= today], key=lambda item: item[0])
    if future:
        return future[0][0].isoformat()
    if dated_rows:
        latest_row = max(rows, key=lambda row: clean(row.get("updated_at")))
        latest_date = _parse_optional_date(latest_row.get("next_followup_date") or latest_row.get("follow_up_date"))
        return latest_date.isoformat() if latest_date else None
    return None


def _merge_followup_notes(target_rows: list[dict], source_rows: list[dict]) -> str:
    def notes(rows: list[dict]) -> str:
        values = []
        for row in rows:
            note = clean(row.get("followup_note")) or clean(row.get("follow_up_note"))
            if note and note not in values:
                values.append(note)
        return "\n".join(values)

    target_note = notes(target_rows) or "-"
    source_note = notes(source_rows) or "-"
    stamp = datetime.now(BANGKOK_TZ).strftime("%d/%m/%Y")
    return (
        f"[รวมข้อมูลวันที่ {stamp}]\n"
        "ข้อมูลเดิมฝั่ง Target:\n"
        f"{target_note}\n\n"
        "ข้อมูลจากฝั่งที่นำมารวม:\n"
        f"{source_note}"
    )


def _followup_stable_key(row: dict):
    for key in ("id", "customer_key", "crm_data_import_id"):
        value = clean(row.get(key))
        if value:
            return (2, int(value)) if value.isdigit() else (1, value)
    return (0, "")


def _followup_latest_sort_key(row: dict):
    updated_at = clean(row.get("updated_at"))
    created_at = clean(row.get("created_at"))
    return (
        1 if updated_at else 0,
        updated_at,
        1 if created_at else 0,
        created_at,
        _followup_stable_key(row),
    )


def _resolve_latest_followup_value(rows: list[dict], keys: tuple[str, ...], default=None):
    for row in sorted(rows or [], key=_followup_latest_sort_key, reverse=True):
        for key in keys:
            value = clean(row.get(key))
            if value:
                return value
    return default


def _resolve_latest_followup_statuses(rows: list[dict]) -> dict:
    return {
        "lead_status": _resolve_latest_followup_value(rows, ("lead_status",)),
        "followup_status": _resolve_latest_followup_value(rows, ("followup_status", "follow_up_status")),
    }


def merge_customer_phone_collision(
    anchor_record_id: str,
    target_anchor_id: str,
    new_phone1,
    new_phone2,
    user: dict | None,
    request_id: str,
    *,
    survivor: str = "target",
    owner_source: str = "target",
    url_source: str = "target",
) -> dict:
    _assert_editor_customer_record_action(user)
    first, second = _validate_customer_phone_inputs(new_phone1, new_phone2)
    request_id = clean(request_id)
    if not request_id:
        raise ValueError("request_id is required")
    if clean(survivor) not in {"target", "source"}:
        raise ValueError("survivor must be target or source")
    if clean(owner_source) not in {"target", "source"}:
        raise ValueError("owner_source must be target or source")
    if clean(url_source) not in {"target", "source"}:
        raise ValueError("url_source must be target or source")
    ensure_crm_data_imports_schema()
    ensure_crm_data_audit_log_schema()
    new_phones = [phone for phone in (first, second) if phone]
    with neon_connection() as conn:
        try:
            with conn.cursor() as cur:
                source_anchor = _fetch_customer_anchor_row(cur, anchor_record_id, lock=True)
                target_anchor = _fetch_customer_anchor_row(cur, target_anchor_id, lock=True)
                old_phones = _record_phones(source_anchor)
                target_phones = _record_phones(target_anchor) or new_phones
                source_rows = _fetch_customer_rows_by_phones(cur, old_phones, lock=True)
                source_ids = {clean(row.get("id")) for row in source_rows}
                target_rows = [
                    row for row in _fetch_customer_rows_by_phones(cur, new_phones or target_phones, lock=True)
                    if clean(row.get("id")) not in source_ids
                ]
                if not target_rows:
                    raise ValueError("Target phone customer was not found for merge")
                all_rows = source_rows + target_rows
                source_followups = _fetch_followups_by_phones(cur, old_phones, lock=True)
                target_followups = _fetch_followups_by_phones(cur, new_phones or target_phones, lock=True)
                chosen_owner_row = target_anchor if owner_source == "target" else source_anchor
                chosen_url_row = target_anchor if url_source == "target" else source_anchor
                final_owner = clean(chosen_owner_row.get("owner"))
                final_staff_code = clean(chosen_owner_row.get("staff_code"))
                final_url = clean(chosen_url_row.get("url"))
                merged_priority = _merge_priority(source_followups + target_followups)
                merged_date = _merge_followup_date(source_followups + target_followups)
                merged_note = _merge_followup_notes(target_followups, source_followups)
                merged_statuses = _resolve_latest_followup_statuses(source_followups + target_followups)
                merged_lead_status = merged_statuses.get("lead_status")
                merged_followup_status = merged_statuses.get("followup_status")
                ids = [clean(row.get("id")) for row in all_rows if clean(row.get("id"))]
                inserted_audit = _insert_crm_audit_log(
                    cur,
                    request_id=request_id,
                    action_type="MERGE_CUSTOMER_PHONE",
                    entity_type="customer_phone",
                    entity_key=clean(anchor_record_id),
                    actor=user,
                    source_page="pages/customers.py",
                    before_snapshot={
                        "source_rows": source_rows,
                        "target_rows": target_rows,
                        "source_followups": source_followups,
                        "target_followups": target_followups,
                    },
                    after_snapshot={
                        "phone1": first,
                        "phone2": second,
                        "owner": final_owner,
                        "staff_code": final_staff_code,
                        "url": final_url,
                        "priority": merged_priority,
                        "next_followup_date": merged_date,
                        "lead_status": merged_lead_status,
                        "followup_status": merged_followup_status,
                    },
                    metadata={
                        "survivor": survivor,
                        "owner_source": owner_source,
                        "url_source": url_source,
                        "old_phones": old_phones,
                        "target_phones": target_phones,
                    },
                )
                if not inserted_audit:
                    conn.rollback()
                    return {"updated_orders": 0, "updated_followups": 0, "duplicate_request": True}
                cur.execute(
                    """
                    update public.crm_data_imports
                    set phone1 = %s,
                        phone2 = %s,
                        owner = coalesce(nullif(%s, ''), owner),
                        staff_code = coalesce(nullif(%s, ''), staff_code),
                        url = coalesce(nullif(%s, ''), url),
                        updated_by = %s,
                        updated_at = now()
                    where id::text = any(%s)
                    """,
                    [first, second, final_owner, final_staff_code, final_url, clean((user or {}).get("email")), ids],
                )
                updated_orders = int(cur.rowcount or 0)
                all_phones = sorted(set(old_phones + target_phones + new_phones))
                cur.execute(
                    """
                    update public.crm_lead_followups
                    set phone1 = %s,
                        phone2 = %s,
                        phone_key = %s,
                        owner = coalesce(nullif(%s, ''), owner),
                        staff_code = coalesce(nullif(%s, ''), staff_code),
                        lead_status = coalesce(nullif(%s, ''), lead_status),
                        followup_status = coalesce(nullif(%s, ''), followup_status),
                        priority = %s,
                        next_followup_date = %s,
                        follow_up_date = %s,
                        followup_note = %s,
                        follow_up_note = %s,
                        updated_by = %s,
                        updated_at = now()
                    where phone1 = any(%s) or phone2 = any(%s)
                    """,
                    [
                        first,
                        second,
                        first or second,
                        final_owner,
                        final_staff_code,
                        merged_lead_status,
                        merged_followup_status,
                        merged_priority,
                        merged_date,
                        merged_date,
                        merged_note,
                        merged_note,
                        clean((user or {}).get("email")),
                        all_phones,
                        all_phones,
                    ],
                )
                updated_followups = int(cur.rowcount or 0)
            conn.commit()
            return {
                "updated_orders": updated_orders,
                "updated_followups": updated_followups,
                "duplicate_request": False,
            }
        except Exception:
            conn.rollback()
            raise


def assign_owner_to_order_record(
    record_id: str,
    order_id: str,
    owner: str,
    updated_by: str,
    staff_code: str = "",
    allow_owner_only: bool = False,
) -> int:
    record_id = clean(record_id)
    order_id = clean(order_id)
    owner = clean(owner)
    staff_code = clean(staff_code)
    if not record_id or not owner:
        return 0
    if not staff_code and not allow_owner_only:
        raise ValueError("staff_code is required when assigning an owner")
    ensure_crm_data_imports_schema()
    with neon_connection() as conn:
        try:
            with conn.cursor() as cur:
                if order_id and staff_code:
                    cur.execute(
                        """
                        update public.crm_data_imports
                        set owner = %s,
                            staff_code = %s,
                            updated_at = now()
                        where order_id = %s
                        """,
                        [owner, staff_code, order_id],
                    )
                elif order_id:
                    cur.execute(
                        """
                        update public.crm_data_imports
                        set owner = %s,
                            updated_at = now()
                        where order_id = %s
                        """,
                        [owner, order_id],
                    )
                elif staff_code:
                    cur.execute(
                        """
                        update public.crm_data_imports
                        set owner = %s,
                            staff_code = %s,
                            updated_at = now()
                        where id = %s
                        """,
                        [owner, staff_code, record_id],
                    )
                else:
                    cur.execute(
                        """
                        update public.crm_data_imports
                        set owner = %s,
                            updated_at = now()
                        where id = %s
                        """,
                        [owner, record_id],
                    )
                updated = int(cur.rowcount or 0)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    return updated


@st.cache_data(ttl=900)
def fetch_filter_options() -> dict[str, list[str]]:
    ensure_crm_data_imports_schema()
    with neon_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select distinct owner
                from public.crm_data_imports
                where owner is not null and owner <> ''
                order by owner
                limit 1000
                """
            )
            owners = [row["owner"] for row in cur.fetchall()]
            return {"product_group": [], "sales_staff": owners, "owners": owners}


def search_terms(keyword: str) -> dict[str, tuple[str, ...]]:
    keyword = clean(keyword)
    if not keyword:
        return {"phones": (), "customers": ()}
    ensure_crm_data_imports_schema()
    like = f"%{keyword}%"
    with neon_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select customer_name, phone1, phone2
                from public.crm_data_imports
                where customer_name ilike %s
                   or phone1 ilike %s
                   or phone2 ilike %s
                   or postal_code ilike %s
                   or tracking_no ilike %s
                   or order_id ilike %s
                limit 80
                """,
                [like, like, like, like, like, like],
            )
            rows = cur.fetchall()
    phones: list[str] = []
    customers: list[str] = []
    for row in rows:
        for name in ("phone1", "phone2"):
            phone = normalize_phone(row.get(name))
            if phone and phone not in phones:
                phones.append(phone)
        customer = clean(row.get("customer_name"))
        if customer and customer not in customers:
            customers.append(customer)
    return {"phones": tuple(phones[:30]), "customers": tuple(customers[:20])}


def fetch_orders_by_phones(phones: tuple[str, ...], limit: int = 5000) -> list[dict]:
    clean_phones = [normalize_phone(phone) for phone in phones if normalize_phone(phone)]
    if not clean_phones:
        return []
    ensure_crm_data_imports_schema()
    raw_qty_expr = (
        "case when nullif(raw_data->>'qty', '') ~ '^[0-9]+(\\.[0-9]+)?$' "
        "then (raw_data->>'qty')::numeric end"
    )
    raw_thai_qty_expr = (
        "case when nullif(raw_data->>'จำนวน', '') ~ '^[0-9]+(\\.[0-9]+)?$' "
        "then (raw_data->>'จำนวน')::numeric end"
    )
    if neon_column_exists("crm_data_imports", "quantity"):
        quantity_expr = f"coalesce(quantity, {raw_qty_expr}, {raw_thai_qty_expr})"
    else:
        quantity_expr = f"coalesce({raw_qty_expr}, {raw_thai_qty_expr})"
    amount_expr = "amount" if neon_column_exists("crm_data_imports", "amount") else "null::numeric as amount"
    sale_type_expr = "sale_type" if neon_column_exists("crm_data_imports", "sale_type") else "null::text as sale_type"
    clauses = []
    params: list = []
    for phone in clean_phones[:6]:
        clauses.append("(phone1 = %s or phone2 = %s)")
        params.extend([phone, phone])
    with neon_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                select
                  id::text as source_key,
                  order_id,
                  order_date::text as date_text,
                  order_date,
                  customer_name as customer,
                  phone1,
                  phone2,
                  raw_data->>'ที่อยู่จัดส่ง' as address,
                  raw_data->>'ตำบล' as subdistrict,
                  city as district,
                  province,
                  postal_code as postcode,
                  raw_data->>'ช่องทางขาย' as channel,
                  raw_data->>'พนักงานเปิดบิล' as sales_staff,
                  raw_data->>'พนักงานอัพเซลล์' as upsell_staff,
                  owner as care_staff,
                  {quantity_expr} as quantity,
                  total_amount as total_sales,
                  {amount_expr},
                  {sale_type_expr},
                  order_status,
                  raw_data->>'วิธีการชำระ' as payment_method,
                  carrier as shipping,
                  tracking_no,
                  url as channel_url,
                  sku,
                  product_name,
                  raw_data,
                  updated_at
                from public.crm_data_imports
                where import_status = 'valid'
                  and ({' or '.join(clauses)})
                order by order_date desc nulls last, uploaded_at desc, id desc
                limit %s
                """,
                params + [limit],
            )
            rows = cur.fetchall()
    for row in rows:
        row["products"] = [
            {
                "sku": clean(row.get("sku")),
                "name": clean(row.get("product_name")),
                "qty": clean(row.get("quantity")) or clean((row.get("raw_data") or {}).get("จำนวน")),
                "price": clean(row.get("amount")) or clean(row.get("total_sales")),
            }
        ]
    return rows


@st.cache_data(ttl=300, show_spinner=False)
def fetch_import_history(limit: int = 50) -> list[dict]:
    ensure_crm_data_imports_schema()
    with neon_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select
                  import_batch_id::text,
                  max(source_file_name) as source_file_name,
                  max(sheet_name) as sheet_name,
                  max(uploaded_by) as uploaded_by,
                  max(uploaded_at) as uploaded_at,
                  count(*) as total_rows,
                  count(*) filter (where import_status = 'valid') as valid_rows,
                  count(*) filter (where import_status = 'invalid') as invalid_rows
                from public.crm_data_imports
                group by import_batch_id
                order by max(uploaded_at) desc
                limit %s
                """,
                [limit],
            )
            return cur.fetchall()


def delete_import_batch(batch_id: str) -> int:
    ensure_crm_data_imports_schema()
    with neon_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("delete from public.crm_data_imports where import_batch_id = %s", [batch_id])
            deleted = cur.rowcount
        conn.commit()
    return int(deleted or 0)


def fetch_lead_followups(limit: int = 100000) -> list[dict]:
    ensure_crm_data_imports_schema()
    with neon_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select
                  id::text as id,
                  customer_key,
                  crm_data_import_id::text,
                  order_id,
                  customer_id,
                  customer_name,
                  phone_key,
                  phone1,
                  phone2,
                  product_group,
                  product_name,
                  sku,
                  staff_code,
                  owner,
                  lead_status,
                  coalesce(followup_status, follow_up_status) as follow_up_status,
                  coalesce(next_followup_date, follow_up_date)::text as follow_up_date,
                  coalesce(followup_note, follow_up_note) as follow_up_note,
                  followup_status,
                  next_followup_date::text as next_followup_date,
                  followup_note,
                  priority,
                  updated_by,
                  updated_at,
                  created_at
                from public.crm_lead_followups
                order by updated_at desc
                limit %s
                """,
                [int(limit)],
            )
            return cur.fetchall()


def fetch_lead_followup_by_customer(
    customer_key: object | None = None,
    crm_data_import_id: object | None = None,
    phone1: object | None = None,
    phone2: object | None = None,
) -> dict:
    clauses: list[str] = []
    params: list = []
    clean_customer_key = clean(customer_key)
    clean_import_id = clean(crm_data_import_id)
    clean_phone1 = normalize_phone(phone1)
    clean_phone2 = normalize_phone(phone2)
    if clean_customer_key:
        clauses.append("customer_key = %s")
        params.append(clean_customer_key)
    if clean_import_id:
        clauses.append("crm_data_import_id::text = %s")
        params.append(clean_import_id)
    if clean_phone1:
        clauses.append("(phone1 = %s or phone2 = %s)")
        params.extend([clean_phone1, clean_phone1])
    if clean_phone2:
        clauses.append("(phone1 = %s or phone2 = %s)")
        params.extend([clean_phone2, clean_phone2])
    if not clauses:
        return {}
    ensure_crm_data_imports_schema()
    with neon_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                select
                  id::text as id,
                  customer_key,
                  crm_data_import_id::text,
                  order_id,
                  customer_id,
                  customer_name,
                  phone_key,
                  phone1,
                  phone2,
                  product_group,
                  product_name,
                  sku,
                  staff_code,
                  owner,
                  coalesce(lead_status, 'new') as lead_status,
                  null::text as customer_status,
                  coalesce(followup_status, follow_up_status, 'none') as followup_status,
                  coalesce(followup_status, follow_up_status, 'none') as follow_up_status,
                  coalesce(priority, %s) as priority,
                  coalesce(next_followup_date, follow_up_date)::text as next_followup_date,
                  coalesce(next_followup_date, follow_up_date)::text as follow_up_date,
                  coalesce(followup_note, follow_up_note, '') as followup_note,
                  coalesce(followup_note, follow_up_note, '') as follow_up_note,
                  updated_by,
                  updated_at
                from public.crm_lead_followups
                where {" or ".join(clauses)}
                order by updated_at desc nulls last, created_at desc nulls last
                limit 1
                """,
                [DEFAULT_FOLLOWUP_PRIORITY] + params,
            )
            row = cur.fetchone()
            return dict(row) if row else {}


def upsert_lead_followup(payload: dict) -> None:
    ensure_crm_data_imports_schema()
    payload = dict(payload)
    payload["priority"] = normalize_followup_priority(payload.get("priority"))
    columns = [
        "customer_key",
        "crm_data_import_id",
        "order_id",
        "customer_id",
        "customer_name",
        "phone_key",
        "phone1",
        "phone2",
        "product_group",
        "product_name",
        "sku",
        "staff_code",
        "owner",
        "lead_status",
        "followup_status",
        "next_followup_date",
        "followup_note",
        "follow_up_status",
        "follow_up_date",
        "follow_up_note",
        "priority",
        "updated_by",
        "updated_at",
    ]
    values = [payload.get(column) for column in columns]
    set_clause = ", ".join([f"{column} = excluded.{column}" for column in columns[1:]])
    with neon_connection() as conn:
        try:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    insert into public.crm_lead_followups ({', '.join(columns)})
                    values ({', '.join(['%s'] * len(columns))})
                    on conflict (customer_key) do update
                    set {set_clause}
                    """,
                    values,
                )
            conn.commit()
        except Exception:
            conn.rollback()
            raise


def _normalized_text_sql(column: str) -> str:
    return f"regexp_replace(trim(coalesce({column}, '')), '\\s+', ' ', 'g')"


def _followup_staff_scope(user: dict, alias: str = "d") -> tuple[str, list]:
    if clean(user.get("role")) in {"ADMIN", "EDITOR"}:
        return "", []

    staff_code = clean(user.get("staff_code"))
    if not staff_code:
        return "1 = 0", []
    return f"nullif(trim(coalesce({alias}.staff_code, '')), '') = %s", [staff_code]


def build_followup_where(filters: dict[str, str], user: dict) -> tuple[str, list]:
    clauses = ["d.import_status = 'valid'"]
    params: list = []
    scope_clause, scope_params = _followup_staff_scope(user, "d")
    if scope_clause:
        clauses.append(scope_clause)
        params.extend(scope_params)
    phone = normalize_phone(filters.get("phone"))
    if phone:
        like_phone = f"%{phone}%"
        clauses.append("(d.phone1 like %s or d.phone2 like %s)")
        params.extend([like_phone, like_phone])
        return "where " + " and ".join(clauses), params

    keyword = clean(filters.get("keyword"))
    if keyword:
        like = f"%{keyword}%"
        clauses.append(
            "(d.customer_name ilike %s or d.order_id ilike %s or d.sku ilike %s or d.product_name ilike %s)"
        )
        params.extend([like, like, like, like])

    owner = clean(filters.get("owner"))
    if owner and owner != "ทั้งหมด":
        clauses.append("d.owner = %s")
        params.append(owner)

    lead_status = clean(filters.get("lead_status"))
    if lead_status and lead_status != "ทั้งหมด":
        clauses.append("coalesce(l.lead_status, 'new') = %s")
        params.append(lead_status)

    followup_status = clean(filters.get("followup_status"))
    if followup_status and followup_status != "ทั้งหมด":
        clauses.append("coalesce(l.followup_status, l.follow_up_status, 'none') = %s")
        params.append(followup_status)

    priority = clean(filters.get("priority"))
    if priority and priority != "ทั้งหมด":
        normalized_priority = normalize_followup_priority(priority)
        if normalized_priority == DEFAULT_FOLLOWUP_PRIORITY:
            clauses.append("(l.priority = any(%s) or l.priority is null or btrim(l.priority) = '')")
        else:
            clauses.append("l.priority = any(%s)")
        params.append(followup_priority_filter_values(normalized_priority))

    product = clean(filters.get("product"))
    if product and product != "ทั้งหมด":
        like = f"%{product}%"
        clauses.append("(d.product_name ilike %s or d.sku ilike %s)")
        params.extend([like, like])

    date_start = clean(filters.get('date_start'))
    date_end = clean(filters.get('date_end'))
    if date_start and date_end:
        clauses.append('coalesce(l.next_followup_date, l.follow_up_date) between %s::date and %s::date')
        params.extend([date_start, date_end])
    elif date_start:
        clauses.append('coalesce(l.next_followup_date, l.follow_up_date) = %s::date')
        params.append(date_start)

    return "where " + " and ".join(clauses), params


@st.cache_data(ttl=900, show_spinner=False)
def fetch_followup_filter_options(user: dict) -> dict[str, list[str]]:
    ensure_crm_data_imports_schema()
    clauses = ["d.import_status = 'valid'"]
    params: list = []
    scope_clause, scope_params = _followup_staff_scope(user, "d")
    if scope_clause:
        clauses.append(scope_clause)
        params.extend(scope_params)
    where = "where " + " and ".join(clauses)
    with neon_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                select distinct d.owner
                from public.crm_data_imports d
                {where}
                  and d.owner is not null
                  and d.owner <> ''
                order by d.owner
                limit 500
                """,
                params,
            )
            owners = [row["owner"] for row in cur.fetchall()]
            cur.execute(
                f"""
                select distinct concat_ws(' ', nullif(d.sku, ''), nullif(d.product_name, '')) as product
                from public.crm_data_imports d
                {where}
                  and (d.sku is not null or d.product_name is not null)
                order by product
                limit 1000
                """,
                params,
            )
            products = [row["product"] for row in cur.fetchall() if clean(row.get("product"))]
    return {"owners": owners, "products": products}


def fetch_followup_page(filters: dict[str, str], user: dict, page_size: int, page: int) -> tuple[list[dict], int]:
    ensure_crm_data_imports_schema()
    where, params = build_followup_where(filters, user)
    limit = int(page_size)
    offset = (max(int(page), 1) - 1) * limit
    source_sql = """
      from (
        select
          id,
          customer_name,
          phone1,
          phone2,
          order_id,
          sku,
          product_name,
          url,
          owner,
          staff_code,
          order_date,
          uploaded_at,
          updated_at,
          import_status,
          case
            when nullif(phone1, '') is not null and nullif(phone2, '') is not null then least(phone1, phone2)
            else coalesce(nullif(phone1, ''), nullif(phone2, ''), id::text)
          end as phone_key
        from public.crm_data_imports
        where import_status = 'valid'
      ) d
      left join public.crm_lead_followups l
        on l.customer_key = concat('customer_id:', d.id::text)
    """
    with neon_connection() as conn:
        with conn.cursor() as cur:
            count_sql = f"""
              with ranked as (
                select
                       d.id,
                       d.phone_key,
                       d.customer_name,
                       d.phone1,
                       d.phone2,
                       d.order_id,
                       d.sku,
                       d.product_name,
                       d.url,
                       d.owner,
                       d.staff_code,
                       d.import_status,
                       row_number() over (
                         partition by d.phone_key
                         order by d.order_date desc nulls last, d.uploaded_at desc, d.id desc
                       ) as rn
                {source_sql}
              )
              select count(*) as total
              from ranked d
              left join public.crm_lead_followups l
                on l.customer_key = concat('customer_id:', d.id::text)
              {where}
                and d.rn = 1
            """
            cur.execute(count_sql, params)
            total = int(cur.fetchone()["total"] or 0)
            cur.execute(
                f"""
                with ranked as (
                  select
                    d.id,
                    d.phone_key,
                    d.customer_name,
                    d.phone1,
                    d.phone2,
                    d.order_id,
                    d.sku,
                    d.product_name,
                    d.url,
                    d.owner,
                    d.staff_code,
                    d.import_status,
                    d.order_date,
                    d.updated_at as customer_updated_at,
                    row_number() over (
                      partition by d.phone_key
                      order by d.order_date desc nulls last, d.uploaded_at desc, d.id desc
                    ) as rn
                  from (
                    select
                      id,
                      customer_name,
                      phone1,
                      phone2,
                      order_id,
                      sku,
                      product_name,
                      url,
                      owner,
                      staff_code,
                      order_date,
                      uploaded_at,
                      updated_at,
                      import_status,
                      case
                        when nullif(phone1, '') is not null and nullif(phone2, '') is not null then least(phone1, phone2)
                        else coalesce(nullif(phone1, ''), nullif(phone2, ''), id::text)
                      end as phone_key
                    from public.crm_data_imports
                    where import_status = 'valid'
                  ) d
                )
                select
                  d.id::text as crm_data_import_id,
                  concat('customer_id:', d.id::text) as customer_key,
                  d.customer_name,
                  d.phone1,
                  d.phone2,
                  d.order_id,
                  d.sku,
                  d.product_name,
                  d.url,
                  d.owner,
                  d.staff_code,
                  coalesce(l.lead_status, 'new') as lead_status,
                  coalesce(l.followup_status, l.follow_up_status, 'none') as followup_status,
                  coalesce(l.priority, 'NEW') as priority,
                  coalesce(l.next_followup_date, l.follow_up_date)::text as next_followup_date,
                  coalesce(l.followup_note, l.follow_up_note, '') as followup_note,
                  l.updated_by,
                  coalesce(l.updated_at, d.customer_updated_at) as updated_at
                from ranked d
                left join public.crm_lead_followups l
                  on l.customer_key = concat('customer_id:', d.id::text)
                {where}
                  and d.rn = 1
                order by
                  coalesce(l.next_followup_date, l.follow_up_date) asc nulls last,
                  case coalesce(l.priority, 'NEW')
                    when 'Super VIP' then 6
                    when 'urgent' then 6
                    when 'เธ”เนเธงเธเธกเธฒเธ' then 6
                    when 'VIP' then 5
                    when 'high' then 5
                    when 'เธชเธนเธ' then 5
                    when 'Premium' then 4
                    when 'Economy' then 3
                    when 'low' then 3
                    when 'เธ•เนเธณ' then 3
                    when 'Upsell' then 2
                    when '\u0e42\u0e2d\u0e19\u0e0a\u0e33\u0e23\u0e30' then 2
                    when 'Upsell \u0e42\u0e2d\u0e19\u0e0a\u0e33\u0e23\u0e30' then 2
                    when 'NEW' then 2
                    when 'normal' then 2
                    when 'เธเธเธ•เธด' then 2
                    when 'Dismiss' then 0
                    else 1
                  end desc,
                  case coalesce(l.followup_status, l.follow_up_status, 'none')
                    when 'done' then 1
                    else 0
                  end asc,
                  coalesce(l.updated_at, d.customer_updated_at) desc
                limit %s offset %s
                """,
                params + [limit, offset],
            )
            rows = cur.fetchall()
            for row in rows:
                row["priority"] = normalize_followup_priority(row.get("priority"))
            return rows, total


def fetch_user_role_from_neon(email: str) -> dict | None:
    normalized_email = clean(email).lower()
    if not normalized_email:
        return None
    ensure_crm_data_imports_schema()
    with neon_connection() as conn:
        with conn.cursor() as cur:
            owner_alias_expr = "owner_alias" if table_has_column(cur, "crm_user_roles", "owner_alias") else "null::text as owner_alias"
            cur.execute(
                f"""
                select email, role, staff_code, staff_name, {owner_alias_expr}, is_active
                from public.crm_user_roles
                where email = %s
                  and is_active = true
                limit 1
                """,
                [normalized_email],
            )
            return cur.fetchone()


def table_has_column(cur, table_name: str, column_name: str) -> bool:
    cur.execute(
        """
        select 1
        from information_schema.columns
        where table_schema = 'public'
          and table_name = %s
          and column_name = %s
        limit 1
        """,
        [table_name, column_name],
    )
    return cur.fetchone() is not None


def fetch_user_role_record(email: str) -> dict | None:
    normalized_email = clean(email).lower()
    if not normalized_email:
        return None
    ensure_crm_data_imports_schema()
    with neon_connection() as conn:
        with conn.cursor() as cur:
            owner_alias_expr = "owner_alias" if table_has_column(cur, "crm_user_roles", "owner_alias") else "null::text as owner_alias"
            cur.execute(
                f"""
                select email, role, staff_code, staff_name, {owner_alias_expr}, is_active, created_at, updated_at
                from public.crm_user_roles
                where email = %s
                limit 1
                """,
                [normalized_email],
            )
            return cur.fetchone()


def fetch_user_roles() -> list[dict]:
    ensure_crm_data_imports_schema()
    with neon_connection() as conn:
        with conn.cursor() as cur:
            owner_alias_expr = "owner_alias" if table_has_column(cur, "crm_user_roles", "owner_alias") else "null::text as owner_alias"
            cur.execute(
                f"""
                select email, role, staff_code, staff_name, {owner_alias_expr}, is_active, created_at, updated_at
                from public.crm_user_roles
                order by is_active desc, email asc
                """
            )
            return cur.fetchall()


@st.cache_data(ttl=900)
def fetch_crm_owner_options(limit: int = 1000) -> list[str]:
    ensure_crm_data_imports_schema()
    with neon_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select distinct owner
                from public.crm_data_imports
                where import_status = 'valid'
                  and owner is not null
                  and owner <> ''
                order by owner
                limit %s
                """,
                [int(limit)],
            )
            return [row["owner"] for row in cur.fetchall() if clean(row.get("owner"))]


def upsert_user_role(payload: dict) -> None:
    ensure_crm_data_imports_schema()
    with neon_connection() as conn:
        try:
            with conn.cursor() as cur:
                has_owner_alias = table_has_column(cur, "crm_user_roles", "owner_alias")
                columns = ["email", "role", "staff_code", "staff_name", "is_active", "updated_at"]
                if has_owner_alias:
                    columns.insert(4, "owner_alias")
                values = [payload.get(column) for column in columns]
                update_fields = [column for column in columns if column != "email"]
                cur.execute(
                    f"""
                    insert into public.crm_user_roles ({', '.join(columns)})
                    values ({', '.join(['%s'] * len(columns))})
                    on conflict (email) do update
                    set {', '.join([f'{field} = excluded.{field}' for field in update_fields])}
                    """,
                    values,
                )
            conn.commit()
        except Exception:
            conn.rollback()
            raise


def set_user_role_active(email: str, is_active: bool, updated_at: str) -> None:
    normalized_email = clean(email).lower()
    if not normalized_email:
        return
    ensure_crm_data_imports_schema()
    with neon_connection() as conn:
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    update public.crm_user_roles
                    set is_active = %s,
                        updated_at = %s
                    where email = %s
                    """,
                    [bool(is_active), updated_at, normalized_email],
                )
            conn.commit()
        except Exception:
            conn.rollback()
            raise


def test_user_role_visibility(email: str, limit: int = 10) -> dict:
    user = fetch_user_role_record(email)
    if not user:
        return {"user": None, "total": 0, "samples": []}
    ensure_crm_data_imports_schema()
    where_clause = "where d.import_status = 'valid'"
    params: list = []
    scope_clause, scope_params = _followup_staff_scope(user, "d")
    if scope_clause:
        where_clause += f" and {scope_clause}"
        params.extend(scope_params)
    with neon_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                select count(*) as total
                from public.crm_data_imports d
                {where_clause}
                """,
                params,
            )
            total = int(cur.fetchone()["total"] or 0)
            cur.execute(
                f"""
                select
                  d.customer_name,
                  d.phone1,
                  d.phone2,
                  d.order_id,
                  d.sku,
                  d.product_name,
                  d.owner,
                  d.staff_code,
                  d.source_type,
                  d.updated_at
                from public.crm_data_imports d
                {where_clause}
                order by d.order_date desc nulls last, d.uploaded_at desc, d.id desc
                limit %s
                """,
                params + [int(limit)],
            )
            samples = cur.fetchall()
    return {"user": user, "total": total, "samples": samples}


def fetch_staff_options(active_only: bool = False) -> list[dict]:
    ensure_crm_data_imports_schema()
    where = "where is_active = true" if active_only else ""
    with neon_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                select
                  id::text as id,
                  staff_code,
                  staff_name,
                  is_active,
                  sort_order,
                  updated_at
                from public.crm_staff_options
                {where}
                order by sort_order asc, staff_name asc
                """
            )
            return cur.fetchall()


@st.cache_data(ttl=900, show_spinner=False)
def fetch_owner_user_options(active_only: bool = False) -> list[dict]:
    ensure_crm_data_imports_schema()
    active_clause = "and is_active = true" if active_only else ""
    normalized_staff_name_sql = _normalized_text_sql("staff_name")
    with neon_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                with source_rows as (
                  select
                    staff_code,
                    staff_name,
                    is_active,
                    0 as sort_order,
                    updated_at
                  from public.crm_user_roles
                  where staff_name is not null
                    and staff_name <> ''
                    {active_clause}
                  union all
                  select
                    staff_code,
                    staff_name,
                    is_active,
                    sort_order,
                    updated_at
                  from public.crm_staff_options
                  where staff_name is not null
                    and staff_name <> ''
                    {active_clause}
                ),
                normalized_rows as (
                  select
                    staff_code,
                    {normalized_staff_name_sql} as staff_name,
                    is_active,
                    sort_order,
                    updated_at
                  from source_rows
                )
                select
                  min(md5(coalesce(staff_code, '') || '|' || staff_name)) as id,
                  staff_code,
                  staff_name,
                  bool_or(is_active) as is_active,
                  min(sort_order) as sort_order,
                  max(updated_at) as updated_at
                from normalized_rows
                group by staff_code, staff_name
                order by min(sort_order) asc, staff_name asc
                """
            )
            return cur.fetchall()


def upsert_staff_option(payload: dict) -> None:
    ensure_crm_data_imports_schema()
    columns = ["staff_name", "sort_order", "is_active", "created_by", "updated_by", "updated_at"]
    with neon_connection() as conn:
        try:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    insert into public.crm_staff_options ({', '.join(columns)})
                    values ({', '.join(['%s'] * len(columns))})
                    on conflict (staff_name) do update
                    set sort_order = excluded.sort_order,
                        is_active = excluded.is_active,
                        updated_by = excluded.updated_by,
                        updated_at = excluded.updated_at
                    """,
                    [payload.get(column) for column in columns],
                )
            conn.commit()
        except Exception:
            conn.rollback()
            raise


def update_staff_option(option_id: str, payload: dict) -> None:
    ensure_crm_data_imports_schema()
    fields = ["staff_name", "sort_order", "is_active", "updated_by", "updated_at"]
    with neon_connection() as conn:
        try:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    update public.crm_staff_options
                    set {', '.join([f'{field} = %s' for field in fields])}
                    where id = %s
                    """,
                    [payload.get(field) for field in fields] + [option_id],
                )
            conn.commit()
        except Exception:
            conn.rollback()
            raise


def delete_staff_option(option_id: str) -> None:
    ensure_crm_data_imports_schema()
    with neon_connection() as conn:
        try:
            with conn.cursor() as cur:
                cur.execute("delete from public.crm_staff_options where id = %s", [option_id])
            conn.commit()
        except Exception:
            conn.rollback()
            raise


# ---------------------------------------------------------------------------
# Owner sync from an uploaded xlsx
#
# The customer export is edited offline and uploaded back to move customers
# between CRM owners. It never creates or deletes anything: only the owner and
# staff_code of rows that already exist, on the CRM side only, are rewritten.
# ---------------------------------------------------------------------------

OWNER_SYNC_SOURCE_PAGE = "import_excel.owner_sync"


def fetch_crm_side_rows_by_phones(phones: list[str]) -> list[dict]:
    """Read the CRM side of each linked customer, without writing a preview."""
    from crm_data.owner_sync import read_owner_sync_rows

    wanted = sorted({normalize_phone(phone) for phone in phones if normalize_phone(phone)})
    if not wanted:
        return []
    with neon_connection() as conn:
        with conn.cursor() as cur:
            return read_owner_sync_rows(cur, wanted)


def apply_owner_sync_updates(
    updates: list[dict],
    user: dict | None,
    request_id: str,
) -> dict:
    """Revalidate and apply a confirmed owner-only preview atomically."""
    from crm_data.owner_sync import apply_owner_sync

    _assert_editor_customer_record_action(user)
    if not clean(request_id):
        raise ValueError("request_id is required")
    if not updates:
        return {"updated_rows": 0, "updated_customers": 0, "audit_logged": 0}
    with neon_connection() as conn:
        try:
            with conn.cursor() as cur:
                result = apply_owner_sync(cur, updates, user, clean(request_id))
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    clear_cached_data_functions(
        fetch_customer_page,
        fetch_customer_export_rows,
        fetch_filter_options,
        fetch_followup_filter_options,
        fetch_crm_owner_options,
        fetch_sales_report_owner_options,
    )
    return result
