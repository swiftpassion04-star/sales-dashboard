"""Ask before saving an order number that another customer already uses.

It only warns: one number can be right for two customers, so staff can tick the
box and save. The tick counts for that number and those phones only.
"""
from uuid import uuid4

import streamlit as st

from app_logging import log_exception
import neon_utils as neon
from ui.order_alert_popup import show_order_alert
from ui.perf import perf_trace


CONFIRM_LABEL = "ตรวจแล้ว เลขคำสั่งซื้อนี้ถูกต้อง"


def _signature(order_id: str, phone1: str, phone2: str) -> tuple[str, str, str]:
    return neon.clean(order_id), neon.normalize_phone(phone1), neon.normalize_phone(phone2)


def _box_key(prefix: str, pending: dict) -> str:
    return f"{prefix}order_number_ok_{pending['token']}"


def _heading(pending: dict) -> str:
    return f"เลขคำสั่งซื้อ {pending['signature'][0]} มีลูกค้าคนอื่นใช้อยู่แล้ว"


def _describe(conflict: dict) -> str:
    owner = neon.clean(conflict.get("owner")) or neon.clean(conflict.get("staff_code"))
    text = f"เบอร์ลงท้าย {neon.clean(conflict.get('phone_tail')) or '-'} · "
    text += f"ผู้ดูแล {owner}" if owner else "ไม่มีผู้ดูแล"
    saved_at = conflict.get("saved_at")
    if saved_at:
        text += f" · บันทึกเมื่อ {saved_at:%d/%m}/{saved_at.year + 543} {saved_at:%H:%M} น."
    return text


def render_order_number_confirmation(prefix: str, order_id: str, phone1: str, phone2: str):
    """Show the pending warning for these values.

    Returns the place it is drawn in and whether staff ticked the box.
    """
    slot = st.empty()
    return slot, _render_pending(slot, prefix, order_id, phone1, phone2)


def _render_pending(slot, prefix: str, order_id: str, phone1: str, phone2: str) -> bool:
    pending = st.session_state.get(f"{prefix}order_number_warning")
    if not pending or pending["signature"] != _signature(order_id, phone1, phone2):
        return False
    with slot.container():
        st.warning(
            f"{_heading(pending)}\n\n"
            + "\n".join(f"- {_describe(conflict)}" for conflict in pending["conflicts"])
            + "\n\nถ้าพิมพ์ผิด แก้เลขแล้วกดบันทึกอีกครั้ง ถ้าเลขถูกแล้ว ติ๊กยืนยันก่อนกดบันทึก"
        )
        return st.checkbox(CONFIRM_LABEL, key=_box_key(prefix, pending))


def order_number_needs_confirmation(slot, prefix: str, order_id: str, phone1: str, phone2: str) -> bool:
    """Look the number up; True when the warning is now on screen and nothing may be saved.

    The warning goes into the slot instead of a rerun: a rerun opens the dialog
    again from its top, which leaves the warning below the edge of the screen.
    """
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
    pending = st.session_state[key] = {
        "signature": _signature(order_id, phone1, phone2),
        "conflicts": conflicts,
        # A new box each time, so an earlier tick never carries over.
        "token": uuid4().hex[:8],
    }
    _render_pending(slot, prefix, order_id, phone1, phone2)
    show_order_alert(
        "เลขคำสั่งซื้อซ้ำ",
        [_heading(pending), *(_describe(conflict) for conflict in conflicts)],
        f"ออเดอร์นี้ยังไม่ถูกบันทึก ถ้าพิมพ์ผิด แก้เลขแล้วกดบันทึกอีกครั้ง "
        f"ถ้าเลขถูกแล้ว ติ๊ก “{CONFIRM_LABEL}” เหนือปุ่มบันทึก แล้วกดบันทึก",
        next_key=_box_key(prefix, pending),
    )
    return True
