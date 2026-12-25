"""Ask before saving an order number that another customer already uses.

It only warns: one number can be right for two customers, so staff can tick the
box and save. The tick counts for that number and those phones only.
"""
from uuid import uuid4

import streamlit as st

from app_logging import log_exception
import neon_utils as neon
from ui.perf import perf_trace


def _signature(order_id: str, phone1: str, phone2: str) -> tuple[str, str, str]:
    return neon.clean(order_id), neon.normalize_phone(phone1), neon.normalize_phone(phone2)


def _describe(conflict: dict) -> str:
    owner = neon.clean(conflict.get("owner")) or neon.clean(conflict.get("staff_code"))
    text = f"- เบอร์ลงท้าย {neon.clean(conflict.get('phone_tail')) or '-'} · "
    text += f"ผู้ดูแล {owner}" if owner else "ไม่มีผู้ดูแล"
    saved_at = conflict.get("saved_at")
    if saved_at:
        text += f" · บันทึกเมื่อ {saved_at:%d/%m}/{saved_at.year + 543} {saved_at:%H:%M} น."
    return text


def render_order_number_confirmation(prefix: str, order_id: str, phone1: str, phone2: str) -> bool:
    """Show the pending warning for these values; True once staff tick the box."""
    pending = st.session_state.get(f"{prefix}order_number_warning")
    if not pending or pending["signature"] != _signature(order_id, phone1, phone2):
        return False
    st.warning(
        f"เลขคำสั่งซื้อ {pending['signature'][0]} มีลูกค้าคนอื่นใช้อยู่แล้ว\n\n"
        + "\n".join(_describe(conflict) for conflict in pending["conflicts"])
        + "\n\nถ้าพิมพ์ผิด แก้เลขแล้วกดบันทึกอีกครั้ง ถ้าเลขถูกแล้ว ติ๊กยืนยันก่อนกดบันทึก"
    )
    return st.checkbox("ตรวจแล้ว เลขคำสั่งซื้อนี้ถูกต้อง", key=f"{prefix}order_number_ok_{pending['token']}")


def order_number_needs_confirmation(prefix: str, order_id: str, phone1: str, phone2: str) -> bool:
    """Look the number up; True when the form must show the warning before saving."""
    key = f"{prefix}order_number_warning"
    try:
        with perf_trace("manual_order.check_order_number"):
            conflicts = neon.find_order_number_conflicts(order_id, phone1, phone2)
    except Exception as exc:
        # The check is a reminder. Failing to run it must not stop a sale.
        log_exception(
            "order_number_check_failed", exc,
            safe_metadata_values={"page": "manual_order", "action": "check_order_number", "outcome": "failure"},
        )
        conflicts = []
    if not conflicts:
        st.session_state.pop(key, None)
        return False
    st.session_state[key] = {
        "signature": _signature(order_id, phone1, phone2),
        "conflicts": conflicts,
        # A new box each time, so an earlier tick never carries over.
        "token": uuid4().hex[:8],
    }
    return True
