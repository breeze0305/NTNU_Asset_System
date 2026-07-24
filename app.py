from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import tempfile
import threading
import time
import warnings
import zipfile
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from functools import wraps
from io import BytesIO
from pathlib import Path
from urllib.parse import unquote, urlsplit
from uuid import uuid4

from flask import (
    Flask,
    abort,
    flash,
    g,
    has_request_context,
    redirect,
    render_template,
    request,
    send_file,
    send_from_directory,
    session,
    url_for,
)
from flask_wtf.csrf import CSRFProtect
from PIL import Image, ImageOps, UnidentifiedImageError
import pillow_heif
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

pillow_heif.register_heif_opener(thumbnails=False)

app = Flask(__name__)
app.config["SECRET_KEY"] = "dev-change-me"
app.config["MAX_CONTENT_LENGTH"] = 32 * 1024 * 1024
csrf = CSRFProtect(app)

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
PHOTOS_DIR = DATA_DIR / "photos"
ASSETS_FILE = DATA_DIR / "assets.json"
USERS_FILE = DATA_DIR / "users.json"
ACTIVITY_LOGS_FILE = DATA_DIR / "activity_logs.json"
MAX_ACTIVITY_LOGS = 1000
BACKUPS_DIR = DATA_DIR / "backups"
BACKUP_STATE_FILE = DATA_DIR / "backup_state.json"
BACKUP_INTERVAL_DAYS = 4
BACKUP_CHECK_SECONDS = 60 * 60
MAX_BACKUPS = 8
_backup_worker_started = False
_backup_worker_lock_file = None
_backup_worker_start_lock = threading.Lock()
APP_HOST = "0.0.0.0"
APP_PORT = 5007
APP_DEBUG = False
DEFAULT_ORG_SLUG = "aiot-lab"
DEFAULT_ORG_NAME = "aiot-lab"
GLOBAL_ADMIN_USERNAME = "system-admin"
LOGIN_ATTEMPT_LIMIT = 5
LOGIN_ATTEMPT_WINDOW = timedelta(minutes=15)
LOGIN_LOCKOUT_DURATION = timedelta(minutes=15)
_storage_thread_lock = threading.RLock()
_storage_lock_state = threading.local()


def storage_lock_path() -> Path:
    return DATA_DIR / ".data.lock"


@contextmanager
def storage_transaction():
    """Serialize one complete JSON read-modify-write transaction."""
    with _storage_thread_lock:
        depth = getattr(_storage_lock_state, "depth", 0)
        if depth == 0:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            lock_file = storage_lock_path().open("a+", encoding="utf-8")
            try:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            except Exception:
                lock_file.close()
                raise
            _storage_lock_state.lock_file = lock_file
        _storage_lock_state.depth = depth + 1
        try:
            yield
        finally:
            remaining_depth = _storage_lock_state.depth - 1
            _storage_lock_state.depth = remaining_depth
            if remaining_depth == 0:
                lock_file = _storage_lock_state.lock_file
                try:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
                finally:
                    lock_file.close()
                    del _storage_lock_state.lock_file
                    del _storage_lock_state.depth


