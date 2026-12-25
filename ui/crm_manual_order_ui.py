"""Separate CRM order entry: no contact reads until an explicit phone lookup."""
from datetime import datetime
import streamlit as st

from app_logging import log_exception, user_error_message
from crm_data.common import BANGKOK_TZ
import neon_utils as neon
from ui.manual_order_ui import filter_product_selector_options, parse_required_price_input
from ui.order_alert_popup import show_order_alert, show_order_failure
from ui.order_number_warning import order_number_needs_confirmation, render_order_number_confirmation
from ui.perf import perf_trace

PREFIX = "crm_new_order_"
NO_CUSTOMER = "ไม่พบรายการที่บัญชีนี้เลือกได้"
CONTACT_LABELS = (
    ("customer_name", "ชื่อลูกค้า"),
    ("phone1", "เบอร์โทร"),
    ("phone2", "เบอร์สำรอง"),
    ("url", "URL"),
    ("address", "ที่อยู่"),
)


def _reset_sale_draft():
    for key in list(st.session_state):
        if key.startswith(PREFIX + "sale_"):
            del st.session_state[key]


def close_crm_order():
    for key in list(st.session_state):
        if key.startswith(PREFIX):
            del st.session_state[key]
    st.session_state["crm_manual_order_dialog_open"] = False


def _change_customer():
    for key in ("selected", "candidate", "searched"):
        st.session_state.pop(PREFIX + key, None)
    _reset_sale_draft()


def _lookup_customer(user: dict):
    with st.form(PREFIX + "lookup"):
        entered = st.text_input("เบอร์โทรลูกค้า (หลักหรือสำรอง)", max_chars=24, key=PREFIX + "lookup_phone")
        submitted = st.form_submit_button("ค้นหาลูกค้า")
    if submitted:
        st.session_state.pop(PREFIX + "candidate", None)
        st.session_state[PREFIX + "searched"] = False
        phone = neon.normalize_phone(entered)
        if not phone.isascii() or neon.validate_phone_pair(phone, ""):
            st.warning("กรุณากรอกเบอร์โทรให้ครบ 10 หลัก")
            show_order_alert("ข้อมูลยังไม่ครบหรือไม่ถูกต้อง", ["กรุณากรอกเบอร์โทรให้ครบ 10 หลัก"], note="")
            return {}
        try:
            with st.spinner("กำลังค้นหาลูกค้า..."):
                with perf_trace("crm_manual_order.lookup", role=user.get("role")):
                    candidate = neon.lookup_crm_order_customer(phone, user)
        except Exception as exc:
            reference = log_exception(
                "crm_manual_order_lookup_failed", exc,
                safe_metadata_values={"page": "manual_order", "action": "lookup_customer", "outcome": "failure"},
            )
            st.error(user_error_message(reference))
            show_order_failure("ค้นหาลูกค้าไม่สำเร็จ", reference)
            return {}
        st.session_state[PREFIX + "searched"] = True
        if candidate:
            st.session_state[PREFIX + "candidate"] = {**candidate, "lookup_phone": phone}
        else:
            show_order_alert(
                "เพิ่มคำสั่งซื้อให้เบอร์นี้ไม่ได้", [NO_CUSTOMER],
                "เบอร์นี้อาจยังไม่มีในระบบ หรือมีพนักงานอื่นดูแลอยู่",
            )

    if candidate := st.session_state.get(PREFIX + "candidate"):
        st.text(f"{candidate['customer_name']} · {candidate['lookup_phone']}")
        if st.button("ใช้ข้อมูลลูกค้านี้", key=PREFIX + "pick_customer"):
            st.session_state[PREFIX + "selected"] = candidate
            st.session_state.pop(PREFIX + "candidate", None)
            return candidate
    elif st.session_state.get(PREFIX + "searched"):
        st.info(NO_CUSTOMER)
    return {}


def _remove_product(sku: str):
    key = PREFIX + "sale_items"
    st.session_state[key] = [item for item in st.session_state.get(key, []) if item["sku"] != sku]
    for kind in ("qty_", "amount_"):
        st.session_state.pop(PREFIX + "sale_" + kind + sku, None)


