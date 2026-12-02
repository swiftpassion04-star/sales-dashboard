from __future__ import annotations

from datetime import date, datetime, timedelta
from io import BytesIO

import pandas as pd
import streamlit as st

from neon_utils import fetch_customer_export_rows, normalize_followup_priority, team_display_label
from permissions import can_export_customers


EXPORT_MODE_ALL_ROWS = "คำสั่งซื้อทั้งหมด"
EXPORT_MODE_LATEST_OWNER = "ผู้ดูแลล่าสุดต่อเบอร์"
EXPORT_MODE_OPTIONS = [EXPORT_MODE_ALL_ROWS, EXPORT_MODE_LATEST_OWNER]
EXPORT_PERIOD_OPTIONS = ["ทั้งหมด", "รายวัน", "รายเดือน", "กำหนดช่วงวันที่"]
CRM_EXPORT_HEADERS = [
    "วันที่สั่งซื้อ",
    "เลขคำสั่งซื้อ",
    "ช่องทางขาย",
    "SKU",
    "สินค้า",
    "จำนวน",
    "ราคา",
    "วิธีการชำระ",
    "ขนส่ง",
    "หมายเลขพัสดุ",
    "URL",
    "ชื่อลูกค้า",
    "เบอร์โทร",
    "เบอร์สำรอง",
    "ที่อยู่จัดส่ง",
    "ตำบล",
    "อำเภอ",
    "จังหวัด",
    "รหัสไปรษณีย์",
    "พนักงานเปิดบิล",
    "พนักงานอัพเซลล์",
    "พนักงานดูแล",
    "ทีม",
    "ความสำคัญ",
    "วันนัดติดตาม",
    "โน้ตติดตาม",
]
CRM_LATEST_OWNER_HEADER = "ผู้ดูแลล่าสุด"
UNASSIGNED_OWNER_LABEL = "ไม่มีผู้ดูแล"

# พ.ศ. = ค.ศ. + 543. Written as text in วว/ดด/ปปปป, which is how the office
# reads a date -- Excel then sorts this column as text, not by date.
BUDDHIST_YEAR_OFFSET = 543


def followup_date_display(value) -> str:
    """A follow-up appointment date as วว/ดด/ปปปป in พ.ศ., or blank."""
    if value in (None, ""):
        return ""
    if isinstance(value, datetime):
        value = value.date()
    if not isinstance(value, date):
        text = str(value).strip()
        if not text:
            return ""
        try:
            value = date.fromisoformat(text[:10])
        except ValueError:
            return text
    return f"{value.day:02d}/{value.month:02d}/{value.year + BUDDHIST_YEAR_OFFSET}"


def render_customer_export_panel(
    filters: dict[str, str] | None,
    user: dict | None,
    *,
    form_key: str = "customer_xlsx_export",
    state_prefix: str = "customers_export",
    allow_latest_owner_mode: bool = False,
) -> None:
    if not can_export_customers(user):
        return

    st.markdown("#### ดาวน์โหลดข้อมูลลูกค้า (.xlsx)")
    with st.form(form_key):
        period_col, date_col = st.columns([1, 2])
        period = period_col.selectbox("ช่วงข้อมูล", EXPORT_PERIOD_OPTIONS, key=f"{state_prefix}_period")
        start_date, end_date = resolve_export_dates(period, date_col, state_prefix)
        export_mode = EXPORT_MODE_ALL_ROWS
        if allow_latest_owner_mode:
            export_mode = st.selectbox("รูปแบบไฟล์", EXPORT_MODE_OPTIONS, key=f"{state_prefix}_mode")
        prepared = st.form_submit_button("เตรียมไฟล์ดาวน์โหลด", use_container_width=True)

    if prepared:
        try:
            latest_owner_only = export_mode == EXPORT_MODE_LATEST_OWNER
            rows = fetch_customer_export_rows(
                filters or {},
                user,
                start_date=start_date,
                end_date=end_date,
                latest_owner_only=latest_owner_only,
            )
            st.session_state[f"{state_prefix}_xlsx"] = build_customer_export_xlsx(
                rows,
                include_latest_owner=latest_owner_only,
            )
            st.session_state[f"{state_prefix}_count"] = len(rows)
            st.session_state[f"{state_prefix}_name"] = build_export_filename(
                start_date,
                end_date,
                latest_owner_only=latest_owner_only,
            )
        except Exception as exc:
            st.error(f"เตรียมไฟล์ดาวน์โหลดไม่สำเร็จ: {exc}")
            return

    xlsx_data = st.session_state.get(f"{state_prefix}_xlsx")
    if xlsx_data:
        count = int(st.session_state.get(f"{state_prefix}_count") or 0)
        file_name = clean(st.session_state.get(f"{state_prefix}_name")) or "crm_customers_export.xlsx"
        st.success(f"เตรียมไฟล์แล้ว {count:,} แถว")
        st.download_button(
            "ดาวน์โหลด .xlsx",
            data=xlsx_data,
            file_name=file_name,
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            use_container_width=True,
            key=f"{state_prefix}_download_button",
        )


def resolve_export_dates(period: str, container, state_prefix: str) -> tuple[date | None, date | None]:
    today = date.today()
    if period == "ทั้งหมด":
        container.info("ดาวน์โหลดข้อมูลทั้งหมดตามตัวกรองปัจจุบัน")
        return None, None
    if period == "รายวัน":
        selected = container.date_input("เลือกวันที่สร้าง", value=today, key=f"{state_prefix}_day")
        return selected, selected
    if period == "รายเดือน":
        selected = container.date_input("เลือกเดือน", value=today.replace(day=1), key=f"{state_prefix}_month")
        start = selected.replace(day=1)
        next_month = start.replace(year=start.year + 1, month=1) if start.month == 12 else start.replace(month=start.month + 1)
        return start, next_month - timedelta(days=1)

    selected_range = container.date_input(
        "เลือกช่วงวันที่สร้าง",
        value=(today, today),
        key=f"{state_prefix}_range",
    )
    if isinstance(selected_range, tuple) and len(selected_range) == 2:
        start, end = selected_range
        return start, end
    return today, today


