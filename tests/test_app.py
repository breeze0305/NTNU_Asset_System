import json
import re
import tempfile
import threading
import time
import unittest
import zipfile
from unittest.mock import patch
from io import BytesIO
from datetime import datetime
from pathlib import Path

import app as lab_app


class LabManagementSmokeTest(unittest.TestCase):
    def reset_backup_worker_state(self):
        if lab_app._backup_worker_lock_file is not None:
            lab_app.release_backup_worker_lock(lab_app._backup_worker_lock_file)
        lab_app._backup_worker_lock_file = None
        lab_app._backup_worker_started = False

    def setUp(self):
        self.reset_backup_worker_state()
        self.tmpdir = tempfile.TemporaryDirectory()
        data_dir = Path(self.tmpdir.name) / "data"
        lab_app.DATA_DIR = data_dir
        lab_app.PHOTOS_DIR = data_dir / "photos"
        lab_app.ASSETS_FILE = data_dir / "assets.json"
        lab_app.USERS_FILE = data_dir / "users.json"
        lab_app.ACTIVITY_LOGS_FILE = data_dir / "activity_logs.json"
        lab_app.BACKUPS_DIR = data_dir / "backups"
        lab_app.BACKUP_STATE_FILE = data_dir / "backup_state.json"
        lab_app.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
        lab_app.ensure_storage()
        lab_app.save_assets([])
        self.client = lab_app.app.test_client()

    def tearDown(self):
        self.reset_backup_worker_state()
        self.tmpdir.cleanup()

    def login(self, username="admin", password="admin"):
        return self.client.post(
            "/login",
            data={"username": username, "password": password},
            follow_redirects=True,
        )

    def create_viewer(self):
        users = lab_app.load_users()
        users.append(
            {
                "id": "viewer",
                "username": "viewer",
                "password_hash": lab_app.generate_password_hash("viewer"),
                "role": "viewer",
                "created_at": lab_app.now_text(),
                "updated_at": lab_app.now_text(),
            }
        )
        lab_app.save_users(users)

    def create_uploader(self):
        users = lab_app.load_users()
        users.append(
            {
                "id": "uploader",
                "username": "uploader",
                "password_hash": lab_app.generate_password_hash("uploader"),
                "role": "uploader",
                "created_at": lab_app.now_text(),
                "updated_at": lab_app.now_text(),
            }
        )
        lab_app.save_users(users)

    def create_org_user(self, username, password, role, organization):
        users = lab_app.load_users()
        users.append(
            {
                "id": username,
                "username": username,
                "password_hash": lab_app.generate_password_hash(password),
                "role": role,
                "organization": organization,
                "created_at": lab_app.now_text(),
                "updated_at": lab_app.now_text(),
            }
        )
        lab_app.save_users(users)

    def sample_asset(self):
        return {
            "取得日期": "115.01.15",
            "財產編號": "EXAMPLE-001",
            "財產分號": "0001",
            "財產名稱": "範例設備",
            "財產別名": "範例設備（不含配件）",
            "型式": "MODEL-001",
            "廠牌": "ExampleBrand",
            "數量": "1",
            "金額": "10000",
            "使用年限": "4",
            "保管單位": "範例保管單位",
            "保管人": "範例保管人",
            "使用單位": "範例使用單位",
            "使用人": "範例使用者",
            "存置地點": "範例地點-A101",
            "備註": "所有內容均為虛構範例",
        }

    def image_bytes(self, image_format: str, *, mode: str = "RGB") -> bytes:
        image = lab_app.Image.new(mode, (4, 3), (255, 0, 0, 128) if mode == "RGBA" else "red")
        output = BytesIO()
        if image_format == "HEIF":
            lab_app.pillow_heif.from_pillow(image).save(output)
        else:
            image.save(output, format=image_format)
        return output.getvalue()

    def assert_asset_initial_visibility(self, page, asset, expected):
        expected_value = "true" if expected else "false"
        self.assertIn(
            f'data-asset-id="{asset["id"]}" data-initially-visible="{expected_value}"',
            page,
        )

    def test_homepage_requires_login_and_admin_can_login(self):
        self.assertFalse(lab_app.APP_DEBUG)
        self.assertEqual(lab_app.APP_HOST, "0.0.0.0")
        response = self.client.get("/")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response.headers["Location"])

        response = self.login()
        self.assertEqual(response.status_code, 200)
        self.assertIn("財產清單", response.get_data(as_text=True))

        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn("沒有符合條件的財產資料", page)
        self.assertEqual(page.count('class="filter-row"'), 1)
        self.assertIn('id="add-filter"', page)
        self.assertIn("data-live-filter-form", page)
        self.assertIn("applyLiveFilters", page)
        self.assertNotIn("event.preventDefault()", page)
        self.assertIn('method="get" action="/"', page)
        self.assertIn("/activity/search", page)
        self.assertIn('name="filter_logic"', page)
        self.assertIn('<option value="and" selected>AND</option>', page)
        self.assertIn('<option value="or" >OR</option>', page)
        self.assertIn(f'{json.dumps("取得日期")}: "date"', page)
        self.assertIn(f'{json.dumps("金額")}: "number"', page)
        self.assertIn(f'{json.dumps("保管人")}: "select"', page)
        self.assertIn(f'{json.dumps("select")}: {json.dumps(["equals"])}', page)
        self.assertIn("if (kind === 'select') return String(fieldValue || '') === String(expectedValue || '');", page)
        self.assertIn(
            f'{json.dumps("text")}: {json.dumps(["contains", "equals"])}',
            page,
        )
        self.assertIn("if (operator === 'contains') return actualText.includes(expectedText);", page)
        operator_markup = page.split('<select name="filter_op">', 1)[1].split("</select>", 1)[0]
        self.assertIn('<option value="equals" selected>等於</option>', operator_markup)
        self.assertNotIn('value="contains"', operator_markup)
        self.assertIn("filter-value-control", page)



    def test_login_redirects_only_to_safe_local_urls(self):
        response = self.client.post(
            "/login",
            query_string={"next": "/?q=asset"},
            data={"username": "admin", "password": "admin"},
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/?q=asset")
        self.client.post("/logout")

        unsafe_targets = [
            "//evil.example/path",
            "https://evil.example/path",
            "/\\evil.example",
            "/%5cevil.example",
            "/%252f%252fevil.example",
        ]
        for target in unsafe_targets:
            with self.subTest(target=target):
                response = self.client.post(
                    "/login",
                    query_string={"next": target},
                    data={"username": "admin", "password": "admin"},
                    follow_redirects=False,
                )
                self.assertEqual(response.status_code, 302)
                self.assertEqual(response.headers["Location"], "/")
                self.client.post("/logout")

    def test_login_attempts_lock_account_and_expire(self):
        self.create_viewer()
        started_at = datetime(2026, 7, 24, 10, 0, 0)

        with patch.object(lab_app, "login_now", return_value=started_at):
            for _ in range(lab_app.LOGIN_ATTEMPT_LIMIT):
                response = self.client.post(
                    "/login",
                    data={"username": "viewer", "password": "wrong"},
                    follow_redirects=False,
                )
                self.assertEqual(response.status_code, 200)
                self.assertIn("帳號或密碼錯誤", response.get_data(as_text=True))

            response = self.client.post(
                "/login",
                data={"username": "viewer", "password": "viewer"},
                follow_redirects=False,
            )
        self.assertEqual(response.status_code, 200)
        with self.client.session_transaction() as login_session:
            self.assertNotIn("username", login_session)

        viewer = next(user for user in lab_app.load_users() if user["username"] == "viewer")
        self.assertEqual(viewer["failed_login_attempts"], lab_app.LOGIN_ATTEMPT_LIMIT)
        self.assertEqual(
            viewer["locked_until"],
            lab_app.login_timestamp(started_at + lab_app.LOGIN_LOCKOUT_DURATION),
        )

        after_lockout = started_at + lab_app.LOGIN_LOCKOUT_DURATION + lab_app.timedelta(seconds=1)
        with patch.object(lab_app, "login_now", return_value=after_lockout):
            response = self.client.post(
                "/login",
                data={"username": "viewer", "password": "viewer"},
                follow_redirects=False,
            )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/")
        viewer = next(user for user in lab_app.load_users() if user["username"] == "viewer")
        for field in ("failed_login_attempts", "failed_login_started_at", "locked_until"):
            self.assertNotIn(field, viewer)

    def test_successful_login_clears_failure_counter(self):
        self.create_viewer()
        attempted_at = datetime(2026, 7, 24, 11, 0, 0)
        with patch.object(lab_app, "login_now", return_value=attempted_at):
            for _ in range(2):
                self.client.post(
                    "/login",
                    data={"username": "viewer", "password": "wrong"},
                )
            response = self.client.post(
                "/login",
                data={"username": "viewer", "password": "viewer"},
                follow_redirects=False,
            )

        self.assertEqual(response.status_code, 302)
        viewer = next(user for user in lab_app.load_users() if user["username"] == "viewer")
        for field in ("failed_login_attempts", "failed_login_started_at", "locked_until"):
            self.assertNotIn(field, viewer)

    def test_csrf_protects_form_and_json_posts(self):
        original_setting = lab_app.app.config.get("WTF_CSRF_ENABLED")
        lab_app.app.config["WTF_CSRF_ENABLED"] = True
        try:
            response = self.client.post(
                "/login",
                data={"username": "admin", "password": "admin"},
            )
            self.assertEqual(response.status_code, 400)

            login_page = self.client.get("/login")
            login_html = login_page.get_data(as_text=True)
            token_match = re.search(r'name="csrf_token" value="([^"]+)"', login_html)
            self.assertIsNotNone(token_match)
            token = token_match.group(1)
            response = self.client.post(
                "/login",
                data={"username": "admin", "password": "admin", "csrf_token": token},
                follow_redirects=False,
            )
            self.assertEqual(response.status_code, 302)

            index_page = self.client.get("/")
            index_html = index_page.get_data(as_text=True)
            self.assertIn('<meta name="csrf-token"', index_html)
            self.assertIn('name="csrf_token"', index_html)
            self.assertIn("X-CSRFToken", index_html)
            meta_match = re.search(r'<meta name="csrf-token" content="([^"]+)">', index_html)
            self.assertIsNotNone(meta_match)
            token = meta_match.group(1)

            payload = {"query": "", "filters": [], "filter_logic": "and", "result_count": 0}
            response = self.client.post("/activity/search", json=payload)
            self.assertEqual(response.status_code, 400)
            response = self.client.post(
                "/activity/search",
                json=payload,
                headers={"X-CSRFToken": token},
            )
            self.assertEqual(response.status_code, 200)
        finally:
            lab_app.app.config["WTF_CSRF_ENABLED"] = original_setting

    def test_admin_actions_are_available_on_homepage(self):
        lab_app.save_assets([lab_app.normalize_asset(self.sample_asset(), uploader="admin")])
        response = self.login()
        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn("新增財產", page)
        self.assertIn("匯入資料", page)
        self.assertIn("匯出 ZIP", page)
        self.assertIn("編輯", page)
        self.assertIn("刪除", page)
        self.assertIn('id="select-all-assets"', page)
        self.assertIn('class="select-all-checkbox"', page)
        self.assertNotIn('select-all-heading', page)
        self.assertIn("bulk-delete-form", page)
        self.assertIn("floating-bulk-actions", page)
        self.assertIn('class="action-cell"', page)
        self.assertIn('class="actions table-actions"', page)
        self.assertIn("建議報廢", page)
        self.assertIn("報廢", page)
        self.assertIn("恢復使用", page)
        self.assertIn("確定要將勾選的財產標記為建議報廢？", page)
        self.assertIn("確定要將勾選的財產報廢？", page)
        self.assertIn("確定要將勾選的財產恢復使用？", page)
        self.assertIn("確定要刪除勾選的財產？", page)
        self.assertNotIn("管理後台", page)

        response = self.client.get("/admin/users")
        self.assertEqual(response.status_code, 200)
        self.assertIn("Uploader", response.get_data(as_text=True))

    def test_global_admin_only_manages_organizations_and_managers(self):
        response = self.login("system-admin", "admin")
        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn("組織管理", page)
        self.assertIn("全域 Admin 密碼", page)
        self.assertIn(lab_app.DEFAULT_ORG_SLUG, page)
        self.assertNotIn("財產清單", page)
        self.assertNotIn("新增財產", page)

        response = self.client.get("/", follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn("組織管理", response.get_data(as_text=True))

        response = self.client.post(
            "/admin/organizations",
            data={
                "name": "Second Lab",
                "slug": "second-lab",
                "manager_username": "second-manager",
                "manager_password": "secret",
            },
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn("Second Lab", page)
        self.assertIn("second-manager", page)

        self.client.post("/logout")
        response = self.login("second-manager", "secret")
        self.assertEqual(response.status_code, 200)
        self.assertIn("財產清單", response.get_data(as_text=True))

    def test_global_admin_cannot_access_org_assets_or_photos(self):
        asset = lab_app.normalize_asset(self.sample_asset(), uploader="admin")
        asset["財產名稱"] = "隔離機密財產"
        asset["photos"] = [
            {
                "filename": "secret.jpg",
                "path": f"photos/{asset['id']}/secret.jpg",
            }
        ]
        lab_app.save_assets([asset])
        photo_dir = lab_app.org_photos_dir() / asset["id"]
        photo_dir.mkdir(parents=True, exist_ok=True)
        (photo_dir / "secret.jpg").write_bytes(b"secret photo bytes")

        self.login("system-admin", "admin")
        for path in (
            "/",
            f"/assets/{asset['id']}",
            f"/photos/{asset['id']}/secret.jpg",
        ):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 302)
                self.assertIn("/admin/organizations", response.headers["Location"])
                self.assertNotIn("隔離機密財產", response.get_data(as_text=True))
                self.assertNotEqual(response.get_data(), b"secret photo bytes")

        for path, payload in (
            ("/activity/search", {"query": "機密", "filters": [], "result_count": 1}),
            (f"/assets/{asset['id']}/photos", None),
        ):
            with self.subTest(path=path):
                if payload is None:
                    response = self.client.post(path)
                else:
                    response = self.client.post(path, json=payload)
                self.assertEqual(response.status_code, 302)
                self.assertIn("/admin/organizations", response.headers["Location"])

        logs = lab_app.read_json(lab_app.global_activity_logs_file(), [])
        self.assertTrue(any(log.get("action") == "組織財產訪問被拒" for log in logs))

    def test_global_admin_can_change_own_password(self):
        self.login("system-admin", "admin")
        before = next(user for user in lab_app.load_users() if user["username"] == "system-admin")
        old_session_version = before["session_version"]

        response = self.client.post(
            "/admin/account/password",
            data={"password": "new-admin-pass", "password_confirm": "new-admin-pass"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn("已更新全域 Admin 密碼", page)
        self.assertIn("請重新登入", page)
        with self.client.session_transaction() as login_session:
            self.assertNotIn("username", login_session)

        after = next(user for user in lab_app.load_users() if user["username"] == "system-admin")
        self.assertNotEqual(after["session_version"], old_session_version)
        response = self.login("system-admin", "admin")
        self.assertIn("帳號或密碼錯誤", response.get_data(as_text=True))
        response = self.login("system-admin", "new-admin-pass")
        self.assertEqual(response.status_code, 200)
        self.assertIn("組織管理", response.get_data(as_text=True))

    def test_global_admin_password_update_rejects_same_or_mismatched_password(self):
        self.login("system-admin", "admin")
        before = next(user for user in lab_app.load_users() if user["username"] == "system-admin")

        response = self.client.post(
            "/admin/account/password",
            data={"password": "admin", "password_confirm": "admin"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("新密碼不能與目前密碼相同", response.get_data(as_text=True))
        after_same = next(user for user in lab_app.load_users() if user["username"] == "system-admin")
        self.assertEqual(after_same["session_version"], before["session_version"])

        response = self.client.post(
            "/admin/account/password",
            data={"password": "one", "password_confirm": "two"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("兩次輸入的密碼不一致", response.get_data(as_text=True))

        self.client.post("/logout")
        response = self.login("system-admin", "admin")
        self.assertEqual(response.status_code, 200)
        self.assertIn("組織管理", response.get_data(as_text=True))

    def test_global_admin_reset_invalidates_manager_sessions(self):
        self.create_org_user("other-manager", "old-manager-pass", "manager", lab_app.DEFAULT_ORG_SLUG)
        manager_client = lab_app.app.test_client()
        response = manager_client.post(
            "/login",
            data={"username": "other-manager", "password": "old-manager-pass"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("財產清單", response.get_data(as_text=True))

        self.login("system-admin", "admin")
        manager = next(user for user in lab_app.load_users() if user["username"] == "other-manager")
        old_session_version = manager["session_version"]

        response = self.client.post(
            f"/admin/organizations/{lab_app.DEFAULT_ORG_SLUG}/managers/{manager['id']}/update",
            data={"password": "old-manager-pass"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("新密碼不能與目前密碼相同", response.get_data(as_text=True))
        unchanged = next(user for user in lab_app.load_users() if user["id"] == manager["id"])
        self.assertEqual(unchanged["session_version"], old_session_version)
        self.assertEqual(manager_client.get("/").status_code, 200)

        response = self.client.post(
            f"/admin/organizations/{lab_app.DEFAULT_ORG_SLUG}/managers/{manager['id']}/update",
            data={"password": "new-manager-pass"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("已更新 Manager", response.get_data(as_text=True))
        changed = next(user for user in lab_app.load_users() if user["id"] == manager["id"])
        self.assertNotEqual(changed["session_version"], old_session_version)

        response = manager_client.get("/", follow_redirects=False)
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response.headers["Location"])
        response = manager_client.post(
            "/login",
            data={"username": "other-manager", "password": "old-manager-pass"},
        )
        self.assertIn("帳號或密碼錯誤", response.get_data(as_text=True))
        response = manager_client.post(
            "/login",
            data={"username": "other-manager", "password": "new-manager-pass"},
            follow_redirects=True,
        )
        self.assertIn("財產清單", response.get_data(as_text=True))

    def test_org_manager_reset_rejects_same_password_and_invalidates_viewer(self):
        self.create_viewer()
        viewer_client = lab_app.app.test_client()
        response = viewer_client.post(
            "/login",
            data={"username": "viewer", "password": "viewer"},
            follow_redirects=True,
        )
        self.assertIn("財產清單", response.get_data(as_text=True))

        self.login()
        viewer = next(user for user in lab_app.load_users() if user["username"] == "viewer")
        old_session_version = viewer["session_version"]
        response = self.client.post(
            f"/admin/users/{viewer['id']}/update",
            data={"role": "uploader", "password": "viewer"},
            follow_redirects=True,
        )
        self.assertIn("新密碼不能與目前密碼相同", response.get_data(as_text=True))
        unchanged = next(user for user in lab_app.load_users() if user["id"] == viewer["id"])
        self.assertEqual(unchanged["role"], "viewer")
        self.assertEqual(unchanged["session_version"], old_session_version)
        self.assertEqual(viewer_client.get("/").status_code, 200)

        response = self.client.post(
            f"/admin/users/{viewer['id']}/update",
            data={"role": "viewer", "password": "new-viewer-pass"},
            follow_redirects=True,
        )
        self.assertIn("已更新使用者", response.get_data(as_text=True))
        changed = next(user for user in lab_app.load_users() if user["id"] == viewer["id"])
        self.assertNotEqual(changed["session_version"], old_session_version)

        response = viewer_client.get("/", follow_redirects=False)
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response.headers["Location"])
        response = viewer_client.post(
            "/login",
            data={"username": "viewer", "password": "viewer"},
        )
        self.assertIn("帳號或密碼錯誤", response.get_data(as_text=True))
        response = viewer_client.post(
            "/login",
            data={"username": "viewer", "password": "new-viewer-pass"},
            follow_redirects=True,
        )
        self.assertIn("財產清單", response.get_data(as_text=True))

    def test_org_manager_changing_own_password_logs_out(self):
        self.login()
        manager = next(user for user in lab_app.load_users() if user["username"] == "admin")
        response = self.client.post(
            f"/admin/users/{manager['id']}/update",
            data={"role": "manager", "password": "new-manager-pass"},
            follow_redirects=True,
        )
        page = response.get_data(as_text=True)
        self.assertIn("已更新使用者密碼", page)
        self.assertIn("請重新登入", page)
        with self.client.session_transaction() as login_session:
            self.assertNotIn("username", login_session)

        response = self.login("admin", "admin")
        self.assertIn("帳號或密碼錯誤", response.get_data(as_text=True))
        response = self.login("admin", "new-manager-pass")
        self.assertIn("財產清單", response.get_data(as_text=True))

    def test_organizations_have_isolated_assets_photos_and_logs(self):
        lab_app.save_assets([lab_app.normalize_asset({**self.sample_asset(), "財產編號": "DEFAULT-ONLY"}, uploader="admin")])
        lab_app.save_organizations(
            lab_app.load_organizations()
            + [
                {
                    "id": "other-lab",
                    "slug": "other-lab",
                    "name": "Other Lab",
                    "created_at": lab_app.now_text(),
                    "updated_at": lab_app.now_text(),
                }
            ]
        )
        lab_app.ensure_org_files("other-lab")
        self.create_org_user("other-manager", "other", "manager", "other-lab")
        other_asset = lab_app.normalize_asset({**self.sample_asset(), "財產編號": "OTHER-ONLY"}, uploader="other-manager")
        other_asset["photos"] = [{"filename": "secret.jpg", "path": f"photos/{other_asset['id']}/secret.jpg"}]
        lab_app.save_assets([other_asset], org_slug="other-lab")
        photo_dir = lab_app.org_photos_dir("other-lab") / other_asset["id"]
        photo_dir.mkdir(parents=True, exist_ok=True)
        (photo_dir / "secret.jpg").write_bytes(b"other photo")

        self.login()
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn("DEFAULT-ONLY", page)
        self.assertNotIn("OTHER-ONLY", page)
        response = self.client.get(f"/assets/{other_asset['id']}")
        self.assertEqual(response.status_code, 404)
        response = self.client.get(f"/photos/{other_asset['id']}/secret.jpg")
        self.assertEqual(response.status_code, 404)

        self.client.post("/logout")
        self.login("other-manager", "other")
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn("OTHER-ONLY", page)
        self.assertNotIn("DEFAULT-ONLY", page)
        response = self.client.get(f"/photos/{other_asset['id']}/secret.jpg")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_data(), b"other photo")
        response.close()

        lab_app.write_json(lab_app.org_activity_logs_file(lab_app.DEFAULT_ORG_SLUG), [{"action": "DEFAULT_LOG"}])
        lab_app.write_json(lab_app.org_activity_logs_file("other-lab"), [{"action": "OTHER_LOG"}])
        response = self.client.get("/admin/users")
        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn("OTHER_LOG", page)
        self.assertNotIn("DEFAULT_LOG", page)


    def test_hidden_table_columns_are_only_on_detail_page(self):
        asset = lab_app.normalize_asset(self.sample_asset(), uploader="admin")
        lab_app.save_assets([asset])
        self.login()

        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn("<th>序號</th>", page)
        self.assertNotIn("<th>index</th>", page)
        self.assertIn("<th>取得日期</th>", page)
        self.assertIn("<th>備註</th>", page)
        self.assertIn("<td>1</td>", page)
        self.assertIn("115.01.15", page)
        self.assertIn("所有內容均為虛構範例", page)
        for field in ["數量", "金額", "保管人", "使用人"]:
            self.assertNotIn(f"<th>{field}</th>", page)
        self.assertNotIn("<td>10000</td>", page)
        self.assertNotIn("<td>範例保管人</td>", page)

        response = self.client.get(f"/assets/{asset['id']}")
        self.assertEqual(response.status_code, 200)
        detail_page = response.get_data(as_text=True)
        for field in ["數量", "金額", "保管人", "使用人", "序號"]:
            self.assertIn(field, detail_page)
        self.assertIn("10000", detail_page)
        self.assertIn("範例保管人", detail_page)


    def test_homepage_photo_preview_only_for_assets_with_photos(self):
        with_photo = lab_app.normalize_asset(self.sample_asset(), uploader="admin")
        with_photo["photos"] = [
            {"filename": "one.jpg", "path": f"photos/{with_photo['id']}/one.jpg"},
            {"filename": "two.jpg", "path": f"photos/{with_photo['id']}/two.jpg"},
        ]
        without_photo = lab_app.normalize_asset(self.sample_asset(), uploader="admin")
        without_photo["財產編號"] = "NO-PHOTO"
        lab_app.save_assets([with_photo, without_photo])
        self.login()

        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertEqual(page.count('class="asset-row has-photo-preview"'), 1)
        self.assertIn("asset-photo-preview", page)
        self.assertIn("preview.offsetWidth || 630", page)
        self.assertIn("preloadPreviewImage", page)
        self.assertIn("_retry", page)
        self.assertIn(f"/photos/{with_photo['id']}/one.jpg", page)
        self.assertIn(f"/photos/{with_photo['id']}/two.jpg", page)
        self.assertNotIn(f"/photos/{without_photo['id']}/", page)


    def test_detail_page_photos_can_open_lightbox(self):
        asset = lab_app.normalize_asset(self.sample_asset(), uploader="admin")
        asset["photos"] = [
            {"filename": "detail.jpg", "path": f"photos/{asset['id']}/detail.jpg"},
        ]
        lab_app.save_assets([asset])
        self.login()

        response = self.client.get(f"/assets/{asset['id']}")
        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn("photo-zoom-trigger", page)
        self.assertIn("photo-lightbox", page)
        self.assertIn("放大查看 detail.jpg", page)
        self.assertIn(f"/photos/{asset['id']}/detail.jpg", page)
        self.assertIn("data-resilient-image", page)
        self.assertIn("preloadLightboxImage", page)
        self.assertIn("addEventListener('wheel'", page)
        self.assertIn("scale(${zoom})", page)

    def test_photo_route_blocks_directory_traversal(self):
        asset = lab_app.normalize_asset(self.sample_asset(), uploader="admin")
        asset["photos"] = [
            {"filename": "safe.jpg", "path": f"photos/{asset['id']}/safe.jpg"},
        ]
        lab_app.save_assets([asset])
        photo_dir = lab_app.PHOTOS_DIR / asset["id"]
        photo_dir.mkdir(parents=True, exist_ok=True)
        (photo_dir / "safe.jpg").write_bytes(b"safe image")
        self.login()

        response = self.client.get("/photos/../users.json")
        self.assertEqual(response.status_code, 404)
        self.assertNotIn("password_hash", response.get_data(as_text=True))

        response = self.client.get(f"/photos/{asset['id']}/users.json")
        self.assertEqual(response.status_code, 404)

        response = self.client.get(f"/photos/{asset['id']}/safe.jpg")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_data(), b"safe image")
        self.assertIn("max-age=2592000", response.headers.get("Cache-Control", ""))
        response.close()


    def test_admin_can_bulk_delete_selected_assets_from_homepage(self):
        self.login()
        first = self.sample_asset()
        first["財產編號"] = "DELETE-1"
        second = self.sample_asset()
        second["財產編號"] = "KEEP-1"
        third = self.sample_asset()
        third["財產編號"] = "DELETE-2"
        lab_app.save_assets(
            [
                lab_app.normalize_asset(first, uploader="admin"),
                lab_app.normalize_asset(second, uploader="admin"),
                lab_app.normalize_asset(third, uploader="admin"),
            ]
        )
        assets = lab_app.load_assets()
        response = self.client.post(
            "/admin/assets/bulk-delete",
            data={"asset_ids": [assets[0]["id"], assets[2]["id"]]},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("已刪除 2 筆財產", response.get_data(as_text=True))
        remaining = lab_app.load_assets()
        self.assertEqual(len(remaining), 1)
        self.assertEqual(remaining[0]["財產編號"], "KEEP-1")
        self.assertEqual(remaining[0]["index"], 1)

    def test_admin_can_bulk_update_selected_asset_statuses(self):
        self.login()
        first = lab_app.normalize_asset(self.sample_asset(), uploader="admin")
        second = lab_app.normalize_asset(self.sample_asset(), uploader="admin")
        second["財產編號"] = "BULK-STATUS-2"
        lab_app.save_assets([first, second])
        assets = lab_app.load_assets()

        response = self.client.post(
            "/admin/assets/bulk-status",
            data={"asset_ids": [assets[0]["id"], assets[1]["id"]], "狀態": "報廢"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("已將 2 筆財產報廢", response.get_data(as_text=True))
        self.assertEqual([asset["狀態"] for asset in lab_app.load_assets()], ["報廢", "報廢"])

        response = self.client.post(
            "/admin/assets/bulk-status",
            data={"asset_ids": [assets[1]["id"]], "狀態": "建議報廢"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("已將 1 筆財產標記為建議報廢", response.get_data(as_text=True))
        self.assertEqual(lab_app.load_assets()[1]["狀態"], "建議報廢")

        response = self.client.post(
            "/admin/assets/bulk-status",
            data={"asset_ids": [assets[0]["id"]], "狀態": "使用中"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        updated_assets = lab_app.load_assets()
        self.assertEqual(updated_assets[0]["狀態"], "使用中")
        self.assertEqual(updated_assets[1]["狀態"], "建議報廢")

    def test_bulk_delete_requires_a_selection(self):
        self.login()
        response = self.client.post("/admin/assets/bulk-delete", data={}, follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn("請先勾選要刪除的財產", response.get_data(as_text=True))

    def test_bulk_status_requires_a_selection(self):
        self.login()
        response = self.client.post("/admin/assets/bulk-status", data={"狀態": "報廢"}, follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn("請先勾選要更新狀態的財產", response.get_data(as_text=True))

    def test_viewer_can_view_assets_but_not_admin_pages(self):
        lab_app.save_assets([lab_app.normalize_asset(self.sample_asset(), uploader="admin")])
        self.create_viewer()

        response = self.login("viewer", "viewer")
        self.assertEqual(response.status_code, 200)
        self.assertIn("財產清單", response.get_data(as_text=True))

        asset_id = lab_app.load_assets()[0]["id"]
        response = self.client.get(f"/assets/{asset_id}")
        self.assertEqual(response.status_code, 200)
        self.assertIn("範例設備", response.get_data(as_text=True))

        response = self.client.get("/admin", follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn("財產清單", page)
        self.assertNotIn("新增財產", page)
        self.assertNotIn("bulk-delete-form", page)

    def test_uploader_can_only_upload_photos(self):
        asset = lab_app.normalize_asset(self.sample_asset(), uploader="admin")
        lab_app.save_assets([asset])
        self.create_uploader()

        response = self.login("uploader", "uploader")
        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertNotIn("新增財產", page)
        self.assertNotIn("編輯", page)
        self.assertNotIn("刪除", page)

        response = self.client.get(f"/assets/{asset['id']}")
        self.assertEqual(response.status_code, 200)
        detail_page = response.get_data(as_text=True)
        self.assertIn("photo-upload-form", detail_page)
        self.assertIn("上傳照片", detail_page)
        self.assertNotIn("刪除照片", detail_page)
        self.assertNotIn("更新狀態", detail_page)

        response = self.client.post(
            f"/assets/{asset['id']}/photos",
            data={"photos": (BytesIO(self.image_bytes("JPEG")), "uploaded.jpg")},
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("已上傳 1 張照片", response.get_data(as_text=True))
        updated = lab_app.load_assets()[0]
        self.assertEqual(len(updated["photos"]), 1)
        self.assertEqual(updated["photos"][0]["filename"], "uploaded.jpg")
        self.assertEqual(updated["photos"][0]["uploaded_by"], "uploader")
        self.assertEqual(updated["修改者"], "uploader")

        response = self.client.post(
            f"/admin/assets/{asset['id']}/photos/0/delete",
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("此功能需要組織 Manager 權限", response.get_data(as_text=True))
        self.assertEqual(len(lab_app.load_assets()[0]["photos"]), 1)

    def test_photo_upload_validates_size_and_normalizes_formats(self):
        asset = lab_app.normalize_asset(self.sample_asset(), uploader="admin")
        lab_app.save_assets([asset])
        self.create_uploader()
        self.login("uploader", "uploader")

        response = self.client.post(
            f"/assets/{asset['id']}/photos",
            data={
                "photos": [
                    (BytesIO(self.image_bytes("JPEG")), "camera.jpeg"),
                    (BytesIO(self.image_bytes("PNG", mode="RGBA")), "transparent.png"),
                    (BytesIO(self.image_bytes("WEBP")), "browser.webp"),
                    (BytesIO(self.image_bytes("HEIF")), "phone.heic"),
                ]
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("已上傳 4 張照片", response.get_data(as_text=True))

        photos = lab_app.load_assets()[0]["photos"]
        self.assertEqual(
            [Path(photo["path"]).suffix for photo in photos],
            [".jpg", ".png", ".jpg", ".jpg"],
        )
        self.assertEqual(
            [photo["filename"] for photo in photos],
            ["camera.jpeg", "transparent.png", "browser.webp", "phone.heic"],
        )
        expected_formats = ["JPEG", "PNG", "JPEG", "JPEG"]
        for photo, expected_format in zip(photos, expected_formats):
            stored_path = lab_app.org_data_dir() / photo["path"]
            with lab_app.Image.open(stored_path) as stored:
                self.assertEqual(stored.format, expected_format)
                self.assertNotIn("exif", stored.info)

        invalid_uploads = [
            (b"not an image", "forged.jpg", "不是有效的照片檔案"),
            (self.image_bytes("GIF"), "animation.gif", "格式不支援"),
            (b"x" * (lab_app.MAX_PHOTO_SIZE + 1), "oversized.png", "超過單檔 16MB"),
        ]
        for data, filename, error_text in invalid_uploads:
            with self.subTest(filename=filename):
                response = self.client.post(
                    f"/assets/{asset['id']}/photos",
                    data={"photos": (BytesIO(data), filename)},
                    content_type="multipart/form-data",
                    follow_redirects=True,
                )
                self.assertEqual(response.status_code, 200)
                self.assertIn(error_text, response.get_data(as_text=True))
                self.assertEqual(len(lab_app.load_assets()[0]["photos"]), 4)

        with patch.object(lab_app, "MAX_PHOTO_PIXELS", 10):
            response = self.client.post(
                f"/assets/{asset['id']}/photos",
                data={"photos": (BytesIO(self.image_bytes("PNG")), "too-many-pixels.png")},
                content_type="multipart/form-data",
                follow_redirects=True,
            )
        self.assertEqual(response.status_code, 200)
        self.assertIn("像素尺寸過大", response.get_data(as_text=True))
        self.assertEqual(len(lab_app.load_assets()[0]["photos"]), 4)

    def test_photo_request_size_limit_is_enforced(self):
        self.assertEqual(lab_app.app.config["MAX_CONTENT_LENGTH"], 32 * 1024 * 1024)
        asset = lab_app.normalize_asset(self.sample_asset(), uploader="admin")
        lab_app.save_assets([asset])
        self.create_uploader()
        self.login("uploader", "uploader")

        original_limit = lab_app.app.config["MAX_CONTENT_LENGTH"]
        try:
            lab_app.app.config["MAX_CONTENT_LENGTH"] = 1024
            response = self.client.post(
                f"/assets/{asset['id']}/photos",
                data={"photos": (BytesIO(b"x" * 2048), "large.jpg")},
                content_type="multipart/form-data",
            )
            self.assertEqual(response.status_code, 413)
        finally:
            lab_app.app.config["MAX_CONTENT_LENGTH"] = original_limit

    def test_viewer_cannot_upload_photos(self):
        asset = lab_app.normalize_asset(self.sample_asset(), uploader="admin")
        lab_app.save_assets([asset])
        self.create_viewer()
        self.login("viewer", "viewer")

        response = self.client.get(f"/assets/{asset['id']}")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("photo-upload-form", response.get_data(as_text=True))

        response = self.client.post(
            f"/assets/{asset['id']}/photos",
            data={"photos": (BytesIO(b"fake image"), "viewer.jpg")},
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("此功能需要照片上傳權限", response.get_data(as_text=True))
        self.assertEqual(lab_app.load_assets()[0]["photos"], [])

    def test_activity_logs_record_user_actions_and_show_on_users_page(self):
        asset = lab_app.normalize_asset(self.sample_asset(), uploader="admin")
        lab_app.save_assets([asset])
        self.create_viewer()

        response = self.client.post(
            "/login",
            data={"username": "viewer", "password": "wrong"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("帳號或密碼錯誤", response.get_data(as_text=True))

        response = self.login("viewer", "viewer")
        self.assertEqual(response.status_code, 200)
        response = self.client.get(
            "/",
            query_string=[
                ("q", "範例"),
                ("filter_field", "財產名稱"),
                ("filter_op", "contains"),
                ("filter_value", "範例"),
            ],
        )
        self.assertEqual(response.status_code, 200)
        response = self.client.get(f"/assets/{asset['id']}")
        self.assertEqual(response.status_code, 200)
        response = self.client.post(
            "/activity/search",
            json={
                "query": "ExampleBrand",
                "filters": [{"field": "金額", "operator": "gt", "value": "2000"}],
                "result_count": 1,
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {"ok": True})
        response = self.client.get("/admin/users", follow_redirects=True)
        self.assertEqual(response.status_code, 200)

        self.client.post("/logout")
        self.login()
        response = self.client.get("/admin/users")
        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn("操作紀錄", page)
        self.assertIn("登入失敗", page)
        self.assertIn("登入成功", page)
        self.assertIn("瀏覽財產清單", page)
        self.assertIn("搜尋：範例", page)
        self.assertIn("篩選：財產名稱 包含 範例", page)
        self.assertIn("查看財產", page)
        self.assertIn("即時搜尋財產清單", page)
        self.assertIn("搜尋：ExampleBrand", page)
        self.assertIn("篩選：金額 大於 2000", page)
        self.assertIn("管理功能訪問被拒", page)

        logs = lab_app.load_activity_logs()
        actions = [log["action"] for log in logs]
        for action in ["登入失敗", "登入成功", "瀏覽財產清單", "查看財產", "即時搜尋財產清單", "管理功能訪問被拒"]:
            self.assertIn(action, actions)

    def test_activity_log_retention_keeps_latest_entries(self):
        self.assertEqual(lab_app.MAX_ACTIVITY_LOGS, 5000)
        logs = [
            {"action": f"事件 {index}", "sequence": index}
            for index in range(5)
        ]

        with patch.object(lab_app, "MAX_ACTIVITY_LOGS", 3):
            lab_app.save_activity_logs(logs, org_slug=lab_app.DEFAULT_ORG_SLUG)

        retained = lab_app.load_activity_logs(org_slug=lab_app.DEFAULT_ORG_SLUG)
        self.assertEqual(
            [entry["sequence"] for entry in retained],
            [2, 3, 4],
        )

    def test_text_filter_equality_matches_frontend_case_rules(self):
        raw = self.sample_asset()
        asset = lab_app.normalize_asset(raw, uploader="admin")
        asset["財產名稱"] = " ExampleBrand Workstation "
        asset["型式"] = "Model-A"

        self.assertTrue(
            lab_app.asset_matches_condition(
                asset,
                {"field": "財產名稱", "op": "equals", "value": "examplebrand workstation"},
            )
        )
        self.assertTrue(
            lab_app.asset_matches_condition(
                asset,
                {"field": "財產名稱", "op": "contains", "value": "WORKSTATION"},
            )
        )
        self.assertFalse(
            lab_app.asset_matches_condition(
                asset,
                {"field": "型式", "op": "equals", "value": "model-a"},
            )
        )

        lab_app.save_assets([asset])
        self.login()
        response = self.client.get(
            "/",
            query_string=[
                ("filter_field", "財產名稱"),
                ("filter_op", "equals"),
                ("filter_value", "examplebrand workstation"),
            ],
        )
        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assert_asset_initial_visibility(page, asset, True)
        self.assertEqual(
            lab_app.load_activity_logs()[-1]["metadata"]["result_count"],
            1,
        )

    def test_multi_field_filters_are_combined(self):
        self.login()
        first = self.sample_asset()
        first["金額"] = "10000"
        first["存置地點"] = "範例地點"
        second = self.sample_asset()
        second["財產編號"] = "LOW-PRICE"
        second["金額"] = "1000"
        second["存置地點"] = "範例地點"
        third = self.sample_asset()
        third["財產編號"] = "OTHER-PLACE"
        third["金額"] = "3000"
        third["存置地點"] = "other-lab"
        assets = [
            lab_app.normalize_asset(first, uploader="admin"),
            lab_app.normalize_asset(second, uploader="admin"),
            lab_app.normalize_asset(third, uploader="admin"),
        ]
        lab_app.save_assets(assets)

        response = self.client.get(
            "/",
            query_string=[
                ("filter_field", "金額"),
                ("filter_op", "gt"),
                ("filter_value", "2000"),
                ("filter_field", "存置地點"),
                ("filter_op", "equals"),
                ("filter_value", "範例地點"),
            ],
        )
        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn("EXAMPLE-001", page)
        self.assertIn("LOW-PRICE", page)
        self.assertIn("OTHER-PLACE", page)
        self.assert_asset_initial_visibility(page, assets[0], True)
        self.assert_asset_initial_visibility(page, assets[1], False)
        self.assert_asset_initial_visibility(page, assets[2], False)
        self.assertIn("目前顯示 1 / 共 3 筆財產", page)

    def test_multi_field_filters_can_use_or_logic(self):
        self.login()
        first = self.sample_asset()
        first["取得日期"] = "108.01.01"
        first["財產編號"] = "YEAR-108"
        second = self.sample_asset()
        second["取得日期"] = "109.01.01"
        second["財產編號"] = "YEAR-109"
        third = self.sample_asset()
        third["取得日期"] = "110.01.01"
        third["財產編號"] = "YEAR-110"
        assets = [
            lab_app.normalize_asset(first, uploader="admin"),
            lab_app.normalize_asset(second, uploader="admin"),
            lab_app.normalize_asset(third, uploader="admin"),
        ]
        lab_app.save_assets(assets)

        response = self.client.get(
            "/",
            query_string=[
                ("filter_logic", "or"),
                ("filter_field", "取得日期"),
                ("filter_op", "equals"),
                ("filter_value", "2019-01-01"),
                ("filter_field", "取得日期"),
                ("filter_op", "equals"),
                ("filter_value", "2020-01-01"),
            ],
        )
        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn('<option value="or" selected>OR</option>', page)
        self.assertIn("YEAR-108", page)
        self.assertIn("YEAR-109", page)
        self.assertIn("YEAR-110", page)
        self.assert_asset_initial_visibility(page, assets[0], True)
        self.assert_asset_initial_visibility(page, assets[1], True)
        self.assert_asset_initial_visibility(page, assets[2], False)

        response = self.client.get(
            "/",
            query_string=[
                ("filter_logic", "and"),
                ("filter_field", "取得日期"),
                ("filter_op", "equals"),
                ("filter_value", "2019-01-01"),
                ("filter_field", "取得日期"),
                ("filter_op", "equals"),
                ("filter_value", "2020-01-01"),
            ],
        )
        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn("YEAR-108", page)
        self.assertIn("YEAR-109", page)
        self.assertIn("YEAR-110", page)
        self.assert_asset_initial_visibility(page, assets[0], False)
        self.assert_asset_initial_visibility(page, assets[1], False)
        self.assert_asset_initial_visibility(page, assets[2], False)
        self.assertIn('data-initial-visible-count="0"', page)

    def test_filter_options_only_load_assets_on_index(self):
        asset = lab_app.normalize_asset(self.sample_asset(), uploader="admin")
        lab_app.save_assets([asset])
        self.login()

        with patch.object(lab_app, "load_assets", wraps=lab_app.load_assets) as mocked_load:
            response = self.client.get(f"/assets/{asset['id']}")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(mocked_load.call_count, 1)

        with patch.object(lab_app, "load_assets", wraps=lab_app.load_assets) as mocked_load:
            response = self.client.get("/admin/users")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(mocked_load.call_count, 0)

        with patch.object(lab_app, "load_assets", wraps=lab_app.load_assets) as mocked_load:
            response = self.client.get("/")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(mocked_load.call_count, 1)

        self.client.post("/logout")
        with patch.object(lab_app, "load_assets", wraps=lab_app.load_assets) as mocked_load:
            response = self.client.get("/login")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(mocked_load.call_count, 0)

    def test_filter_options_use_database_values_for_select_fields(self):
        self.login()
        first = self.sample_asset()
        first["保管人"] = "王小明"
        first["型式"] = "Model-A"
        second = self.sample_asset()
        second["保管人"] = "李小華"
        second["型式"] = "Model-B"
        lab_app.save_assets(
            [
                lab_app.normalize_asset(first, uploader="admin"),
                lab_app.normalize_asset(second, uploader="admin"),
            ]
        )

        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn(
            f'{json.dumps("保管人")}: {json.dumps(["李小華", "王小明"])}',
            page,
        )
        self.assertIn(
            f'{json.dumps("型式")}: {json.dumps(["Model-A", "Model-B"])}',
            page,
        )

    def test_select_filters_use_exact_match_only(self):
        self.login()
        exact_raw = self.sample_asset()
        exact_raw["財產編號"] = "STATUS-EXACT"
        exact_asset = lab_app.normalize_asset(exact_raw, uploader="admin")
        exact_asset[lab_app.STATUS_FIELD] = "報廢"
        suggested_raw = self.sample_asset()
        suggested_raw["財產編號"] = "STATUS-SUGGESTED"
        suggested_asset = lab_app.normalize_asset(suggested_raw, uploader="admin")
        suggested_asset[lab_app.STATUS_FIELD] = "建議報廢"
        lab_app.save_assets([exact_asset, suggested_asset])

        for field in lab_app.SELECT_FILTER_FIELDS:
            condition = lab_app.normalize_filter_condition(field, "contains", "測試值")
            self.assertEqual(condition["op"], "equals")
        self.assertEqual(
            lab_app.normalize_filter_condition("財產名稱", "contains", "個人")["op"],
            "contains",
        )
        self.assertIsNone(
            lab_app.normalize_filter_condition("財產名稱", "gt", "個人")
        )
        self.assertIsNone(lab_app.normalize_filter_condition("金額", "contains", "37"))
        self.assertIsNone(lab_app.normalize_filter_condition("取得日期", "contains", "113"))
        self.assertFalse(
            lab_app.asset_matches_condition(
                suggested_asset,
                {"field": lab_app.STATUS_FIELD, "op": "contains", "value": "報廢"},
            )
        )

        response = self.client.get(
            "/",
            query_string=[
                ("filter_field", lab_app.STATUS_FIELD),
                ("filter_op", "contains"),
                ("filter_value", "報廢"),
            ],
        )
        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn("STATUS-EXACT", page)
        self.assertIn("STATUS-SUGGESTED", page)
        self.assert_asset_initial_visibility(page, exact_asset, True)
        self.assert_asset_initial_visibility(page, suggested_asset, False)
        operator_markup = page.split('<select name="filter_op">', 1)[1].split("</select>", 1)[0]
        self.assertIn('<option value="equals" selected>等於</option>', operator_markup)
        self.assertNotIn('value="contains"', operator_markup)
        self.assertEqual(
            lab_app.load_activity_logs()[-1]["metadata"]["filters"],
            [{"field": lab_app.STATUS_FIELD, "op": "equals", "value": "報廢"}],
        )

        response = self.client.post(
            "/activity/search",
            json={
                "filters": [{"field": lab_app.STATUS_FIELD, "operator": "contains", "value": "報廢"}],
                "result_count": 1,
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            lab_app.load_activity_logs()[-1]["metadata"]["filters"],
            [{"field": lab_app.STATUS_FIELD, "op": "equals", "value": "報廢"}],
        )

    def test_status_is_manual_only_and_can_be_scrapped(self):
        self.login()
        payload = self.sample_asset()
        payload["狀態"] = "報廢"
        response = self.client.post(
            "/admin/assets/new",
            data={
                "mode": "json",
                "json_file": (BytesIO(json.dumps(payload, ensure_ascii=False).encode("utf-8")), "asset.json"),
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        asset = lab_app.load_assets()[0]
        self.assertEqual(asset["狀態"], "使用中")

        response = self.client.post(
            f"/admin/assets/{asset['id']}/status",
            data={"狀態": "報廢"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("已更新財產狀態", response.get_data(as_text=True))
        self.assertEqual(lab_app.load_assets()[0]["狀態"], "報廢")

        response = self.client.post(
            f"/admin/assets/{asset['id']}/status",
            data={"狀態": "建議報廢"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(lab_app.load_assets()[0]["狀態"], "建議報廢")
        response = self.client.get("/")
        page = response.get_data(as_text=True)
        self.assertIn("建議報廢", page)
        self.assertIn("status-badge recommended", page)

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
        self.assertEqual(assets[0]["財產名稱"], "範例設備")
        self.assertEqual(assets[0]["備註"], "所有內容均為虛構範例")
        self.assertEqual(assets[0]["狀態"], "使用中")
        self.assertEqual(assets[0]["index"], 1)

        asset_id = assets[0]["id"]
        response = self.client.get(f"/assets/{asset_id}")
        self.assertEqual(response.status_code, 200)
        self.assertIn("範例設備", response.get_data(as_text=True))

        response = self.client.get(f"/admin/assets/{asset_id}/edit")
        self.assertEqual(response.status_code, 200)
        edit_page = response.get_data(as_text=True)
        self.assertIn("note-photo-grid", edit_page)
        self.assertIn("photo-drop-field", edit_page)
        self.assertIn("上傳區域", edit_page)
        self.assertIn("upload-icon", edit_page)
        self.assertNotIn("file-pick-button", edit_page)
        self.assertIn("拖曳照片到這裡，或點擊選擇檔案", edit_page)
        self.assertIn("JPG / PNG（WebP / HEIC / HEIF〔HEVC〕自動轉 JPG）", edit_page)
        self.assertIn("單檔最大 16MB", edit_page)
        self.assertNotIn('accept="image/*"', edit_page)

        response = self.client.get("/admin/export.zip")
        self.assertEqual(response.status_code, 200)
        self.assertIn("zip", response.headers["Content-Type"])

        response = self.client.post(f"/admin/assets/{asset_id}/delete", follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(lab_app.load_assets(), [])



    def test_empty_values_use_asset_defaults(self):
        self.login()
        response = self.client.post(
            "/admin/assets/new",
            data={
                "取得日期": "",
                "財產名稱": "",
                "數量": "",
                "金額": "",
                "使用年限": "",
                "保管單位": "",
                "保管人": "",
                "使用單位": "",
                "使用人": "",
                "存置地點": "",
                "備註": "",
            },
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        asset = lab_app.load_assets()[0]
        self.assertEqual(asset["取得日期"], lab_app.today_asset_date())
        self.assertEqual(asset["財產編號"], "")
        self.assertEqual(asset["財產名稱"], "")
        self.assertEqual(asset["數量"], "1")
        self.assertEqual(asset["金額"], "0")
        self.assertEqual(asset["使用年限"], "0")
        self.assertEqual(asset["保管單位"], "無")
        self.assertEqual(asset["保管人"], "無")
        self.assertEqual(asset["使用單位"], "無")
        self.assertEqual(asset["使用人"], "無")
        self.assertEqual(asset["存置地點"], "無")
        self.assertEqual(asset["備註"], "無")

    def test_admin_can_create_asset_from_single_json_without_photos(self):
        self.login()
        payload = self.sample_asset()
        payload.update(
            {
                "id": "should-not-be-used",
                "index": 999,
                "photos": [{"filename": "ignored.jpg", "path": "photos/ignored.jpg"}],
                "不存在欄位": "會被忽略",
            }
        )
        response = self.client.post(
            "/admin/assets/new",
            data={
                "mode": "json",
                "json_file": (BytesIO(json.dumps(payload, ensure_ascii=False).encode("utf-8")), "asset.json"),
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        assets = lab_app.load_assets()
        self.assertEqual(len(assets), 1)
        self.assertNotEqual(assets[0]["id"], "should-not-be-used")
        self.assertEqual(assets[0]["photos"], [])
        self.assertEqual(assets[0]["index"], 1)
        self.assertEqual(assets[0]["備註"], "所有內容均為虛構範例")
        self.assertEqual(assets[0]["狀態"], "使用中")
        self.assertNotIn("不存在欄位", assets[0])


    def test_admin_can_create_multiple_assets_from_json_array(self):
        self.login()
        first = self.sample_asset()
        first["photos"] = [{"filename": "ignored.jpg", "path": "photos/ignored.jpg"}]
        second = {
            "財產編號": "EXAMPLE-002",
            "財產名稱": "示範財產",
            "數量": "1",
            "備註": "第二筆備註",
        }
        response = self.client.post(
            "/admin/assets/new",
            data={
                "mode": "json",
                "json_file": (
                    BytesIO(json.dumps([first, second], ensure_ascii=False).encode("utf-8")),
                    "assets.json",
                ),
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn("已用 JSON 新增 2 筆財產", page)
        assets = lab_app.load_assets()
        self.assertEqual(len(assets), 2)
        self.assertEqual(assets[0]["photos"], [])
        self.assertEqual([asset["index"] for asset in assets], [1, 2])
        self.assertEqual(assets[1]["財產編號"], "EXAMPLE-002")
        self.assertEqual(assets[1]["備註"], "第二筆備註")
        self.assertEqual(assets[1]["取得日期"], lab_app.today_asset_date())
        self.assertEqual(assets[1]["數量"], "1")
        self.assertEqual(assets[1]["金額"], "0")
        self.assertEqual(assets[1]["使用人"], "無")
        self.assertEqual(assets[1]["存置地點"], "無")

    def test_loading_existing_assets_adds_missing_note_field(self):
        lab_app.write_json(
            lab_app.ASSETS_FILE,
            [
                {
                    "id": "old-asset",
                    "建立日期": "",
                    "上傳者": "admin",
                    "修改日期": "",
                    "修改者": "admin",
                    "photos": [],
                    "財產名稱": "舊資料",
                }
            ],
        )
        assets = lab_app.load_assets()
        self.assertEqual(assets[0]["index"], 1)
        self.assertEqual(assets[0]["備註"], "無")
        self.assertEqual(assets[0]["狀態"], "使用中")
        self.assertEqual(assets[0]["取得日期"], lab_app.today_asset_date())
        self.assertEqual(assets[0]["數量"], "1")
        self.assertEqual(assets[0]["金額"], "0")
        self.assertEqual(assets[0]["使用人"], "無")
        self.assertEqual(assets[0]["存置地點"], "無")
        saved_asset = lab_app.read_json(lab_app.org_assets_file(), [])[0]
        self.assertIn("備註", saved_asset)
        self.assertEqual(saved_asset["index"], 1)
        self.assertFalse(lab_app.ASSETS_FILE.exists())

    def test_asset_number_and_subnumber_combination_is_unique(self):
        self.login()
        original = self.sample_asset()
        response = self.client.post("/admin/assets/new", data=original, follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(lab_app.load_assets()), 1)

        duplicate = dict(original)
        duplicate["財產名稱"] = "重複財產"
        response = self.client.post("/admin/assets/new", data=duplicate, follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn("財產唯一鍵已存在", response.get_data(as_text=True))
        self.assertEqual(len(lab_app.load_assets()), 1)

        different_subnumber = dict(original)
        different_subnumber["財產分號"] = "0046382"
        different_subnumber["財產名稱"] = "不同分號"
        response = self.client.post(
            "/admin/assets/new",
            data=different_subnumber,
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        assets = lab_app.load_assets()
        self.assertEqual(len(assets), 2)
        second_id = next(asset["id"] for asset in assets if asset["財產分號"] == "0046382")

        response = self.client.post(
            f"/admin/assets/{second_id}/edit",
            data=original,
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("財產唯一鍵已存在", response.get_data(as_text=True))
        second = next(asset for asset in lab_app.load_assets() if asset["id"] == second_id)
        self.assertEqual(second["財產分號"], "0046382")

        duplicate_batch = [
            {**original, "財產編號": "BATCH-001", "財產分號": "01"},
            {**original, "財產編號": "BATCH-001", "財產分號": "01"},
        ]
        response = self.client.post(
            "/admin/assets/new",
            data={
                "mode": "json",
                "json_file": (
                    BytesIO(json.dumps(duplicate_batch, ensure_ascii=False).encode("utf-8")),
                    "duplicates.json",
                ),
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("JSON 新增資料包含重複的唯一鍵", response.get_data(as_text=True))
        self.assertEqual(len(lab_app.load_assets()), 2)

    def test_export_reimport_upserts_and_restores_asset_state(self):
        self.login()
        duplicate_import = self.sample_asset()
        duplicate_payload = [duplicate_import, dict(duplicate_import)]
        response = self.client.post(
            "/admin/import",
            data={
                "file": (
                    BytesIO(json.dumps(duplicate_payload, ensure_ascii=False).encode("utf-8")),
                    "duplicate-import.json",
                )
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("匯入資料包含重複的唯一鍵", response.get_data(as_text=True))
        self.assertEqual(lab_app.load_assets(), [])

        asset = lab_app.normalize_asset(self.sample_asset(), uploader="admin")
        asset[lab_app.STATUS_FIELD] = "報廢"
        asset["建立日期"] = "2020-01-02 03:04:05"
        lab_app.save_assets([asset])
        export_response = self.client.get("/admin/export.zip")
        self.assertEqual(export_response.status_code, 200)
        exported_zip = export_response.get_data()

        lab_app.save_assets([])
        response = self.client.post(
            "/admin/import",
            data={"file": (BytesIO(exported_zip), "restore.zip")},
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        restored = lab_app.load_assets()
        self.assertEqual(len(restored), 1)
        self.assertEqual(restored[0][lab_app.STATUS_FIELD], "報廢")
        self.assertEqual(restored[0]["建立日期"], "2020-01-02 03:04:05")
        restored_id = restored[0]["id"]

        response = self.client.post(
            "/admin/import",
            data={"file": (BytesIO(exported_zip), "restore-again.zip")},
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        restored = lab_app.load_assets()
        self.assertEqual(len(restored), 1)
        self.assertEqual(restored[0]["id"], restored_id)
        self.assertEqual(restored[0][lab_app.STATUS_FIELD], "報廢")

        restored[0]["photos"] = [{"filename": "kept.jpg", "path": "photos/kept.jpg"}]
        lab_app.save_assets(restored)
        update = self.sample_asset()
        update["財產名稱"] = "匯入更新名稱"
        update[lab_app.STATUS_FIELD] = "建議報廢"
        response = self.client.post(
            "/admin/import",
            data={
                "file": (
                    BytesIO(json.dumps(update, ensure_ascii=False).encode("utf-8")),
                    "update.json",
                )
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        updated = lab_app.load_assets()
        self.assertEqual(len(updated), 1)
        self.assertEqual(updated[0]["id"], restored_id)
        self.assertEqual(updated[0]["財產名稱"], "匯入更新名稱")
        self.assertEqual(updated[0][lab_app.STATUS_FIELD], "建議報廢")
        self.assertEqual(updated[0]["photos"], [{"filename": "kept.jpg", "path": "photos/kept.jpg"}])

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
        self.assertEqual(assets[0]["財產編號"], "EXAMPLE-001")
        self.assertEqual(assets[0]["備註"], "所有內容均為虛構範例")

    def test_json_transactions_prevent_lost_updates(self):
        path = lab_app.DATA_DIR / "concurrent.json"
        lab_app.write_json(path, [])
        barrier = threading.Barrier(6)
        errors = []

        def append_value(value):
            try:
                barrier.wait(timeout=5)
                with lab_app.storage_transaction():
                    values = lab_app.read_json(path, [])
                    time.sleep(0.01)
                    values.append(value)
                    lab_app.write_json(path, values)
            except BaseException as exc:
                errors.append(exc)

        threads = [
            threading.Thread(
                target=append_value,
                args=(value,),
                name=f"json-writer-{value}",
            )
            for value in range(6)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)

        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual(errors, [])
        self.assertEqual(sorted(lab_app.read_json(path, [])), list(range(6)))
        self.assertEqual(
            list(path.parent.glob(f".{path.name}.*.tmp")),
            [],
        )

    def test_zip_import_rejects_photo_metadata_outside_archive(self):
        self.login()
        outside_path = Path(self.tmpdir.name) / "outside-secret.txt"
        outside_path.write_bytes(b"must not be imported")

        unsafe_paths = (str(outside_path), "../outside-secret.txt")
        for unsafe_path in unsafe_paths:
            with self.subTest(unsafe_path=unsafe_path):
                raw = self.sample_asset()
                raw["photos"] = [
                    {
                        "filename": "leaked-secret.jpg",
                        "path": unsafe_path,
                    }
                ]
                archive = BytesIO()
                with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
                    zf.writestr(
                        "assets.json",
                        json.dumps([raw], ensure_ascii=False).encode("utf-8"),
                    )
                archive.seek(0)

                response = self.client.post(
                    "/admin/import",
                    data={"file": (archive, "unsafe.zip")},
                    content_type="multipart/form-data",
                    follow_redirects=True,
                )

                self.assertEqual(response.status_code, 200)
                self.assertIn("ZIP 內含不安全的路徑", response.get_data(as_text=True))
                self.assertEqual(lab_app.load_assets(), [])
                self.assertFalse(any(path.is_file() for path in lab_app.org_photos_dir().rglob("*")))

    def test_zip_import_validates_and_normalizes_photo_content(self):
        self.login()
        photo_path = "photos/source/archive.webp"
        raw = self.sample_asset()
        raw["photos"] = [{"filename": "archive.webp", "path": photo_path}]

        invalid_archive = BytesIO()
        with zipfile.ZipFile(invalid_archive, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(
                "assets.json",
                json.dumps([raw], ensure_ascii=False).encode("utf-8"),
            )
            zf.writestr(photo_path, b"not an image")
        invalid_archive.seek(0)
        response = self.client.post(
            "/admin/import",
            data={"file": (invalid_archive, "invalid-photo.zip")},
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("不是有效的照片檔案", response.get_data(as_text=True))
        self.assertEqual(lab_app.load_assets(), [])

        missing_archive = BytesIO()
        with zipfile.ZipFile(missing_archive, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(
                "assets.json",
                json.dumps([raw], ensure_ascii=False).encode("utf-8"),
            )
        missing_archive.seek(0)
        response = self.client.post(
            "/admin/import",
            data={"file": (missing_archive, "missing-photo.zip")},
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("ZIP 找不到照片檔案", response.get_data(as_text=True))
        self.assertEqual(lab_app.load_assets(), [])

        valid_archive = BytesIO()
        with zipfile.ZipFile(valid_archive, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(
                "assets.json",
                json.dumps([raw], ensure_ascii=False).encode("utf-8"),
            )
            zf.writestr(photo_path, self.image_bytes("WEBP"))
        valid_archive.seek(0)
        response = self.client.post(
            "/admin/import",
            data={"file": (valid_archive, "normalized-photo.zip")},
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("匯入完成", response.get_data(as_text=True))
        imported = lab_app.load_assets()[0]
        self.assertEqual(len(imported["photos"]), 1)
        self.assertEqual(imported["photos"][0]["filename"], "archive.webp")
        self.assertTrue(imported["photos"][0]["path"].endswith(".jpg"))
        stored_path = lab_app.org_data_dir() / imported["photos"][0]["path"]
        with lab_app.Image.open(stored_path) as stored:
            self.assertEqual(stored.format, "JPEG")

    def test_zip_import_rejects_excessive_uncompressed_size(self):
        self.login()
        raw = self.sample_asset()
        archive = BytesIO()
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(
                "assets.json",
                json.dumps([raw], ensure_ascii=False).encode("utf-8"),
            )
            zf.writestr("unused-padding.txt", b"x" * 1024)
        archive.seek(0)

        with patch.object(lab_app, "MAX_ZIP_UNCOMPRESSED_SIZE", 512):
            response = self.client.post(
                "/admin/import",
                data={"file": (archive, "oversized-expanded.zip")},
                content_type="multipart/form-data",
                follow_redirects=True,
            )

        self.assertEqual(response.status_code, 200)
        self.assertIn("ZIP 解壓後總大小超過", response.get_data(as_text=True))
        self.assertEqual(lab_app.load_assets(), [])

    def test_backup_worker_uses_single_cross_process_lock(self):
        first_lock = lab_app.acquire_backup_worker_lock()
        self.assertIsNotNone(first_lock)
        try:
            self.assertIsNone(lab_app.acquire_backup_worker_lock())
        finally:
            lab_app.release_backup_worker_lock(first_lock)

        original_testing = lab_app.app.config["TESTING"]
        try:
            lab_app.app.config["TESTING"] = False
            with patch.object(lab_app.threading, "Thread") as thread_class:
                self.assertTrue(lab_app.start_backup_worker())
                self.assertFalse(lab_app.start_backup_worker())
                competing_lock = lab_app.acquire_backup_worker_lock()
                try:
                    self.assertIsNone(competing_lock)
                finally:
                    if competing_lock is not None:
                        lab_app.release_backup_worker_lock(competing_lock)
                thread_class.assert_called_once_with(
                    target=lab_app.backup_worker_loop,
                    name="lab-backup-worker",
                    daemon=True,
                )
                thread_class.return_value.start.assert_called_once_with()
        finally:
            lab_app.app.config["TESTING"] = original_testing
            self.reset_backup_worker_state()

    def test_local_backup_zip_contains_only_assets_and_prunes_old_backups(self):
        asset = lab_app.normalize_asset(self.sample_asset(), uploader="admin")
        lab_app.save_assets([asset])
        lab_app.write_json(lab_app.org_activity_logs_file(), [{"action": "測試"}])
        photo_dir = lab_app.org_photos_dir() / asset["id"]
        photo_dir.mkdir(parents=True, exist_ok=True)
        (photo_dir / "private.jpg").write_bytes(self.image_bytes("JPEG"))
        lab_app.org_backups_dir().mkdir(parents=True, exist_ok=True)
        for index in range(10):
            old_backup = lab_app.org_backups_dir() / f"lab-assets-backup-202601{index + 1:02d}-000000.zip"
            old_backup.write_bytes(b"old")

        backup_path = lab_app.create_data_backup(datetime(2026, 7, 1, 14, 30, 0))

        self.assertEqual(backup_path.name, "lab-assets-backup-20260701-143000.zip")
        backups = lab_app.backup_files()
        self.assertEqual(len(backups), 8)
        self.assertIn(backup_path, backups)
        self.assertFalse((lab_app.org_backups_dir() / "lab-assets-backup-20260101-000000.zip").exists())
        state = lab_app.read_json(lab_app.org_backup_state_file(), {})
        self.assertEqual(state["last_backup_file"], backup_path.name)
        self.assertEqual(state["interval_days"], 4)
        self.assertEqual(state["max_backups"], 8)

        with zipfile.ZipFile(backup_path) as zf:
            names = set(zf.namelist())
            backup_assets = json.loads(zf.read("assets.json").decode("utf-8"))
        self.assertEqual(names, {"assets.json"})
        self.assertEqual(len(backup_assets), 1)
        self.assertEqual(backup_assets[0]["id"], asset["id"])
        self.assertNotIn("password_hash", json.dumps(backup_assets))


if __name__ == "__main__":
    unittest.main()
