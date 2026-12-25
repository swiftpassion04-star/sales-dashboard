"""A pop-up in the middle of the screen for anything that stops an order.

The order forms are dialogs already, and Streamlit cannot open one dialog
inside another, so this draws its own box. It closes in the browser without a
rerun, so what staff typed and the message inside the form both stay.
"""
from html import escape
from uuid import uuid4

import streamlit as st

from app_logging import user_error_message

NOT_SAVED = "ออเดอร์นี้ยังไม่ถูกบันทึก"

_CSS = """
.order-alert-closed{position:fixed;opacity:0;width:1px;height:1px;pointer-events:none}
.order-alert{position:fixed;inset:0;z-index:2147483000;display:flex;align-items:center;justify-content:center;
  padding:16px;background:rgba(31,22,15,.55)}
.order-alert-closed:checked + .order-alert{display:none}
.order-alert-card{box-sizing:border-box;width:min(440px,100%);max-height:100%;overflow:auto;padding:24px;
  border-radius:20px;border-top:6px solid #FF7A1A;background:#fff;color:#1F160F;text-align:left;
  box-shadow:0 24px 60px rgba(31,22,15,.35);font-size:16px;line-height:1.6}
.order-alert-card h3{margin:0 0 8px;padding:0;font-size:20px;line-height:1.4;color:#1F160F}
.order-alert-card ul{margin:0;padding-left:20px}
.order-alert-card li{margin:2px 0;font-size:16px;overflow-wrap:anywhere}
.order-alert-card p{margin:12px 0 0;font-size:14px;color:#5B4636}
.order-alert-ok{display:block;margin:20px 0 0;padding:10px;border-radius:999px;background:#FF7A1A;color:#1F160F;
  font-size:16px;font-weight:700;text-align:center;cursor:pointer}
.order-alert-closed:focus-visible + .order-alert .order-alert-ok{outline:3px solid #1F160F;outline-offset:2px}
"""

# Keyboard and scrolling only; the button works without this. Escape has to be caught here,
# because the form behind would take it, close, and lose everything typed.
_SCRIPT = """
(() => {
  const box = document.getElementById("%s");
  if (!box) return;
  box.focus({preventScroll: true});
  box.addEventListener("change", () => {
    const next = document.querySelector(".st-key-%s");
    if (next) next.scrollIntoView({block: "center"});
  });
  const onKey = (event) => {
    if (!box.isConnected || box.checked) return window.removeEventListener("keydown", onKey, true);
    if (!["Escape", "Enter", " ", "Tab"].includes(event.key)) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    if (event.key !== "Tab" && !event.repeat) box.click();
  };
  window.addEventListener("keydown", onKey, true);
})();
"""


def show_order_alert(title: str, lines: list[str], note: str = NOT_SAVED, next_key: str = "none") -> None:
    """Show the pop-up once. It is gone after the form's next rerun.

    Closing it scrolls to the widget with the key next_key, if there is one.
    """
    # A new id each time: the same message twice in a row must open again.
    box = f"order-alert-{uuid4().hex}"
    items = "".join(f"<li>{escape(line)}</li>" for line in lines)
    st.html(
        f"<style>{_CSS}</style>"
        f'<input type="checkbox" class="order-alert-closed" id="{box}" aria-label="ปิดข้อความเตือน">'
        f'<div class="order-alert" role="alertdialog" aria-modal="true" aria-labelledby="{box}-title">'
        f'<div class="order-alert-card"><h3 id="{box}-title">{escape(title)}</h3><ul>{items}</ul>'
        + (f"<p>{escape(note)}</p>" if note else "")
        + f'<label class="order-alert-ok" for="{box}">ตกลง</label></div></div>'
        f"<script>{_SCRIPT % (box, next_key)}</script>",
        unsafe_allow_javascript=True,
    )


def show_order_failure(title: str, reference: str) -> None:
    """For an unexpected error. It does not say whether anything was saved: we cannot know."""
    show_order_alert(title, [user_error_message(reference)], note="")