def _pick_products():
    prefix = PREFIX + "sale_"
    needle = st.text_input("ค้นหาสินค้าตาม SKU หรือชื่อ", key=prefix + "product_query", max_chars=120)
    if st.button("ค้นหาสินค้า", key=prefix + "search_product"):
        st.session_state.pop(prefix + "product_choices", None)
        if not neon.clean(needle):
            st.warning("กรอก SKU หรือชื่อสินค้าก่อนค้นหา")
        else:
            try:
                with perf_trace("crm_manual_order.find_product"):
                    matches = filter_product_selector_options(neon.fetch_order_product_options(), neon.clean(needle))
                st.session_state[prefix + "product_choices"] = [
                    (neon.clean(p.get("sku")), neon.clean(p.get("product_name"))) for p in matches[:25]
                    if neon.clean(p.get("sku")) and neon.clean(p.get("product_name"))
                ]
                if len(matches) > 25:
                    st.caption("แสดง 25 รายการแรก ค้นด้วย SKU เพื่อให้ผลแม่นขึ้น")
                if not matches:
                    st.info("ไม่พบสินค้า")
            except Exception as exc:
                reference = log_exception(
                    "crm_manual_order_products_failed", exc,
                    safe_metadata_values={"page": "manual_order", "action": "load_products", "outcome": "failure"},
                )
                st.error(user_error_message(reference))
    choices = list(dict.fromkeys(st.session_state.get(prefix + "product_choices", [])))
    if choices:
        selected = st.selectbox("สินค้าที่ค้นพบ", choices, format_func=lambda row: f"{row[0]} · {row[1]}", key=prefix + "product_choice")
        if st.button("เพิ่มสินค้าลงออเดอร์", key=prefix + "add_product"):
            items = list(st.session_state.get(prefix + "items", []))
            sku, name = selected
            if any(item["sku"] == sku for item in items):
                st.warning("SKU นี้อยู่ในออเดอร์แล้ว แก้จำนวนที่รายการเดิมได้เลย")
            else:
                st.session_state[prefix + "items"] = [*items, {"sku": sku, "product_name": name}]


def _edit_items() -> tuple[list[dict], bool]:
    prefix = PREFIX + "sale_"
    values = []
    valid = True
    for product in st.session_state.get(prefix + "items", []):
        sku = product["sku"]
        name, qty_col, price_col, remove = st.columns([2.3, 1, 1, 0.8])
        name.text(f"{sku} · {product['product_name']}")
        qty = qty_col.number_input("จำนวน", min_value=1, step=1, key=prefix + "qty_" + sku)
        price_text = price_col.text_input("ราคา", key=prefix + "amount_" + sku)
        remove.button("ลบ", key=prefix + "remove_" + sku, on_click=_remove_product, args=(sku,))
        ok, amount, _ = parse_required_price_input(price_text)
        valid = valid and ok
        values.append({**product, "qty": qty, "amount": amount})
    return values, valid


