from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
import time
import zipfile
from datetime import date, datetime, timedelta
from functools import wraps
from io import BytesIO
from pathlib import Path
from uuid import uuid4

from flask import (
    Flask,
    abort,
    flash,
    redirect,
    render_template,
    request,
    send_file,
    send_from_directory,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

app = Flask(__name__)
app.config["SECRET_KEY"] = "dev-change-me"
app.config["MAX_CONTENT_LENGTH"] = 64 * 1024 * 1024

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
APP_HOST = "0.0.0.0"
APP_PORT = 5007
APP_DEBUG = False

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
ALLOWED_PHOTO_EXTENSIONS = {"jpg", "jpeg", "png", "gif", "webp"}
ROLE_OPTIONS = [
    ("viewer", "Viewer"),
    ("uploader", "Uploader"),
    ("admin", "Admin"),
]
VALID_ROLES = {value for value, _label in ROLE_OPTIONS}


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


def today_asset_date() -> str:
    today = datetime.now()
    return f"{today.year - 1911:03d}.{today.month:02d}.{today.day:02d}"


def asset_field_default(field: str) -> str:
    if field == "取得日期":
        return today_asset_date()
    return STATIC_ASSET_DEFAULTS.get(field, "")


def ensure_storage() -> None:
    DATA_DIR.mkdir(exist_ok=True)
    PHOTOS_DIR.mkdir(exist_ok=True)
    BACKUPS_DIR.mkdir(exist_ok=True)
    if not ASSETS_FILE.exists():
        write_json(ASSETS_FILE, [])
    if not USERS_FILE.exists():
        write_json(
            USERS_FILE,
            [
                {
                    "id": "admin",
                    "username": "admin",
                    "password_hash": generate_password_hash("admin"),
                    "role": "admin",
                    "created_at": now_text(),
                    "updated_at": now_text(),
                }
            ],
        )
    if not ACTIVITY_LOGS_FILE.exists():
        write_json(ACTIVITY_LOGS_FILE, [])


def parse_datetime(value: str) -> datetime | None:
    try:
        return datetime.strptime(value, "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return None


def read_json(path: Path, default):
    if not path.exists():
        return default
    try:
        with path.open("r", encoding="utf-8") as fh:
            return json.load(fh)
    except json.JSONDecodeError:
        return default


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    tmp.replace(path)


def backup_filename(created_at: datetime | None = None) -> str:
    timestamp = (created_at or datetime.now()).strftime("%Y%m%d-%H%M%S")
    return f"lab-assets-backup-{timestamp}.zip"


def backup_files() -> list[Path]:
    if not BACKUPS_DIR.exists():
        return []
    return sorted(
        BACKUPS_DIR.glob("lab-assets-backup-*.zip"),
        key=lambda path: (path.stat().st_mtime, path.name),
    )


def prune_old_backups() -> None:
    files = backup_files()
    for path in files[:-MAX_BACKUPS]:
        path.unlink(missing_ok=True)


def should_create_backup(now: datetime | None = None) -> bool:
    now = now or datetime.now()
    state = read_json(BACKUP_STATE_FILE, {})
    last_backup_at = parse_datetime(state.get("last_backup_at", "")) if isinstance(state, dict) else None
    if not last_backup_at:
        return True
    return now - last_backup_at >= timedelta(days=BACKUP_INTERVAL_DAYS)


def create_data_backup(created_at: datetime | None = None) -> Path:
    ensure_storage()
    created_at = created_at or datetime.now()
    target = BACKUPS_DIR / backup_filename(created_at)
    temp_target = target.with_suffix(".zip.tmp")
    with zipfile.ZipFile(temp_target, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path in DATA_DIR.rglob("*"):
            if not path.is_file():
                continue
            relative = path.relative_to(DATA_DIR)
            if relative.parts and relative.parts[0] == BACKUPS_DIR.name:
                continue
            if path == temp_target or path.suffix == ".tmp":
                continue
            zf.write(path, relative.as_posix())
    temp_target.replace(target)
    write_json(
        BACKUP_STATE_FILE,
        {
            "last_backup_at": created_at.strftime("%Y-%m-%d %H:%M:%S"),
            "last_backup_file": target.name,
            "interval_days": BACKUP_INTERVAL_DAYS,
            "max_backups": MAX_BACKUPS,
        },
    )
    prune_old_backups()
    return target


def backup_worker_loop() -> None:
    while True:
        try:
            if should_create_backup():
                backup_path = create_data_backup()
                app.logger.info("Created local backup: %s", backup_path)
        except Exception:
            app.logger.exception("Local backup failed")
        time.sleep(BACKUP_CHECK_SECONDS)


def start_backup_worker() -> None:
    global _backup_worker_started
    if _backup_worker_started or app.config.get("TESTING"):
        return
    _backup_worker_started = True
    thread = threading.Thread(target=backup_worker_loop, name="lab-backup-worker", daemon=True)
    thread.start()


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


def load_assets() -> list[dict]:
    ensure_storage()
    data = read_json(ASSETS_FILE, [])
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
        save_assets(assets)
    return assets


def save_assets(assets: list[dict]) -> None:
    reindex_assets(assets)
    write_json(ASSETS_FILE, assets)


def load_users() -> list[dict]:
    ensure_storage()
    data = read_json(USERS_FILE, [])
    return data if isinstance(data, list) else []


def save_users(users: list[dict]) -> None:
    write_json(USERS_FILE, users)


def load_activity_logs(limit: int | None = None) -> list[dict]:
    ensure_storage()
    data = read_json(ACTIVITY_LOGS_FILE, [])
    logs = data if isinstance(data, list) else []
    logs = [item for item in logs if isinstance(item, dict)]
    return logs[-limit:] if limit else logs


def save_activity_logs(logs: list[dict]) -> None:
    write_json(ACTIVITY_LOGS_FILE, logs[-MAX_ACTIVITY_LOGS:])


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
) -> None:
    user = current_user()
    log_username = username if username is not None else (user.get("username") if user else "匿名")
    log_role = role if role is not None else (user.get("role") if user else "guest")
    logs = load_activity_logs()
    logs.append(
        {
            "id": uuid4().hex,
            "time": now_text(),
            "username": log_username,
            "role": log_role,
            "action": action,
            "target_type": target_type,
            "target_id": target_id,
            "target_name": target_name,
            "detail": detail,
            "metadata": metadata or {},
            "ip": request.headers.get("X-Forwarded-For", request.remote_addr or ""),
        }
    )
    save_activity_logs(logs)


def asset_display_name(asset: dict) -> str:
    return asset.get("財產名稱") or asset.get("財產編號") or asset.get("id", "財產")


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
    username = session.get("username")
    if not username:
        return None
    return next((user for user in load_users() if user.get("username") == username), None)


def is_admin() -> bool:
    user = current_user()
    return bool(user and user.get("role") == "admin")


def can_upload_photos() -> bool:
    user = current_user()
    return bool(user and user.get("role") in {"admin", "uploader"})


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


def admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        user = current_user()
        if not user:
            log_activity("未登入訪問被拒", detail=f"路徑：{request.path}", username="匿名", role="guest")
            flash("請先登入。", "warning")
            return redirect(url_for("login", next=login_next_url()))
        if user.get("role") != "admin":
            log_activity("管理功能訪問被拒", detail=f"路徑：{request.path}")
            flash("此功能需要管理員權限。", "error")
            return redirect(url_for("index"))
        return view(*args, **kwargs)

    return wrapped


def find_asset(asset_id: str) -> dict | None:
    return next((asset for asset in load_assets() if asset.get("id") == asset_id), None)


def normalize_asset(raw: dict, *, existing: dict | None = None, uploader: str = "admin") -> dict:
    if not isinstance(raw, dict):
        raw = {}

    created_at = existing.get("建立日期") if existing else now_text()
    created_by = existing.get("上傳者") if existing else uploader
    photos = existing.get("photos", []) if existing else []

    asset = {
        INDEX_FIELD: existing.get(INDEX_FIELD, "") if existing else "",
        "id": existing.get("id") if existing else uuid4().hex,
        "建立日期": created_at or now_text(),
        "上傳者": created_by or uploader,
        "修改日期": now_text(),
        "修改者": uploader,
        STATUS_FIELD: existing.get(STATUS_FIELD, STATUS_DEFAULT) if existing else STATUS_DEFAULT,
        "photos": photos if isinstance(photos, list) else [],
    }
    for field in ASSET_FIELDS:
        value = raw.get(field, "")
        text = "" if value is None else str(value).strip()
        asset[field] = text or asset_field_default(field)
    return asset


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


def allowed_photo(filename: str) -> bool:
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_PHOTO_EXTENSIONS


def save_uploaded_photos(asset: dict, files) -> list[str]:
    uploaded = []
    asset_dir = PHOTOS_DIR / asset["id"]
    asset_dir.mkdir(parents=True, exist_ok=True)
    photos = asset.setdefault("photos", [])

    for file in files:
        if not file or not file.filename:
            continue
        if not allowed_photo(file.filename):
            flash(f"略過不支援的照片格式：{file.filename}", "warning")
            continue
        safe_name = secure_filename(file.filename)
        if not safe_name:
            continue
        target = asset_dir / safe_name
        if target.exists():
            stem = target.stem
            suffix = target.suffix
            safe_name = f"{stem}-{uuid4().hex[:8]}{suffix}"
            target = asset_dir / safe_name
        file.save(target)
        photos.append(
            {
                "filename": file.filename,
                "path": f"photos/{asset['id']}/{safe_name}",
                "uploaded_at": now_text(),
                "uploaded_by": session.get("username", "admin"),
            }
        )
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


def parse_filter_conditions(args) -> list[dict]:
    fields = args.getlist("filter_field")
    operators = args.getlist("filter_op")
    values = args.getlist("filter_value")
    conditions = []
    for field, operator, value in zip(fields, operators, values):
        value = value.strip()
        if field not in FILTER_FIELDS or operator not in {item[0] for item in FILTER_OPERATORS} or not value:
            continue
        conditions.append({"field": field, "op": operator, "value": value})
    return conditions


def parse_filter_logic(args) -> str:
    logic = args.get("filter_logic", "and").lower()
    return logic if logic in {"and", "or"} else "and"


def asset_matches_condition(asset: dict, condition: dict) -> bool:
    field = condition["field"]
    operator = condition["op"]
    expected = condition["value"]
    actual = str(asset.get(field, ""))

    if field in DATE_FILTER_FIELDS and operator != "contains":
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

    if field in NUMBER_FILTER_FIELDS and operator != "contains":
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

    if operator == "contains":
        return expected.lower() in actual.lower()
    if operator == "equals":
        return actual == expected

    actual_number = parse_number(actual)
    expected_number = parse_number(expected)
    if actual_number is None or expected_number is None:
        return False
    if operator == "gt":
        return actual_number > expected_number
    if operator == "gte":
        return actual_number >= expected_number
    if operator == "lt":
        return actual_number < expected_number
    if operator == "lte":
        return actual_number <= expected_number
    return False


def visible_assets(query: str, filters: list[dict], filter_logic: str = "and") -> list[dict]:
    assets = load_assets()
    if query:
        lowered = query.lower()
        assets = [
            asset
            for asset in assets
            if any(lowered in str(asset.get(field, "")).lower() for field in FILTER_FIELDS)
        ]
    if filters:
        matcher = any if filter_logic == "or" else all
        assets = [asset for asset in assets if matcher(asset_matches_condition(asset, item) for item in filters)]
    return assets


def filter_rows(filters: list[dict], minimum_rows: int = 1) -> list[dict]:
    rows = [dict(item) for item in filters]
    while len(rows) < minimum_rows:
        rows.append({"field": "存置地點", "op": "contains", "value": ""})
    return rows


def filter_field_kinds() -> dict[str, str]:
    kinds = {}
    for field in FILTER_FIELDS:
        if field in DATE_FILTER_FIELDS:
            kinds[field] = "date"
        elif field in NUMBER_FILTER_FIELDS:
            kinds[field] = "number"
        elif field in SELECT_FILTER_FIELDS:
            kinds[field] = "select"
        else:
            kinds[field] = "text"
    return kinds


def filter_value_options() -> dict[str, list[str]]:
    assets = load_assets()
    options = {field: [] for field in SELECT_FILTER_FIELDS}
    for asset in assets:
        for field in SELECT_FILTER_FIELDS:
            value = str(asset.get(field, "")).strip()
            if value and value not in options[field]:
                options[field].append(value)
    options[STATUS_FIELD] = list(STATUS_OPTIONS)
    return {field: sorted(values) for field, values in options.items()}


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
    return {
        "asset_fields": ASSET_FIELDS,
        "list_fields": LIST_FIELDS,
        "system_fields": SYSTEM_FIELDS,
        "filter_fields": FILTER_FIELDS,
        "field_labels": FIELD_LABELS,
        "asset_preview_urls": asset_preview_urls,
        "filter_operators": FILTER_OPERATORS,
        "filter_operator_labels": dict(FILTER_OPERATORS),
        "filter_logic_options": FILTER_LOGIC_OPTIONS,
        "filter_field_kinds": filter_field_kinds(),
        "filter_value_options": filter_value_options(),
        "status_options": STATUS_OPTIONS,
        "role_options": ROLE_OPTIONS,
        "current_user": current_user(),
        "is_admin": is_admin(),
        "can_upload_photos": can_upload_photos(),
        "asset_live_filter_values": asset_live_filter_values,
        "asset_live_search_text": asset_live_search_text,
    }


@app.before_request
def launch_background_workers():
    start_backup_worker()


@app.get("/")
@login_required
def index():
    query = request.args.get("q", "").strip()
    filters = parse_filter_conditions(request.args)
    filter_logic = parse_filter_logic(request.args)
    assets = visible_assets(query, filters, filter_logic)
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
        metadata={"query": query, "filters": filters, "filter_logic": filter_logic, "result_count": len(assets)},
    )
    return render_template("index.html", assets=assets, query=query, filters=filter_rows(filters), filter_logic=filter_logic)


@app.post("/activity/search")
@login_required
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
            field = item.get("field", "")
            operator = item.get("operator", "contains")
            value = str(item.get("value", "")).strip()
            if field in FILTER_FIELDS and operator in {op for op, _label in FILTER_OPERATORS} and value:
                filters.append({"field": field, "op": operator, "value": value})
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
@login_required
def asset_detail(asset_id: str):
    asset = find_asset(asset_id)
    if not asset:
        abort(404)
    log_activity("查看財產", target_type="asset", target_id=asset_id, target_name=asset_display_name(asset))
    return render_template("detail.html", asset=asset)


@app.post("/assets/<asset_id>/photos")
@login_required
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
        flash("請選擇要上傳的照片。", "warning")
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
        user = next((user for user in load_users() if user.get("username") == username), None)
        if user and check_password_hash(user.get("password_hash", ""), password):
            session["username"] = user["username"]
            log_activity("登入成功", username=user.get("username"), role=user.get("role", "viewer"), detail=f"登入帳號：{username}")
            flash("已登入。", "success")
            next_url = request.args.get("next", "")
            if next_url.startswith("/"):
                return redirect(next_url)
            return redirect(url_for("index"))
        log_activity("登入失敗", username=username or "匿名", role="guest", detail=f"嘗試登入帳號：{username or '空白'}")
        flash("帳號或密碼錯誤。", "error")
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
    return redirect(url_for("index"))


@app.route("/admin/assets/new", methods=["GET", "POST"])
@admin_required
def asset_new():
    if request.method == "POST":
        if request.form.get("mode") == "json":
            return asset_new_from_json()

        asset = asset_from_form()
        uploaded_photos = save_uploaded_photos(asset, request.files.getlist("photos"))
        assets = load_assets()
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
            shutil.rmtree(PHOTOS_DIR / asset_id, ignore_errors=True)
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
    photo_path = DATA_DIR / photo.get("path", "")
    try:
        photo_path.resolve().relative_to(DATA_DIR.resolve())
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
@login_required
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
    return send_from_directory(PHOTOS_DIR / asset_id, filename, max_age=60 * 60 * 24 * 30)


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


def safe_extract_zip(zf: zipfile.ZipFile, target_dir: Path) -> None:
    target_root = target_dir.resolve()
    for member in zf.infolist():
        member_path = (target_dir / member.filename).resolve()
        try:
            member_path.relative_to(target_root)
        except ValueError as exc:
            raise ValueError("ZIP 內含不安全的路徑。") from exc
    zf.extractall(target_dir)


def import_json_file(upload) -> int:
    payload = json.load(upload.stream)
    raw_assets = payload_to_asset_items(payload)
    username = session.get("username", "admin")
    assets = load_assets()
    for raw in raw_assets:
        assets.append(normalize_asset(raw, uploader=username))
    save_assets(assets)
    return len(raw_assets)


def import_zip_file(upload) -> int:
    username = session.get("username", "admin")
    assets = load_assets()
    count = 0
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
        for raw in raw_assets:
            imported = normalize_asset(raw, uploader=username)
            existing_photos = raw.get("photos", []) if isinstance(raw, dict) else []
            imported["photos"] = []
            asset_photo_dir = PHOTOS_DIR / imported["id"]
            asset_photo_dir.mkdir(parents=True, exist_ok=True)
            for photo_info in existing_photos if isinstance(existing_photos, list) else []:
                rel = photo_info.get("path", "") if isinstance(photo_info, dict) else str(photo_info)
                source = extracted / rel
                if source.exists() and source.is_file():
                    safe_name = secure_filename(source.name) or f"photo-{uuid4().hex}"
                    target = asset_photo_dir / safe_name
                    shutil.copy2(source, target)
                    imported["photos"].append(
                        {
                            "filename": photo_info.get("filename", safe_name) if isinstance(photo_info, dict) else safe_name,
                            "path": f"photos/{imported['id']}/{safe_name}",
                            "uploaded_at": now_text(),
                            "uploaded_by": username,
                        }
                    )
            assets.append(imported)
            count += 1
    save_assets(assets)
    return count


@app.get("/admin/export.zip")
@admin_required
def export_zip():
    ensure_storage()
    log_activity("匯出資料", target_type="asset", detail="匯出 ZIP")
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.write(ASSETS_FILE, "assets.json")
        if PHOTOS_DIR.exists():
            for path in PHOTOS_DIR.rglob("*"):
                if path.is_file() and path.name != ".gitkeep":
                    zf.write(path, path.relative_to(DATA_DIR).as_posix())
    buffer.seek(0)
    return send_file(buffer, as_attachment=True, download_name="lab-assets-export.zip", mimetype="application/zip")


@app.route("/admin/users", methods=["GET", "POST"])
@admin_required
def users():
    users = load_users()
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        role = request.form.get("role", "viewer")
        if not username or not password:
            flash("新增使用者需要帳號與密碼。", "warning")
            return redirect(url_for("users"))
        if any(user.get("username") == username for user in users):
            flash("使用者已存在。", "error")
            return redirect(url_for("users"))
        users.append(
            {
                "id": uuid4().hex,
                "username": username,
                "password_hash": generate_password_hash(password),
                "role": role if role in VALID_ROLES else "viewer",
                "created_at": now_text(),
                "updated_at": now_text(),
            }
        )
        save_users(users)
        log_activity("新增使用者", target_type="user", target_name=username, detail=f"新增使用者 {username}，角色 {role if role in VALID_ROLES else 'viewer'}")
        flash("已新增使用者。", "success")
        return redirect(url_for("users"))
    return render_template("users.html", users=users, activity_logs=list(reversed(load_activity_logs(limit=200))))


@app.post("/admin/users/<user_id>/update")
@admin_required
def user_update(user_id: str):
    users = load_users()
    user = next((item for item in users if item.get("id") == user_id), None)
    if not user:
        abort(404)
    role = request.form.get("role", user.get("role", "viewer"))
    password = request.form.get("password", "")
    old_role = user.get("role", "viewer")
    new_role = role if role in VALID_ROLES else "viewer"
    user["role"] = new_role
    password_changed = bool(password)
    if password:
        user["password_hash"] = generate_password_hash(password)
    user["updated_at"] = now_text()
    save_users(users)
    changes = []
    if old_role != new_role:
        changes.append(f"角色 {old_role} -> {new_role}")
    if password_changed:
        changes.append("更新密碼")
    log_activity("更新使用者", target_type="user", target_id=user_id, target_name=user.get("username", ""), detail="；".join(changes) if changes else "未變更欄位")
    flash("已更新使用者。", "success")
    return redirect(url_for("users"))


@app.post("/admin/users/<user_id>/delete")
@admin_required
def user_delete(user_id: str):
    users = load_users()
    user = next((item for item in users if item.get("id") == user_id), None)
    if not user:
        abort(404)
    if user.get("username") == session.get("username"):
        flash("不能刪除目前登入的帳號。", "warning")
        return redirect(url_for("users"))
    admin_count = sum(1 for item in users if item.get("role") == "admin")
    if user.get("role") == "admin" and admin_count <= 1:
        flash("至少需要保留一個管理員。", "warning")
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
