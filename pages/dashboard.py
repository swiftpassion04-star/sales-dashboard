import hashlib
import html
from datetime import date, datetime, timedelta

import pandas as pd
import streamlit as st

from app_logging import log_exception, user_error_message
from auth_utils import current_user, require_login
from crm_data.common import BANGKOK_TZ, bangkok_today
from crm_theme import render_page_header
from nav_utils import render_sidebar_nav
from neon_utils import (
    clear_cached_data_functions,
    delete_sales_report_records,
    fetch_dashboard_kpis,
    fetch_delete_history,
    fetch_sales_report,
    fetch_sales_report_owner_options,
    fetch_sales_report_rows,
)
from permissions import can_delete_order
from ui.glass_theme import inject_liquid_glass
from ui.perf import perf_trace
from ui.sales_export_ui import (
    DAILY_SALES_COLUMNS,
    render_daily_sales_download,
    render_sales_report_download,
    sales_export_product_name,
    thai_date,
)


st.set_page_config(page_title="Dashboard", layout="wide")


DASHBOARD_AUTO_REFRESH_INTERVAL_SECONDS = 15
DASHBOARD_SALES_TABLE_DISPLAY_LIMIT_OPTIONS = [100, 200, 500, 1000]
DASHBOARD_SALES_TABLE_DEFAULT_DISPLAY_LIMIT = 200
DASHBOARD_DELETE_NOTICE_KEY = "dashboard_delete_notice"
DELETE_HISTORY_LIMIT = 100
DELETE_SOURCE_LABELS = {"pages/dashboard.py": "Dashboard", "pages/customers.py": "หน้าลูกค้า"}
THAI_WEEKDAYS = ("จ.", "อ.", "พ.", "พฤ.", "ศ.", "ส.", "อา.")

SALES_SHEET_CSS = """
<style>
.sales-sheet-grid {
  display: grid;
  grid-template-columns: 52px 84px 132px 120px minmax(300px, 2fr) 96px 112px minmax(160px, 1fr);
  border: 1px solid #d97706;
  border-radius: 10px;
  overflow: hidden;
  background: #fff;
}
.daily-sales-grid {
  grid-template-columns: minmax(130px, 1.2fr) repeat(6, minmax(108px, 1fr));
}
.sales-sheet-total {
  background: #ffe5ce;
  font-weight: 800;
}
.sales-sheet-cell {
  border-right: 1px solid #f59e0b;
  border-bottom: 1px solid #f59e0b;
  min-height: 38px;
  padding: 8px 10px;
  font-size: 13px;
  line-height: 1.35;
  color: #111827;
  display: flex;
  align-items: center;
}
.sales-sheet-head {
  background: #e86a00;
  color: #ffffff;
  font-weight: 800;
  justify-content: center;
}
.sales-sheet-row-highlight {
  background: #fff3b0;
}
.sales-sheet-row-alt {
  background: #fff7ed;
}
.sales-sheet-center {
  justify-content: center;
  text-align: center;
}
.sales-sheet-right {
  justify-content: flex-end;
  text-align: right;
}
.sales-summary-card {
  margin-top: 14px;
  max-width: 460px;
  border: 1px solid #d97706;
  border-radius: 10px;
  overflow: hidden;
  background: #fff7ed;
}
.sales-summary-row {
  display: grid;
  grid-template-columns: 1fr 1fr;
  border-bottom: 1px solid #f59e0b;
}
.sales-summary-row:last-child {
  border-bottom: 0;
}
.sales-summary-label {
  padding: 8px 12px;
  background: #fbbf24;
  font-weight: 800;
}
.sales-summary-value {
  padding: 8px 12px;
  background: #ffedd5;
  font-weight: 800;
  text-align: right;
}
.sales-summary-total .sales-summary-label,
.sales-summary-total .sales-summary-value {
  background: #f97316;
  color: #fff;
}
</style>
"""


def main() -> None:
    with perf_trace("dashboard.page_render"):
        _render_dashboard_page()