@st.dialog("เพิ่มคำสั่งซื้อ CRM", width="large", on_dismiss=close_crm_order)
def render_crm_manual_order_dialog(user: dict) -> None:
    email = neon.clean(user.get("email"))
    prior_email = st.session_state.get(PREFIX + "actor")
    if prior_email and prior_email != email:
        _change_customer()
        st.session_state.pop(PREFIX + "lookup_phone", None)
    st.session_state[PREFIX + "actor"] = email
    owner = neon.clean(user.get("staff_name"))
    staff_code = neon.clean(user.get("staff_code"))
    if not email or not owner or not staff_code:
        st.info("บัญชีนี้ยังไม่มีชื่อหรือรหัสพนักงาน จึงใช้ปุ่ม CRM ไม่ได้")
        return
    if st.session_state.pop(PREFIX + "stale_warning", False):
        message = "ข้อมูลหรือสิทธิ์ผู้ดูแลเปลี่ยนไป กรุณาค้นหาลูกค้าใหม่ก่อนบันทึก"
        st.warning(message)
        show_order_alert("ข้อมูลลูกค้าหรือผู้ดูแลเปลี่ยนไป", [message])
    contact = st.session_state.get(PREFIX + "selected") or _lookup_customer(user)
    if not contact:
        return
    st.button("เปลี่ยนลูกค้า", key=PREFIX + "change", on_click=_change_customer)
    for field, label in CONTACT_LABELS:
        st.text_input(label, value=contact.get(field, ""), disabled=True, key=PREFIX + "locked_" + field + contact["id"])
    st.text_input("ผู้บันทึกตามบัญชี", value=owner, disabled=True, key=PREFIX + "locked_owner")
    order_number = st.text_input("หมายเลขคำสั่งซื้อใหม่", key=PREFIX + "sale_order_number")
    sale_type = st.selectbox(
        "ประเภทการขาย", ["NEW_ORDER", "UPSELL", "FOLLOW", "⭐NEW_ORDER", "⭐UPSELL"],
        index=None, placeholder="เลือกประเภทการขาย", key=PREFIX + "sale_type",
    )
    _pick_products()
    items, prices_ok = _edit_items()
    number_check = (PREFIX + "sale_", order_number, contact["phone1"], contact["phone2"])
    number_slot, order_number_confirmed = render_order_number_confirmation(*number_check)
    if not st.button("บันทึกคำสั่งซื้อ CRM", type="primary", key=PREFIX + "sale_submit"):
        return
    if not neon.clean(order_number) or not sale_type or not items or not prices_ok:
        st.error("กรุณากรอกเลขออเดอร์ เลือกประเภทการขายและสินค้า แล้วใส่ราคาทุกรายการ")
        show_order_alert("ข้อมูลยังไม่ครบหรือไม่ถูกต้อง", [
            text for missing, text in (
                (not neon.clean(order_number), "กรุณากรอกหมายเลขคำสั่งซื้อ"),
                (not sale_type, "กรุณาเลือกประเภทการขาย"),
                (not items, "กรุณาเลือกสินค้าอย่างน้อย 1 รายการ"),
                (not prices_ok, "กรุณาใส่ราคาเป็นตัวเลขให้ครบทุกรายการ"),
            ) if missing
        ])
        return
    if not order_number_confirmed and order_number_needs_confirmation(number_slot, *number_check):
        return

    payload = {
        **{field: contact[field] for field, _ in CONTACT_LABELS},
        "order_id": order_number,
        "order_date": datetime.now(BANGKOK_TZ).date().isoformat(),
        "sale_type": sale_type,
        "owner": owner,
        "staff_code": staff_code,
        "uploaded_by": neon.clean(user.get("email")),
        "updated_by": neon.clean(user.get("email")),
    }
    try:
        with st.spinner("กำลังบันทึกคำสั่งซื้อ..."):
            with perf_trace("crm_manual_order.save", role=user.get("role"), count=len(items)):
                result = neon.upsert_manual_order_items(payload, items, crm_customer=contact)
    except neon.CRMOrderCustomerUnavailable:
        _change_customer()
        st.session_state[PREFIX + "stale_warning"] = True
        st.rerun()
    except neon.CRMOrderNumberExists:
        message = "เลขออเดอร์นี้มีอยู่แล้ว กรุณาระบุเลขออเดอร์ใหม่"
        st.warning(message)
        show_order_alert("เลขคำสั่งซื้อซ้ำ", [message])
        return
    except Exception as exc:
        reference = log_exception(
            "crm_manual_order_save_failed", exc,
            safe_metadata_values={"page": "manual_order", "action": "save_order", "outcome": "failure"},
        )
        st.error(user_error_message(reference))
        show_order_failure("บันทึกไม่สำเร็จ", reference)
        return

    neon.clear_cached_data_functions(
        neon.fetch_followup_filter_options,
        neon.fetch_filter_options,
        neon.fetch_sales_report_owner_options,
        neon.fetch_dashboard_kpis,
        neon.fetch_sales_report,
        neon.fetch_crm_owner_options,
    )
    st.session_state["manual_order_success_message"] = f"บันทึก CRM สำเร็จ: สินค้า {result['item_count']} รายการ"
    close_crm_order()
    st.rerun()