def storage_locked(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        with storage_transaction():
            return func(*args, **kwargs)

    return wrapper


ASSET_FIELDS = [
    "取得日期",
    "財產編號",
    "財產分號",
    "財產名稱",
    "財產別名",
    "型式",
    "廠牌",
    "數量",
    "金額",
    "使用年限",
    "保管單位",
    "保管人",
    "使用單位",
    "使用人",
    "存置地點",
    "備註",
]
ASSET_UNIQUE_FIELDS = ("財產編號", "財產分號")

INDEX_FIELD = "index"

LIST_FIELDS = [
    INDEX_FIELD,
    "取得日期",
    "財產編號",
    "財產分號",
    "財產名稱",
    "財產別名",
    "型式",
    "廠牌",
    "存置地點",
    "狀態",
    "備註",
]

FIELD_LABELS = {
    INDEX_FIELD: "序號",
}

STATUS_FIELD = "狀態"
STATUS_DEFAULT = "使用中"
STATUS_OPTIONS = ["使用中", "建議報廢", "報廢"]
FILTER_FIELDS = [INDEX_FIELD] + ASSET_FIELDS + [STATUS_FIELD]
FILTER_OPERATORS = [
    ("contains", "包含"),
    ("equals", "等於"),
    ("gt", "大於"),
    ("gte", "大於等於"),
    ("lt", "小於"),
    ("lte", "小於等於"),
]
FILTER_OPERATOR_LABELS = dict(FILTER_OPERATORS)
FILTER_OPERATORS_BY_KIND = {
    "date": ("equals", "gte", "lte", "gt", "lt"),
    "number": ("equals", "gt", "gte", "lt", "lte"),
    "select": ("equals",),
    "text": ("contains", "equals"),
}
FILTER_LOGIC_OPTIONS = [("and", "AND"), ("or", "OR")]
DATE_FILTER_FIELDS = {"取得日期"}
NUMBER_FILTER_FIELDS = {INDEX_FIELD, "數量", "金額", "使用年限"}
SELECT_FILTER_FIELDS = {
    "型式",
    "廠牌",
    "保管單位",
    "保管人",
    "使用單位",
    "使用人",
    "存置地點",
    STATUS_FIELD,
}
SYSTEM_FIELDS = [INDEX_FIELD, "id", "建立日期", "上傳者", "修改日期", "修改者", "photos"]
MAX_PHOTO_SIZE = 16 * 1024 * 1024
MAX_PHOTO_PIXELS = 50_000_000
MAX_ZIP_ENTRIES = 1024
MAX_ZIP_ENTRY_SIZE = 32 * 1024 * 1024
MAX_ZIP_UNCOMPRESSED_SIZE = 64 * 1024 * 1024
PHOTO_PRESERVED_FORMATS = {"JPEG", "PNG"}
PHOTO_CONVERTED_FORMATS = {"WEBP", "HEIF"}
ROLE_OPTIONS = [
    ("viewer", "Viewer"),
    ("uploader", "Uploader"),
    ("manager", "Manager"),
]
ORG_ROLE_OPTIONS = ROLE_OPTIONS
VALID_ORG_ROLES = {value for value, _label in ORG_ROLE_OPTIONS}
GLOBAL_ADMIN_ROLE = "admin"


STATIC_ASSET_DEFAULTS = {
    "財產編號": "",
    "財產分號": "",
    "財產名稱": "",
    "財產別名": "",
    "型式": "",
    "廠牌": "",
    "數量": "1",
    "金額": "0",
    "使用年限": "0",
    "保管單位": "無",
    "保管人": "無",
    "使用單位": "無",
    "使用人": "林政宏",
    "存置地點": "aiot-lab",
    "備註": "無",
}


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def new_session_version() -> str:
    return uuid4().hex


def today_asset_date() -> str:
    today = datetime.now()
    return f"{today.year - 1911:03d}.{today.month:02d}.{today.day:02d}"


def asset_field_default(field: str) -> str:
    if field == "取得日期":
        return today_asset_date()
    return STATIC_ASSET_DEFAULTS.get(field, "")


def normalize_org_slug(value: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", str(value or "").strip().lower()).strip("-")
    return slug or DEFAULT_ORG_SLUG


def organizations_file() -> Path:
    return DATA_DIR / "organizations.json"


def organizations_root() -> Path:
    return DATA_DIR / "organizations"


def org_data_dir(org_slug: str | None = None) -> Path:
    return organizations_root() / normalize_org_slug(org_slug or DEFAULT_ORG_SLUG)


def org_assets_file(org_slug: str | None = None) -> Path:
    return org_data_dir(org_slug) / "assets.json"


def org_photos_dir(org_slug: str | None = None) -> Path:
    return org_data_dir(org_slug) / "photos"


def org_activity_logs_file(org_slug: str | None = None) -> Path:
    return org_data_dir(org_slug) / "activity_logs.json"


def org_backups_dir(org_slug: str | None = None) -> Path:
    return org_data_dir(org_slug) / "backups"


def org_backup_state_file(org_slug: str | None = None) -> Path:
    return org_data_dir(org_slug) / "backup_state.json"


def global_activity_logs_file() -> Path:
    return DATA_DIR / "global_activity_logs.json"


@storage_locked
def ensure_org_files(org_slug: str) -> None:
    org_data_dir(org_slug).mkdir(parents=True, exist_ok=True)
    org_photos_dir(org_slug).mkdir(parents=True, exist_ok=True)
    org_backups_dir(org_slug).mkdir(parents=True, exist_ok=True)
    if not org_assets_file(org_slug).exists():
        write_json(org_assets_file(org_slug), [])
    if not org_activity_logs_file(org_slug).exists():
        write_json(org_activity_logs_file(org_slug), [])


@storage_locked
def load_organizations() -> list[dict]:
    data = read_json(organizations_file(), [])
    organizations = data if isinstance(data, list) else []
    cleaned = []
    changed = False
    for item in organizations:
        if not isinstance(item, dict):
            changed = True
            continue
        slug = normalize_org_slug(item.get("slug") or item.get("id") or item.get("name"))
        name = str(item.get("name") or slug).strip() or slug
        org = {
            "id": item.get("id") or slug,
            "slug": slug,
            "name": name,
            "created_at": item.get("created_at") or now_text(),
            "updated_at": item.get("updated_at") or item.get("created_at") or now_text(),
        }
        if org != item:
            changed = True
        cleaned.append(org)
    if not any(org.get("slug") == DEFAULT_ORG_SLUG for org in cleaned):
        cleaned.insert(
            0,
            {
                "id": DEFAULT_ORG_SLUG,
                "slug": DEFAULT_ORG_SLUG,
                "name": DEFAULT_ORG_NAME,
                "created_at": now_text(),
                "updated_at": now_text(),
            },
        )
        changed = True
    if changed or not organizations_file().exists():
        save_organizations(cleaned)
    return cleaned


def save_organizations(organizations: list[dict]) -> None:
    write_json(organizations_file(), organizations)


def find_organization(slug: str) -> dict | None:
    normalized = normalize_org_slug(slug)
    return next((org for org in load_organizations() if org.get("slug") == normalized), None)


def current_org_slug(default: str | None = DEFAULT_ORG_SLUG) -> str | None:
    user = current_user()
    if user:
        if user.get("role") == GLOBAL_ADMIN_ROLE:
            return None
        return normalize_org_slug(user.get("organization") or default or DEFAULT_ORG_SLUG)
    return default


def migrate_legacy_org_data() -> None:
    ensure_org_files(DEFAULT_ORG_SLUG)
    if ASSETS_FILE.exists():
        if read_json(org_assets_file(DEFAULT_ORG_SLUG), []) == []:
            write_json(org_assets_file(DEFAULT_ORG_SLUG), read_json(ASSETS_FILE, []))
        ASSETS_FILE.unlink(missing_ok=True)
    if ACTIVITY_LOGS_FILE.exists():
        if read_json(org_activity_logs_file(DEFAULT_ORG_SLUG), []) == []:
            write_json(org_activity_logs_file(DEFAULT_ORG_SLUG), read_json(ACTIVITY_LOGS_FILE, []))
        ACTIVITY_LOGS_FILE.unlink(missing_ok=True)
    if BACKUP_STATE_FILE.exists() and not org_backup_state_file(DEFAULT_ORG_SLUG).exists():
        shutil.copy2(BACKUP_STATE_FILE, org_backup_state_file(DEFAULT_ORG_SLUG))
        BACKUP_STATE_FILE.unlink(missing_ok=True)
    if BACKUPS_DIR.exists() and not any(org_backups_dir(DEFAULT_ORG_SLUG).iterdir()):
        for path in BACKUPS_DIR.iterdir():
            target = org_backups_dir(DEFAULT_ORG_SLUG) / path.name
            if path.is_dir():
                shutil.copytree(path, target, dirs_exist_ok=True)
            elif path.is_file():
                shutil.copy2(path, target)
        shutil.rmtree(BACKUPS_DIR, ignore_errors=True)
    elif BACKUPS_DIR.exists():
        shutil.rmtree(BACKUPS_DIR, ignore_errors=True)
    if PHOTOS_DIR.exists() and not any(org_photos_dir(DEFAULT_ORG_SLUG).iterdir()):
        for path in PHOTOS_DIR.iterdir():
            target = org_photos_dir(DEFAULT_ORG_SLUG) / path.name
            if path.is_dir():
                shutil.copytree(path, target, dirs_exist_ok=True)
            elif path.is_file():
                shutil.copy2(path, target)
        shutil.rmtree(PHOTOS_DIR, ignore_errors=True)
    elif PHOTOS_DIR.exists():
        shutil.rmtree(PHOTOS_DIR, ignore_errors=True)


def ensure_global_admin(users: list[dict]) -> bool:
    if any(user.get("role") == GLOBAL_ADMIN_ROLE for user in users):
        return False
    username = GLOBAL_ADMIN_USERNAME
    if not any(user.get("username") == "admin" for user in users):
        username = "admin"
    users.append(
        {
            "id": uuid4().hex,
            "username": username,
            "password_hash": generate_password_hash("admin"),
            "session_version": new_session_version(),
            "role": GLOBAL_ADMIN_ROLE,
            "scope": "global",
            "organization": "",
            "created_at": now_text(),
            "updated_at": now_text(),
        }
    )
    return True


def migrate_users(users: list[dict]) -> tuple[list[dict], bool]:
    changed = False
    migrated = []
    for item in users:
        if not isinstance(item, dict):
            changed = True
            continue
        user = dict(item)
        user.setdefault("id", uuid4().hex)
        user.setdefault("created_at", now_text())
        user.setdefault("updated_at", user.get("created_at", now_text()))
        if not user.get("session_version"):
            user["session_version"] = new_session_version()
        role = user.get("role", "viewer")
        if role == GLOBAL_ADMIN_ROLE and user.get("scope") != "global":
            role = "manager"
        if role not in VALID_ORG_ROLES and role != GLOBAL_ADMIN_ROLE:
            role = "viewer"
        user["role"] = role
        if role == GLOBAL_ADMIN_ROLE:
            user["organization"] = ""
        else:
            user["organization"] = normalize_org_slug(user.get("organization") or DEFAULT_ORG_SLUG)
        if user != item:
            changed = True
        migrated.append(user)
    changed = ensure_global_admin(migrated) or changed
    return migrated, changed


@storage_locked
def ensure_storage() -> None:
    DATA_DIR.mkdir(exist_ok=True)
    organizations_root().mkdir(exist_ok=True)
    if not organizations_file().exists():
        write_json(
            organizations_file(),
            [
                {
                    "id": DEFAULT_ORG_SLUG,
                    "slug": DEFAULT_ORG_SLUG,
                    "name": DEFAULT_ORG_NAME,
                    "created_at": now_text(),
                    "updated_at": now_text(),
                }
            ],
        )
    for organization in load_organizations():
        ensure_org_files(organization["slug"])
    migrate_legacy_org_data()
    if not USERS_FILE.exists():
        write_json(
            USERS_FILE,
            [
                {
                    "id": "admin",
                    "username": "admin",
                    "password_hash": generate_password_hash("admin"),
                    "session_version": new_session_version(),
                    "role": "manager",
                    "organization": DEFAULT_ORG_SLUG,
                    "created_at": now_text(),
                    "updated_at": now_text(),
                }
            ],
        )
    users = read_json(USERS_FILE, [])
    migrated_users, users_changed = migrate_users(users if isinstance(users, list) else [])
    if users_changed:
        write_json(USERS_FILE, migrated_users)
    if not global_activity_logs_file().exists():
        write_json(global_activity_logs_file(), [])


def parse_datetime(value: str) -> datetime | None:
    try:
        return datetime.strptime(value, "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return None


def login_now() -> datetime:
    return datetime.now()


def login_timestamp(value: datetime) -> str:
    return value.strftime("%Y-%m-%d %H:%M:%S")


def clear_login_failure_state(user: dict) -> bool:
    changed = False
    for field in ("failed_login_attempts", "failed_login_started_at", "locked_until"):
        if field in user:
            user.pop(field, None)
            changed = True
    return changed


def update_user_password(user: dict, password: str) -> bool:
    if check_password_hash(user.get("password_hash", ""), password):
        return False
    user["password_hash"] = generate_password_hash(password)
    user["session_version"] = new_session_version()
    user["updated_at"] = now_text()
    clear_login_failure_state(user)
    return True


def login_is_locked(user: dict, now: datetime) -> bool:
    locked_until = parse_datetime(user.get("locked_until", ""))
    return bool(locked_until and now < locked_until)


def record_failed_login(user: dict, now: datetime) -> bool:
    started_at = parse_datetime(user.get("failed_login_started_at", ""))
    try:
        attempts = max(0, int(user.get("failed_login_attempts", 0)))
    except (TypeError, ValueError):
        attempts = 0
    if (
        started_at is None
        or now < started_at
        or now - started_at >= LOGIN_ATTEMPT_WINDOW
    ):
        started_at = now
        attempts = 0

    attempts += 1
    user["failed_login_attempts"] = attempts
    user["failed_login_started_at"] = login_timestamp(started_at)
    user["updated_at"] = login_timestamp(now)
    if attempts >= LOGIN_ATTEMPT_LIMIT:
        user["locked_until"] = login_timestamp(now + LOGIN_LOCKOUT_DURATION)
        return True
    user.pop("locked_until", None)
    return False


def read_json(path: Path, default):
    with storage_transaction():
        if not path.exists():
            return default
        try:
            with path.open("r", encoding="utf-8") as fh:
                return json.load(fh)
        except json.JSONDecodeError:
            return default


def write_json(path: Path, data) -> None:
    with storage_transaction():
        path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                "w",
                encoding="utf-8",
                dir=path.parent,
                prefix=f".{path.name}.",
                suffix=".tmp",
                delete=False,
            ) as fh:
                temp_path = Path(fh.name)
                json.dump(data, fh, ensure_ascii=False, indent=2)
                fh.write("\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(temp_path, path)
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)


def backup_filename(created_at: datetime | None = None) -> str:
    timestamp = (created_at or datetime.now()).strftime("%Y%m%d-%H%M%S")
    return f"lab-assets-backup-{timestamp}.zip"


def backup_files(org_slug: str | None = None) -> list[Path]:
    backup_dir = org_backups_dir(org_slug or DEFAULT_ORG_SLUG)
    if not backup_dir.exists():
        return []
    return sorted(
        backup_dir.glob("lab-assets-backup-*.zip"),
        key=lambda path: (path.stat().st_mtime, path.name),
    )


def prune_old_backups(org_slug: str | None = None) -> None:
    files = backup_files(org_slug)
    for path in files[:-MAX_BACKUPS]:
        path.unlink(missing_ok=True)


def should_create_backup(now: datetime | None = None, org_slug: str | None = None) -> bool:
    now = now or datetime.now()
    state = read_json(org_backup_state_file(org_slug or DEFAULT_ORG_SLUG), {})
    last_backup_at = parse_datetime(state.get("last_backup_at", "")) if isinstance(state, dict) else None
    if not last_backup_at:
        return True
    return now - last_backup_at >= timedelta(days=BACKUP_INTERVAL_DAYS)


@storage_locked
def create_data_backup(created_at: datetime | None = None, org_slug: str | None = None) -> Path:
    ensure_storage()
    created_at = created_at or datetime.now()
    org_slug = normalize_org_slug(org_slug or DEFAULT_ORG_SLUG)
    assets_file = org_assets_file(org_slug)
    backup_dir = org_backups_dir(org_slug)
    backup_dir.mkdir(parents=True, exist_ok=True)
    target = backup_dir / backup_filename(created_at)
    temp_target = target.with_suffix(".zip.tmp")
    with zipfile.ZipFile(temp_target, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.write(assets_file, "assets.json")
    temp_target.replace(target)
    write_json(
        org_backup_state_file(org_slug),
        {
            "last_backup_at": created_at.strftime("%Y-%m-%d %H:%M:%S"),
            "last_backup_file": target.name,
            "interval_days": BACKUP_INTERVAL_DAYS,
            "max_backups": MAX_BACKUPS,
            "organization": org_slug,
        },
    )
    prune_old_backups(org_slug)
    return target


def backup_worker_loop() -> None:
    while True:
        try:
            for organization in load_organizations():
                org_slug = organization["slug"]
                if should_create_backup(org_slug=org_slug):
                    backup_path = create_data_backup(org_slug=org_slug)
                    app.logger.info("Created local backup for %s: %s", org_slug, backup_path)
        except Exception:
            app.logger.exception("Local backup failed")
        time.sleep(BACKUP_CHECK_SECONDS)


def backup_worker_lock_path() -> Path:
    return DATA_DIR / ".backup-worker.lock"


def acquire_backup_worker_lock():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    lock_file = backup_worker_lock_path().open("a+", encoding="utf-8")
    try:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock_file.close()
        return None
    return lock_file


def release_backup_worker_lock(lock_file) -> None:
    try:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
    finally:
        lock_file.close()


def start_backup_worker() -> bool:
    global _backup_worker_lock_file, _backup_worker_started
    if app.config.get("TESTING"):
        return False
    with _backup_worker_start_lock:
        if _backup_worker_started:
            return False
        lock_file = acquire_backup_worker_lock()
        if lock_file is None:
            return False
        thread = threading.Thread(
            target=backup_worker_loop,
            name="lab-backup-worker",
            daemon=True,
        )
        try:
            thread.start()
        except Exception:
            release_backup_worker_lock(lock_file)
            raise
        _backup_worker_lock_file = lock_file
        _backup_worker_started = True
        return True


def reindex_assets(assets: list[dict]) -> bool:
    changed = False
    for index, asset in enumerate(assets, start=1):
        if asset.get(INDEX_FIELD) != index:
            asset[INDEX_FIELD] = index
            changed = True
    return changed


def ensure_asset_defaults(asset: dict) -> bool:
    changed = False
    for field in ASSET_FIELDS:
        value = asset.get(field, "")
        if value is None or str(value).strip() == "":
            asset[field] = asset_field_default(field)
            changed = True
    if asset.get(STATUS_FIELD) not in STATUS_OPTIONS:
        asset[STATUS_FIELD] = STATUS_DEFAULT
        changed = True
    if "photos" not in asset or not isinstance(asset.get("photos"), list):
        asset["photos"] = []
        changed = True
    return changed


@storage_locked
def load_assets(org_slug: str | None = None) -> list[dict]:
    user = current_user() if has_request_context() else None
    if user and user.get("role") == GLOBAL_ADMIN_ROLE:
        abort(403)
    ensure_storage()
    org_slug = normalize_org_slug(org_slug or current_org_slug() or DEFAULT_ORG_SLUG)
    data = read_json(org_assets_file(org_slug), [])
    if not isinstance(data, list):
        return []

    changed = False
    assets = []
    for item in data:
        if not isinstance(item, dict):
            changed = True
            continue
        changed = ensure_asset_defaults(item) or changed
        assets.append(item)
    changed = reindex_assets(assets) or changed
    if changed:
        save_assets(assets, org_slug=org_slug)
    return assets


def save_assets(assets: list[dict], org_slug: str | None = None) -> None:
    org_slug = normalize_org_slug(org_slug or current_org_slug() or DEFAULT_ORG_SLUG)
    reindex_assets(assets)
    write_json(org_assets_file(org_slug), assets)


def load_users() -> list[dict]:
    ensure_storage()
    data = read_json(USERS_FILE, [])
    return data if isinstance(data, list) else []


def save_users(users: list[dict]) -> None:
    write_json(USERS_FILE, users)


def activity_logs_path_for(org_slug: str | None = None) -> Path:
    if org_slug:
        return org_activity_logs_file(org_slug)
    if not has_request_context():
        return org_activity_logs_file(DEFAULT_ORG_SLUG)
    user = current_user()
    if user and user.get("role") != GLOBAL_ADMIN_ROLE:
        return org_activity_logs_file(user.get("organization") or DEFAULT_ORG_SLUG)
    return global_activity_logs_file()


def load_activity_logs(limit: int | None = None, org_slug: str | None = None) -> list[dict]:
    ensure_storage()
    data = read_json(activity_logs_path_for(org_slug), [])
    logs = data if isinstance(data, list) else []
    logs = [item for item in logs if isinstance(item, dict)]
    return logs[-limit:] if limit else logs


def save_activity_logs(logs: list[dict], org_slug: str | None = None) -> None:
    write_json(activity_logs_path_for(org_slug), logs[-MAX_ACTIVITY_LOGS:])


@storage_locked
def log_activity(
    action: str,
    *,
    target_type: str = "",
    target_id: str = "",
    target_name: str = "",
    detail: str = "",
    metadata: dict | None = None,
    username: str | None = None,
    role: str | None = None,
    org_slug: str | None = None,
) -> None:
    user = current_user()
    log_username = username if username is not None else (user.get("username") if user else "匿名")
    log_role = role if role is not None else (user.get("role") if user else "guest")
    if org_slug:
        org_slug = normalize_org_slug(org_slug)
    elif user and user.get("role") != GLOBAL_ADMIN_ROLE:
        org_slug = user.get("organization") or DEFAULT_ORG_SLUG
    logs = load_activity_logs(org_slug=org_slug)
    logs.append(
        {
            "id": uuid4().hex,
            "time": now_text(),
            "username": log_username,
            "role": log_role,
            "organization": org_slug or "",
            "action": action,
            "target_type": target_type,
            "target_id": target_id,
            "target_name": target_name,
            "detail": detail,
            "metadata": metadata or {},
            "ip": request.headers.get("X-Forwarded-For", request.remote_addr or ""),
        }
    )
    save_activity_logs(logs, org_slug=org_slug)


def asset_display_name(asset: dict) -> str:
    return asset.get("財產名稱") or asset.get("財產編號") or asset.get("id", "財產")


def asset_unique_key(asset: dict) -> tuple[str, str]:
    return (
        str(asset.get(ASSET_UNIQUE_FIELDS[0], "") or "").strip(),
        str(asset.get(ASSET_UNIQUE_FIELDS[1], "") or "").strip(),
    )


def asset_unique_key_text(key: tuple[str, str]) -> str:
    return f"財產編號「{key[0]}」、財產分號「{key[1]}」"


def ensure_distinct_asset_keys(assets: list[dict], source_label: str) -> None:
    seen = set()
    for asset in assets:
        key = asset_unique_key(asset)
        if key in seen:
            raise ValueError(f"{source_label}包含重複的唯一鍵：{asset_unique_key_text(key)}。")
        seen.add(key)


def find_asset_key_conflict(
    assets: list[dict],
    candidate: dict,
    *,
    exclude_id: str | None = None,
) -> dict | None:
    candidate_key = asset_unique_key(candidate)
    for asset in assets:
        if exclude_id and asset.get("id") == exclude_id:
            continue
        if asset_unique_key(asset) == candidate_key:
            return asset
    return None


def assets_by_unique_key(assets: list[dict]) -> dict[tuple[str, str], dict]:
    ensure_distinct_asset_keys(assets, "現有財產資料")
    return {asset_unique_key(asset): asset for asset in assets}


def changed_asset_fields(before: dict, after: dict) -> list[str]:
    changed = []
    for field in ASSET_FIELDS:
        if str(before.get(field, "")) != str(after.get(field, "")):
            changed.append(field)
    return changed


def filter_condition_text(condition: dict) -> str:
    operator_label = next(
        (label for operator, label in FILTER_OPERATORS if operator == condition.get("op")),
        condition.get("op", ""),
    )
    field_label = FIELD_LABELS.get(condition.get("field", ""), condition.get("field", ""))
    return f"{field_label} {operator_label} {condition.get('value', '')}"


def current_user() -> dict | None:
    if not has_request_context():
        return None
    username = session.get("username")
    if not username:
        return None
    user = next((item for item in load_users() if item.get("username") == username), None)
    if (
        not user
        or not session.get("session_version")
        or session.get("session_version") != user.get("session_version")
    ):
        session.clear()
        return None
    return user


def is_admin() -> bool:
    user = current_user()
    return bool(user and user.get("role") == "manager")


def is_system_admin() -> bool:
    user = current_user()
    return bool(user and user.get("role") == GLOBAL_ADMIN_ROLE)


def can_upload_photos() -> bool:
    user = current_user()
    return bool(user and user.get("role") in {"manager", "uploader"})


def safe_login_next_url(value: str) -> str | None:
    candidate = str(value or "").strip()
    if not candidate:
        return None

    decoded = candidate
    for _ in range(3):
        next_decoded = unquote(decoded)
        if next_decoded == decoded:
            break
        decoded = next_decoded

    if "\\" in decoded or any(ord(character) < 32 for character in decoded):
        return None
    if not decoded.startswith("/") or decoded.startswith("//"):
        return None
    try:
        parsed = urlsplit(decoded)
    except ValueError:
        return None
    if parsed.scheme or parsed.netloc:
        return None
    if not parsed.path.startswith("/") or parsed.path.startswith("//"):
        return None
    return candidate


def login_next_url() -> str:
    if request.method == "GET":
        return request.full_path.rstrip("?")
    return request.path


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not current_user():
            log_activity("未登入訪問被拒", detail=f"路徑：{request.path}", username="匿名", role="guest")
            flash("請先登入。", "warning")
            return redirect(url_for("login", next=login_next_url()))
        return view(*args, **kwargs)

    return wrapped


def organization_member_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        user = current_user()
        if not user:
            log_activity("未登入訪問被拒", detail=f"路徑：{request.path}", username="匿名", role="guest")
            flash("請先登入。", "warning")
            return redirect(url_for("login", next=login_next_url()))
        if user.get("role") == GLOBAL_ADMIN_ROLE:
            log_activity(
                "組織財產訪問被拒",
                detail=f"全域 Admin 嘗試訪問組織財產路徑：{request.path}",
            )
            flash("全域 Admin 不可存取組織財產資料。", "error")
            return redirect(url_for("organizations"))
        return view(*args, **kwargs)

    return wrapped


def admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        user = current_user()
        if not user:
            log_activity("未登入訪問被拒", detail=f"路徑：{request.path}", username="匿名", role="guest")
            flash("請先登入。", "warning")
            return redirect(url_for("login", next=login_next_url()))
        if user.get("role") != "manager":
            log_activity("管理功能訪問被拒", detail=f"路徑：{request.path}")
            flash("此功能需要組織 Manager 權限。", "error")
            return redirect(url_for("organizations") if user.get("role") == GLOBAL_ADMIN_ROLE else url_for("index"))
        return view(*args, **kwargs)

    return wrapped


def system_admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        user = current_user()
        if not user:
            log_activity("未登入訪問被拒", detail=f"路徑：{request.path}", username="匿名", role="guest")
            flash("請先登入。", "warning")
            return redirect(url_for("login", next=login_next_url()))
        if user.get("role") != GLOBAL_ADMIN_ROLE:
            log_activity("全域管理功能訪問被拒", detail=f"路徑：{request.path}")
            flash("此功能需要全域 Admin 權限。", "error")
            return redirect(url_for("index"))
        return view(*args, **kwargs)

    return wrapped


def find_asset(asset_id: str) -> dict | None:
    return next((asset for asset in load_assets() if asset.get("id") == asset_id), None)


def normalize_asset(
    raw: dict,
    *,
    existing: dict | None = None,
    uploader: str = "admin",
    restore_system_fields: bool = False,
) -> dict:
    if not isinstance(raw, dict):
        raw = {}

    if existing:
        created_at = existing.get("建立日期")
        created_by = existing.get("上傳者")
    elif restore_system_fields:
        created_at = str(raw.get("建立日期", "") or "").strip()
        created_by = str(raw.get("上傳者", "") or "").strip()
    else:
        created_at = now_text()
        created_by = uploader
    photos = existing.get("photos", []) if existing else []
    status = existing.get(STATUS_FIELD, STATUS_DEFAULT) if existing else STATUS_DEFAULT
    if restore_system_fields and raw.get(STATUS_FIELD) in STATUS_OPTIONS:
        status = raw[STATUS_FIELD]

    asset = {
        INDEX_FIELD: existing.get(INDEX_FIELD, "") if existing else "",
        "id": existing.get("id") if existing else uuid4().hex,
        "建立日期": created_at or now_text(),
        "上傳者": created_by or uploader,
        "修改日期": now_text(),
        "修改者": uploader,
        STATUS_FIELD: status,
        "photos": photos if isinstance(photos, list) else [],
    }
    for field in ASSET_FIELDS:
        value = raw.get(field, "")
        text = "" if value is None else str(value).strip()
        asset[field] = text or asset_field_default(field)
    return asset


def prepare_asset_import(
    raw_assets: list[dict],
    assets: list[dict],
    uploader: str,
) -> list[tuple[dict, dict, dict | None]]:
    ensure_distinct_asset_keys(raw_assets, "匯入資料")
    existing_by_key = assets_by_unique_key(assets)
    prepared = []
    for raw in raw_assets:
        existing = existing_by_key.get(asset_unique_key(raw))
        imported = normalize_asset(
            raw,
            existing=existing,
            uploader=uploader,
            restore_system_fields=True,
        )
        prepared.append((raw, imported, existing))
    return prepared


def apply_prepared_asset_import(
    assets: list[dict],
    prepared: list[tuple[dict, dict, dict | None]],
) -> None:
    for _raw, imported, existing in prepared:
        if existing is None:
            assets.append(imported)
        else:
            assets[assets.index(existing)] = imported


def asset_from_form(existing: dict | None = None) -> dict:
    username = session.get("username", "admin")
    raw = {field: request.form.get(field, "") for field in ASSET_FIELDS}
    return normalize_asset(raw, existing=existing, uploader=username)


def payload_to_asset_items(payload, *, require_non_empty: bool = True) -> list[dict]:
    if isinstance(payload, dict):
        return [payload]
    if isinstance(payload, list):
        if require_non_empty and not payload:
            raise ValueError("JSON 陣列不能是空的。")
        if not all(isinstance(item, dict) for item in payload):
            raise ValueError("JSON 陣列中的每一筆資料都必須是物件。")
        return payload
    raise ValueError("JSON 必須是單筆物件或多筆物件陣列。")


class PhotoValidationError(ValueError):
    pass


def normalize_photo_stream(source, filename: str) -> tuple[bytes, str]:
    data = source.read(MAX_PHOTO_SIZE + 1)
    if len(data) > MAX_PHOTO_SIZE:
        raise PhotoValidationError(f"{filename} 超過單檔 16MB 限制。")
    if not data:
        raise PhotoValidationError(f"{filename} 是空檔案。")

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(data)) as opened:
                source_format = str(opened.format or "").upper()
                if source_format not in PHOTO_PRESERVED_FORMATS | PHOTO_CONVERTED_FORMATS:
                    raise PhotoValidationError(
                        f"{filename} 的格式不支援；僅接受 JPG、PNG、WebP、HEIC 或 HEIF。"
                    )
                if opened.width * opened.height > MAX_PHOTO_PIXELS:
                    raise PhotoValidationError(
                        f"{filename} 的像素尺寸過大；上限為 {MAX_PHOTO_PIXELS:,} 像素。"
                    )
                opened.load()
                image = ImageOps.exif_transpose(opened)
                has_alpha = "A" in image.getbands() or "transparency" in opened.info
                output = BytesIO()
                if source_format == "PNG":
                    image.convert("RGBA" if has_alpha else "RGB").save(
                        output,
                        format="PNG",
                        optimize=True,
                    )
                    return output.getvalue(), ".png"

                if has_alpha:
                    rgba = image.convert("RGBA")
                    flattened = Image.new("RGB", rgba.size, "white")
                    flattened.paste(rgba, mask=rgba.getchannel("A"))
                    image = flattened
                else:
                    image = image.convert("RGB")
                image.save(output, format="JPEG", quality=90, optimize=True)
                return output.getvalue(), ".jpg"
    except PhotoValidationError:
        raise
    except (
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
        UnidentifiedImageError,
        OSError,
        SyntaxError,
        ValueError,
    ) as error:
        raise PhotoValidationError(f"{filename} 不是有效的照片檔案。") from error


def normalized_photo_name(
    target_dir: Path,
    original_filename: str,
    suffix: str,
    used_names: set[str] | None = None,
) -> str:
    used_names = used_names if used_names is not None else set()
    stem = secure_filename(Path(original_filename).stem) or f"photo-{uuid4().hex[:8]}"
    safe_name = f"{stem}{suffix}"
    while safe_name in used_names or (target_dir / safe_name).exists():
        safe_name = f"{stem}-{uuid4().hex[:8]}{suffix}"
    used_names.add(safe_name)
    return safe_name


def write_normalized_photo(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as temp_file:
            temp_path = Path(temp_file.name)
            temp_file.write(data)
            temp_file.flush()
            os.fsync(temp_file.fileno())
        os.replace(temp_path, target)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def photo_metadata(
    asset_id: str,
    original_filename: str,
    safe_name: str,
    uploaded_by: str,
) -> dict:
    return {
        "filename": original_filename,
        "path": f"photos/{asset_id}/{safe_name}",
        "uploaded_at": now_text(),
        "uploaded_by": uploaded_by,
    }


def save_uploaded_photos(asset: dict, files) -> list[str]:
    uploaded = []
    asset_dir = org_photos_dir(current_org_slug() or DEFAULT_ORG_SLUG) / asset["id"]
    photos = asset.setdefault("photos", [])
    uploaded_by = session.get("username", "admin")

    for file in files:
        if not file or not file.filename:
            continue
        try:
            normalized, suffix = normalize_photo_stream(file.stream, file.filename)
        except PhotoValidationError as error:
            flash(f"略過照片：{error}", "warning")
            continue
        safe_name = normalized_photo_name(asset_dir, file.filename, suffix)
        write_normalized_photo(asset_dir / safe_name, normalized)
        photos.append(photo_metadata(asset["id"], file.filename, safe_name, uploaded_by))
        uploaded.append(file.filename)
    return uploaded


def parse_number(value: str) -> float | None:
    try:
        return float(str(value).replace(",", "").strip())
    except ValueError:
        return None


def parse_asset_date(value: str) -> date | None:
    text = str(value).strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%Y.%m.%d", "%Y/%m/%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    normalized = text.replace("/", ".").replace("-", ".")
    parts = normalized.split(".")
    if len(parts) != 3:
        return None
    try:
        year, month, day = (int(part) for part in parts)
        if year < 1911:
            year += 1911
        return date(year, month, day)
    except ValueError:
        return None


def filter_field_kind(field: str) -> str:
    if field in DATE_FILTER_FIELDS:
        return "date"
    if field in NUMBER_FILTER_FIELDS:
        return "number"
    if field in SELECT_FILTER_FIELDS:
        return "select"
    return "text"


def allowed_filter_operators(field: str) -> tuple[str, ...]:
    return FILTER_OPERATORS_BY_KIND[filter_field_kind(field)]


def normalize_filter_condition(field: object, operator: object, value: object) -> dict | None:
    field = str(field)
    operator = str(operator)
    value = str(value).strip()
    if field not in FILTER_FIELDS or not value:
        return None
    if field in SELECT_FILTER_FIELDS:
        operator = "equals"
    if operator not in allowed_filter_operators(field):
        return None
    return {"field": field, "op": operator, "value": value}


def parse_filter_conditions(args) -> list[dict]:
    fields = args.getlist("filter_field")
    operators = args.getlist("filter_op")
    values = args.getlist("filter_value")
    conditions = []
    for field, operator, value in zip(fields, operators, values):
        condition = normalize_filter_condition(field, operator, value)
        if condition:
            conditions.append(condition)
    return conditions


def parse_filter_logic(args) -> str:
    logic = args.get("filter_logic", "and").lower()
    return logic if logic in {"and", "or"} else "and"


def asset_matches_condition(asset: dict, condition: dict) -> bool:
    condition = normalize_filter_condition(
        condition.get("field", ""),
        condition.get("op", ""),
        condition.get("value", ""),
    )
    if condition is None:
        return False
    field = condition["field"]
    operator = condition["op"]
    expected = condition["value"]
    actual = str(asset.get(field, ""))

    if field in DATE_FILTER_FIELDS:
        actual_date = parse_asset_date(actual)
        expected_date = parse_asset_date(expected)
        if actual_date is None or expected_date is None:
            return False
        if operator == "equals":
            return actual_date == expected_date
        if operator == "gt":
            return actual_date > expected_date
        if operator == "gte":
            return actual_date >= expected_date
        if operator == "lt":
            return actual_date < expected_date
        if operator == "lte":
            return actual_date <= expected_date
        return False

    if field in NUMBER_FILTER_FIELDS:
        actual_number = parse_number(actual)
        expected_number = parse_number(expected)
        if actual_number is None or expected_number is None:
            return False
        if operator == "equals":
            return actual_number == expected_number
        if operator == "gt":
            return actual_number > expected_number
        if operator == "gte":
            return actual_number >= expected_number
        if operator == "lt":
            return actual_number < expected_number
        if operator == "lte":
            return actual_number <= expected_number
        return False

    if field in SELECT_FILTER_FIELDS:
        return actual == expected

    actual_text = actual.strip().lower()
    expected_text = expected.strip().lower()
    if operator == "contains":
        return expected_text in actual_text
    if operator == "equals":
        return actual_text == expected_text
    return False


def filter_assets(
    assets: list[dict],
    query: str,
    filters: list[dict],
    filter_logic: str = "and",
) -> list[dict]:
    filtered = list(assets)
    if query:
        lowered = query.lower()
        filtered = [
            asset
            for asset in filtered
            if any(lowered in str(asset.get(field, "")).lower() for field in FILTER_FIELDS)
        ]
    if filters:
        matcher = any if filter_logic == "or" else all
        filtered = [asset for asset in filtered if matcher(asset_matches_condition(asset, item) for item in filters)]
    return filtered


def visible_assets(query: str, filters: list[dict], filter_logic: str = "and") -> list[dict]:
    return filter_assets(load_assets(), query, filters, filter_logic)


def filter_rows(filters: list[dict], minimum_rows: int = 1) -> list[dict]:
    rows = [dict(item) for item in filters]
    while len(rows) < minimum_rows:
        rows.append({"field": "存置地點", "op": "equals", "value": ""})
    return rows


def filter_field_kinds() -> dict[str, str]:
    return {field: filter_field_kind(field) for field in FILTER_FIELDS}


def filter_value_options(assets: list[dict]) -> dict[str, list[str]]:
    options = {field: set() for field in SELECT_FILTER_FIELDS}
    for asset in assets:
        for field in SELECT_FILTER_FIELDS:
            value = str(asset.get(field, "")).strip()
            if value:
                options[field].add(value)
    sorted_options = {field: sorted(values) for field, values in options.items()}
    sorted_options[STATUS_FIELD] = list(STATUS_OPTIONS)
    return sorted_options


def asset_preview_urls(asset: dict) -> list[str]:
    urls = []
    for photo in asset.get("photos", []):
        if not isinstance(photo, dict):
            continue
        path = photo.get("path", "")
        filename = path.split("/")[-1]
        if filename:
            urls.append(url_for("photo", asset_id=asset.get("id", ""), filename=filename))
    return urls


def asset_live_filter_values(asset: dict) -> dict[str, str]:
    return {field: str(asset.get(field, "")) for field in FILTER_FIELDS}


def asset_live_search_text(asset: dict) -> str:
    search_fields = [INDEX_FIELD] + ASSET_FIELDS + [STATUS_FIELD]
    return " ".join(str(asset.get(field, "")) for field in search_fields).lower()


@app.context_processor
def inject_globals():
    user = current_user()
    system_admin = bool(user and user.get("role") == GLOBAL_ADMIN_ROLE)
    org_slug = None if system_admin else current_org_slug(None)
    return {
        "asset_fields": ASSET_FIELDS,
        "list_fields": LIST_FIELDS,
        "system_fields": SYSTEM_FIELDS,
        "filter_fields": FILTER_FIELDS,
        "field_labels": FIELD_LABELS,
        "asset_preview_urls": asset_preview_urls,
        "filter_operators": FILTER_OPERATORS,
        "filter_operator_labels": FILTER_OPERATOR_LABELS,
        "filter_operators_by_kind": FILTER_OPERATORS_BY_KIND,
        "filter_logic_options": FILTER_LOGIC_OPTIONS,
        "filter_field_kinds": filter_field_kinds(),
        "status_options": STATUS_OPTIONS,
        "role_options": ORG_ROLE_OPTIONS,
        "current_user": user,
        "is_admin": bool(user and user.get("role") == "manager"),
        "is_system_admin": system_admin,
        "can_upload_photos": bool(user and user.get("role") in {"manager", "uploader"}),
        "current_organization": find_organization(org_slug) if org_slug else None,
        "asset_live_filter_values": asset_live_filter_values,
        "asset_live_search_text": asset_live_search_text,
    }


@app.before_request
def lock_request_storage():
    if request.endpoint == "static":
        return
    transaction = storage_transaction()
    transaction.__enter__()
    g._storage_transaction_context = transaction


def release_request_storage_lock():
    transaction = g.pop("_storage_transaction_context", None)
    if transaction is not None:
        transaction.__exit__(None, None, None)


@app.after_request
def unlock_request_storage(response):
    release_request_storage_lock()
    return response


@app.teardown_request
def cleanup_request_storage_lock(_error):
    release_request_storage_lock()


@app.before_request
def launch_background_workers():
    start_backup_worker()


@app.get("/")
@organization_member_required
def index():
    query = request.args.get("q", "").strip()
    filters = parse_filter_conditions(request.args)
    filter_logic = parse_filter_logic(request.args)
    assets = load_assets()
    initial_visible_assets = filter_assets(assets, query, filters, filter_logic)
    initial_visible_asset_ids = {asset.get("id") for asset in initial_visible_assets}
    detail_parts = []
    if query:
        detail_parts.append(f"搜尋：{query}")
    if filters:
        filter_text = "；".join(filter_condition_text(item) for item in filters)
        detail_parts.append(f"篩選邏輯：{filter_logic.upper()}")
        detail_parts.append(f"篩選：{filter_text}")
    log_activity(
        "瀏覽財產清單",
        detail="；".join(detail_parts) if detail_parts else "未使用搜尋或篩選",
        metadata={"query": query, "filters": filters, "filter_logic": filter_logic, "result_count": len(initial_visible_assets)},
    )
    return render_template(
        "index.html",
        assets=assets,
        filter_value_options=filter_value_options(assets),
        initial_visible_asset_ids=initial_visible_asset_ids,
        initial_visible_count=len(initial_visible_assets),
        query=query,
        filters=filter_rows(filters),
        filter_logic=filter_logic,
    )


@app.post("/activity/search")
@organization_member_required
def activity_search():
    payload = request.get_json(silent=True) or {}
    query = str(payload.get("query", "")).strip()
    filter_logic = str(payload.get("filter_logic", "and")).lower()
    if filter_logic not in {"and", "or"}:
        filter_logic = "and"
    raw_filters = payload.get("filters", [])
    filters = []
    if isinstance(raw_filters, list):
        for item in raw_filters:
            if not isinstance(item, dict):
                continue
            condition = normalize_filter_condition(
                item.get("field", ""),
                item.get("operator", "contains"),
                item.get("value", ""),
            )
            if condition:
                filters.append(condition)
    result_count = payload.get("result_count", 0)
    try:
        result_count = int(result_count)
    except (TypeError, ValueError):
        result_count = 0
    detail_parts = []
    if query:
        detail_parts.append(f"搜尋：{query}")
    if filters:
        detail_parts.append(f"篩選邏輯：{filter_logic.upper()}")
        detail_parts.append("篩選：" + "；".join(filter_condition_text(item) for item in filters))
    if not detail_parts:
        detail_parts.append("清除搜尋條件")
    log_activity(
        "即時搜尋財產清單",
        detail="；".join(detail_parts),
        metadata={"query": query, "filters": filters, "filter_logic": filter_logic, "result_count": result_count},
    )
    return {"ok": True}


@app.get("/assets/<asset_id>")
@organization_member_required
def asset_detail(asset_id: str):
    asset = find_asset(asset_id)
    if not asset:
        abort(404)
    log_activity("查看財產", target_type="asset", target_id=asset_id, target_name=asset_display_name(asset))
    return render_template("detail.html", asset=asset)


@app.post("/assets/<asset_id>/photos")
@organization_member_required
def photo_upload(asset_id: str):
    assets = load_assets()
    asset = next((item for item in assets if item.get("id") == asset_id), None)
    if not asset:
        abort(404)
    if not can_upload_photos():
        log_activity(
            "照片上傳權限被拒",
            target_type="asset",
            target_id=asset_id,
            target_name=asset_display_name(asset),
            detail="嘗試上傳照片但沒有 uploader 或 admin 權限",
        )
        flash("此功能需要照片上傳權限。", "error")
        return redirect(url_for("asset_detail", asset_id=asset_id))

    uploaded_photos = save_uploaded_photos(asset, request.files.getlist("photos"))
    if not uploaded_photos:
        flash("沒有可上傳的有效照片。", "warning")
        return redirect(url_for("asset_detail", asset_id=asset_id))
    asset["修改日期"] = now_text()
    asset["修改者"] = session.get("username", "admin")
    save_assets(assets)
    log_activity(
        "上傳照片",
        target_type="asset",
        target_id=asset_id,
        target_name=asset_display_name(asset),
        detail="新增照片：" + "、".join(uploaded_photos),
        metadata={"photos": uploaded_photos},
    )
    flash(f"已上傳 {len(uploaded_photos)} 張照片。", "success")
    return redirect(url_for("asset_detail", asset_id=asset_id))


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        users = load_users()
        user = next((item for item in users if item.get("username") == username), None)
        now = login_now()
        locked = bool(user and login_is_locked(user, now))

        if user and not locked:
            state_changed = False
            if user.get("locked_until"):
                state_changed = clear_login_failure_state(user)
            if check_password_hash(user.get("password_hash", ""), password):
                state_changed = clear_login_failure_state(user) or state_changed
                if state_changed:
                    user["updated_at"] = login_timestamp(now)
                    save_users(users)
                session.clear()
                session["username"] = user["username"]
                session["session_version"] = user["session_version"]
                log_activity(
                    "登入成功",
                    username=user.get("username"),
                    role=user.get("role", "viewer"),
                    detail=f"登入帳號：{username}",
                )
                flash("已登入。", "success")
                next_url = safe_login_next_url(request.args.get("next", ""))
                if next_url:
                    return redirect(next_url)
                if user.get("role") == GLOBAL_ADMIN_ROLE:
                    return redirect(url_for("organizations"))
                return redirect(url_for("index"))

            locked = record_failed_login(user, now)
            save_users(users)

        detail = f"嘗試登入帳號：{username or '空白'}"
        if locked:
            detail += "；帳號已暫時鎖定"
        log_activity(
            "登入失敗",
            username=username or "匿名",
            role=user.get("role", "guest") if user else "guest",
            org_slug=(user.get("organization") or DEFAULT_ORG_SLUG) if user and user.get("role") != GLOBAL_ADMIN_ROLE else None,
            detail=detail,
        )
        flash("帳號或密碼錯誤，或帳號暫時鎖定。", "error")
    return render_template("login.html")


@app.post("/logout")
def logout():
    username = session.get("username", "匿名")
    log_activity("登出", username=username, detail=f"登出帳號：{username}")
    session.clear()
    flash("已登出。", "info")
    return redirect(url_for("login"))


@app.get("/admin")
@login_required
def admin_redirect():
    return redirect(url_for("organizations") if is_system_admin() else url_for("index"))


@app.route("/admin/assets/new", methods=["GET", "POST"])
@admin_required
def asset_new():
    if request.method == "POST":
        if request.form.get("mode") == "json":
            return asset_new_from_json()

        asset = asset_from_form()
        assets = load_assets()
        conflict = find_asset_key_conflict(assets, asset)
        if conflict:
            flash(f"財產唯一鍵已存在：{asset_unique_key_text(asset_unique_key(asset))}。", "error")
            return redirect(url_for("asset_new"))
        uploaded_photos = save_uploaded_photos(asset, request.files.getlist("photos"))
        assets.append(asset)
        save_assets(assets)
        log_activity(
            "新增財產",
            target_type="asset",
            target_id=asset["id"],
            target_name=asset_display_name(asset),
            detail=f"手動新增財產；照片 {len(uploaded_photos)} 張",
            metadata={"fields": ASSET_FIELDS, "photos": uploaded_photos},
        )
        flash("已新增財產。", "success")
        return redirect(url_for("asset_detail", asset_id=asset["id"]))
    return render_template("form.html", asset={}, title="新增財產", allow_json_upload=True)


def asset_new_from_json():
    upload = request.files.get("json_file")
    if not upload or not upload.filename:
        flash("請選擇財產 JSON 檔案。", "warning")
        return redirect(url_for("asset_new"))
    try:
        payload = json.load(upload.stream)
        raw_assets = payload_to_asset_items(payload)
    except json.JSONDecodeError:
        flash("JSON 格式錯誤，請確認檔案內容。", "error")
        return redirect(url_for("asset_new"))
    except ValueError as error:
        flash(str(error), "warning")
        return redirect(url_for("asset_new"))

    username = session.get("username", "admin")
    new_assets = []
    for raw in raw_assets:
        asset = normalize_asset(raw, uploader=username)
        asset["photos"] = []
        new_assets.append(asset)

    assets = load_assets()
    try:
        ensure_distinct_asset_keys(new_assets, "JSON 新增資料")
        for asset in new_assets:
            conflict = find_asset_key_conflict(assets, asset)
            if conflict:
                raise ValueError(
                    f"財產唯一鍵已存在：{asset_unique_key_text(asset_unique_key(asset))}。"
                )
    except ValueError as error:
        flash(str(error), "error")
        return redirect(url_for("asset_new"))
    assets.extend(new_assets)
    save_assets(assets)
    log_activity(
        "JSON 新增財產",
        target_type="asset",
        detail=f"用 JSON 新增 {len(new_assets)} 筆財產",
        metadata={"asset_ids": [asset["id"] for asset in new_assets]},
    )
    if len(new_assets) == 1:
        flash("已用 JSON 新增 1 筆財產。照片請後續到編輯頁手動上傳。", "success")
        return redirect(url_for("asset_detail", asset_id=new_assets[0]["id"]))
    flash(f"已用 JSON 新增 {len(new_assets)} 筆財產。照片請後續到編輯頁手動上傳。", "success")
    return redirect(url_for("index"))


@app.route("/admin/assets/<asset_id>/edit", methods=["GET", "POST"])
@admin_required
def asset_edit(asset_id: str):
    assets = load_assets()
    asset = next((item for item in assets if item.get("id") == asset_id), None)
    if not asset:
        abort(404)
    if request.method == "POST":
        before = dict(asset)
        updated = asset_from_form(existing=asset)
        conflict = find_asset_key_conflict(assets, updated, exclude_id=asset_id)
        if conflict:
            flash(f"財產唯一鍵已存在：{asset_unique_key_text(asset_unique_key(updated))}。", "error")
            return redirect(url_for("asset_edit", asset_id=asset_id))
        uploaded_photos = save_uploaded_photos(updated, request.files.getlist("photos"))
        changed_fields = changed_asset_fields(before, updated)
        index = assets.index(asset)
        assets[index] = updated
        save_assets(assets)
        detail_parts = []
        if changed_fields:
            detail_parts.append("變更欄位：" + "、".join(changed_fields))
        if uploaded_photos:
            detail_parts.append("新增照片：" + "、".join(uploaded_photos))
        log_activity(
            "編輯財產",
            target_type="asset",
            target_id=asset_id,
            target_name=asset_display_name(updated),
            detail="；".join(detail_parts) if detail_parts else "未變更欄位",
            metadata={"changed_fields": changed_fields, "photos": uploaded_photos},
        )
        flash("已更新財產。", "success")
        return redirect(url_for("asset_detail", asset_id=asset_id))
    return render_template("form.html", asset=asset, title="編輯財產", allow_json_upload=False)


@app.post("/admin/assets/<asset_id>/status")
@admin_required
def asset_status_update(asset_id: str):
    assets = load_assets()
    asset = next((item for item in assets if item.get("id") == asset_id), None)
    if not asset:
        abort(404)
    status = request.form.get(STATUS_FIELD, STATUS_DEFAULT)
    if status not in STATUS_OPTIONS:
        flash("不支援的財產狀態。", "error")
        return redirect(url_for("asset_detail", asset_id=asset_id))
    old_status = asset.get(STATUS_FIELD, STATUS_DEFAULT)
    asset[STATUS_FIELD] = status
    asset["修改日期"] = now_text()
    asset["修改者"] = session.get("username", "admin")
    save_assets(assets)
    log_activity(
        "更新財產狀態",
        target_type="asset",
        target_id=asset_id,
        target_name=asset_display_name(asset),
        detail=f"狀態由 {old_status} 改為 {status}",
        metadata={"old_status": old_status, "new_status": status},
    )
    flash("已更新財產狀態。", "success")
    return redirect(url_for("asset_detail", asset_id=asset_id))


def delete_assets_by_ids(asset_ids: set[str]) -> int:
    assets = load_assets()
    kept = []
    deleted_ids = []
    for asset in assets:
        asset_id = asset.get("id", "")
        if asset_id in asset_ids:
            deleted_ids.append(asset_id)
        else:
            kept.append(asset)
    if deleted_ids:
        for asset_id in deleted_ids:
            shutil.rmtree(org_photos_dir(current_org_slug() or DEFAULT_ORG_SLUG) / asset_id, ignore_errors=True)
        save_assets(kept)
    return len(deleted_ids)


def update_assets_status_by_ids(asset_ids: set[str], status: str) -> int:
    assets = load_assets()
    updated_count = 0
    username = session.get("username", "admin")
    for asset in assets:
        if asset.get("id", "") in asset_ids:
            asset[STATUS_FIELD] = status
            asset["修改日期"] = now_text()
            asset["修改者"] = username
            updated_count += 1
    if updated_count:
        save_assets(assets)
    return updated_count


@app.post("/admin/assets/bulk-delete")
@admin_required
def asset_bulk_delete():
    asset_ids = {item for item in request.form.getlist("asset_ids") if item}
    if not asset_ids:
        flash("請先勾選要刪除的財產。", "warning")
        return redirect(url_for("index"))
    deleted_count = delete_assets_by_ids(asset_ids)
    if deleted_count == 0:
        flash("找不到可刪除的財產。", "warning")
        return redirect(url_for("index"))
    log_activity("批次刪除財產", target_type="asset", detail=f"刪除 {deleted_count} 筆財產", metadata={"asset_ids": sorted(asset_ids)})
    flash(f"已刪除 {deleted_count} 筆財產。", "info")
    return redirect(url_for("index"))


@app.post("/admin/assets/bulk-status")
@admin_required
def asset_bulk_status():
    asset_ids = {item for item in request.form.getlist("asset_ids") if item}
    if not asset_ids:
        flash("請先勾選要更新狀態的財產。", "warning")
        return redirect(url_for("index"))
    status = request.form.get(STATUS_FIELD, "")
    if status not in STATUS_OPTIONS:
        flash("不支援的財產狀態。", "error")
        return redirect(url_for("index"))
    updated_count = update_assets_status_by_ids(asset_ids, status)
    if updated_count == 0:
        flash("找不到可更新狀態的財產。", "warning")
        return redirect(url_for("index"))
    action_text = {
        "使用中": "恢復使用",
        "建議報廢": "標記為建議報廢",
        "報廢": "報廢",
    }.get(status, "更新狀態")
    log_activity(
        "批次更新財產狀態",
        target_type="asset",
        detail=f"將 {updated_count} 筆財產{action_text}",
        metadata={"asset_ids": sorted(asset_ids), "status": status},
    )
    flash(f"已將 {updated_count} 筆財產{action_text}。", "success")
    return redirect(url_for("index"))


@app.post("/admin/assets/<asset_id>/delete")
@admin_required
def asset_delete(asset_id: str):
    asset = find_asset(asset_id)
    target_name = asset_display_name(asset) if asset else ""
    deleted_count = delete_assets_by_ids({asset_id})
    if deleted_count == 0:
        abort(404)
    log_activity("刪除財產", target_type="asset", target_id=asset_id, target_name=target_name, detail="刪除單筆財產")
    flash("已刪除財產。", "info")
    return redirect(url_for("index"))


@app.post("/admin/assets/<asset_id>/photos/<int:photo_index>/delete")
@admin_required
def photo_delete(asset_id: str, photo_index: int):
    assets = load_assets()
    asset = next((item for item in assets if item.get("id") == asset_id), None)
    if not asset:
        abort(404)
    photos = asset.get("photos", [])
    if photo_index < 0 or photo_index >= len(photos):
        abort(404)
    photo = photos.pop(photo_index)
    photo_path = org_data_dir(current_org_slug() or DEFAULT_ORG_SLUG) / photo.get("path", "")
    try:
        photo_path.resolve().relative_to(org_data_dir(current_org_slug() or DEFAULT_ORG_SLUG).resolve())
        photo_path.unlink(missing_ok=True)
    except (ValueError, OSError):
        pass
    asset["修改日期"] = now_text()
    asset["修改者"] = session.get("username", "admin")
    save_assets(assets)
    log_activity(
        "刪除照片",
        target_type="asset",
        target_id=asset_id,
        target_name=asset_display_name(asset),
        detail=f"刪除照片：{photo.get('filename', photo.get('path', ''))}",
        metadata={"photo": photo},
    )
    flash("已刪除照片。", "info")
    return redirect(url_for("asset_detail", asset_id=asset_id))


@app.get("/photos/<asset_id>/<filename>")
@organization_member_required
def photo(asset_id: str, filename: str):
    asset = find_asset(asset_id)
    if not asset:
        abort(404)
    allowed_filenames = {
        Path(photo.get("path", "")).name
        for photo in asset.get("photos", [])
        if isinstance(photo, dict) and photo.get("path")
    }
    if filename not in allowed_filenames:
        abort(404)
    return send_from_directory(org_photos_dir(current_org_slug() or DEFAULT_ORG_SLUG) / asset_id, filename, max_age=60 * 60 * 24 * 30)


@app.route("/admin/import", methods=["GET", "POST"])
@admin_required
def import_data():
    if request.method == "POST":
        upload = request.files.get("file")
        if not upload or not upload.filename:
            flash("請選擇 JSON 或 ZIP 檔案。", "warning")
            return redirect(url_for("import_data"))
        suffix = upload.filename.rsplit(".", 1)[-1].lower()
        if suffix == "json":
            count = import_json_file(upload)
        elif suffix == "zip":
            count = import_zip_file(upload)
        else:
            flash("僅支援 JSON 或 ZIP 匯入。", "error")
            return redirect(url_for("import_data"))
        log_activity("匯入資料", target_type="asset", detail=f"匯入 {suffix.upper()}，共處理 {count} 筆財產", metadata={"file": upload.filename, "type": suffix, "count": count})
        flash(f"匯入完成，共處理 {count} 筆財產。", "success")
        return redirect(url_for("index"))
    return render_template("import.html")


def resolve_zip_member_path(target_dir: Path, member_path: str) -> Path:
    target_root = target_dir.resolve()
    resolved_path = (target_dir / str(member_path)).resolve()
    try:
        resolved_path.relative_to(target_root)
    except ValueError as exc:
        raise ValueError("ZIP 內含不安全的路徑。") from exc
    return resolved_path


def safe_extract_zip(zf: zipfile.ZipFile, target_dir: Path) -> None:
    members = zf.infolist()
    if len(members) > MAX_ZIP_ENTRIES:
        raise ValueError(f"ZIP 項目數超過 {MAX_ZIP_ENTRIES} 筆限制。")

    total_size = 0
    member_names: set[str] = set()
    for member in members:
        resolve_zip_member_path(target_dir, member.filename)
        if member.filename in member_names:
            raise ValueError("ZIP 內含重複路徑。")
        member_names.add(member.filename)
        if member.is_dir():
            continue
        if member.file_size > MAX_ZIP_ENTRY_SIZE:
            raise ValueError(
                f"ZIP 單一項目解壓後超過 {MAX_ZIP_ENTRY_SIZE // (1024 * 1024)}MB 限制。"
            )
        total_size += member.file_size
        if total_size > MAX_ZIP_UNCOMPRESSED_SIZE:
            raise ValueError(
                "ZIP 解壓後總大小超過 "
                f"{MAX_ZIP_UNCOMPRESSED_SIZE // (1024 * 1024)}MB 限制。"
            )
    zf.extractall(target_dir, members=members)


def import_json_file(upload) -> int:
    payload = json.load(upload.stream)
    raw_assets = payload_to_asset_items(payload)
    username = session.get("username", "admin")
    assets = load_assets()
    prepared = prepare_asset_import(raw_assets, assets, username)
    apply_prepared_asset_import(assets, prepared)
    save_assets(assets)
    return len(raw_assets)


def import_zip_file(upload) -> int:
    username = session.get("username", "admin")
    assets = load_assets()
    with tempfile.TemporaryDirectory() as tmpdir:
        archive_path = Path(tmpdir) / "upload.zip"
        upload.save(archive_path)
        with zipfile.ZipFile(archive_path) as zf:
            safe_extract_zip(zf, Path(tmpdir))
        extracted = Path(tmpdir)
        json_path = extracted / "assets.json"
        if not json_path.exists():
            json_files = [path for path in extracted.rglob("*.json") if path.name != "users.json"]
            if not json_files:
                raise ValueError("ZIP 內找不到 assets.json 或 JSON 檔案。")
            payload = [read_json(path, {}) for path in json_files]
        else:
            payload = read_json(json_path, [])

        raw_assets = payload_to_asset_items(payload)
        prepared = prepare_asset_import(raw_assets, assets, username)
        staging_root = extracted / ".normalized-photos"
        staged_photos: dict[str, list[tuple[Path, str, str]]] = {}

        for raw, imported, _existing in prepared:
            source_photos = raw.get("photos") if isinstance(raw, dict) else None
            if not isinstance(source_photos, list):
                continue
            staging_dir = staging_root / imported["id"]
            used_names: set[str] = set()
            staged_photos[imported["id"]] = []
            for photo_info in source_photos:
                rel = photo_info.get("path", "") if isinstance(photo_info, dict) else str(photo_info)
                source = resolve_zip_member_path(extracted, rel)
                if not source.exists() or not source.is_file():
                    raise ValueError(
                        f"ZIP 找不到照片檔案：{rel}。"
                    )
                original_filename = (
                    str(photo_info.get("filename") or source.name)
                    if isinstance(photo_info, dict)
                    else source.name
                )
                with source.open("rb") as photo_file:
                    normalized, suffix = normalize_photo_stream(photo_file, original_filename)
                safe_name = normalized_photo_name(
                    staging_dir,
                    original_filename,
                    suffix,
                    used_names,
                )
                staged_path = staging_dir / safe_name
                write_normalized_photo(staged_path, normalized)
                staged_photos[imported["id"]].append(
                    (staged_path, safe_name, original_filename)
                )

        for raw, imported, _existing in prepared:
            source_photos = raw.get("photos") if isinstance(raw, dict) else None
            if not isinstance(source_photos, list):
                continue
            imported["photos"] = []
            asset_photo_dir = org_photos_dir(current_org_slug() or DEFAULT_ORG_SLUG) / imported["id"]
            for staged_path, safe_name, original_filename in staged_photos[imported["id"]]:
                write_normalized_photo(asset_photo_dir / safe_name, staged_path.read_bytes())
                imported["photos"].append(
                    photo_metadata(
                        imported["id"],
                        original_filename,
                        safe_name,
                        username,
                    )
                )
        apply_prepared_asset_import(assets, prepared)
    save_assets(assets)
    return len(raw_assets)


def organization_managers(org_slug: str) -> list[dict]:
    return [
        user
        for user in load_users()
        if user.get("organization") == normalize_org_slug(org_slug) and user.get("role") == "manager"
    ]


@app.route("/admin/organizations", methods=["GET", "POST"])
@system_admin_required
def organizations():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        slug = normalize_org_slug(request.form.get("slug") or name)
        manager_username = request.form.get("manager_username", "").strip()
        manager_password = request.form.get("manager_password", "")
        if not name or not manager_username or not manager_password:
            flash("建立組織需要名稱、第一個 Manager 帳號與密碼。", "warning")
            return redirect(url_for("organizations"))
        organizations = load_organizations()
        if any(org.get("slug") == slug for org in organizations):
            flash("組織代號已存在。", "error")
            return redirect(url_for("organizations"))
        users = load_users()
        if any(user.get("username") == manager_username for user in users):
            flash("Manager 帳號已存在。", "error")
            return redirect(url_for("organizations"))
        now = now_text()
        organizations.append({"id": slug, "slug": slug, "name": name, "created_at": now, "updated_at": now})
        save_organizations(organizations)
        ensure_org_files(slug)
        users.append(
            {
                "id": uuid4().hex,
                "username": manager_username,
                "password_hash": generate_password_hash(manager_password),
                "session_version": new_session_version(),
                "role": "manager",
                "organization": slug,
                "created_at": now,
                "updated_at": now,
            }
        )
        save_users(users)
        log_activity("新增組織", target_type="organization", target_id=slug, target_name=name, detail=f"建立組織 {name}，第一個 Manager：{manager_username}")
        flash("已建立組織與第一個 Manager。", "success")
        return redirect(url_for("organizations"))

    orgs = []
    for organization in load_organizations():
        org = dict(organization)
        org["managers"] = organization_managers(org["slug"])
        orgs.append(org)
    return render_template("organizations.html", organizations=orgs)


@app.post("/admin/account/password")
@system_admin_required
def system_admin_password_update():
    password = request.form.get("password", "")
    password_confirm = request.form.get("password_confirm", "")
    if not password:
        flash("請輸入新密碼。", "warning")
        return redirect(url_for("organizations"))
    if password != password_confirm:
        flash("兩次輸入的密碼不一致。", "error")
        return redirect(url_for("organizations"))
    users = load_users()
    user = next((item for item in users if item.get("username") == session.get("username") and item.get("role") == GLOBAL_ADMIN_ROLE), None)
    if not user:
        abort(404)
    if not update_user_password(user, password):
        flash("新密碼不能與目前密碼相同。", "error")
        return redirect(url_for("organizations"))
    save_users(users)
    log_activity(
        "更新全域 Admin 密碼",
        target_type="user",
        target_id=user.get("id", ""),
        target_name=user.get("username", ""),
        detail="全域 Admin 更新自己的密碼",
        username=user.get("username", ""),
        role=GLOBAL_ADMIN_ROLE,
    )
    session.clear()
    flash("已更新全域 Admin 密碼，請重新登入。", "success")
    return redirect(url_for("login"))


@app.post("/admin/organizations/<org_slug>/managers")
@system_admin_required
def organization_manager_create(org_slug: str):
    organization = find_organization(org_slug)
    if not organization:
        abort(404)
    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")
    if not username or not password:
        flash("新增 Manager 需要帳號與密碼。", "warning")
        return redirect(url_for("organizations"))
    users = load_users()
    if any(user.get("username") == username for user in users):
        flash("使用者已存在。", "error")
        return redirect(url_for("organizations"))
    users.append(
        {
            "id": uuid4().hex,
            "username": username,
            "password_hash": generate_password_hash(password),
            "session_version": new_session_version(),
            "role": "manager",
            "organization": organization["slug"],
            "created_at": now_text(),
            "updated_at": now_text(),
        }
    )
    save_users(users)
    log_activity("新增組織 Manager", target_type="organization", target_id=organization["slug"], target_name=organization["name"], detail=f"新增 Manager：{username}")
    flash("已新增 Manager。", "success")
    return redirect(url_for("organizations"))


@app.post("/admin/organizations/<org_slug>/managers/<user_id>/update")
@system_admin_required
def organization_manager_update(org_slug: str, user_id: str):
    organization = find_organization(org_slug)
    if not organization:
        abort(404)
    password = request.form.get("password", "")
    if not password:
        flash("請輸入新密碼。", "warning")
        return redirect(url_for("organizations"))
    users = load_users()
    user = next((item for item in users if item.get("id") == user_id and item.get("organization") == organization["slug"] and item.get("role") == "manager"), None)
    if not user:
        abort(404)
    if not update_user_password(user, password):
        flash("新密碼不能與目前密碼相同。", "error")
        return redirect(url_for("organizations"))
    save_users(users)
    log_activity("更新組織 Manager", target_type="user", target_id=user_id, target_name=user.get("username", ""), detail=f"更新 {organization['name']} Manager 密碼")
    flash("已更新 Manager。", "success")
    return redirect(url_for("organizations"))


@app.post("/admin/organizations/<org_slug>/managers/<user_id>/delete")
@system_admin_required
def organization_manager_delete(org_slug: str, user_id: str):
    organization = find_organization(org_slug)
    if not organization:
        abort(404)
    users = load_users()
    managers = [user for user in users if user.get("organization") == organization["slug"] and user.get("role") == "manager"]
    user = next((item for item in managers if item.get("id") == user_id), None)
    if not user:
        abort(404)
    if len(managers) <= 1:
        flash("每個組織至少需要保留一個 Manager。", "warning")
        return redirect(url_for("organizations"))
    save_users([item for item in users if item.get("id") != user_id])
    log_activity("刪除組織 Manager", target_type="user", target_id=user_id, target_name=user.get("username", ""), detail=f"刪除 {organization['name']} Manager")
    flash("已刪除 Manager。", "info")
    return redirect(url_for("organizations"))


@app.get("/admin/export.zip")
@admin_required
def export_zip():
    ensure_storage()
    log_activity("匯出資料", target_type="asset", detail="匯出 ZIP")
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        org_slug = current_org_slug() or DEFAULT_ORG_SLUG
        zf.write(org_assets_file(org_slug), "assets.json")
        if org_photos_dir(org_slug).exists():
            for path in org_photos_dir(org_slug).rglob("*"):
                if path.is_file() and path.name != ".gitkeep":
                    zf.write(path, path.relative_to(org_data_dir(org_slug)).as_posix())
    buffer.seek(0)
    return send_file(buffer, as_attachment=True, download_name="lab-assets-export.zip", mimetype="application/zip")


@app.route("/admin/users", methods=["GET", "POST"])
@admin_required
def users():
    org_slug = current_org_slug() or DEFAULT_ORG_SLUG
    all_users = load_users()
    users = [user for user in all_users if user.get("organization") == org_slug and user.get("role") != GLOBAL_ADMIN_ROLE]
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        role = request.form.get("role", "viewer")
        if not username or not password:
            flash("新增使用者需要帳號與密碼。", "warning")
            return redirect(url_for("users"))
        if any(user.get("username") == username for user in all_users):
            flash("使用者已存在。", "error")
            return redirect(url_for("users"))
        all_users.append(
            {
                "id": uuid4().hex,
                "username": username,
                "password_hash": generate_password_hash(password),
                "session_version": new_session_version(),
                "role": role if role in VALID_ORG_ROLES else "viewer",
                "organization": org_slug,
                "created_at": now_text(),
                "updated_at": now_text(),
            }
        )
        save_users(all_users)
        log_activity("新增使用者", target_type="user", target_name=username, detail=f"新增使用者 {username}，角色 {role if role in VALID_ORG_ROLES else 'viewer'}")
        flash("已新增使用者。", "success")
        return redirect(url_for("users"))
    return render_template("users.html", users=users, activity_logs=list(reversed(load_activity_logs(limit=200))))


@app.post("/admin/users/<user_id>/update")
@admin_required
def user_update(user_id: str):
    users = load_users()
    org_slug = current_org_slug() or DEFAULT_ORG_SLUG
    user = next((item for item in users if item.get("id") == user_id and item.get("organization") == org_slug and item.get("role") != GLOBAL_ADMIN_ROLE), None)
    if not user:
        abort(404)
    role = request.form.get("role", user.get("role", "viewer"))
    password = request.form.get("password", "")
    old_role = user.get("role", "viewer")
    new_role = role if role in VALID_ORG_ROLES else "viewer"
    if password and check_password_hash(user.get("password_hash", ""), password):
        flash("新密碼不能與目前密碼相同。", "error")
        return redirect(url_for("users"))
    if old_role == "manager" and new_role != "manager":
        manager_count = sum(1 for item in users if item.get("role") == "manager" and item.get("organization") == org_slug)
        if manager_count <= 1:
            flash("至少需要保留一個 Manager。", "warning")
            return redirect(url_for("users"))

    actor_username = session.get("username", "")
    actor = next((item for item in users if item.get("username") == actor_username), None)
    actor_role = actor.get("role", "manager") if actor else "manager"
    self_password_change = bool(password and user.get("username") == actor_username)

    user["role"] = new_role
    password_changed = bool(password)
    if password:
        update_user_password(user, password)
    else:
        user["updated_at"] = now_text()
    save_users(users)
    changes = []
    if old_role != new_role:
        changes.append(f"角色 {old_role} -> {new_role}")
    if password_changed:
        changes.append("更新密碼")
    log_activity(
        "更新使用者",
        target_type="user",
        target_id=user_id,
        target_name=user.get("username", ""),
        detail="；".join(changes) if changes else "未變更欄位",
        username=actor_username,
        role=actor_role,
        org_slug=org_slug,
    )
    if self_password_change:
        session.clear()
        flash("已更新使用者密碼，請重新登入。", "success")
        return redirect(url_for("login"))
    flash("已更新使用者。", "success")
    return redirect(url_for("users"))


@app.post("/admin/users/<user_id>/delete")
@admin_required
def user_delete(user_id: str):
    users = load_users()
    org_slug = current_org_slug() or DEFAULT_ORG_SLUG
    user = next((item for item in users if item.get("id") == user_id and item.get("organization") == org_slug and item.get("role") != GLOBAL_ADMIN_ROLE), None)
    if not user:
        abort(404)
    if user.get("username") == session.get("username"):
        flash("不能刪除目前登入的帳號。", "warning")
        return redirect(url_for("users"))
    manager_count = sum(1 for item in users if item.get("role") == "manager" and item.get("organization") == org_slug)
    if user.get("role") == "manager" and manager_count <= 1:
        flash("至少需要保留一個 Manager。", "warning")
        return redirect(url_for("users"))
    save_users([item for item in users if item.get("id") != user_id])
    log_activity("刪除使用者", target_type="user", target_id=user_id, target_name=user.get("username", ""), detail=f"刪除使用者 {user.get('username', '')}")
    flash("已刪除使用者。", "info")
    return redirect(url_for("users"))


@app.errorhandler(404)
def not_found(_error):
    return render_template("error.html", message="找不到資料或頁面。"), 404


@app.errorhandler(ValueError)
def value_error(error):
    flash(str(error), "error")
    return redirect(url_for("import_data"))


if __name__ == "__main__":
    ensure_storage()
    if not APP_DEBUG or os.environ.get("WERKZEUG_RUN_MAIN") == "true":
        start_backup_worker()
    app.run(debug=APP_DEBUG, host=APP_HOST, port=APP_PORT)