def _render_dashboard_page() -> None:
    render_sidebar_nav()
    require_login()
    user = current_user() or {}
    inject_liquid_glass("crm-dashboard-glass")
    render_page_header("Dashboard", "ภาพรวมงาน CRM รายวันสำหรับทีม Telesales", hero=True)
    notice = st.session_state.pop(DASHBOARD_DELETE_NOTICE_KEY, None)
    if notice:
        st.toast(notice)  # Visible from the bottom of the page, where the delete button is.

    control_cols = st.columns([1.2, 1])
    auto_refresh = control_cols[0].toggle(
        "เปิดอัปเดตอัตโนมัติ",
        value=False,
        key="dashboard_auto_refresh",
        help="เปิดเมื่อต้องการให้ยอดและตารางอัปเดตเองทุก 15 วินาที",
    )
    control_cols[0].caption("ปิดไว้เพื่อลดโหลดอัตโนมัติ เปิดเมื่อต้องการติดตามยอดแบบสด")
    if control_cols[1].button("รีเฟรชข้อมูล", key="dashboard_manual_refresh", use_container_width=True):
        clear_cached_data_functions(
            fetch_dashboard_kpis,
            fetch_sales_report,
            fetch_sales_report_rows,
            fetch_sales_report_owner_options,
        )
        st.rerun()

    if auto_refresh:
        render_dashboard_auto_refresh(user)
    else:
        render_dashboard_once(user)


def render_dashboard_live(user: dict, *, auto_refresh: bool) -> None:
    refresh_label = (
        f"อัปเดตอัตโนมัติทุก {DASHBOARD_AUTO_REFRESH_INTERVAL_SECONDS} วินาที"
        if auto_refresh
        else "ปิดการอัปเดตอัตโนมัติ"
    )
    updated_at = st.empty()

    st.markdown('<div class="crm-section-title">สถานะระบบ</div>', unsafe_allow_html=True)
    st.markdown(
        """
<div class="crm-card">
  ข้อมูล CRM หลักอ่าน/เขียนจาก Neon PostgreSQL และ Supabase ใช้เฉพาะ Login/Auth เท่านั้น
</div>
""",
        unsafe_allow_html=True,
    )
    if auto_refresh:
        clear_cached_data_functions(fetch_sales_report)
    fetched_at = render_sales_report(user) or datetime.now(BANGKOK_TZ)
    updated_at.caption(f"{refresh_label} · อัปเดตล่าสุด: {fetched_at:%H:%M:%S} น.")


@st.fragment(run_every=DASHBOARD_AUTO_REFRESH_INTERVAL_SECONDS)
def render_dashboard_auto_refresh(user: dict) -> None:
    render_dashboard_live(user, auto_refresh=True)


@st.fragment
def render_dashboard_once(user: dict) -> None:
    render_dashboard_live(user, auto_refresh=False)


