"""Opt-in Sheets catalog sync. Never writes order or customer tables."""
import re
from collections import Counter
from urllib.parse import quote

TAB = "คลังสินค้า_DB"
_ID = re.compile(r"^[A-Za-z0-9_-]{10,128}$")
_DRIVE = re.compile(r"^https://drive\.google\.com/file/d/([A-Za-z0-9_-]{10,128})/view/?(?:\?[^#]*)?$")


def clean(value):
    return str(value if value is not None else "").strip()


def drive_id(url):
    match = _DRIVE.fullmatch(clean(url))
    return match[1] if match else None


def is_editor(user):
    return (user or {}).get("role") == "EDITOR" and (user or {}).get("is_active") is not False


def plan_sync(rows, products, bindings):
    parsed = [(i, *[clean(v) for v in (list(row) + [None]*4)[:4]])
              for i, row in enumerate(rows, 2) if any(clean(v) for v in row)]
    keys = Counter(row[-1].casefold() for row in parsed)
    pairs = Counter((row[1].casefold(), row[2].casefold()) for row in parsed)
    existing_by_id = {p["id"]: p for p in products}
    target_keys = {pid: key for key, pid in bindings.items()}
    proposals = []
    for i, sku, name, image, jst in parsed:
        key = jst.casefold()
        item = dict(row=i, key=key, sku=sku, product_name=name, image_url=image or None,
                    id=None, action="review", reason="")
        proposals.append(item)
        matches = [p for p in products if clean(p.get("sku")).casefold() == sku.casefold()]
        exact = [p for p in matches if clean(p.get("product_name")).casefold() == name.casefold()]
        if not jst or keys[key] != 1 or not sku or not name or pairs[(sku.casefold(), name.casefold())] != 1 or (image and not drive_id(image)):
            item["reason"] = "missing or duplicate identity, or invalid image link"
            continue
        if key in bindings:
            p = existing_by_id.get(bindings[key])
            if not p or not p.get("is_active") or p.get("archived_at") or any(x["id"] != p["id"] for x in exact):
                item["reason"] = "bound item unavailable or changed identity collides"
                continue
            item["id"] = p["id"]
            item["before"] = [clean(p.get(k)) for k in ("sku", "product_name", "image_url")]
            item["action"] = ("update" if any(clean(p.get(k)) != clean(item[k])
                                              for k in ("sku", "product_name", "image_url") if k != "image_url" or image) else "unchanged")
        elif len(exact) == 1 and exact[0].get("is_active") and not exact[0].get("archived_at") and exact[0]["id"] not in target_keys:
            item.update(id=exact[0]["id"], action="link", before=[clean(exact[0].get(k)) for k in ("sku", "product_name", "image_url")])
        elif not matches:
            item["action"] = "add"
        else:
            item["reason"] = "existing SKU could be another variant; no safe match"
    targets = Counter(p["id"] for p in proposals if p["id"] is not None)
    for p in proposals:
        if p["id"] is not None and targets[p["id"]] > 1:
            p.update(action="review", reason="multiple source variants target the same product", id=None)
    return proposals


def google_session(config, scopes):
    from google.auth.transport.requests import AuthorizedSession
    from google.oauth2.service_account import Credentials
    return AuthorizedSession(Credentials.from_service_account_info(dict(config["service_account"]), scopes=scopes))


def source_rows(config):
    sheet = clean(config["sheet_id"])
    if not _ID.fullmatch(sheet):
        raise ValueError("Invalid source configuration")
    with google_session(config, ["https://www.googleapis.com/auth/spreadsheets.readonly"]) as session:
        target = quote(f"'{TAB}'!A:D", safe="")
        response = session.get(f"https://sheets.googleapis.com/v4/spreadsheets/{sheet}/values/{target}", timeout=12)
        response.raise_for_status()
        rows = response.json().get("values") or []
    if not rows or rows[0][:4] != ["SKU", "ชื่อสินค้า", "ลิงก์รูป", "SKU เชื่อม JST"]:
        raise ValueError("Unexpected sheet columns")
    return rows[1:]


def image_bytes(config, url):
    ident = drive_id(url)
    folder = clean(config.get("image_folder_id"))
    if not ident or not _ID.fullmatch(folder):
        return None
    allowed = {"image/jpeg", "image/png", "image/webp", "image/gif"}
    endpoint = f"https://www.googleapis.com/drive/v3/files/{ident}"
    with google_session(config, ["https://www.googleapis.com/auth/drive.readonly"]) as session:
        meta = session.get(endpoint, params={"fields": "parents,mimeType,size,trashed",
                                            "supportsAllDrives": "true"}, timeout=8, allow_redirects=False)
        if meta.status_code != 200:
            return None
        obj = meta.json()
        try:
            size = int(obj.get("size", 0))
        except (TypeError, ValueError):
            return None
        if (folder not in (obj.get("parents") or []) or obj.get("trashed")
                or obj.get("mimeType") not in allowed or not 0 < size <= 2_000_000):
            return None
        with session.get(endpoint, params={"alt": "media", "supportsAllDrives": "true"},
                         stream=True, timeout=8, allow_redirects=False) as response:
            if response.status_code != 200 or response.headers.get("Content-Type", "").split(";")[0] != obj["mimeType"]:
                return None
            data = bytearray()
            for chunk in response.iter_content(65536):
                data.extend(chunk)
                if len(data) > 2_000_000:
                    return None
            return bytes(data)


def _get_plan(cur, rows):
    cur.execute("select id, sku, product_name, image_url, is_active, archived_at from public.crm_product_options")
    products = cur.fetchall()
    cur.execute("select source_key, product_id from public.crm_catalog_sheet_bindings")
    return plan_sync(rows, products, {r["source_key"]: r["product_id"] for r in cur.fetchall()})


def preview(rows, user):
    if not is_editor(user):
        raise PermissionError("EDITOR only")
    from neon_utils import neon_connection
    with neon_connection() as conn, conn.cursor() as cur:
        return _get_plan(cur, rows)


def apply(rows, expected, user):
    if not is_editor(user):
        raise PermissionError("EDITOR only")
    from neon_utils import neon_connection
    with neon_connection() as conn, conn.cursor() as cur:
        cur.execute("set local lock_timeout = '1s'")
        cur.execute("lock table public.crm_product_options, public.crm_catalog_sheet_bindings in share row exclusive mode")
        if _get_plan(cur, rows) != expected:
            raise ValueError("Catalog changed; preview again")
        count = 0
        for p in expected:
            action = p["action"]
            if action not in {"link", "update", "add"}:
                continue
            product_id = p["id"]
            if action in {"link", "update"}:
                # An empty image cell never removes an existing image.
                cur.execute("""update public.crm_product_options set sku=%s, product_name=%s,
                            image_url=coalesce(%s,image_url), updated_at=now() where id=%s""",
                            (p["sku"], p["product_name"], p["image_url"], product_id))
            else:
                cur.execute("""insert into public.crm_product_options (sku, product_name, image_url, product_group, is_active)
                            values (%s,%s,%s,'',true) returning id""",
                            (p["sku"], p["product_name"], p["image_url"]))
                product_id = cur.fetchone()["id"]
            if action in {"link", "add"}:
                cur.execute("insert into public.crm_catalog_sheet_bindings (source_key,product_id) values (%s,%s)", (p["key"], product_id))
            count += 1
        conn.commit()
        return count
