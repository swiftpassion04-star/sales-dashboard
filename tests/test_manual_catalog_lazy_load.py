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


def test_drive_preview_only_reads_media_after_click(monkeypatch):
    url = "https://drive.google.com/file/d/fixture-file-id/view"
    fake = {"enabled": True}
    actions = []
    monkeypatch.setattr(ui, "st", SimpleNamespace(secrets={"product_catalog_sync": fake}))
    monkeypatch.setattr(ui, "selected_product_image_preview_url", lambda p: url)
    monkeypatch.setattr(ui.sheet_catalog, "image_bytes", lambda c, u: actions.append((c, u)) or b"fixture")
    clicked = [False]
    box = SimpleNamespace(
        button=lambda *a, **k: clicked[0],
        image=lambda *a, **k: actions.append(a[0]),
        link_button=lambda *a, **k: actions.append("link"),
    )
    ui.render_product_picker_thumbnail(box, {"image_url": url}, preview_key="p1")
    assert actions == []
    clicked[0] = True
    ui.render_product_picker_thumbnail(box, {"image_url": url}, preview_key="p1")
    assert actions == [(fake, url), b"fixture"]