def render_sales_report(user: dict) -> datetime | None:
    """Render the report and return when its data was read, if it was."""
    st.markdown('<div class="crm-section-title">📊 รายงานยอดขาย</div>', unsafe_allow_html=True)
    range_col, owner_col = st.columns([1, 1])
    range_label = range_col.selectbox(
        "ช่วงเวลา",
        ["วันนี้", "เลือกวันเดียว", "เลือกช่วงวันที่", "เมื่อวาน", "7 วัน", "30 วัน", "เดือนนี้"],
        key="dashboard_sales_range",
    )
    start_date, end_date = resolve_sales_range(range_label)
    if range_label == "เลือกวันเดียว":
        selected_date = st.date_input(
            "เลือกวันที่", value=bangkok_today(), format="DD/MM/YYYY", key="dashboard_sales_single_date"
        )
        start_date = selected_date
        end_date = selected_date
    elif range_label == "เลือกช่วงวันที่":
        custom_cols = st.columns(2)
        start_date = custom_cols[0].date_input(
            "ตั้งแต่วันที่", value=bangkok_today(), format="DD/MM/YYYY", key="dashboard_sales_start"
        )
        end_date = custom_cols[1].date_input(
            "ถึงวันที่", value=bangkok_today(), format="DD/MM/YYYY", key="dashboard_sales_end"
        )
        if start_date > end_date:
            st.warning("วันที่เริ่มต้นต้องไม่มากกว่าวันที่สิ้นสุด")
            return None

    owner_filter = "ทั้งหมด"
    if (user or {}).get("role") in {"ADMIN", "EDITOR"}:
        owner_options = ["ทั้งหมด", *fetch_sales_report_owner_options(user)]
        owner_filter = owner_col.selectbox("ผู้ดูแล", owner_options, key="dashboard_sales_owner")
    else:
        owner_col.caption("รายงานนี้แสดงเฉพาะข้อมูลของคุณ")

    with st.spinner("กำลังโหลดรายงานยอดขายจาก Neon..."):
        with perf_trace("dashboard.fetch_table_report_data", role=user.get("role")):
            report = fetch_sales_report(user, start_date, end_date, owner_filter)
    if not report.get("ready"):
        st.warning(
            "ยังใช้งานรายงานยอดขายไม่ได้ กรุณารัน migration "
            "`202606060001_add_sales_report_fields.sql` ใน Neon ก่อน"
        )
        return None

    rows = report.get("rows") or []
    summary = report["summary"]
    new_order = summary.get("NEW_ORDER", {})
    upsell = summary.get("UPSELL", {})
    total = summary.get("TOTAL", {})

    st.markdown("##### NEW ORDER")
    cols = st.columns(3)
    cols[0].metric("ยอดขาย NEW ORDER", format_money(new_order.get("sales_amount")))
    cols[1].metric("จำนวนออเดอร์ NEW ORDER", f"{int(new_order.get('order_count') or 0):,}")
    cols[2].metric("ค่าเฉลี่ยต่อออเดอร์", format_money(new_order.get("aov")))

    st.markdown("##### UPSELL")
    cols = st.columns(3)
    cols[0].metric("ยอดขาย UPSELL", format_money(upsell.get("sales_amount")))
    cols[1].metric("จำนวนออเดอร์ UPSELL", f"{int(upsell.get('order_count') or 0):,}")
    cols[2].metric("ค่าเฉลี่ยต่อออเดอร์", format_money(upsell.get("aov")))

    st.markdown("##### รวม")
    cols = st.columns(3)
    cols[0].metric("ยอดขายรวม", format_money(total.get("sales_amount")))
    cols[1].metric("จำนวนออเดอร์รวม", f"{int(total.get('order_count') or 0):,}")
    cols[2].metric("AOV", format_money(total.get("aov")))

    render_daily_sales_table(report.get("daily") or [], total, start_date=start_date, end_date=end_date)
    render_sales_order_table(
        rows,
        total.get("sales_amount"),
        total.get("order_count"),
        user,
        start_date=start_date,
        end_date=end_date,
    )
    render_delete_history(user)
    return report.get("fetched_at")


def render_daily_sales_table(daily: list[dict], total: dict, *, start_date: date, end_date: date) -> None:
    if not daily:
        return
    st.markdown("##### ยอดขายรายวัน")
    st.caption("วันล่าสุดอยู่บนสุด วันที่ไม่มียอดขายจะไม่แสดง")
    inject_sales_sheet_css()
    parts = ['<div class="sales-sheet-grid daily-sales-grid">']
    for label in ("วันที่", *DAILY_SALES_COLUMNS.values()):
        parts.append(f'<div class="sales-sheet-cell sales-sheet-head">{html.escape(label)}</div>')

    def add_row(first_cell: str, row: dict, row_class: str) -> None:
        parts.append(f'<div class="sales-sheet-cell {row_class}">{html.escape(first_cell)}</div>')
        for key in DAILY_SALES_COLUMNS:
            value = f"{int(row[key]):,}" if key == "order_count" else format_money(row[key])
            parts.append(f'<div class="sales-sheet-cell sales-sheet-right {row_class}">{value}</div>')

    for index, day in enumerate(daily, start=1):
        weekday = THAI_WEEKDAYS[day["sales_date"].weekday()]
        add_row(f"{weekday} {thai_date(day['sales_date'])}", day, "sales-sheet-row-alt" if index % 2 == 0 else "")
    add_row("รวม", daily_sales_total(daily, total), "sales-sheet-total")
    parts.append("</div>")
    st.markdown("".join(parts), unsafe_allow_html=True)
    render_daily_sales_download(daily, daily_sales_total(daily, total), start_date=start_date, end_date=end_date)


