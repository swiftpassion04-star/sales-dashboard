from contextlib import nullcontext
from types import SimpleNamespace

from ui import manual_order_ui as ui


def test_empty_order_dialog_does_not_fetch_product_catalog(monkeypatch):
    monkeypatch.setattr(ui, "st", SimpleNamespace(session_state={}))
    def forbidden():
        raise AssertionError("opening order form must not load the catalog")
    monkeypatch.setattr(ui, "fetch_manual_product_options", forbidden)
    assert ui.load_manual_product_options_if_open("EDITOR") == []


def test_picker_still_loads_product_catalog_when_open(monkeypatch):
    expected = [{"sku": "SP001", "product_name": "Sample"}]
    monkeypatch.setattr(ui, "st", SimpleNamespace(session_state={"manual_product_selector_open": True}))
    monkeypatch.setattr(ui, "perf_trace", lambda *a, **kw: nullcontext())
    monkeypatch.setattr(ui, "fetch_manual_product_options", lambda: expected)
    assert ui.load_manual_product_options_if_open("EDITOR") == expected


def test_a_drive_share_link_is_shown_as_a_picture(monkeypatch):
    shown = []
    box = SimpleNamespace(image=lambda url, **kw: shown.append(url), caption=shown.append)
    product = {"image_url": "https://drive.google.com/file/d/fixture-file-id/view"}
    ui.render_product_picker_thumbnail(box, product)
    ui.render_manual_order_item_preview(box, product)
    assert shown == ["https://drive.google.com/thumbnail?id=fixture-file-id&sz=w500"] * 2
