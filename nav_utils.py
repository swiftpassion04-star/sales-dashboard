import html
import os

import streamlit as st

from crm_theme import inject_saas_theme, render_page_header


PRODUCTS_PAGE = "pages/products.py"
CUSTOMERS_PAGE = "pages/customers.py"
LEGACY_FOLLOWUP_PAGE = "pages/followup.py"


# Canonical CRM routes. Legacy Thai-named pages remain in the repo for
# compatibility, but the sidebar must only point to these English route files.
NAV_GROUPS = [
    (
        "ภาพรวม",
        [
            ("📊Dashboard", "pages/dashboard.py"),
            ("🎖️ยอดขายทีม", "pages/team_sales.py"),
            ("📅ตารางยอดขายรายวัน", "pages/daily_matrix.py"),
        ],
    ),
    (
        "ลูกค้า",
        [
            ("🔍ค้นหาลูกค้า", CUSTOMERS_PAGE),
            ("🔔ติดตามลูกค้า", LEGACY_FOLLOWUP_PAGE),
            ("🛒เพิ่มคำสั่งซื้อ", "pages/import_excel.py"),
        ],
    ),
    (
        "ข้อมูล",
        [
            ("📦สินค้า", PRODUCTS_PAGE),
        ],
    ),
    (
        "ระบบ",
        [
            ("🔄Sync / System Status", "pages/system_status.py"),
            ("👥User / Role", "pages/users.py"),
            ("⚙️Settings", "pages/settings.py"),
        ],
    ),
]


def legacy_followup_enabled() -> bool:
    """Opt in only when the legacy queue is temporarily needed."""
    return os.getenv("SALES_DASHBOARD_ENABLE_LEGACY_FOLLOWUP", "").strip() == "1"


def visible_nav_groups():
    show_followup = legacy_followup_enabled()
    return [
        (group, [(label, page) for label, page in links if show_followup or page != LEGACY_FOLLOWUP_PAGE])
        for group, links in NAV_GROUPS
    ]


def _has_auth_session() -> bool:
    return bool(st.session_state.get("auth_user") and st.session_state.get("auth_role"))


def render_sidebar_nav(disabled: bool | None = None) -> None:
    inject_saas_theme()
    if disabled is None:
        disabled = not _has_auth_session()
    st.session_state.crm_sidebar_nav_last_disabled = bool(disabled)
    st.sidebar.markdown(
        """
<div class="crm-nav-brand">
  <div class="crm-clay-avatar" aria-hidden="true">SD</div>
  <div class="crm-nav-brand-title">Sales CRM</div>
  <div class="crm-nav-brand-subtitle">Telesales workspace</div>
</div>
""",
        unsafe_allow_html=True,
    )
    for group, links in visible_nav_groups():
        st.sidebar.markdown(f'<div class="crm-nav-title">{group}</div>', unsafe_allow_html=True)
        for label, page in links:
            if disabled:
                st.sidebar.markdown(
                    f'<div class="crm-nav-disabled" title="เข้าสู่ระบบก่อนใช้งาน">{html.escape(label)}</div>',
                    unsafe_allow_html=True,
                )
            else:
                st.sidebar.page_link(page, label=label)
        st.sidebar.markdown('<div class="crm-nav-spacer"></div>', unsafe_allow_html=True)

    # The dock reuses native Streamlit routes; no duplicate action handlers.
    if not disabled:
        visible = {page for _, links in visible_nav_groups() for _, page in links}
        tabs = [(text, target) for text, target in (
            ("Dashboard", "pages/dashboard.py"),
            ("ค้นหา", CUSTOMERS_PAGE),
            ("ยอดขาย", "pages/team_sales.py"),
            ("สินค้า", PRODUCTS_PAGE),
        ) if target in visible]
        with st.container(key="crm-clay-dock"):
            columns = st.columns(len(tabs) + 1)
            for column, (text, target) in zip(columns, tabs):
                with column:
                    st.page_link(target, label=text)
            with columns[-1], st.container(key="crm-clay-add"):
                st.page_link("pages/import_excel.py", label="เพิ่มออเดอร์", help="เปิดหน้าเพิ่มคำสั่งซื้อ")


def render_placeholder_page(title: str, description: str = "เตรียมพื้นที่สำหรับพัฒนาต่อ") -> None:
    render_sidebar_nav()
    render_page_header(title, description)
    st.markdown(f'<div class="crm-card crm-muted">{description}</div>', unsafe_allow_html=True)