def daily_sales_total(daily: list[dict], total: dict) -> dict:
    """The total row: per-type sums, with the same overall figures as the cards above."""
    row = {key: sum(day[key] for day in daily) for key in DAILY_SALES_COLUMNS}
    row["order_count"] = int(total.get("order_count") or 0)
    row["sales_amount"] = float(total.get("sales_amount") or 0)
    return row


def inject_sales_sheet_css() -> None:
    st.markdown(SALES_SHEET_CSS, unsafe_allow_html=True)


def render_sales_order_table(
    rows: list[dict],
    total_amount,
    total_orders,
    user: dict | None,
    *,
    start_date: date | None = None,
    end_date: date | None = None,
) -> None:
    st.markdown("##### ตารางรายการขาย")
    if not rows:
        st.info("ยังไม่มีรายการ NEW_ORDER / UPSELL ในช่วงเวลานี้")
        return
    display_limit = st.selectbox(
        "จำนวนแถวที่แสดง",
        DASHBOARD_SALES_TABLE_DISPLAY_LIMIT_OPTIONS,
        index=DASHBOARD_SALES_TABLE_DISPLAY_LIMIT_OPTIONS.index(DASHBOARD_SALES_TABLE_DEFAULT_DISPLAY_LIMIT),
        key="dashboard_sales_table_display_limit",
    )
    display_rows = rows[:display_limit]
    st.caption(f"แสดง {len(display_rows):,} จากทั้งหมด {len(rows):,} รายการ")
    if len(rows) >= 1000:
        st.caption("ตารางแสดงรายละเอียดได้สูงสุด 1,000 แถว ส่วนยอดสรุปด้านบนคิดจากทุกรายการที่ตรงตัวกรอง")
    inject_sales_sheet_css()
    header = ["ลำดับ", "เวลา", "ประเภทคำสั่งซื้อ", "เลขคำสั่งซื้อ", "ชื่อสินค้า", "จำนวนชิ้น", "ราคาอัพ", "พนักงานที่สร้าง"]
    html_parts = ['<div class="sales-sheet-grid">']
    for label in header:
        html_parts.append(f'<div class="sales-sheet-cell sales-sheet-head">{html.escape(label)}</div>')
    for index, row in enumerate(display_rows, start=1):
        sale_type = str(row.get("sale_type") or "").strip()
        row_class = (
            "sales-sheet-row-highlight"
            if sale_type in {"⭐NEW_ORDER", "⭐UPSELL"}
            else "sales-sheet-row-alt" if index % 2 == 0 else ""
        )
        product = " ".join(part for part in [str(row.get("sku") or "").strip(), str(row.get("product_name") or "").strip()] if part)
        cells = [
            (str(index), "sales-sheet-center"),
            (f"{row.get('sale_time') or '-'} น.", "sales-sheet-center"),
            (sale_type or "-", "sales-sheet-center"),
            (str(row.get("order_id") or "-"), "sales-sheet-center"),
            (product or "-", ""),
            (str(int(row.get("quantity") or 0)), "sales-sheet-center"),
            (format_money(row.get("amount")), "sales-sheet-right"),
            (str(row.get("created_staff") or ""), ""),
        ]
        for value, extra_class in cells:
            classes = " ".join(part for part in ["sales-sheet-cell", row_class, extra_class] if part)
            html_parts.append(f'<div class="{classes}">{html.escape(value)}</div>')
    html_parts.append("</div>")
    st.markdown("".join(html_parts), unsafe_allow_html=True)
    # Exports exactly `display_rows` -- the rows rendered above, after the
    # "จำนวนแถวที่แสดง" limit; only EDITOR may export the extra phone column.
    render_sales_report_download(display_rows, start_date=start_date, end_date=end_date, user=user)
    render_sales_delete_controls(rows, user)
    st.markdown(
        f"""
<div class="sales-summary-card">
  <div class="sales-summary-row"><div class="sales-summary-label">จำนวนออเดอร์</div><div class="sales-summary-value">{int(total_orders or 0):,}</div></div>
  <div class="sales-summary-row sales-summary-total"><div class="sales-summary-label">ยอดขายทั้งหมด</div><div class="sales-summary-value">{format_money(total_amount)}</div></div>
</div>
""",
        unsafe_allow_html=True,
    )


