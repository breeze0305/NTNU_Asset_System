import json
import tempfile
import unittest
from io import BytesIO
from pathlib import Path

import app as lab_app


class LabManagementSmokeTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        data_dir = Path(self.tmpdir.name) / "data"
        lab_app.DATA_DIR = data_dir
        lab_app.PHOTOS_DIR = data_dir / "photos"
        lab_app.ASSETS_FILE = data_dir / "assets.json"
        lab_app.USERS_FILE = data_dir / "users.json"
        lab_app.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
        lab_app.ensure_storage()
        lab_app.save_assets([])
        self.client = lab_app.app.test_client()

    def tearDown(self):
        self.tmpdir.cleanup()

    def login(self):
        return self.client.post(
            "/login",
            data={"username": "admin", "password": "admin"},
            follow_redirects=True,
        )

    def sample_asset(self):
        return {
            "取得日期": "113.03.15",
            "財產編號": "3140101-003",
            "財產分號": "0046381",
            "財產名稱": "個人電腦",
            "財產別名": "個人電腦(無螢幕)",
            "型式": "S500TE",
            "廠牌": "ASUS",
            "數量": "1",
            "金額": "37000",
            "使用年限": "4",
            "保管單位": "跨域科技產業創新研究學院",
            "保管人": "陳怡韵",
            "使用單位": "電機工程學系",
            "使用人": "林政宏",
            "存置地點": "機電大樓TB511",
        }

    def test_empty_homepage_and_admin_login(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("尚未建立財產資料", response.get_data(as_text=True))

        response = self.login()
        self.assertEqual(response.status_code, 200)
        self.assertIn("管理後台", response.get_data(as_text=True))

    def test_admin_can_create_view_export_and_delete_asset(self):
        self.login()
        response = self.client.post(
            "/admin/assets/new",
            data=self.sample_asset(),
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        assets = lab_app.load_assets()
        self.assertEqual(len(assets), 1)
        self.assertEqual(assets[0]["上傳者"], "admin")
        self.assertEqual(assets[0]["財產名稱"], "個人電腦")

        asset_id = assets[0]["id"]
        response = self.client.get(f"/assets/{asset_id}")
        self.assertEqual(response.status_code, 200)
        self.assertIn("個人電腦", response.get_data(as_text=True))

        response = self.client.get("/admin/export.zip")
        self.assertEqual(response.status_code, 200)
        self.assertIn("zip", response.headers["Content-Type"])

        response = self.client.post(f"/admin/assets/{asset_id}/delete", follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(lab_app.load_assets(), [])

    def test_admin_can_import_user_upload_json_without_system_fields(self):
        self.login()
        payload = json.dumps(self.sample_asset(), ensure_ascii=False).encode("utf-8")
        response = self.client.post(
            "/admin/import",
            data={"file": (BytesIO(payload), "asset.json")},
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        assets = lab_app.load_assets()
        self.assertEqual(len(assets), 1)
        self.assertEqual(assets[0]["上傳者"], "admin")
        self.assertEqual(assets[0]["photos"], [])
        self.assertEqual(assets[0]["財產編號"], "3140101-003")


if __name__ == "__main__":
    unittest.main()
