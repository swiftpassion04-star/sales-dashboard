import html

import streamlit as st

from ui.clay_theme import HERO_ART, inject_clay_theme


def inject_saas_theme() -> None:
    st.markdown(
        """
<style>
@import url('https://fonts.googleapis.com/css2?family=Manrope:wght@400;500;600;700;800&family=Noto+Sans+Thai:wght@400;500;600;700;800&display=swap');
:root {
  /* typography standard (24/12/2569, same on all 5 sites): Manrope for English and numbers, Noto Sans Thai for Thai; headings 19px, everything else 13px */
  --crm-font-body:Manrope,"Noto Sans Thai",sans-serif;
  --crm-font-head:var(--crm-font-body);
  --crm-font-num:var(--crm-font-body);
  --crm-primary:#FF5000;
  --crm-primary-hover:#E85D04;
  --crm-primary-press:#C94A00;
  --crm-primary-tint:#FDBA74;
  --crm-primary-soft:#FED7AA;
  --crm-primary-pale:#FFF2E2;
  --crm-bg:#F7F2EA;
  --crm-bg-soft:#F3F0EA;
  --crm-bg-lift:#FFFDF9;
  --crm-surface:#FFFFFF;
  --crm-border:#EADACA;
  --crm-text:#1F160F;
  --crm-muted:#6B5545;
  --crm-warm-muted:#8A6A52;
  --crm-soft:#FFF5EB;
  --crm-success:#C15A0A;
  --crm-warning:#B4780B;
  --crm-danger:#B3300F;
  --crm-radius:18px;
  --crm-radius-sm:14px;
  --crm-pill:999px;
  --crm-shadow:0 18px 42px rgba(120, 70, 20, .14);
  --crm-shadow-soft:0 4px 14px rgba(120, 70, 20, .075);
  --crm-shadow-focus:0 0 0 4px rgba(255,80,0,.20);
  --crm-glass-bg:rgba(255,255,255,.18);
  --crm-glass-bg-strong:rgba(255,255,255,.28);
  --crm-glass-bg-solid:rgba(255,255,255,.82);
  --crm-glass-border:rgba(255,255,255,.42);
  --crm-glass-border-warm:rgba(255,80,0,.55);
  --crm-glass-blur:blur(24px) saturate(180%);
  --crm-glass-blur-soft:blur(14px) saturate(140%);
  --crm-glass-shadow:0 20px 40px rgba(120,70,20,.14),0 2px 8px rgba(120,70,20,.10),inset 0 1px 1px rgba(255,255,255,.7);
  --crm-glass-shadow-hover:0 26px 52px rgba(120,70,20,.20),0 4px 12px rgba(255,80,0,.16),inset 0 1px 1px rgba(255,255,255,.8);
  /* ---- orange liquid glass -------------------------------------------
     A translucent pane, NOT a flat #FF5000 fill: the white stop is light
     catching the top edge, the amber mid-stop is the body of the glass,
     and the brand core #FF5000 shows through at the base. #FF5000 itself
     stays available as --crm-primary for borders and accents.
     Composited over the cream page this lands light, so text on it is
     DARK (--crm-on-orange) at 7.4-16.6:1. White would be 1.1-2.3:1. */
  --crm-orange-glass:linear-gradient(135deg,rgba(255,255,255,.34) 0%,rgba(255,150,70,.48) 38%,rgba(255,80,0,.62) 100%);
  --crm-orange-glass-hover:linear-gradient(135deg,rgba(255,255,255,.42) 0%,rgba(255,150,70,.56) 38%,rgba(255,80,0,.70) 100%);
  --crm-orange-glass-border:rgba(255,255,255,.52);
  --crm-orange-glass-shadow:0 18px 36px rgba(255,80,0,.22),0 4px 12px rgba(120,70,20,.14),inset 0 1px 2px rgba(255,255,255,.78),inset 0 -10px 18px rgba(255,80,0,.20);
  /* Near-opaque stand-in for @supports-not and mobile, where there is no
     blur to sell the effect and a translucent pane just looks washed out.
     Still light enough that dark text stays well clear of AA. */
  --crm-orange-glass-solid:linear-gradient(135deg,rgba(255,226,206,.97) 0%,rgba(255,182,128,.97) 38%,rgba(255,124,54,.97) 100%);
  /* The older names now just point at the glass, so every orange surface
     moves together and no raw colour is repeated at the call sites. */
  --crm-glass-active:var(--crm-orange-glass);
  --crm-glass-active-glow:var(--crm-orange-glass-shadow);
  --crm-glass-hero:var(--crm-orange-glass);
  --crm-glass-hero-border:var(--crm-orange-glass-border);
  --crm-glass-hero-shadow:var(--crm-orange-glass-shadow);
  /* Text that sits ON the orange glass. Dark, never white. */
  --crm-on-orange:#1F160F;
  --crm-on-orange-soft:#241A12;
  --crm-radius-glass:28px;
  --crm-ease-glass:cubic-bezier(.4,0,.2,1);
}
html, body, [class*="css"], .stApp {
  font-family:var(--crm-font-body) !important;
  font-size:15px;
}
/* html stays 15px because Streamlit sizes its spacing in rem; the text itself is 13px. */
body, .stApp,
.stApp [data-testid="stMarkdownContainer"]:not([data-testid="stMetricValue"] *),
[data-testid="stMarkdownContainer"]:not([data-testid="stMetricValue"] *) :is(p,li,td,th),
[data-testid="stWidgetLabel"] p,
[data-testid="stCaptionContainer"],
[data-testid="stCaptionContainer"] p,
[data-testid="stTable"] :is(td,th),
[data-testid="stPageLink-NavLink"] p,
[data-baseweb="tab"] p,
[role="option"],
.stButton > button, .stButton > button p,
.stDownloadButton > button, .stDownloadButton > button p,
[data-testid="stFormSubmitButton"] button, [data-testid="stFormSubmitButton"] button p,
[data-testid="stFileUploader"] :is(section,button,small),
[data-testid="stExpander"] summary p {
  font-size:13px;
}
/* Streamlit's icons are letters in this font: never let a text font reach them. */
[data-testid="stIconMaterial"] {
  font-family:"Material Symbols Rounded" !important;
}
.stApp {
  background:
    radial-gradient(circle at 14% 8%, rgba(255, 219, 181, .52), transparent 28%),
    radial-gradient(circle at 88% 0%, rgba(255, 242, 226, .72), transparent 32%),
    var(--crm-bg) !important;
  color:var(--crm-text) !important;
}
.block-container {
  max-width:1480px;
  padding:32px 40px 64px;
}
[data-testid="stSidebar"] {
  width:240px !important;
  min-width:240px !important;
  background:var(--crm-bg-soft) !important;
  border-right:1px solid var(--crm-border) !important;
}
[data-testid="stSidebar"] > div:first-child {
  width:240px !important;
}
[data-testid="stSidebar"] * {
  color:var(--crm-text) !important;
}
[data-testid="stSidebarNav"] {
  display:none !important;
}
.crm-shell-header {
  display:flex;
  justify-content:space-between;
  gap:16px;
  align-items:flex-start;
  margin:2px 0 24px;
}
.crm-eyebrow {
  color:#9A5A22;
  font-size:13px;
  font-weight:700;
  letter-spacing:0;
  margin-bottom:6px;
}
.crm-title,
h1 {
  font-family:var(--crm-font-head) !important;
  color:var(--crm-text) !important;
  font-size:19px !important;
  line-height:1.22 !important;
  font-weight:600 !important;
  letter-spacing:0 !important;
  margin:0 !important;
}
h2 {
  font-family:var(--crm-font-head) !important;
  color:var(--crm-text) !important;
  font-size:19px !important;
  line-height:1.3 !important;
  font-weight:600 !important;
}
h3 {
  font-family:var(--crm-font-head) !important;
  color:var(--crm-text) !important;
  font-size:19px !important;
  line-height:1.35 !important;
  font-weight:600 !important;
}
.crm-subtitle {
  color:var(--crm-muted);
  font-size:13px;
  margin-top:8px;
}
.crm-card {
  background:var(--crm-surface);
  border:1px solid var(--crm-border);
  border-radius:var(--crm-radius);
  box-shadow:var(--crm-shadow-soft);
  padding:24px;
}
.crm-section-title {
  color:var(--crm-text);
  font-family:var(--crm-font-head);
  font-size:19px;
  font-weight:600;
  margin:20px 0 12px;
}
.crm-nav-brand {
  padding:14px 12px 20px;
  margin:0 0 14px;
  border-bottom:1px solid var(--crm-border);
}
.crm-nav-brand-title {
  font-family:var(--crm-font-head);
  font-size:19px;
  font-weight:600;
  color:var(--crm-text);
}
.crm-nav-brand-subtitle {
  font-size:13px;
  color:var(--crm-muted) !important;
  margin-top:3px;
}
.crm-nav-title {
  margin:20px 12px 8px;
  color:var(--crm-muted) !important;
  font-size:13px;
  font-weight:800;
  text-transform:none;
  letter-spacing:0;
}
.crm-nav-spacer {
  height:8px;
}
[data-testid="stSidebar"] a[data-testid="stPageLink-NavLink"] {
  min-height:42px !important;
  border-radius:var(--crm-pill) !important;
  padding:10px 14px 10px 16px !important;
  border-left:3px solid transparent !important;
  font-weight:650 !important;
  margin:3px 0 !important;
}
[data-testid="stSidebar"] a[data-testid="stPageLink-NavLink"]:hover {
  background:var(--crm-bg) !important;
  border-left-color:var(--crm-primary-tint) !important;
}
[data-testid="stSidebar"] a[data-testid="stPageLink-NavLink"][aria-current="page"] {
  background:#FFE6CC !important;
  border-left-color:var(--crm-primary) !important;
  color:var(--crm-text) !important;
}
.crm-nav-disabled {
  min-height:42px;
  display:flex;
  align-items:center;
  border-radius:var(--crm-pill);
  padding:10px 14px 10px 16px;
  border-left:3px solid transparent;
  margin:2px 0;
  color:#8A6A52 !important;
  font-weight:650;
  opacity:.72;
  cursor:not-allowed;
  user-select:none;
}
.crm-nav-disabled:hover {
  background:#FFF8F0;
}
p, label, span, small, div[data-testid="stMarkdownContainer"] {
  color:var(--crm-text);
  letter-spacing:0;
}
[data-testid="stCaptionContainer"] {
  color:var(--crm-muted) !important;
}
[data-testid="stForm"],
[data-testid="stExpander"],
[data-testid="stDataFrame"],
[data-testid="stMetric"],
[data-testid="stFileUploader"] {
  background:var(--crm-glass-bg-solid) !important;
  border:1px solid var(--crm-glass-border) !important;
  border-radius:var(--crm-radius-glass) !important;
  box-shadow:var(--crm-glass-shadow) !important;
  backdrop-filter:var(--crm-glass-blur-soft) !important;
  -webkit-backdrop-filter:var(--crm-glass-blur-soft) !important;
}
/* stDataFrame keeps the glass surface but drops the blur: it is the one
   widget that scrolls a large virtualised grid, and compositing a blur
   behind it on every scroll frame is the main source of jank on the
   data-heavy pages. */
[data-testid="stDataFrame"] {
  backdrop-filter:none !important;
  -webkit-backdrop-filter:none !important;
  background:rgba(255,255,255,.92) !important;
}
[data-testid="stForm"] {
  padding:20px !important;
}
[data-testid="stMetric"] {
  padding:20px !important;
}
[data-testid="stMetric"] label,
[data-testid="stMetric"] label *,
[data-testid="stMetricLabel"],
[data-testid="stMetricLabel"] * {
  color:var(--crm-muted) !important;
  font-size:13px !important;
  font-weight:700 !important;
}
[data-testid="stMetricValue"] {
  color:var(--crm-text) !important;
  font-family:var(--crm-font-num) !important;
  font-weight:800 !important;
  font-variant-numeric:tabular-nums;
}
div[data-baseweb="input"] > div,
div[data-baseweb="select"] > div,
div[data-baseweb="base-input"],
div[data-baseweb="textarea"],
textarea,
input {
  background:var(--crm-surface) !important;
  color:var(--crm-text) !important;
  -webkit-text-fill-color:var(--crm-text) !important;
  border:1px solid var(--crm-border) !important;
  border-radius:var(--crm-radius-sm) !important;
  box-shadow:none !important;
  font-size:13px !important;
  min-height:44px !important;
}
div[data-baseweb="input"] > div:focus-within,
div[data-baseweb="select"] > div:focus-within,
textarea:focus,
input:focus {
  border-color:var(--crm-primary) !important;
  box-shadow:var(--crm-shadow-focus) !important;
  outline:none !important;
}
input::placeholder,
textarea::placeholder {
  color:#B5967E !important;
}
div[data-baseweb="select"] svg,
div[data-baseweb="input"] svg {
  color:var(--crm-muted) !important;
  fill:var(--crm-muted) !important;
}
div[data-baseweb="popover"],
div[data-baseweb="menu"],
ul[role="listbox"] {
  background:var(--crm-surface) !important;
  border-color:var(--crm-border) !important;
  color:var(--crm-text) !important;
  box-shadow:var(--crm-shadow) !important;
  border-radius:18px !important;
}
div[role="option"] {
  color:var(--crm-text) !important;
}
div[role="option"]:hover {
  background:var(--crm-soft) !important;
}
.stButton > button,
button[kind="formSubmit"],
div.stDownloadButton > button {
  min-height:46px !important;
  border-radius:var(--crm-pill) !important;
  border:1px solid var(--crm-glass-border) !important;
  background:var(--crm-glass-bg-strong) !important;
  color:var(--crm-text) !important;
  font-weight:750 !important;
  box-shadow:var(--crm-glass-shadow) !important;
  backdrop-filter:var(--crm-glass-blur-soft) !important;
  -webkit-backdrop-filter:var(--crm-glass-blur-soft) !important;
  padding:10px 24px !important;
  transition:all .3s var(--crm-ease-glass) !important;
}
.stButton > button:hover,
div.stDownloadButton > button:hover {
  border-color:var(--crm-glass-border-warm) !important;
  color:var(--crm-text) !important;
  background:var(--crm-primary-pale) !important;
  transform:translateY(-2px) !important;
  box-shadow:var(--crm-glass-shadow-hover) !important;
}
button[kind="formSubmit"],
.stButton > button[kind="primary"] {
  background:var(--crm-orange-glass) !important;
  color:var(--crm-on-orange) !important;
  border:1px solid var(--crm-orange-glass-border) !important;
  box-shadow:var(--crm-orange-glass-shadow) !important;
}
/* No extra backdrop-filter is added here on purpose. Every button already
   inherits blur from the base .stButton > button rule above, and pages
   like followup/users/team_sales render one st.form PER ROW -- raising the
   blur on top of that would multiply compositing layers on exactly the
   pages that scroll most, for no visible gain: a pill sits on flat page
   background, so there is no detail behind it to refract. The gradient
   and the inset highlights are what actually sell the glass. */
button[kind="formSubmit"]:hover,
.stButton > button[kind="primary"]:hover {
  background:var(--crm-orange-glass-hover) !important;
  color:var(--crm-on-orange) !important;
  border-color:rgba(255,255,255,.68) !important;
  transform:translateY(-2px) !important;
}
[data-testid="stExpander"] details,
[data-testid="stExpander"] details summary,
[data-testid="stExpander"] details summary *,
[data-testid="stFileUploader"] section,
[data-testid="stFileUploader"] section * {
  background:var(--crm-surface) !important;
  color:var(--crm-text) !important;
}
[data-testid="stFileUploader"] section {
  border-color:var(--crm-border) !important;
  border-radius:14px !important;
  background:#FFFDF9 !important;
}
[data-testid="stAlert"] {
  border-radius:14px !important;
  border-color:var(--crm-border) !important;
  color:var(--crm-text) !important;
}
[data-testid="stAlert"] * {
  color:var(--crm-text) !important;
}
.crm-badge {
  display:inline-flex;
  align-items:center;
  min-height:24px;
  padding:2px 9px;
  border-radius:var(--crm-pill);
  background:var(--crm-soft);
  color:var(--crm-text);
  font-weight:750;
  font-size:13px;
}
/* Tone names are kept verbatim: badge(tone) call sites in
   pages/followup.py and pages/customer_detail.py pass "blue"/"green", so
   renaming a class would silently drop styling. Only the paint changes --
   every tone now resolves to the warm white/orange ramp. */
.crm-badge-blue { background:#FFEAD6; color:#9A4B12; }
.crm-badge-green { background:#FFE2C4; color:#8A3D05; }
.crm-badge-yellow { background:#FFF0D2; color:#8A5A00; }
.crm-badge-orange { background:#FFDBB5; color:#8F3D08; }
.crm-badge-red { background:#FBDCD2; color:#A32D0C; }
.crm-badge-gray { background:#F6EEE8; color:#7B5C44; }
.crm-table {
  width:100%;
  border-collapse:separate;
  border-spacing:0;
  overflow:hidden;
  border:1px solid var(--crm-border);
  border-radius:18px;
  background:var(--crm-surface);
  box-shadow:var(--crm-shadow-soft);
}
.crm-table-header,
.crm-table-row {
  display:grid;
  gap:0;
  align-items:center;
}
.crm-table-header {
  min-height:50px;
  background:var(--crm-primary-pale);
  border-bottom:1px solid var(--crm-border);
  color:var(--crm-muted);
  font-size:13px;
  font-weight:800;
}
.crm-table-row {
  min-height:54px;
  border-bottom:1px solid #F7E8D8;
}
.crm-table-row:nth-child(even) {
  background:var(--crm-bg-lift);
}
.crm-table-row:hover {
  background:#FFF5EB;
}
.crm-table-row:last-child {
  border-bottom:0;
}
.crm-table-cell {
  padding:11px 12px;
  color:var(--crm-text);
  font-size:13px;
  overflow-wrap:anywhere;
}
.crm-inline-detail-title {
  margin:10px 0 8px;
  padding:11px 14px;
  background:var(--crm-primary-pale);
  border:1px solid var(--crm-border);
  border-radius:12px;
  color:var(--crm-text);
  font-size:13px;
  font-weight:800;
}
.crm-muted {
  color:var(--crm-muted) !important;
}
a.crm-link {
  color:var(--crm-primary) !important;
  font-weight:750;
  text-decoration:none;
}
a.crm-link:hover {
  color:var(--crm-primary-hover) !important;
  text-decoration:underline;
}
a.crm-outline-link {
  display:inline-flex;
  align-items:center;
  justify-content:center;
  min-height:34px;
  padding:6px 12px;
  border:1px solid var(--crm-primary);
  border-radius:var(--crm-pill);
  color:var(--crm-primary) !important;
  background:#FFFFFF;
  text-decoration:none !important;
  font-weight:800;
}
a.crm-outline-link:hover {
  background:var(--crm-soft);
  color:var(--crm-primary-hover) !important;
  border-color:var(--crm-primary-hover);
}
.crm-detail-card {
  background:var(--crm-surface);
  border:1px solid var(--crm-border);
  border-radius:22px;
  box-shadow:var(--crm-shadow);
  padding:22px;
  margin:14px 0 24px;
}
.crm-table-header-soft {
  background:var(--crm-primary-pale);
  border:1px solid var(--crm-border);
  border-radius:16px 16px 0 0;
  padding:12px 12px;
  color:var(--crm-text);
  font-weight:800;
}
@media (max-width: 900px) {
  .block-container {
    padding:18px 16px 48px;
  }
  .crm-shell-header {
    display:block;
  }
}
/* Browsers without backdrop-filter get an opaque surface instead of a
   translucent one -- without this the low-alpha glass backgrounds would
   render as barely-tinted transparency and text would sit on raw page
   background. */
@supports not ((backdrop-filter: blur(1px)) or (-webkit-backdrop-filter: blur(1px))) {
  [data-testid="stForm"],
  [data-testid="stExpander"],
  [data-testid="stDataFrame"],
  [data-testid="stMetric"],
  [data-testid="stFileUploader"],
  .stButton > button,
  div.stDownloadButton > button {
    background:rgba(255,255,255,.88) !important;
  }
}
/* Mobile: drop blur entirely. Stacked backdrop-filter layers are the main
   cause of scroll jank on phones, and the effect is barely visible at this
   size anyway. */
@media (max-width: 768px) {
  [data-testid="stForm"],
  [data-testid="stExpander"],
  [data-testid="stDataFrame"],
  [data-testid="stMetric"],
  [data-testid="stFileUploader"],
  .stButton > button,
  div.stDownloadButton > button {
    backdrop-filter:none !important;
    -webkit-backdrop-filter:none !important;
    background:rgba(255,255,255,.90) !important;
  }
  .stButton > button:hover,
  div.stDownloadButton > button:hover {
    transform:none !important;
  }
}
@media (prefers-reduced-motion: reduce) {
  .stButton > button,
  button[kind="formSubmit"],
  div.stDownloadButton > button {
    transition:none !important;
  }
  .stButton > button:hover,
  div.stDownloadButton > button:hover,
  button[kind="formSubmit"]:hover,
  .stButton > button[kind="primary"]:hover {
    transform:none !important;
  }
}
</style>
""",
        unsafe_allow_html=True,
    )
    inject_clay_theme()


def render_page_header(title: str, subtitle: str = "", eyebrow: str = "CRM Core", *, hero: bool = False) -> None:
    surface = " crm-clay-hero" if hero else ""
    art = HERO_ART if hero else ""
    st.markdown(
        f"""
<div class="crm-shell-header{surface}">
  {art}
  <div>
    <div class="crm-eyebrow">{html.escape(eyebrow)}</div>
    <h1 class="crm-title">{html.escape(title)}</h1>
    <div class="crm-subtitle">{html.escape(subtitle)}</div>
  </div>
</div>
""",
        unsafe_allow_html=True,
    )


def badge(text: str, tone: str = "gray") -> str:
    safe = html.escape(str(text or "-"))
    return f'<span class="crm-badge crm-badge-{tone}">{safe}</span>'
