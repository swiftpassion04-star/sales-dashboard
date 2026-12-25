"""XLSX export for the Dashboard "ตารางรายการขาย" table.

Mirrors the shape of ui/customer_export_ui.py (pandas + openpyxl into a
BytesIO, handed to st.download_button).

Kept in its own module rather than inside pages/dashboard.py because that
page calls main() at import time, so nothing in it can be imported by a
test without running the whole page against a live database.

Export scope: exactly the rows the table is currently showing, i.e. after
the "จำนวนแถวที่แสดง" limit has been applied -- what you see is what you
download. No new database query is issued; the rows already fetched for
the table are reused.

Values are written as real types rather than the table's display strings
so the sheet is usable: ลำดับ/จำนวนชิ้น as int, ราคาอัพ as float (so Excel
can sum it), and the time without its " น." suffix. Empty text cells are
left blank instead of the table's "-" placeholder. The optional customer phone
is an export-only column for users with the existing customer export permission.
"""

from datetime import date, datetime
from io import BytesIO
import re

import pandas as pd
import streamlit as st

from crm_data.common import BANGKOK_TZ
from permissions import can_export_customers


SALES_EXPORT_HEADERS = [
    "ลำดับ",
    "เวลา",
    "ประเภทคำสั่งซื้อ",
    "เลขคำสั่งซื้อ",
    "ชื่อสินค้า",
    "จำนวนชิ้น",
    "ราคาอัพ",
    "พนักงานที่สร้าง",
]

# Daily table columns after วันที่, on the page and in its file: key -> header.
DAILY_SALES_COLUMNS = {
    "NEW_ORDER": "NEW ORDER",
    "⭐NEW_ORDER": "⭐NEW ORDER",
    "UPSELL": "UPSELL",
    "⭐UPSELL": "⭐UPSELL",
    "order_count": "จำนวนออเดอร์",
    "sales_amount": "ยอดขายรวม",
}


def thai_date(value: date) -> str:
    """วว/ดด/ปปปป in พ.ศ., the way the office reads a date."""
    return f"{value.day:02d}/{value.month:02d}/{value.year + 543}"


def _text(value) -> str:
    return str(value or "").strip()


def sales_export_product_name(row: dict) -> str:
    """`sku` + `product_name`, matching how the table builds that column."""
    parts = [_text(row.get("sku")), _text(row.get("product_name"))]
    return " ".join(part for part in parts if part)


def _int(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _float(value) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def build_sales_export_rows(display_rows: list[dict]) -> list[dict]:
    """One dict per visible table row, keyed by the Thai column headers.

    `ลำดับ` is the table's 1-based position, so the sheet keeps the same
    ordering the user is looking at.
    """
    exported = []
    for index, row in enumerate(display_rows or [], start=1):
        exported.append(
            {
                "ลำดับ": index,
                "เวลา": _text(row.get("sale_time")),
                "ประเภทคำสั่งซื้อ": _text(row.get("sale_type")),
                "เลขคำสั่งซื้อ": _text(row.get("order_id")),
                "ชื่อสินค้า": sales_export_product_name(row),
                "จำนวนชิ้น": _int(row.get("quantity")),
                "ราคาอัพ": _float(row.get("amount")),
                "พนักงานที่สร้าง": _text(row.get("created_staff")),
            }
        )
    return exported


def build_sales_export_xlsx(display_rows: list[dict], *, include_phone: bool = False) -> bytes:
    df = pd.DataFrame(build_sales_export_rows(display_rows), columns=SALES_EXPORT_HEADERS)
    if include_phone:
        phones = [_text(row.get("order_phone")) for row in (display_rows or [])]
        # The app's phone fields store one validated Thai number each. An invalid
        # legacy value stays blank rather than being guessed or written as a formula.
        df["เบอร์โทร"] = [phone if re.fullmatch(r"0[0-9]{9}", phone) else "" for phone in phones]
    buffer = BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        df.to_excel(writer, index=False, sheet_name="sales_report")
        if include_phone:
            sheet = writer.sheets["sales_report"]
            phone_column = len(SALES_EXPORT_HEADERS) + 1
            for index in range(2, len(df) + 2):
                sheet.cell(row=index, column=phone_column).number_format = "@"
    return buffer.getvalue()


def build_daily_sales_xlsx(daily: list[dict], total: dict) -> bytes:
    """The daily table as shown, ending with its total row."""
    lines = [{"วันที่": thai_date(day["sales_date"]), **_daily_cells(day)} for day in daily]
    lines.append({"วันที่": "รวม", **_daily_cells(total)})
    buffer = BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        pd.DataFrame(lines).to_excel(writer, index=False, sheet_name="daily_sales")
    return buffer.getvalue()


def _daily_cells(row: dict) -> dict:
    return {
        header: _int(row.get(key)) if key == "order_count" else _float(row.get(key))
        for key, header in DAILY_SALES_COLUMNS.items()
    }


def build_sales_export_filename(
    start_date: date | None, end_date: date | None, *, prefix: str = "crm_sales_report"
) -> str:
    stamp = datetime.now(BANGKOK_TZ).strftime("%Y%m%d_%H%M")
    if start_date and end_date:
        return f"{prefix}_{start_date:%Y%m%d}_{end_date:%Y%m%d}_{stamp}.xlsx"
    return f"{prefix}_{stamp}.xlsx"


def _render_xlsx_download(label: str, build, *, file_name: str, key: str) -> None:
    """One-click xlsx button that builds the file on click where Streamlit can.

    Deferred data needs Streamlit 1.52+; older installations within the
    project's supported range build it up front as before.
    """
    version = re.match(r"^(\d+)\.(\d+)", st.__version__)
    deferred = version is not None and tuple(map(int, version.groups())) >= (1, 52)
    st.download_button(
        label,
        data=build if deferred else build(),
        file_name=file_name,
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        key=key,
        **({"on_click": "ignore"} if deferred else {}),
    )


def render_daily_sales_download(
    daily: list[dict], total: dict, *, start_date: date | None = None, end_date: date | None = None
) -> None:
    if not daily:
        return
    snapshot, total = [dict(day) for day in daily], dict(total)
    _render_xlsx_download(
        f"⬇️ ดาวน์โหลดยอดขายรายวัน (.xlsx) — {len(daily):,} วัน",
        lambda: build_daily_sales_xlsx(snapshot, total),
        file_name=build_sales_export_filename(start_date, end_date, prefix="crm_daily_sales"),
        key="dashboard_daily_sales_xlsx",
    )


def render_sales_report_download(
    display_rows: list[dict],
    *,
    start_date: date | None = None,
    end_date: date | None = None,
    key: str = "dashboard_sales_report_xlsx",
    user: dict | None = None,
) -> None:
    """Download button for the rows currently shown in the table."""
    if not display_rows:
        return
    export_options = {"include_phone": True} if can_export_customers(user) else {}
    snapshot = [dict(row) for row in display_rows]
    _render_xlsx_download(
        f"⬇️ ดาวน์โหลดตารางนี้ (.xlsx) — {len(display_rows):,} รายการ",
        lambda: build_sales_export_xlsx(snapshot, **export_options),
        file_name=build_sales_export_filename(start_date, end_date),
        key=key,
    )