def _digest(record_ids: list[str]) -> str:
    return hashlib.sha256("|".join(record_ids).encode("utf-8")).hexdigest()[:16]


@st.fragment
def render_sales_delete_controls(rows: list[dict], user: dict | None) -> None:
    if not can_delete_order(user):
        return

    deletable: list[tuple[dict, list[str]]] = []
    table: list[dict] = []
    for index, row in enumerate(rows, start=1):
        record_ids = row.get("record_ids") or []
        if isinstance(record_ids, str):
            record_ids = [record_ids]
        record_ids = [str(record_id) for record_id in record_ids if str(record_id or "").strip()]
        if not record_ids or not row.get("can_delete"):
            continue
        deletable.append((row, record_ids))
        table.append(
            {
                "ลำดับ": index,
                "เวลา": str(row.get("sale_time") or "-"),
                "เลขคำสั่งซื้อ": str(row.get("order_id") or "-"),
                "ชื่อสินค้า": sales_export_product_name(row) or "-",
                "จำนวนชิ้น": int(row.get("quantity") or 0),
                "ราคาอัพ": float(row.get("amount") or 0),
                "พนักงานที่สร้าง": str(row.get("created_staff") or ""),
            }
        )
    if not deletable:
        return

    with st.expander("🗑️ เลือกลบรายการ"):
        st.caption("ติ๊กช่องหน้ารายการที่ต้องการลบ เลือกได้หลายรายการ ลำดับตรงกับตารางด้านบน")
        # A selection is a list of row positions. Tying the key to the exact rows
        # drops it when they change, so a position can never point at another order.
        rows_key = _digest([record_id for _, record_ids in deletable for record_id in record_ids])
        event = st.dataframe(
            pd.DataFrame(table),
            hide_index=True,
            use_container_width=True,
            on_select="rerun",
            selection_mode="multi-row",
            column_config={"ราคาอัพ": st.column_config.NumberColumn(format="%.2f")},
            key=f"dashboard_delete_rows_{rows_key}",
        )
        picked = [deletable[position] for position in event.selection.rows if position < len(deletable)]
        if not picked:
            return

        selected_ids = [record_id for _, record_ids in picked for record_id in record_ids]
        order_ids = list(dict.fromkeys(str(row.get("order_id") or "-") for row, _ in picked))
        amount = sum(float(row.get("amount") or 0) for row, _ in picked)
        st.warning(
            f"เลือกไว้ {len(picked):,} รายการ รวม {format_money(amount)} บาท "
            f"(เลขคำสั่งซื้อ {', '.join(order_ids)}) ลบแล้วไม่มีปุ่มกู้คืน แต่ดูย้อนหลังได้ในประวัติการลบ"
        )
        # Keyed to the selection: changing it asks for the confirmation again.
        confirm = st.checkbox(
            "ยืนยันว่าต้องการลบรายการที่เลือกแบบถาวร",
            key=f"dashboard_delete_confirm_{_digest(selected_ids)}",
        )
        if st.button(
            f"ลบ {len(picked):,} รายการ",
            key="dashboard_delete_order_button",
            disabled=not confirm,
            type="secondary",
        ):
            delete_selected_orders(selected_ids, len(picked), user)


