"""Presentation only: shared Clay V20 layer for the Sales Dashboard."""
from pathlib import Path

import streamlit as st

_ASSETS = Path(__file__).resolve().parent
_CSS = (_ASSETS / "clay_theme.css").read_text(encoding="utf-8")
HERO_ART = (_ASSETS / "clay_hero.svg").read_text(encoding="utf-8") + (_ASSETS / "clay_sun.svg").read_text(encoding="utf-8")


def inject_clay_theme() -> None:
    st.html('<span class="crm-clay-v20" hidden></span>')
    st.html('<style>' + _CSS + '</style>')
