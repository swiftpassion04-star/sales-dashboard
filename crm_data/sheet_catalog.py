"""Bring products from a Google Sheet into the product list.

Reads the sheet through its "anyone with the link" access, so no Google key is
needed. Never touches orders, customers or prices, and never removes a product.
"""
import io
import re
from collections import defaultdict

import requests

from crm_data.common import collapse_whitespace
from crm_data.drive_images import drive_file_id, picture_url

TAB = "คลังสินค้า_DB"
COLUMNS = ("SKU", "ชื่อสินค้า", "ลิงก์รูป")
DEFAULT_GROUP = "ทั่วไป"
MAX_BYTES = 15_000_000
_SHEET_LINK = re.compile(r"https://docs\.google\.com/spreadsheets/(?:u/\d+/)?d/([A-Za-z0-9_-]{20,128})(?![A-Za-z0-9_-])")
_SHEET_ID = re.compile(r"[A-Za-z0-9_-]{20,128}")


class SheetError(ValueError):
    """The message is written for the person at the screen."""


def is_editor(user) -> bool:
    return (user or {}).get("role") == "EDITOR" and (user or {}).get("is_active") is not False


def _require_editor(user) -> None:
    if not is_editor(user):
        raise PermissionError("EDITOR only")


def sheet_id(link) -> str:
    text = str(link or "").strip()
    match = _SHEET_LINK.match(text)
    if match:
        return match[1]
    return text if _SHEET_ID.fullmatch(text) else ""


def _download(ident: str) -> bytes:
    url = f"https://docs.google.com/spreadsheets/d/{ident}/export?format=xlsx"
    with requests.get(url, timeout=20, stream=True) as response:
        # A sheet that is not shared answers with an error or a sign-in page.
        if response.status_code != 200 or "spreadsheetml" not in response.headers.get("Content-Type", ""):
            raise SheetError("เปิดชีทไม่ได้ ให้ตั้งการแชร์เป็น “ทุกคนที่มีลิงก์” ดูได้ แล้วลองใหม่")
        data = bytearray()
        for chunk in response.iter_content(65536):
            data.extend(chunk)
            if len(data) > MAX_BYTES:
                raise SheetError("ไฟล์ชีทใหญ่เกินไป")
        return bytes(data)


def _cell(value) -> str:
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return collapse_whitespace(value)


def parse_sheet(content: bytes) -> list[dict]:
    from openpyxl import load_workbook

    book = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    try:
        if TAB not in book.sheetnames:
            raise SheetError(f"ไม่พบแท็บ {TAB} ในชีท")
        lines = book[TAB].iter_rows(values_only=True)
        header = [_cell(value) for value in next(lines, ())]
        missing = [name for name in COLUMNS if name not in header]
        if missing:
            raise SheetError(f"แท็บ {TAB} ไม่มีคอลัมน์ {', '.join(missing)}")
        places = [header.index(name) for name in COLUMNS]
        rows = []
        for number, line in enumerate(lines, 2):
            sku, name, image = (_cell(line[place]) if place < len(line) else "" for place in places)
            if sku or name:
                image = picture_url(image) if image.lower().startswith(("http://", "https://")) else ""
                rows.append({"row": number, "sku": sku, "product_name": name, "image_url": image})
        return rows
    finally:
        book.close()


def read_sheet(link) -> list[dict]:
    ident = sheet_id(link)
    if not ident:
        raise SheetError("ลิงก์ชีทไม่ถูกต้อง")
    return parse_sheet(_download(ident))


def _key(value) -> str:
    return collapse_whitespace(value).casefold()


def _picture_key(url) -> str:
    return drive_file_id(url) or str(url or "").strip()


