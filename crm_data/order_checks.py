"""Read-only checks made before an order is saved."""


def find_order_number_conflicts(order_id: str, phone1: str, phone2: str = "", limit: int = 3) -> list[dict]:
    """Other customers already saved under this order number, newest first.

    A row that shares a phone with the order being saved is the same customer.
    Only the last three digits leave the database: the other customer can belong
    to a team this user cannot see. A deactivated owner reads as empty, the same
    as on the customer pages.
    """
    from neon_utils import _active_owner_sql, _owner_activity_joins, clean, neon_connection, normalize_phone

    order_id = clean(order_id)
    phones = [phone for phone in (normalize_phone(phone1), normalize_phone(phone2)) if phone]
    if not order_id or not phones:
        return []
    with neon_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                select right(phone, 3) as phone_tail, owner, staff_code, saved_at
                from (
                  select distinct on (coalesce(nullif(d.phone1, ''), d.phone2))
                    coalesce(nullif(d.phone1, ''), d.phone2) as phone,
                    {_active_owner_sql("d.owner")} as owner,
                    {_active_owner_sql("d.staff_code")} as staff_code,
                    d.created_at at time zone 'Asia/Bangkok' as saved_at
                  from public.crm_data_imports d
                  {_owner_activity_joins("d")}
                  where d.import_status = 'valid'
                    and d.order_id = %s
                    and coalesce(d.phone1, '') <> all(%s)
                    and coalesce(d.phone2, '') <> all(%s)
                  order by coalesce(nullif(d.phone1, ''), d.phone2), d.created_at desc, d.id desc
                ) other_customers
                order by saved_at desc
                limit %s
                """,
                [order_id, phones, phones, int(limit)],
            )
            return [dict(row) for row in cur.fetchall()]
