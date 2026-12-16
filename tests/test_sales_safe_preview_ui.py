"""Render the real Streamlit Pages with fake repositories: no remote credentials."""
from pathlib import Path

import auth_utils
import neon_utils
from crm_data import products, sheet_catalog
from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parents[1]
EDITOR = {"role": "EDITOR", "email": "editor@example.invalid", "is_active": True}


def app(monkeypatch, path, user):
    def sign_in():
        return user
    monkeypatch.setattr(auth_utils, "require_login", sign_in)
    monkeypatch.setattr(auth_utils, "current_user", sign_in)
    return AppTest.from_file(str(ROOT / path))


def test_editor_preview_is_read_only_until_confirmation(monkeypatch):
    monkeypatch.setattr(products, "fetch_product_page", lambda **kw: ([], 0))
    monkeypatch.setattr(neon_utils, "fetch_product_options", lambda: [])
    proposals = [{"row": 2, "sku": "SP001", "product_name": "Fixture", "action": "add", "reason": ""}]
    fake_sheet = [["SP001", "Fixture", None, "fixture-jst"]]
    calls = []
    monkeypatch.setattr(sheet_catalog, "source_rows", lambda config: fake_sheet)
    monkeypatch.setattr(sheet_catalog, "preview", lambda source, user: proposals)
    monkeypatch.setattr(sheet_catalog, "apply", lambda *a: calls.append(a) or 1)
    at = app(monkeypatch, "pages/products.py", EDITOR)
    at.secrets["product_catalog_sync"] = {"enabled": True}
    at.run()
    assert not at.exception
    at.button(key="sheet_catalog_preview").click().run()
    assert not at.exception and not calls
    assert at.button(key="sheet_catalog_apply")
    at.button(key="sheet_catalog_apply").click().run()
    assert not at.exception and calls == [(fake_sheet, proposals, EDITOR)]


def test_non_editor_has_no_catalog_sync_buttons(monkeypatch):
    monkeypatch.setattr(products, "fetch_product_page", lambda **kw: ([], 0))
    monkeypatch.setattr(neon_utils, "fetch_product_options", lambda: [])
    def unreachable(*args, **kwargs):
        raise AssertionError("non-editor UI must not fetch Sheets")
    monkeypatch.setattr(sheet_catalog, "source_rows", unreachable)
    at = app(monkeypatch, "pages/products.py", {"role": "ADMIN", "email": "admin@example.invalid"})
    at.secrets["product_catalog_sync"] = {"enabled": True}
    at.run()
    assert not at.exception
    assert not any(b.key in {"sheet_catalog_preview", "sheet_catalog_apply"} for b in at.button)