def plan_sync(rows: list[dict], products: list[dict]) -> list[dict]:
    """What a sync would do, one entry per sheet row that differs from the site.

    add      a new SKU, or one more colour or size of a SKU whose names all match
    picture  same SKU and name, another picture
    rename   one row in the sheet and one on the site, under different names
    variant  the site has a general name where the sheet lists colours or sizes:
             shown only, because staff pick products by the general name
    skip     nothing safe to do; "reason" says why
    """
    live, known = defaultdict(list), defaultdict(set)
    for product in products:
        sku = _key(product["sku"])
        known[sku].add(_key(product["product_name"]))
        if product["is_active"] and not product["archived_at"]:
            live[sku].append(product)

    plan, by_sku, seen = [], defaultdict(list), set()

    def add(row, action, **extra):
        plan.append({**row, "action": action, "ids": [], "web_name": "", "reason": "", **extra})

    for row in rows:
        identity = _key(row["sku"]), _key(row["product_name"])
        if not all(identity):
            add(row, "skip", reason="ไม่มี SKU หรือชื่อสินค้า")
        elif identity in seen:
            add(row, "skip", reason="SKU และชื่อซ้ำกับแถวก่อนหน้า")
        else:
            seen.add(identity)
            by_sku[identity[0]].append(row)

    for sku, items in by_sku.items():
        on_site = live.get(sku, [])
        names = {_key(item["product_name"]) for item in items}
        general = [product for product in on_site if _key(product["product_name"]) not in names]
        for item in items:
            name = _key(item["product_name"])
            same = [product for product in on_site if _key(product["product_name"]) == name]
            if same:
                other = [p for p in same if _picture_key(p["image_url"]) != _picture_key(item["image_url"])]
                if item["image_url"] and other:
                    add(item, "picture", ids=[p["id"] for p in other],
                        had_picture=any(p["image_url"] for p in other))
            elif name in known.get(sku, ()) or (sku in known and not on_site):
                add(item, "skip", reason="ปิดใช้งานหรือเก็บถาวรไว้ในเว็บ")
            elif not general:
                group = collapse_whitespace(on_site[0]["product_group"]) if on_site else ""
                add(item, "add", product_group=group or DEFAULT_GROUP)
            elif len(items) == len(on_site) == 1:
                add(item, "rename", ids=[general[0]["id"]], web_name=general[0]["product_name"])
            else:
                add(item, "variant", web_name=" / ".join(p["product_name"] for p in general))
    return sorted(plan, key=lambda entry: entry["row"])


def _products(cur) -> list[dict]:
    cur.execute("""
        select id, sku, product_name, product_group, image_url, is_active, archived_at
        from public.crm_product_options order by id
    """)
    return cur.fetchall()


def preview(rows: list[dict], user) -> list[dict]:
    _require_editor(user)
    from neon_utils import neon_connection

    with neon_connection() as conn, conn.cursor() as cur:
        return plan_sync(rows, _products(cur))


def apply(rows: list[dict], expected: list[dict], user) -> int:
    """Save exactly the plan that was shown, all of it or nothing."""
    _require_editor(user)
    from neon_utils import neon_connection

    email = (user or {}).get("email") or ""
    new = [entry for entry in expected if entry["action"] == "add"]
    changed = [
        (product_id, entry["product_name"] if entry["action"] == "rename" else "", entry["image_url"])
        for entry in expected if entry["action"] in {"picture", "rename"} for product_id in entry["ids"]
    ]
    with neon_connection() as conn, conn.cursor() as cur:
        cur.execute("set local lock_timeout = '3s'")
        cur.execute("lock table public.crm_product_options in share row exclusive mode")
        if plan_sync(rows, _products(cur)) != expected:
            raise SheetError("รายการสินค้าในเว็บเปลี่ยนไประหว่างนี้ กรุณากดตรวจชีทใหม่")
        if new:
            cur.execute(
                """
                insert into public.crm_product_options
                  (sku, product_group, product_name, image_url, sort_order, is_active,
                   created_by, updated_by, updated_at)
                select v.sku, v.product_group, v.product_name, nullif(v.image_url, ''), 999999, true,
                       %s::text, %s::text, now()
                from unnest(%s::text[], %s::text[], %s::text[], %s::text[])
                  as v(sku, product_group, product_name, image_url)
                """,
                [email, email, *([entry[field] for entry in new]
                                 for field in ("sku", "product_group", "product_name", "image_url"))],
            )
        if changed:
            # An empty picture cell in the sheet never removes a picture.
            cur.execute(
                """
                update public.crm_product_options p
                set product_name = coalesce(nullif(v.product_name, ''), p.product_name),
                    image_url = coalesce(nullif(v.image_url, ''), p.image_url),
                    updated_by = %s::text,
                    updated_at = now()
                from unnest(%s::bigint[], %s::text[], %s::text[]) as v(id, product_name, image_url)
                where p.id = v.id
                """,
                [email, *(list(column) for column in zip(*changed))],
            )
        conn.commit()
    return len(new) + len(changed)