def delete_selected_orders(selected_ids: list[str], picked_count: int, user: dict | None) -> None:
    meta = {"action": "delete", "count": len(selected_ids), "role": (user or {}).get("role")}
    try:
        with perf_trace("dashboard.confirmed_delete", **meta):
            deleted = delete_sales_report_records(selected_ids, user)
    except Exception as exc:
        reference = log_exception(
            "dashboard_delete_failed",
            exc,
            safe_metadata_values={"page": "dashboard", "action": "delete", "outcome": "failure"},
        )
        st.error(f"ลบไม่สำเร็จ {user_error_message(reference)}")
        return
    with perf_trace("dashboard.clear_caches", action="delete"):
        clear_cached_data_functions(fetch_dashboard_kpis, fetch_sales_report, fetch_sales_report_rows)
    if deleted:
        st.session_state[DASHBOARD_DELETE_NOTICE_KEY] = f"ลบแล้ว {picked_count:,} รายการ"
    else:
        st.session_state[DASHBOARD_DELETE_NOTICE_KEY] = "ไม่มีรายการถูกลบ รายการที่เลือกอาจถูกลบไปก่อนแล้ว"
    with perf_trace("dashboard.rerun", action="delete"):
        st.rerun()


@st.fragment
def render_delete_history(user: dict | None) -> None:
    if not can_delete_order(user):
        return
    # Off by default, so opening the dashboard does not wait for this query.
    if not st.toggle("🕘 แสดงประวัติการลบ", key="dashboard_show_delete_history"):
        return
    try:
        lines = fetch_delete_history(user, DELETE_HISTORY_LIMIT)
    except Exception as exc:
        reference = log_exception(
            "dashboard_delete_history_failed",
            exc,
            safe_metadata_values={"page": "dashboard", "action": "read", "outcome": "failure"},
        )
        st.error(f"โหลดประวัติการลบไม่สำเร็จ {user_error_message(reference)}")
        return
    if not lines:
        st.info("ยังไม่มีประวัติการลบ")
        return
    st.caption(f"รายการที่ถูกลบล่าสุด ไม่เกิน {DELETE_HISTORY_LIMIT} รายการ ไม่ขึ้นกับช่วงวันที่ที่เลือกด้านบน")
    st.dataframe(
        pd.DataFrame(
            {
                "วันที่ลบ": f"{thai_date(line['deleted_at'])} {line['deleted_at']:%H:%M}",
                "ผู้ลบ": line["deleted_by"] or "-",
                "เลขคำสั่งซื้อ": line["order_id"] or "-",
                "ชื่อสินค้า": sales_export_product_name(line) or "-",
                "จำนวนชิ้น": float(line["quantity"] or 0),
                "ราคาอัพ": float(line["amount"] or 0),
                "ผู้ดูแล": line["owner"] or "-",
                "ลบจาก": DELETE_SOURCE_LABELS.get(line["source_page"], "ฐานข้อมูล"),
            }
            for line in lines
        ),
        hide_index=True,
        use_container_width=True,
        column_config={
            "จำนวนชิ้น": st.column_config.NumberColumn(format="%d"),
            "ราคาอัพ": st.column_config.NumberColumn(format="%.2f"),
        },
        key="dashboard_delete_history",
    )


def resolve_sales_range(label: str) -> tuple[date, date]:
    today = bangkok_today()
    if label == "เมื่อวาน":
        yesterday = today - timedelta(days=1)
        return yesterday, yesterday
    if label == "7 วัน":
        return today - timedelta(days=6), today
    if label == "30 วัน":
        return today - timedelta(days=29), today
    if label == "เดือนนี้":
        return today.replace(day=1), today
    return today, today


def format_money(value) -> str:
    return f"{float(value or 0):,.2f}"


main()