def build_export_filename(
    start_date: date | None,
    end_date: date | None,
    *,
    latest_owner_only: bool = False,
) -> str:
    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    prefix = "crm_latest_owner" if latest_owner_only else "crm_customers"
    if start_date and end_date:
        return f"{prefix}_{start_date:%Y%m%d}_{end_date:%Y%m%d}_{stamp}.xlsx"
    return f"{prefix}_all_{stamp}.xlsx"


def build_customer_export_xlsx(rows: list[dict], *, include_latest_owner: bool = False) -> bytes:
    headers = [*CRM_EXPORT_HEADERS]
    if include_latest_owner:
        headers.append(CRM_LATEST_OWNER_HEADER)
    table = [customer_export_row(row, include_latest_owner=include_latest_owner) for row in rows]
    df = pd.DataFrame(table, columns=headers)
    buffer = BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        df.to_excel(writer, index=False, sheet_name="customers")
    return buffer.getvalue()


def assigned_owner_name(value) -> str:
    name = clean(value)
    return "" if name == UNASSIGNED_OWNER_LABEL else name


def customer_export_owner(row: dict, raw: dict) -> str:
    # An explicitly empty owner is a release, not a missing import column.
    for field in ("owner", "latest_owner"):
        if field in row:
            return assigned_owner_name(row[field])
    return assigned_owner_name(clean(raw.get("พนักงานดูแล")) or raw.get("ผู้ดูแล"))


def customer_export_row(row: dict, *, include_latest_owner: bool = False) -> dict:
    raw = row.get("raw_data") or {}
    if not isinstance(raw, dict):
        raw = {}

    def pick(field: str, *raw_keys: str) -> str:
        value = clean(row.get(field))
        if value:
            return value
        for key in raw_keys:
            value = clean(raw.get(key))
            if value:
                return value
        return ""

    price = pick("amount", "ราคา", "ยอดขาย", "ยอดขายรวม")
    if not price:
        price = pick("total_amount", "ราคา", "ยอดขาย", "ยอดขายรวม")

    export_row = {
        "วันที่สั่งซื้อ": pick("order_date", "วันที่สั่งซื้อ", "วันที่"),
        "เลขคำสั่งซื้อ": pick("order_id", "เลขคำสั่งซื้อ", "เลขออเดอร์"),
        "ช่องทางขาย": pick("sales_channel", "ช่องทางขาย", "ช่องทาง"),
        "SKU": pick("sku", "SKU"),
        "สินค้า": pick("product_name", "สินค้า", "ชื่อสินค้า"),
        "จำนวน": pick("quantity", "จำนวน", "qty"),
        "ราคา": price,
        "วิธีการชำระ": pick("payment_method", "วิธีการชำระ", "วิธีชำระ"),
        "ขนส่ง": pick("carrier", "ขนส่ง", "บริษัทขนส่ง"),
        "หมายเลขพัสดุ": pick("tracking_no", "หมายเลขพัสดุ", "เลขพัสดุ"),
        "URL": pick("url", "URL", "ลิงก์"),
        "ชื่อลูกค้า": pick("customer_name", "ชื่อลูกค้า", "ลูกค้า"),
        "เบอร์โทร": pick("phone1", "เบอร์โทร", "เบอร์โทรติดต่อ"),
        "เบอร์สำรอง": pick("phone2", "เบอร์สำรอง", "เบอร์โทรสำรอง"),
        "ที่อยู่จัดส่ง": pick("address", "ที่อยู่จัดส่ง", "ที่อยู่"),
        "ตำบล": pick("subdistrict", "ตำบล", "แขวง"),
        "อำเภอ": pick("city", "อำเภอ", "เขต", "เมือง"),
        "จังหวัด": pick("province", "จังหวัด"),
        "รหัสไปรษณีย์": pick("postal_code", "รหัสไปรษณีย์", "postcode"),
        "พนักงานเปิดบิล": pick("billing_staff", "พนักงานเปิดบิล", "ผู้ขาย"),
        "พนักงานอัพเซลล์": pick("upsell_staff", "พนักงานอัพเซลล์", "พนักงาน UPSELL"),
        "พนักงานดูแล": customer_export_owner(row, raw),
        # The team that owns this order row: its staff_code resolved through
        # crm_user_roles, else whoever uploaded it -- the same rule behind the
        # customer directory's team column.
        "ทีม": team_display_label(row.get("team_code")),
        # The customer's priority -- the highest level in the whole follow-up
        # history of every phone_key sharing a phone number with them
        # (neon_utils.CUSTOMER_PRIORITY_LEVELS) -- on every order row of that
        # customer. With no level anywhere it reads "NEW".
        "ความสำคัญ": normalize_followup_priority(row.get("priority")),
        # From the customer's most recently updated follow-up record, so both
        # read together: the note explains the date next to it.
        "วันนัดติดตาม": followup_date_display(row.get("followup_date")),
        "โน้ตติดตาม": clean(row.get("followup_note")),
    }
    if include_latest_owner:
        export_row[CRM_LATEST_OWNER_HEADER] = assigned_owner_name(row.get("latest_owner", export_row["พนักงานดูแล"]))
    return export_row


def clean(value) -> str:
    return str(value or "").strip()
