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


def sheet_page(monkeypatch, plan, user=EDITOR, secret=None, apply=None):
    monkeypatch.setattr(products, "fetch_product_page", lambda **kw: ([], 0))
    monkeypatch.setattr(neon_utils, "fetch_product_options", lambda: [])
    calls = []
    monkeypatch.setattr(sheet_catalog, "read_sheet", lambda link: calls.append(("read", link)) or ["rows"])
    monkeypatch.setattr(sheet_catalog, "preview", lambda rows, who: plan)
    monkeypatch.setattr(sheet_catalog, "apply", apply or (lambda *a: calls.append(("apply", *a)) or 1))
    at = app(monkeypatch, "pages/products.py", user)
    if secret:
        at.secrets["product_catalog_sync"] = {"sheet_id": secret}
    return at.run(), calls


def entry(action, **extra):
    return {"row": 2, "sku": "SP001", "product_name": "Fixture", "image_url": "", "action": action,
            "ids": [], "web_name": "", "reason": "", **extra}


PLAN = [
    entry("add"), entry("rename", web_name="Old", ids=[1]), entry("picture", ids=[2], had_picture=False),
    entry("picture", ids=[3], had_picture=True), entry("variant", sku="SP002", web_name="General"), entry("skip", reason="why"),
]


def test_nothing_is_saved_before_the_second_button(monkeypatch):
    at, calls = sheet_page(monkeypatch, PLAN, secret="sheet-from-settings")
    assert not at.exception and calls == []
    assert not [box for box in at.text_input if box.key == "sheet_catalog_link"]
    at.button(key="sheet_catalog_preview").click().run()
    assert not at.exception and calls == [("read", "sheet-from-settings")]
    assert [metric.value for metric in at.metric] == ["1", "1", "1", "1"]
    assert at.button(key="sheet_catalog_apply").label == "ยืนยันซิงก์ 4 รายการ"
    assert [box.label for box in at.expander] == ["สี/ขนาดที่ยังไม่เพิ่ม 1 รายการ ใน 1 SKU", "ข้าม 1 รายการ"]
    at.button(key="sheet_catalog_apply").click().run()
    assert not at.exception and calls[1:] == [("apply", ["rows"], PLAN, EDITOR)]
    assert [message.value for message in at.success] == ["ซิงก์แล้ว 4 รายการ"]
    assert not [button for button in at.button if button.key == "sheet_catalog_apply"]


def test_without_a_setting_the_link_is_typed_in(monkeypatch):
    at, calls = sheet_page(monkeypatch, [])
    at.text_input(key="sheet_catalog_link").input("typed-link")
    at.button(key="sheet_catalog_preview").click().run()
    assert calls == [("read", "typed-link")]
    assert "สินค้าในเว็บตรงกับชีทแล้ว" in [message.value for message in at.info]
    assert not [button for button in at.button if button.key == "sheet_catalog_apply"]


def test_failures_are_explained_without_details(monkeypatch):
    def changed(*args):
        raise sheet_catalog.SheetError("changed meanwhile")

    def broken(*args):
        raise RuntimeError("secret detail")

    for failure, expected in ((changed, "changed meanwhile"), (broken, "รหัสอ้างอิง")):
        at, _ = sheet_page(monkeypatch, PLAN, secret="x", apply=failure)
        at.button(key="sheet_catalog_preview").click().run()
        at.button(key="sheet_catalog_apply").click().run()
        assert not at.exception and len(at.error) == 1
        assert expected in at.error[0].value and "secret detail" not in at.error[0].value
        assert not at.success


def test_non_editor_has_no_catalog_sync_buttons(monkeypatch):
    at, calls = sheet_page(monkeypatch, PLAN, secret="x", user={"role": "ADMIN", "email": "admin@example.invalid"})
    assert not at.exception and calls == []
    assert not any(b.key in {"sheet_catalog_preview", "sheet_catalog_apply"} for b in at.button)
