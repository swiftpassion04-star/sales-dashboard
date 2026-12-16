import unittest
from crm_data.sheet_catalog import plan_sync

class SyncTests(unittest.TestCase):
    def test_stable_mapping_updates_only_target(self):
        row = ["SP002", "Renamed", "", "JST-1"]
        old = {"id": 7, "sku": "SP001", "product_name": "Old", "is_active": True}
        a = plan_sync([row], [old], {"jst-1": 7})
        self.assertEqual(a[0]["id"], 7)
        self.assertEqual(a[0]["action"], "update")

    def test_ambiguous_rows_and_missing_key_stay_pending(self):
        rows = [["SP001", "Pink", "", "X"], ["SP001", "Blue", "", "X"], ["SP002","Red","",""]]
        self.assertEqual([r["action"] for r in plan_sync(rows, [], {})], ["review"] * 3)

    def test_no_guess_for_new_variant_of_existing_sku(self):
        old = {"id": 7, "sku": "SP001", "product_name": "Old", "is_active": True}
        self.assertEqual(plan_sync([["SP001","New","","JST"]],[old],{})[0]["action"], "review")

    def test_exact_editor_only_before_database_access(self):
        from crm_data.sheet_catalog import apply, preview
        for who in ({}, {"role": "ADMIN"}, {"role": "TELESELL"},
                    {"role": "EDITOR", "is_active": False}):
            with self.assertRaises(PermissionError):
                preview([], who)
            with self.assertRaises(PermissionError):
                apply([], [], who)

    def test_bound_sku_and_name_change_with_collision_stays_pending(self):
        a = {"id": 1, "sku": "SP001", "product_name": "Old", "is_active": True}
        b = {"id": 2, "sku": "SP002", "product_name": "New", "is_active": True}
        plan = plan_sync([["SP002","New","","JST"]], [a,b], {"jst": 1})
        self.assertEqual(plan[0]["action"], "review")

    def test_canonical_drive_links_only(self):
        from crm_data.sheet_catalog import drive_id
        self.assertEqual(drive_id("https://drive.google.com/file/d/FakeDriveFile123/view"), "FakeDriveFile123")
        for bad in ("https://evil.invalid/file/d/FakeDriveFile123/view",
                    "https://drive.google.com.evil.invalid/file/d/FakeDriveFile123/view",
                    "https://drive.google.com/file/d/FakeDriveFile123%2Fother/view"):
            self.assertIsNone(drive_id(bad))

    def test_disallowed_private_drive_metadata_never_downloads(self):
        from unittest.mock import MagicMock, patch
        from crm_data.sheet_catalog import image_bytes
        folder = "ConfiguredFolder123"
        url = "https://drive.google.com/file/d/FakeDriveFile123/view"
        for metadata in (
            {"parents": ["OtherFolder123"], "size": "12", "mimeType": "image/png"},
            {"parents": [folder], "size": "12", "mimeType": "application/pdf"},
            {"parents": [folder], "size": "3000000", "mimeType": "image/png"},
        ):
            with patch("crm_data.sheet_catalog.google_session") as factory:
                session = factory.return_value.__enter__.return_value
                session.get.return_value = MagicMock(status_code=200, json=lambda: metadata)
                self.assertIsNone(image_bytes({"image_folder_id":folder},url))
                self.assertEqual(session.get.call_count, 1)
                self.assertNotIn("alt", session.get.call_args.kwargs["params"])
        with patch("crm_data.sheet_catalog.google_session") as factory:
            self.assertIsNone(image_bytes({},url))
            factory.assert_not_called()
