"""Rendering a report does not eagerly serialize XLSX on supported runtimes."""
from unittest.mock import Mock, patch

from ui import sales_export_ui


def test_modern_export_builds_on_click_only():
    rows = [{"order_id": "visible"}]
    button = Mock()
    workbook = Mock(return_value=b"sample-xlsx")
    with (
        patch.object(sales_export_ui.st, "__version__", "1.65.0"),
        patch.object(sales_export_ui.st, "download_button", button),
        patch.object(sales_export_ui, "build_sales_export_xlsx", workbook),
    ):
        sales_export_ui.render_sales_report_download(rows)
        workbook.assert_not_called()
        kwargs = button.call_args.kwargs
        assert kwargs["on_click"] == "ignore"
        assert callable(kwargs["data"])
        rows[0]["order_id"] = "later-rerun"
        assert kwargs["data"]() == b"sample-xlsx"
        workbook.assert_called_once_with([{"order_id": "visible"}])


def test_legacy_export_preserves_one_click():
    rows = [{"order_id": "visible"}]
    with (
        patch.object(sales_export_ui.st, "__version__", "1.40.0"),
        patch.object(sales_export_ui.st, "download_button") as button,
        patch.object(sales_export_ui, "build_sales_export_xlsx", return_value=b"xlsx"),
    ):
        sales_export_ui.render_sales_report_download(rows)
        assert button.call_args.kwargs["data"] == b"xlsx"
        assert "on_click" not in button.call_args.kwargs
