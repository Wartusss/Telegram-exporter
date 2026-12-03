"""Telegram channel archive + analytics exporter (Telethon / USER MTProto session).

Read-only: never posts, deletes, edits or subscribes to anything.
Python 3.11+, Telethon 1.x. Access is determined by Telegram server permissions.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import csv
import getpass
from collections import Counter, defaultdict
from datetime import datetime, date, time, timedelta, timezone
import os
import json
import logging
from pathlib import Path
import re
import sqlite3
import sys

import qrcode
from zoneinfo import ZoneInfo
from typing import Any

import copy

import settings
from analytics_extra import (build_extended, collect_report_data, export_post_growth,
                             load_units, write_extended)
from bi_export import export_bi
from console_ui import ui
from report_html import build_comparison_html, build_html_report
from report_md import build_markdown_report
from safe_io import csv_unsafe, redact_obj, safe_csv_writer, sha256_file

try:
    from report_xlsx import build_xlsx_report
except ImportError:
    build_xlsx_report = None

try:
    from telethon import TelegramClient, errors, functions, types, utils
except ImportError as exc:
    import traceback
    traceback.print_exc()
    sys.exit(
        f"Не вдалося імпортувати Telethon або одну з його залежностей: {exc}\n"
        "Перевірка: python -c \"import telethon; print(telethon.__version__)\""
    )

API_ID = 0
API_HASH = ""

EXPORT_DIR = "exports"
SESSION_FILE = ".session/channel_export"
AUTH_METHOD = "qr"
PHONE_NUMBER = ""
MAX_QR_ATTEMPTS = 8
TIMEZONE = "Europe/Kyiv"

FROM_DATE = "90d"
TO_DATE = "today"

FAST_MODE = False
DOWNLOAD_MEDIA = True
DOWNLOAD_POST_GRAPHS = True
DOWNLOAD_PUBLIC_FORWARDS = True
DOWNLOAD_ADMIN_LOG = True
DOWNLOAD_DISCUSSION = True
DOWNLOAD_STORIES = True
INCLUDE_MEMBERS = False
MESSAGE_LIMIT = 0
MAX_MEDIA_MB = 0
MAX_PUBLIC_FORWARDS = 0
HISTORY_WAIT_SECONDS = 1.0
DETAIL_REQUEST_DELAY_SECONDS = 0.4
DOWNLOAD_INVITE_ANALYTICS = True
DOWNLOAD_BOOST_ANALYTICS = True
DOWNLOAD_REVENUE_ANALYTICS = True
DOWNLOAD_GRAPH_ZOOMS = True
INCLUDE_INVITE_USERS = False
MAX_ZOOM_POINTS = 2
MAX_TOTAL_ZOOM_REQUESTS = 10
MAX_POST_STAT_REQUESTS = 250
EXPORT_SCHEDULED = True
REFRESH_DAYS = 7
DETAIL_MIN_INTERVAL_HOURS = 6.0
REPORT_FORMATS = "html,xlsx,md"
STALE_FILES = (
    "channel_statistics.json", "invites_by_admin.json", "invite_analytics.json",
    "boost_status.json", "boost_analytics.json", "stars_revenue.json",
    "stars_balance.json", "ton_revenue.json", "ton_balance.json",
    "monetization_access.json", "graph_zoom_status.json", "audience_analytics.json",
    "scheduled_export_status.json", "post_stat_request_status.json",
    "stars_transactions_meta.json", "ton_transactions_meta.json",
)
REDACTED_SECTIONS = frozenset({
    "invites_by_admin", "invite_links", "invite_importers", "stars_revenue", "stars_balance",
    "stars_transactions_meta", "ton_revenue", "ton_balance", "ton_transactions_meta",
    "stars_transactions", "ton_transactions", "boosts", "gift_boosts", "accessible_members",
    "admin_log", "deleted_messages_from_admin_log", "discussion_messages",
})

LOG = logging.getLogger("channel_export")
APP_DIR = Path(__file__).resolve().parent
if APP_DIR.is_file():
    APP_DIR = APP_DIR.parent
CURRENT_RUN_ID = None


def parse_date_bound(value: str | None, local_zone: ZoneInfo, label: str) -> tuple[date | None, str | None]:
    """Resolve YYYY-MM-DD/today in the channel report's local timezone."""
    if value is None or str(value).strip().lower() in ("", "none", "all"):
        return None, None
    value = str(value).strip().lower()
    if value == "today":
        return datetime.now(local_zone).date(), "today"
    relative = re.fullmatch(r"(\d+)d", value)
    if relative:
        days = int(relative.group(1))
        return datetime.now(local_zone).date() - timedelta(days=days), f"last{days}d"
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise ValueError(f"{label}: використайте YYYY-MM-DD, today або Nd (наприклад 90d), а не {value!r}")
    return parsed, parsed.isoformat()


def configure_date_range(args: argparse.Namespace) -> None:
    """Use inclusive local calendar dates; comparisons are made in UTC."""
    local_zone = ZoneInfo(args.timezone)
    lower, lower_label = parse_date_bound(args.from_date, local_zone, "--from-date")
    upper, upper_label = parse_date_bound(args.to_date, local_zone, "--to-date")
    if lower is not None and upper is not None and lower > upper:
        raise ValueError("Дата початку не може бути пізніше дати завершення")
    args.from_day = lower
    args.to_day = upper
    args.from_utc = (datetime.combine(lower, time.min, local_zone).astimezone(timezone.utc)
                     if lower is not None else None)
    args.end_exclusive_utc = (datetime.combine(upper + timedelta(days=1), time.min, local_zone)
                              .astimezone(timezone.utc) if upper is not None else None)
    args.date_range_folder = (
        f"period_{lower_label or 'beginning'}_to_{upper_label or 'latest'}"
        if lower_label is not None or upper_label is not None else None
    )


def within_period(value: datetime | None, args: argparse.Namespace) -> bool:
    if not isinstance(value, datetime):
        return False
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    value = value.astimezone(timezone.utc)
    return not ((args.from_utc is not None and value < args.from_utc) or
                (args.end_exclusive_utc is not None and value >= args.end_exclusive_utc))


def older_than_period(value: datetime | None, args: argparse.Namespace) -> bool:
    if value is None or args.from_utc is None:
        return False
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc) < args.from_utc
GRAPH_FIELDS = (
    "growth_graph", "followers_graph", "mute_graph", "top_hours_graph",
    "interactions_graph", "iv_interactions_graph", "views_by_source_graph",
    "new_followers_by_source_graph", "languages_graph",
    "reactions_by_emotion_graph", "story_interactions_graph",
    "story_reactions_by_emotion_graph", "views_graph", "votes_graph",
    "members_graph", "new_members_by_source_graph", "messages_graph",
    "actions_graph", "weekdays_graph",
)
POST_COLUMNS = (
    "message_id", "date_utc", "edit_date_utc", "text", "views", "forwards",
    "comments", "reactions", "reactions_breakdown", "media_type", "media_path",
    "media_size_bytes", "grouped_id", "author", "link", "is_service",
    "is_poll", "reply_to_msg_id", "raw_json", "is_current"
)


def dt(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat()
    return str(value)


def jsonable(obj: Any) -> Any:
    """Lossless-ish TL serialization: binary fields are preserved as base64."""
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    if isinstance(obj, datetime):
        return dt(obj)
    if isinstance(obj, bytes):
        return {"__base64__": base64.b64encode(obj).decode("ascii")}
    if isinstance(obj, dict):
        return {str(k): jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [jsonable(v) for v in obj]
    if hasattr(obj, "to_dict"):
        return jsonable(obj.to_dict())
    return str(obj)


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(jsonable(data), ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def append_jsonl(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(jsonable(data), ensure_ascii=False) + "\n")


def safe_label(s: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]", "_", s).strip("_")[:80] or "channel"


UNAVAILABLE_ERROR_NAMES = (
    "ChatAdminRequiredError", "BroadcastForbiddenError", "ChannelPrivateError",
    "ChatForbiddenError", "MessageIdInvalidError", "BroadcastPublicVotersForbiddenError",
    "UserPrivacyRestrictedError", "PremiumAccountRequiredError",
)
UNAVAILABLE_MARKERS = ("CHAT_ADMIN_REQUIRED", "BROADCAST_FORBIDDEN", "CHANNEL_PRIVATE",
                       "MESSAGE_ID_INVALID", "PREMIUM_ACCOUNT_REQUIRED")


def classify_error(exc: BaseException) -> str:
    """'unavailable' — Telegram не дає доступу (очікувано для не-адміністратора); 'error' — збій."""
    candidates = [getattr(errors, name, None) for name in UNAVAILABLE_ERROR_NAMES]
    candidates.append(getattr(errors, "ForbiddenError", None))
    expected = tuple(c for c in candidates if isinstance(c, type))
    if expected and isinstance(exc, expected):
        return "unavailable"
    text = str(exc).upper()
    return "unavailable" if any(marker in text for marker in UNAVAILABLE_MARKERS) else "error"


def error_note(folder: Path, stage: str, exc: Exception, object_id: Any = None) -> None:
    description = f"{type(exc).__name__}: {exc}"
    LOG.warning("%s [%s]: %s", stage, object_id if object_id is not None else "-", description)
    append_jsonl(folder / "errors.jsonl", {
        "timestamp_utc": dt(datetime.now(timezone.utc)), "stage": stage,
        "object_id": object_id, "error": description,
        "run_id": CURRENT_RUN_ID, "severity": classify_error(exc),
    })


class FloodAbort(RuntimeError):
    """Telegram вимагає надто довгого або надто частого очікування: запуск зупиняється, його можна продовжити (--resume)."""


def retire(path: Path, folder: Path) -> None:
    """Замість видалення переносить попередню версію файлу в previous/ (зберігається лише остання)."""
    if not path.exists():
        return
    try:
        destination = folder / "previous" / path.relative_to(folder)
    except ValueError:
        path.unlink(missing_ok=True)
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    os.replace(path, destination)


def file_retrieved_at(path: Path) -> datetime | None:
    try:
        with path.open("r", encoding="utf-8") as stream:
            data = json.load(stream)
        stamp = data.get("retrieved_at_utc") if isinstance(data, dict) else None
        if stamp:
            parsed = datetime.fromisoformat(stamp)
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except (OSError, ValueError):
        pass
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
    except OSError:
        return None


def detail_needed(path: Path, published: datetime | None, now: datetime, args: Any) -> bool:
    """Чи треба (пере)завантажувати детальні дані поста.

    Потрібно, якщо файлу немає, або якщо його отримали, поки пост ще «дозрівав»
    (молодший за refresh_days). Свіжий файл (< detail_min_interval_hours) і файл,
    отриманий зі зрілого поста, пропускаються — так ліміт запитів не витрачається
    щоразу на одні й ті самі найновіші пости.
    """
    if getattr(args, "full_refresh", False) or not path.is_file():
        return True
    retrieved = file_retrieved_at(path)
    if retrieved is None:
        return True
    min_hours = float(getattr(args, "detail_min_interval_hours", 0) or 0)
    if min_hours and (now - retrieved) < timedelta(hours=min_hours):
        return False
    refresh_days = int(getattr(args, "refresh_days", 0) or 0)
    if published is None or not refresh_days:
        return False
    if published.tzinfo is None:
        published = published.replace(tzinfo=timezone.utc)
    return (retrieved - published) < timedelta(days=refresh_days)


def media_record(conn: sqlite3.Connection, kind: str, message_id: int,
                 relative: str, absolute: Path) -> str:
    digest = sha256_file(absolute)
    conn.execute("INSERT OR REPLACE INTO media_files VALUES (?, ?, ?, ?, ?, ?)",
                 (kind, message_id, relative, absolute.stat().st_size, digest,
                  dt(datetime.now(timezone.utc))))
    return digest


def media_known_path(conn: sqlite3.Connection, kind: str, message_id: int) -> str | None:
    row = conn.execute("SELECT path FROM media_files WHERE kind=? AND message_id=?",
                       (kind, message_id)).fetchone()
    return row[0] if row else None


def media_integrity_ok(conn: sqlite3.Connection, kind: str, message_id: int,
                       relative: str, absolute: Path) -> bool:
    row = conn.execute("SELECT path, size_bytes, sha256 FROM media_files WHERE kind=? AND message_id=?",
                       (kind, message_id)).fetchone()
    if row is None or row["path"] != relative:
        media_record(conn, kind, message_id, relative, absolute)
        return True
    return absolute.stat().st_size == row["size_bytes"] and sha256_file(absolute) == row["sha256"]


def export_media_manifest(conn: sqlite3.Connection, folder: Path) -> int:
    rows = list(conn.execute("""SELECT kind, message_id, path, size_bytes, sha256, recorded_at_utc
                                FROM media_files ORDER BY kind, message_id"""))
    if not rows:
        return 0
    with (folder / "media_manifest.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = safe_csv_writer(stream)
        writer.writerow(["kind", "message_id", "path", "exists", "size_bytes", "sha256", "recorded_at_utc"])
        for row in rows:
            writer.writerow([row["kind"], row["message_id"], row["path"],
                             int((folder / row["path"]).is_file()), row["size_bytes"],
                             row["sha256"], row["recorded_at_utc"]])
    return len(rows)


def emoji_key(reaction: Any) -> str:
    if hasattr(reaction, "emoticon"):
        return reaction.emoticon
    if hasattr(reaction, "document_id"):
        return f"custom_emoji:{reaction.document_id}"
    return type(reaction).__name__


def reaction_metrics(message: Any) -> tuple[int | None, dict[str, int]]:
    obj = getattr(message, "reactions", None)
    if obj is None:
        return None, {}
    result = {}
    for item in (getattr(obj, "results", None) or []):
        key = emoji_key(item.reaction)
        result[key] = result.get(key, 0) + int(item.count)
    return sum(result.values()), result


def detect_media(message: Any) -> str | None:
    if getattr(message, "poll", None):
        return "poll"
    for name in ("photo", "video", "video_note", "gif", "voice", "audio", "sticker", "document"):
        if getattr(message, name, None):
            return name
    media = getattr(message, "media", None)
    return type(media).__name__ if media else None


def permalink(entity: Any, msg_id: int) -> str:
    username = getattr(entity, "username", None)
    return f"https://t.me/{username}/{msg_id}" if username else f"https://t.me/c/{entity.id}/{msg_id}"


def row_from_message(message: Any, entity: Any, media_path: str | None) -> tuple:
    total, by_emoji = reaction_metrics(message)
    file = getattr(message, "file", None)
    reply_obj = getattr(message, "reply_to", None)
    return (
        int(message.id), dt(getattr(message, "date", None)), dt(getattr(message, "edit_date", None)),
        getattr(message, "message", None) or "", getattr(message, "views", None),
        getattr(message, "forwards", None),
        getattr(getattr(message, "replies", None), "replies", None), total,
        json.dumps(by_emoji, ensure_ascii=False), detect_media(message), media_path,
        getattr(file, "size", None),
        str(getattr(message, "grouped_id", "") or ""),
        getattr(message, "post_author", None), permalink(entity, message.id),
        int(bool(getattr(message, "action", None))), int(bool(getattr(message, "poll", None))),
        getattr(reply_obj, "reply_to_msg_id", None),
        json.dumps(jsonable(message), ensure_ascii=False), 1,
    )


def init_db(conn: sqlite3.Connection) -> None:
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("""CREATE TABLE IF NOT EXISTS posts (
      message_id INTEGER PRIMARY KEY, date_utc TEXT, edit_date_utc TEXT,
      text TEXT, views INTEGER, forwards INTEGER, comments INTEGER,
      reactions INTEGER, reactions_breakdown TEXT, media_type TEXT,
      media_path TEXT, media_size_bytes INTEGER, grouped_id TEXT,
      author TEXT, link TEXT, is_service INTEGER, is_poll INTEGER,
      reply_to_msg_id INTEGER, raw_json TEXT, is_current INTEGER NOT NULL DEFAULT 1
    )""")
    columns = {r[1] for r in conn.execute("PRAGMA table_info(posts)")}
    if "is_current" not in columns:
        conn.execute("ALTER TABLE posts ADD COLUMN is_current INTEGER NOT NULL DEFAULT 1")
    conn.execute("""CREATE TABLE IF NOT EXISTS snapshots (
      run_id TEXT NOT NULL, message_id INTEGER NOT NULL, recorded_at_utc TEXT,
      views INTEGER, forwards INTEGER, comments INTEGER, reactions INTEGER,
      PRIMARY KEY (run_id, message_id)
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS runs (
      run_id TEXT PRIMARY KEY, started_at_utc TEXT, finished_at_utc TEXT,
      channel_id INTEGER, channel_title TEXT, status TEXT
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS channel_snapshots (
      run_id TEXT PRIMARY KEY, recorded_at_utc TEXT NOT NULL,
      subscribers INTEGER, channel_id INTEGER, channel_title TEXT,
      stats_available INTEGER, stats_period_start TEXT, stats_period_end TEXT
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS media_files (
      kind TEXT NOT NULL, message_id INTEGER NOT NULL, path TEXT, size_bytes INTEGER,
      sha256 TEXT, recorded_at_utc TEXT, PRIMARY KEY (kind, message_id)
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS post_details_done (
      run_id TEXT NOT NULL, message_id INTEGER NOT NULL, PRIMARY KEY (run_id, message_id)
    )""")
    conn.commit()


def save_post(conn: sqlite3.Connection, row: tuple, run_id: str, recorded_at: str) -> None:
    marks = ",".join("?" for _ in POST_COLUMNS)
    cols = ",".join(POST_COLUMNS)
    conn.execute(f"INSERT OR REPLACE INTO posts ({cols}) VALUES ({marks})", row)
    data = dict(zip(POST_COLUMNS, row))
    conn.execute("""INSERT OR REPLACE INTO snapshots
      (run_id, message_id, recorded_at_utc, views, forwards, comments, reactions)
      VALUES (?, ?, ?, ?, ?, ?, ?)""", (
        run_id, data["message_id"], recorded_at, data["views"], data["forwards"],
        data["comments"], data["reactions"],
    ))


def export_posts(conn: sqlite3.Connection, folder: Path, run_id: str) -> None:
    csv_path = folder / "posts.csv"
    raw_path = folder / "posts_full.jsonl"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as out_csv, \
         raw_path.open("w", encoding="utf-8") as out_jsonl:
        writer = safe_csv_writer(out_csv)
        csv_columns = [x for x in POST_COLUMNS if x != "raw_json"]
        writer.writerow(csv_columns)
        for row in conn.execute("""SELECT p.* FROM posts AS p INNER JOIN snapshots AS snap
                                   ON snap.message_id = p.message_id WHERE snap.run_id = ?
                                   ORDER BY p.message_id""", (run_id,)):
            writer.writerow([row[k] for k in csv_columns])
            out_jsonl.write(json.dumps({
                "id": row["message_id"], "raw": json.loads(row["raw_json"]),
                "media_path": row["media_path"],
            }, ensure_ascii=False) + "\n")


def make_summary(conn: sqlite3.Connection, folder: Path, member_count: int | None,
                 timezone_name: str, run_id: str, export_complete: bool = True) -> None:
    records = list(conn.execute("""SELECT p.* FROM posts AS p INNER JOIN snapshots AS snap
                                  ON snap.message_id = p.message_id WHERE snap.run_id=?
                                  AND p.is_service=0 ORDER BY p.message_id""", (run_id,)))
    monthly: dict[str, list[Any]] = defaultdict(list)
    daily: dict[str, list[Any]] = defaultdict(list)
    by_type: dict[str, list[Any]] = defaultdict(list)
    hours: dict[str, list[Any]] = defaultdict(list)
    weekdays: dict[str, list[Any]] = defaultdict(list)
    timezone_local = ZoneInfo(timezone_name)
    emoji_counter: Counter = Counter()
    for r in records:
        date_utc = r["date_utc"] or ""
        by_type[r["media_type"] or "text"].append(r)
        if date_utc:
            local = datetime.fromisoformat(date_utc).astimezone(timezone_local)
            monthly[local.strftime("%Y-%m")].append(r)
            daily[local.strftime("%Y-%m-%d")].append(r)
            hours[f"{local.hour:02d}:00"].append(r)
            weekdays[f"{local.weekday() + 1} - {local.strftime('%A')}"].append(r)
        else:
            monthly["unknown"].append(r)
            daily["unknown"].append(r)
        emoji_counter.update(json.loads(r["reactions_breakdown"] or "{}"))

    def sum_of(rows: list, field: str) -> int:
        return sum(int(r[field] or 0) for r in rows)

    def metrics(rows: list) -> dict:
        n = len(rows)
        v = sum_of(rows, "views")
        f = sum_of(rows, "forwards")
        c = sum_of(rows, "comments")
        reacts = sum_of(rows, "reactions")
        return {
            "posts": n, "views_snapshot_total": v,
            "views_average_per_post": round(v / n, 2) if n else 0,
            "forwards_snapshot_total": f, "comments_snapshot_total": c,
            "reactions_snapshot_total": reacts,
            "interactions_per_100_views": round(100 * (f + c + reacts) / v, 2) if v else None,
        }

    def write_metrics_csv(path: Path, groups: dict, period_col: str) -> None:
        keys = ["posts", "views_snapshot_total", "views_average_per_post",
                "forwards_snapshot_total", "comments_snapshot_total",
                "reactions_snapshot_total", "interactions_per_100_views"]
        with path.open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=[period_col] + keys)
            w.writeheader()
            for name in sorted(groups):
                w.writerow({period_col: name, **metrics(groups[name])})

    write_metrics_csv(folder / "analytics_monthly.csv", monthly, f"month_{timezone_name}")
    write_metrics_csv(folder / "analytics_daily.csv", daily, f"date_{timezone_name}")
    write_metrics_csv(folder / "analytics_by_format.csv", by_type, "format")
    write_metrics_csv(folder / "analytics_posting_hours.csv", hours, f"hour_{timezone_name}")
    write_metrics_csv(folder / "analytics_weekdays.csv", weekdays, f"weekday_{timezone_name}")
    units = defaultdict(list)
    for r in records:
        key = f"album:{r['grouped_id']}" if r["grouped_id"] else f"post:{r['message_id']}"
        units[key].append(r)
    with (folder / "analytics_post_units.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = safe_csv_writer(f)
        w.writerow(["unit_key", "items_in_unit", "message_ids", "date_utc", "max_views_in_unit",
                    "max_reactions_in_unit", "max_forwards_in_unit", "max_comments_in_unit", "link"])
        for key, group in units.items():
            w.writerow([key, len(group), ",".join(str(item["message_id"]) for item in group),
                        group[0]["date_utc"], max((item["views"] or 0) for item in group),
                        max((item["reactions"] or 0) for item in group),
                        max((item["forwards"] or 0) for item in group),
                        max((item["comments"] or 0) for item in group), group[0]["link"]])
    top = sorted(records, key=lambda r: (r["views"] or 0, r["message_id"]), reverse=True)
    with (folder / "top_posts.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = safe_csv_writer(f)
        w.writerow(["rank", "message_id", "date_utc", "views", "forwards",
                    "reactions", "comments", "link", "text_preview"])
        for i, row in enumerate(top[:200], 1):
            w.writerow([i, row["message_id"], row["date_utc"], row["views"],
                        row["forwards"], row["reactions"], row["comments"],
                        row["link"], (row["text"] or "")[:250]])

    overall = metrics(records)
    overall.update({
        "timezone_for_posting_patterns": timezone_name,
        "member_count_snapshot": member_count,
        "post_units_accounting_for_albums": len(units),
        "multi_item_albums": sum(1 for group in units.values() if len(group) > 1),
        "first_post_utc": records[0]["date_utc"] if records else None,
        "last_post_utc": records[-1]["date_utc"] if records else None,
        "total_entries_including_service": conn.execute(
            "SELECT COUNT(*) FROM snapshots WHERE run_id=?", (run_id,)).fetchone()[0],
        "previously_seen_but_no_longer_visible_posts": (
            conn.execute("SELECT COUNT(*) FROM posts WHERE is_current=0").fetchone()[0]
            if export_complete else None),
        "complete_message_scan": export_complete,
        "run_id": run_id,
        "reaction_breakdown_all_posts": dict(emoji_counter.most_common()),
        "definitions": {
            "views_snapshot_total": "Sum of each post's current view counter (not unique people or historical impressions)",
            "interactions_per_100_views": "100 * (forwards + reactions + comments) / sum(views); events, not unique engaged users",
            "member_count_snapshot": "Current channel participant_count from API, if available",
            "post_units_accounting_for_albums": "Count after treating all messages with the same grouped_id as one media album",
        },
    })
    write_json(folder / "summary.json", overall)


FLOOD_MAX_SECONDS = 3600
FLOOD_MAX_ATTEMPTS = 5
TRANSIENT_ERRORS = (ConnectionError, TimeoutError, asyncio.TimeoutError)
TRANSIENT_MAX_ATTEMPTS = 3


async def wait_for_flood(coro_factory, label: str):
    """Повторює запит після FloodWait (до FLOOD_MAX_ATTEMPTS разів) і після короткочасних мережевих збоїв."""
    flood_attempts = 0
    transient_attempts = 0
    while True:
        try:
            return await coro_factory()
        except errors.FloodWaitError as exc:
            seconds = int(exc.seconds)
            flood_attempts += 1
            if seconds > FLOOD_MAX_SECONDS:
                raise FloodAbort(f"FloodWait {seconds}s on {label}; restart export later (--resume)") from exc
            if flood_attempts >= FLOOD_MAX_ATTEMPTS:
                raise FloodAbort(f"FloodWait repeated {flood_attempts} times on {label}; "
                                 "restart export later (--resume)") from exc
            LOG.warning("Telegram FloodWait on %s: sleeping %s seconds (attempt %s/%s)",
                        label, seconds + 2, flood_attempts, FLOOD_MAX_ATTEMPTS)
            await asyncio.sleep(seconds + 2)
        except TRANSIENT_ERRORS as exc:
            transient_attempts += 1
            if transient_attempts >= TRANSIENT_MAX_ATTEMPTS:
                raise
            delay = 2 ** transient_attempts
            LOG.warning("Network error on %s (%s); retry in %ss", label, type(exc).__name__, delay)
            await asyncio.sleep(delay)


async def telegram_request(client: TelegramClient, request: Any, stats_dc: int | None = None) -> Any:
    """Call API, routing stats-only methods to the specified data center if necessary."""
    try:
        return await wait_for_flood(lambda: client(request), "telegram_request")
    except errors.StatsMigrateError as e:
        dc = e.dc
    if not dc and stats_dc:
        dc = stats_dc
    sender = await client._borrow_exported_sender(dc)
    try:
        return await wait_for_flood(lambda: sender.send(request), "stats_datacenter")
    finally:
        await client._return_exported_sender(sender)


async def unpack_graph(client: TelegramClient, graph: Any, stats_dc: int | None, folder: Path, tag: str) -> dict:
    if isinstance(graph, types.StatsGraphAsync):
        try:
            req = functions.stats.LoadAsyncGraphRequest(token=graph.token)
            graph = await telegram_request(client, req, stats_dc)
        except Exception as e:
            error_note(folder, "resolve_graph", e, tag)
            return {"state": "async_unresolved", "token": graph.token}
    if isinstance(graph, types.StatsGraph):
        try:
            data = json.loads(graph.json.data)
        except (ValueError, AttributeError, TypeError):
            data = jsonable(graph)
        return {"state": "ok", "chart_data": data, "zoom_token": getattr(graph, "zoom_token", None)}
    return {"state": type(graph).__name__, "raw": jsonable(graph)}


async def unpack_graphs(client: TelegramClient, stats: Any, stats_dc: int | None, folder: Path, tag: str) -> dict:
    charts = {}
    for name in GRAPH_FIELDS:
        graph = getattr(stats, name, None)
        if graph is not None:
            charts[name] = await unpack_graph(client, graph, stats_dc, folder, tag + "." + name)
    return charts


async def get_stats_safe(client: TelegramClient, entity: Any, folder: Path, stats_dc: int | None, msg_id: int | None = None) -> None:
    label = "channel" if msg_id is None else f"post_{msg_id}"
    try:
        data = await wait_for_flood(lambda: client.get_stats(entity, message=msg_id), label)
        charts = await unpack_graphs(client, data, stats_dc, folder, label)
        target = folder / ("channel_statistics.json" if msg_id is None else f"post_graphs/{msg_id}.json")
        write_json(target, {"raw": jsonable(data), "graphs_resolved": charts,
                            "retrieved_at_utc": dt(datetime.now(timezone.utc)),
                            "run_id": CURRENT_RUN_ID})
        LOG.info("Detailed stats retrieved: %s", label)
    except FloodAbort:
        raise
    except Exception as e:
        error_note(folder, "get_stats", e, msg_id)



def get_graph_series(stats: dict | None, name: str, timezone_name: str) -> list[dict]:
    if not isinstance(stats, dict):
        return []
    chart = (stats.get("graphs_resolved") or {}).get(name) or {}
    raw = chart.get("chart_data") or {}
    if not isinstance(raw, dict):
        return []
    columns = raw.get("columns") or []
    keys = {str(c[0]): list(c[1:]) for c in columns if isinstance(c, list) and c}
    times = keys.get("x") or []
    labels = raw.get("names") or {}
    zone = ZoneInfo(timezone_name)
    rows = []
    for i, stamp in enumerate(times):
        if not isinstance(stamp, (float, int)) or isinstance(stamp, bool):
            continue
        if not 946684800000 <= stamp <= 4102444800000:
            continue
        moment = datetime.fromtimestamp(stamp / 1000, timezone.utc)
        entry = {
            "timestamp_utc": dt(moment),
            "date_local": moment.astimezone(zone).date().isoformat(),
            "timestamp_ms": stamp,
            "series": {},
        }
        for key, values in keys.items():
            if key != "x" and i < len(values):
                entry["series"][key] = {"label": labels.get(key, key), "value": values[i]}
        rows.append(entry)
    return rows


def export_audience_analytics(folder: Path, member_count: int | None, timezone_name: str) -> None:
    data = read_json_if_exists(folder / "channel_statistics.json")
    if data and data.get("run_id") != CURRENT_RUN_ID:
        data = None
    graph_names = ["growth_graph", "followers_graph", "new_followers_by_source_graph",
                   "views_by_source_graph", "languages_graph", "mute_graph"]
    timelines = {key: get_graph_series(data, key, timezone_name) for key in graph_names}
    absolute = timelines["growth_graph"]
    previous = None
    with (folder / "audience_daily.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = safe_csv_writer(stream)
        writer.writerow(["date_local", "timestamp_utc", "subscribers_graph", "net_change_since_previous_point"])
        for item in absolute:
            vals = [s["value"] for s in item["series"].values() if isinstance(s.get("value"), (int, float))]
            n = vals[0] if len(vals) == 1 else None
            change = n - previous if n is not None and previous is not None else None
            writer.writerow([item["date_local"], item["timestamp_utc"], n, change])
            if n is not None:
                previous = n
    result = {
        "snapshot_time_utc": dt(datetime.now(timezone.utc)),
        "current_subscribers_from_channel": member_count,
        "telegram_stats_period": (data or {}).get("raw", {}).get("period") if isinstance((data or {}).get("raw"), dict) else None,
        "followers_stat": (data or {}).get("raw", {}).get("followers") if isinstance((data or {}).get("raw"), dict) else None,
        "timelines": timelines,
        "notes": [
            "Telegram controls the date range in channel graphs, not --from-date/--to-date.",
            "growth_graph typically shows absolute follower totals; first available numeric series is used in audience_daily.csv only when unambiguous.",
            "Net changes between points do not identify individual joins and leaves.",
            "followers_graph series labels and values are preserved without assuming they represent separate joins/leaves.",
            "Missing graphs mean Telegram did not provide them or access was restricted.",
        ],
    }
    write_json(folder / "audience_analytics.json", result)


async def request_zoom_graph(client: TelegramClient, token: str,
                             timestamp: int, stats_dc: int | None) -> Any:
    request = functions.stats.LoadAsyncGraphRequest(token=token, x=timestamp)
    try:
        return await client(request, flood_sleep_threshold=0)
    except errors.StatsMigrateError as exc:
        sender = await client._borrow_exported_sender(exc.dc)
        try:
            return await sender.send(request)
        finally:
            await client._return_exported_sender(sender)


async def export_zoom_graphs(client: TelegramClient, folder: Path,
                             stats_dc: int | None, args: argparse.Namespace) -> None:
    status = {"enabled": not args.skip_zoom_graphs, "request_limit": args.max_total_zoom_requests,
              "max_points_per_graph": args.max_zoom_points, "requested": 0, "resolved": 0,
              "stopped_reason": None, "rate_limit_seconds": None,
              "note": "Zoom is optional extra detail; channel and message statistics are exported separately."}
    if args.skip_zoom_graphs:
        status["stopped_reason"] = "disabled_by_user"
        write_json(folder / "graph_zoom_status.json", status)
        return
    targets = [folder / "channel_statistics.json", folder / "stars_revenue.json", folder / "ton_revenue.json"]
    stop = False
    for path in targets:
        if stop:
            break
        data = read_json_if_exists(path)
        if not isinstance(data, dict):
            continue
        graphs = data.get("graphs_resolved") or {}
        changed = False
        for name, graph in graphs.items():
            if stop:
                break
            if not isinstance(graph, dict) or graph.get("state") != "ok" or not graph.get("zoom_token"):
                continue
            columns = (graph.get("chart_data") or {}).get("columns") or []
            x = next((column[1:] for column in columns
                      if isinstance(column, list) and column and column[0] == "x"), [])
            if not x:
                continue
            points = list(dict.fromkeys(v for v in x if isinstance(v, int)))
            max_points = max(0, args.max_zoom_points)
            if max_points and len(points) > max_points:
                if max_points == 1:
                    points = [points[-1]]
                else:
                    points = [points[round(i * (len(points) - 1) / (max_points - 1))]
                              for i in range(max_points)]
            zoom_data = []
            processed = 0
            for timestamp in points:
                if args.max_total_zoom_requests > 0 and status["requested"] >= args.max_total_zoom_requests:
                    status["stopped_reason"] = "request_budget_reached"
                    stop = True
                    break
                status["requested"] += 1
                processed += 1
                try:
                    result = await request_zoom_graph(client, graph["zoom_token"], timestamp, stats_dc)
                    resolved = await unpack_graph(client, result, stats_dc, folder,
                                                   f"zoom.{path.stem}.{name}.{timestamp}")
                    zoom_data.append({"timestamp_ms": timestamp, "data": resolved})
                    status["resolved"] += 1
                except errors.FloodWaitError as exc:
                    status["rate_limit_seconds"] = int(exc.seconds)
                    status["stopped_reason"] = "telegram_rate_limit"
                    LOG.warning("Telegram limited graph zoom requests (%ss). Stopping ONLY zoom detail; export will continue.", exc.seconds)
                    error_note(folder, "zoom_graph_rate_limit", exc, f"{path.stem}.{name}.{timestamp}")
                    stop = True
                    break
                except Exception as exc:
                    error_note(folder, "zoom_graph", exc, f"{path.stem}.{name}.{timestamp}")
                if args.delay:
                    await asyncio.sleep(args.delay)
            graph["zoomed_points"] = zoom_data
            graph["zoom_points_available"] = len(x)
            graph["zoom_points_requested"] = processed
            graph["zoom_truncated"] = processed < len(x)
            changed = True
        if changed:
            write_json(path, data)
    write_json(folder / "graph_zoom_status.json", status)
    LOG.info("Graph zoom: %s resolved / %s requested; %s", status["resolved"], status["requested"], status["stopped_reason"] or "completed")


async def export_invite_analytics(client: TelegramClient, peer: Any,
                                   folder: Path, args: argparse.Namespace) -> None:
    if args.skip_invite_links:
        return
    links_path = folder / "invite_links.jsonl"
    people_path = folder / "invite_importers.jsonl"
    for path in (links_path, people_path):
        retire(path, folder)
    me = await client.get_me()
    admins = {me.id: me}
    counts = []
    try:
        response = await telegram_request(client, functions.messages.GetAdminsWithInvitesRequest(peer=peer))
        write_json(folder / "invites_by_admin.json", jsonable(response))
        for user in getattr(response, "users", []) or []:
            admins[user.id] = user
        counts = list(getattr(response, "admins", []) or [])
    except Exception as exc:
        error_note(folder, "admins_with_invites", exc)
    ids = sorted(set([me.id] + [getattr(admin, "admin_id") for admin in counts if getattr(admin, "admin_id", None)]))
    exported = 0
    users_exported = 0
    pages = 0
    for admin_id in ids:
        try:
            user = admins.get(admin_id)
            input_user = utils.get_input_user(await client.get_input_entity(user if user is not None else int(admin_id)))
        except Exception as exc:
            error_note(folder, "invite_admin_lookup", exc, admin_id)
            continue
        for revoked in (False, True):
            offset_date = None
            offset_link = None
            seen = set()
            while True:
                try:
                    response = await telegram_request(client, functions.messages.GetExportedChatInvitesRequest(
                        peer=peer, admin_id=input_user, revoked=revoked,
                        offset_date=offset_date, offset_link=offset_link, limit=100))
                except Exception as exc:
                    error_note(folder, "invite_links", exc, f"{admin_id}:{revoked}")
                    break
                records = list(getattr(response, "invites", []) or [])
                pages += 1
                for link in records:
                    append_jsonl(links_path, {"admin_id": admin_id, "revoked_query": revoked, "invite": link})
                    exported += 1
                    if args.include_invite_users and getattr(link, "link", None):
                        try:
                            n = await export_invite_importers(client, peer, folder, link.link,
                                                              people_path, args)
                            users_exported += n
                        except Exception as exc:
                            error_note(folder, "invite_importers", exc, str(admin_id))
                if not records or len(records) < 100:
                    break
                last = records[-1]
                next_page = (getattr(last, "date", None), getattr(last, "link", None))
                if not all(next_page) or next_page in seen:
                    break
                seen.add(next_page)
                offset_date, offset_link = next_page
                if args.delay:
                    await asyncio.sleep(args.delay)
    pending = None
    try:
        response = await telegram_request(client, functions.messages.GetChatInviteImportersRequest(
            peer=peer, requested=True, offset_date=0, offset_user=types.InputUserEmpty(),
            limit=1, link=None, q=None))
        pending = getattr(response, "count", None)
    except Exception as exc:
        error_note(folder, "pending_join_requests", exc)
    write_json(folder / "invite_analytics.json", {
        "admins_queried": ids, "invite_links_exported": exported,
        "pages_queried": pages, "pending_join_requests": pending,
        "invite_users_exported": users_exported,
        "includes_user_level_invite_history": args.include_invite_users,
        "note": "Invite use counts are historical counters as provided by Telegram; not limited to the post date range. Some links created by other admins may be hidden by permissions."
    })


async def export_invite_importers(client: TelegramClient, peer: Any, folder: Path, link: str,
                                  output: Path, args: argparse.Namespace) -> int:
    offset_date = 0
    offset_user = types.InputUserEmpty()
    seen = set()
    saved = 0
    while True:
        result = await telegram_request(client, functions.messages.GetChatInviteImportersRequest(
            peer=peer, requested=False, link=link, q=None,
            offset_date=offset_date, offset_user=offset_user, limit=100))
        users = {u.id: u for u in getattr(result, "users", []) or []}
        importers = list(getattr(result, "importers", []) or [])
        for importer in importers:
            user_id = getattr(importer, "user_id", None)
            append_jsonl(output, {"invite_link": link, "importer": importer,
                                  "user": users.get(user_id)})
            saved += 1
        if not importers or len(importers) < 100:
            break
        last = importers[-1]
        user = users.get(getattr(last, "user_id", None))
        cursor = (getattr(last, "date", None), getattr(last, "user_id", None))
        if not user or cursor in seen:
            break
        seen.add(cursor)
        offset_user = utils.get_input_user(await client.get_input_entity(user))
        offset_date = int(last.date)
        if args.delay:
            await asyncio.sleep(args.delay)
    return saved


async def export_boost_analytics(client: TelegramClient, peer: Any,
                                  folder: Path, args: argparse.Namespace) -> None:
    if args.skip_boosts:
        return
    try:
        status = await telegram_request(client, functions.premium.GetBoostsStatusRequest(peer=peer))
        write_json(folder / "boost_status.json", status)
    except Exception as exc:
        error_note(folder, "boost_status", exc)
    summary = {}
    for gifts in (False, True):
        path = folder / ("boosts_from_gifts.jsonl" if gifts else "boosts.jsonl")
        retire(path, folder)
        offset = ""
        seen = set()
        count = 0
        try:
            while True:
                result = await telegram_request(client, functions.premium.GetBoostsListRequest(
                    peer=peer, offset=offset, limit=100, gifts=gifts))
                for boost in getattr(result, "boosts", []) or []:
                    append_jsonl(path, {"boost": boost})
                    count += 1
                next_offset = getattr(result, "next_offset", None)
                summary["gift_only" if gifts else "all"] = {
                    "telegram_total": getattr(result, "count", None), "exported": count}
                if not next_offset or next_offset in seen:
                    break
                seen.add(next_offset)
                offset = next_offset
                if args.delay:
                    await asyncio.sleep(args.delay)
        except Exception as exc:
            error_note(folder, "boosts_gift" if gifts else "boosts_all", exc)
    write_json(folder / "boost_analytics.json", summary)


async def export_revenue_analytics(client: TelegramClient, peer: Any,
                                    folder: Path, args: argparse.Namespace) -> None:
    if args.skip_monetization:
        return
    flags = {"stars": args.can_view_stars_revenue, "ton": args.can_view_revenue}
    write_json(folder / "monetization_access.json", flags)
    for label, ton in (("stars", False), ("ton", True)):
        if not flags[label]:
            continue
        try:
            response = await telegram_request(client, functions.payments.GetStarsRevenueStatsRequest(
                peer=peer, ton=ton, dark=False))
            graphs = await unpack_graphs(client, response, args.stats_dc, folder, label + "_revenue")
            extra = getattr(response, "revenue_graph", None)
            if extra is not None:
                graphs["revenue_graph"] = await unpack_graph(client, extra, args.stats_dc, folder,
                                                                label + "_revenue.revenue_graph")
            extra = getattr(response, "top_hours_graph", None)
            if extra is not None:
                graphs["top_hours_graph"] = await unpack_graph(client, extra, args.stats_dc, folder,
                                                                  label + "_revenue.top_hours_graph")
            write_json(folder / f"{label}_revenue.json", {"raw": response, "graphs_resolved": graphs})
        except Exception as exc:
            error_note(folder, f"{label}_revenue", exc)
        try:
            status = await telegram_request(client, functions.payments.GetStarsStatusRequest(
                peer=peer, ton=ton))
            write_json(folder / f"{label}_balance.json", status)
        except Exception as exc:
            error_note(folder, f"{label}_balance", exc)
        target = folder / f"{label}_transactions.jsonl"
        retire(target, folder)
        offset = ""
        seen = set()
        total = 0
        try:
            while True:
                page = await telegram_request(client, functions.payments.GetStarsTransactionsRequest(
                    peer=peer, ton=ton, offset=offset, limit=100))
                transactions = getattr(page, "history", []) or []
                for item in transactions:
                    append_jsonl(target, item)
                    total += 1
                next_offset = getattr(page, "next_offset", None)
                if not next_offset or next_offset in seen or not transactions:
                    break
                seen.add(next_offset)
                offset = next_offset
                if args.delay:
                    await asyncio.sleep(args.delay)
            write_json(folder / f"{label}_transactions_meta.json", {"exported": total})
        except Exception as exc:
            error_note(folder, f"{label}_transactions", exc)


async def export_one_off_analytics(client: TelegramClient, peer: Any, folder: Path,
                                    args: argparse.Namespace, member_count: int | None) -> None:
    await export_invite_analytics(client, peer, folder, args)
    await export_boost_analytics(client, peer, folder, args)
    await export_revenue_analytics(client, peer, folder, args)
    await export_zoom_graphs(client, folder, args.stats_dc, args)
    export_audience_analytics(folder, member_count, args.timezone)



async def media_download(client: TelegramClient, source: Any, folder: Path,
                         old_path: str | None, no_media: bool, max_media_mb: int,
                         conn: sqlite3.Connection | None = None, kind: str = "channel",
                         verify: bool = False) -> str | None:
    """Завантажує медіа; повторно використовує вже наявний файл (без дублікатів «(1)») і веде реєстр sha256."""
    if no_media or not getattr(source, "media", None):
        return old_path
    archive_root = folder.parent.parent
    message_id = getattr(source, "id", None)
    candidate = old_path
    if not candidate and conn is not None and message_id is not None:
        candidate = media_known_path(conn, kind, message_id)
    if not candidate and folder.is_dir():
        expected = getattr(getattr(source, "file", None), "size", None)
        for found in sorted(p for p in folder.iterdir() if p.is_file()):
            if expected and found.stat().st_size != expected:
                found.unlink(missing_ok=True)
                continue
            candidate = str(found.resolve().relative_to(archive_root.resolve()))
            break
    if candidate and (archive_root / candidate).is_file():
        absolute = archive_root / candidate
        if conn is not None and message_id is not None:
            if verify and not media_integrity_ok(conn, kind, message_id, candidate, absolute):
                LOG.warning("Media integrity mismatch for %s %s; downloading again", kind, message_id)
                error_note(archive_root, "media_integrity", RuntimeError("sha256/size mismatch"), message_id)
                absolute.unlink(missing_ok=True)
                candidate = None
            elif not verify and media_known_path(conn, kind, message_id) is None:
                media_record(conn, kind, message_id, candidate, absolute)
        if candidate:
            return candidate
    file_obj = getattr(source, "file", None)
    size = getattr(file_obj, "size", None)
    if max_media_mb and size and size > max_media_mb * 1024 * 1024:
        return old_path
    folder.mkdir(parents=True, exist_ok=True)
    try:
        path = await wait_for_flood(
            lambda: client.download_media(source, file=str(folder) + os.sep), "media_download")
        if not isinstance(path, str):
            return old_path
        absolute = Path(path).resolve()
        relative = str(absolute.relative_to(archive_root.resolve()))
        if conn is not None and message_id is not None:
            media_record(conn, kind, message_id, relative, absolute)
        return relative
    except FloodAbort:
        raise
    except Exception as e:
        error_note(folder.parent.parent, "media_download", e, message_id)
        return old_path


async def collect_forwards(client: TelegramClient, channel_input: Any, msg_id: int,
                           folder: Path, stats_dc: int | None, max_items: int) -> None:
    target = folder / "public_forwards" / f"{msg_id}.json"
    seen_offsets = set()
    offset = ""
    collected = []
    total = None
    while True:
        response = await telegram_request(client, functions.stats.GetMessagePublicForwardsRequest(
            channel=channel_input, msg_id=msg_id, offset=offset, limit=100), stats_dc)
        total = getattr(response, "count", total)
        collected.extend(jsonable(x) for x in getattr(response, "forwards", []))
        next_offset = getattr(response, "next_offset", None)
        if not next_offset or next_offset in seen_offsets or (max_items and len(collected) >= max_items):
            break
        seen_offsets.add(next_offset)
        offset = next_offset
    write_json(target, {"message_id": msg_id, "total_public_forwards": total,
                        "retrieved": collected[:max_items] if max_items else collected,
                        "limit_applied": bool(max_items and len(collected) >= max_items)})


async def collect_story_forwards(client: TelegramClient, channel_input: Any, story_id: int,
                                 folder: Path, stats_dc: int | None, max_items: int) -> None:
    target = folder / "story_public_forwards" / f"{story_id}.json"
    offset = ""
    seen_offsets = set()
    collected = []
    total = None
    while True:
        response = await telegram_request(client, functions.stats.GetStoryPublicForwardsRequest(
            peer=channel_input, id=story_id, offset=offset, limit=100), stats_dc)
        total = getattr(response, "count", total)
        collected.extend(jsonable(x) for x in getattr(response, "forwards", []))
        next_offset = getattr(response, "next_offset", None)
        if not next_offset or next_offset in seen_offsets or (max_items and len(collected) >= max_items):
            break
        seen_offsets.add(next_offset)
        offset = next_offset
    write_json(target, {"story_id": story_id, "total_public_forwards": total,
                        "retrieved": collected[:max_items] if max_items else collected,
                        "limit_applied": bool(max_items and len(collected) >= max_items)})


async def collect_post_details(client: TelegramClient, entity: Any, folder: Path,
                               args: argparse.Namespace, msg: Any, counters: dict) -> bool:
    """Детальна статистика поста: пропускає свіжі/зрілі файли, щоб ліміт не йшов на ті самі пости."""
    now = datetime.now(timezone.utc)
    published = getattr(msg, "date", None)
    made_request = False
    if not args.skip_post_graphs:
        if not detail_needed(folder / "post_graphs" / f"{msg.id}.json", published, now, args):
            counters["fresh"] += 1
        elif args.max_post_stats and counters["attempted"] >= args.max_post_stats:
            counters["skipped_budget"] += 1
        else:
            counters["attempted"] += 1
            made_request = True
            await get_stats_safe(client, entity, folder, args.stats_dc, msg_id=msg.id)
    if not args.skip_public_forwards and (getattr(msg, "forwards", 0) or 0) > 0:
        if detail_needed(folder / "public_forwards" / f"{msg.id}.json", published, now, args):
            made_request = True
            try:
                await collect_forwards(client, args.channel_input, msg.id, folder,
                                       args.stats_dc, args.max_public_forwards)
            except FloodAbort:
                raise
            except Exception as e:
                error_note(folder, "public_forwards", e, msg.id)
    if getattr(msg, "poll", None) and detail_needed(folder / "poll_results" / f"{msg.id}.json",
                                                    published, now, args):
        made_request = True
        try:
            current_poll = await telegram_request(client, functions.messages.GetPollResultsRequest(
                peer=args.channel_input, msg_id=msg.id, poll_hash=0))
            write_json(folder / "poll_results" / f"{msg.id}.json", {
                "raw": current_poll, "retrieved_at_utc": dt(datetime.now(timezone.utc))})
        except FloodAbort:
            raise
        except Exception as e:
            error_note(folder, "poll_results", e, msg.id)
        try:
            poll = await telegram_request(client, functions.stats.GetPollStatsRequest(
                peer=args.channel_input, msg_id=msg.id), args.stats_dc)
            charts = await unpack_graphs(client, poll, args.stats_dc, folder, f"poll_{msg.id}")
            write_json(folder / "poll_stats" / f"{msg.id}.json",
                       {"raw": poll, "graphs_resolved": charts})
        except FloodAbort:
            raise
        except Exception as e:
            error_note(folder, "poll_stats", e, msg.id)
    return made_request


async def export_messages(client: TelegramClient, entity: Any, folder: Path, conn: sqlite3.Connection,
                          args: argparse.Namespace, run_id: str, kind: str = "channel") -> int:
    last_id = 0
    existing = ({r[0]: r[1] for r in conn.execute("SELECT message_id, media_path FROM posts")}
                if kind == "channel" else {})
    counters = {"attempted": 0, "skipped_budget": 0, "fresh": 0, "resumed": 0}
    seen = 0
    resume_active = bool(getattr(args, "resume_active", False))
    done_ids: set[int] = set()
    if resume_active and kind == "channel":
        done_ids = {r[0] for r in conn.execute(
            "SELECT message_id FROM post_details_done WHERE run_id=?", (run_id,))}
    discussion_jsonl = folder / "discussion_messages.jsonl"
    discussion_csv = folder / "discussion_messages.csv"
    if kind == "discussion":
        retire(discussion_jsonl, folder)
        retire(discussion_csv, folder)
        discussion_f = discussion_csv.open("w", encoding="utf-8-sig", newline="")
        discussion_w = safe_csv_writer(discussion_f)
        discussion_w.writerow(["message_id", "date_utc", "text", "sender_id", "replies_to_msg_id",
                               "replies_to_top_id", "forwarded_channel_post_id", "media_path"])
    else:
        discussion_f = None
        discussion_w = None
    skip_media = args.skip_media or (kind == "discussion" and getattr(args, "skip_discussion_media", False))
    label = "Пости каналу" if kind == "channel" else "Повідомлення обговорення"
    ui.scan_start(label)
    try:
        async for msg in client.iter_messages(
                entity, limit=None, wait_time=args.history_wait,
                offset_date=args.end_exclusive_utc):
            msg_date = getattr(msg, "date", None)
            if older_than_period(msg_date, args):
                break
            if not within_period(msg_date, args):
                continue
            if args.limit and seen >= args.limit:
                break
            seen += 1
            last_id = msg.id
            if seen % 10 == 0:
                ui.scan_update(f"{label}: {seen} · {msg_date:%Y-%m-%d}")
            old = existing.get(msg.id)
            file_path = await media_download(
                client, msg, folder / ("media" if kind == "channel" else "discussion_media") / str(msg.id),
                old, skip_media, args.max_media_mb, conn=conn, kind=kind,
                verify=bool(getattr(args, "verify_media", False)))
            if kind == "channel":
                row = row_from_message(msg, entity, file_path)
                save_post(conn, row, run_id, dt(datetime.now(timezone.utc)))
                if seen % 100 == 0:
                    conn.commit()
                    LOG.info("Retrieved channel posts: %s, last ID: %s", seen, last_id)
            else:
                peer = getattr(msg, "from_id", None)
                reply = getattr(msg, "reply_to", None)
                fwd = getattr(msg, "fwd_from", None)
                values = [msg.id, dt(msg.date), getattr(msg, "message", "") or "",
                          utils.get_peer_id(peer) if peer else None,
                          getattr(reply, "reply_to_msg_id", None), getattr(reply, "reply_to_top_id", None),
                          getattr(fwd, "channel_post", None), file_path]
                discussion_w.writerow(values)
                append_jsonl(discussion_jsonl, {"raw": msg, "media_path": file_path})
            if kind == "channel" and not args.fast and not getattr(msg, "action", None):
                if msg.id in done_ids:
                    counters["resumed"] += 1
                    continue
                made_request = await collect_post_details(client, entity, folder, args, msg, counters)
                conn.execute("INSERT OR IGNORE INTO post_details_done VALUES (?, ?)", (run_id, msg.id))
                conn.commit()
                if made_request and args.delay:
                    await asyncio.sleep(args.delay)
    finally:
        ui.scan_stop()
        if discussion_f:
            discussion_f.close()
        conn.commit()
    if kind == "channel":
        if not args.limit:
            conn.execute("""UPDATE posts SET is_current = CASE WHEN message_id IN
                             (SELECT message_id FROM snapshots WHERE run_id=?) THEN 1 ELSE 0 END""", (run_id,))
            conn.commit()
        write_json(folder / "post_stat_request_status.json", {
            "attempted": counters["attempted"],
            "skipped_due_to_budget": counters["skipped_budget"],
            "skipped_recent_or_mature_data": counters["fresh"],
            "skipped_already_done_in_resumed_run": counters["resumed"],
            "budget": args.max_post_stats,
            "refresh_days": getattr(args, "refresh_days", None),
            "detail_min_interval_hours": getattr(args, "detail_min_interval_hours", None),
            "full_refresh": bool(getattr(args, "full_refresh", False)),
            "note": "Basic per-post counters are exported regardless of detailed-stat request budget. "
                    "Posts older than refresh_days whose detailed file already exists are not requested again "
                    "(use --full-refresh to force)."
        })
    LOG.info("%s messages retrieved: %s", kind, seen)
    return seen


async def export_admin_log(client: TelegramClient, entity: Any, folder: Path,
                           args: argparse.Namespace) -> None:
    path = folder / "admin_log.jsonl"
    deleted_path = folder / "deleted_messages_from_log.jsonl"
    retire(path, folder)
    retire(deleted_path, folder)
    count = 0
    try:
        async for event in client.iter_admin_log(entity, limit=None):
            raw = getattr(event, "original", event)
            event_date = getattr(raw, "date", None)
            if older_than_period(event_date, args):
                break
            if not within_period(event_date, args):
                continue
            append_jsonl(path, raw)
            action = getattr(raw, "action", None)
            if isinstance(action, types.ChannelAdminLogEventActionDeleteMessage):
                append_jsonl(deleted_path, {"event_id": getattr(raw, "id", None),
                                            "message": getattr(action, "message", None)})
            count += 1
        LOG.info("Admin log events: %d", count)
    except Exception as e:
        error_note(folder, "admin_log", e)


async def export_users(client: TelegramClient, entity: Any, folder: Path, include_members: bool) -> None:
    admins_path = folder / "admins.jsonl"
    retire(admins_path, folder)
    try:
        async for user in client.iter_participants(entity, filter=types.ChannelParticipantsAdmins()):
            append_jsonl(admins_path, {"user": user, "participant": getattr(user, "participant", None)})
    except Exception as e:
        error_note(folder, "admins", e)
    if not include_members:
        return
    path = folder / "accessible_members.jsonl"
    retire(path, folder)
    count = 0
    try:
        async for user in client.iter_participants(entity, filter=types.ChannelParticipantsRecent()):
            append_jsonl(path, {"user": user, "participant": getattr(user, "participant", None)})
            count += 1
        write_json(folder / "members_export_meta.json", {
            "retrieved": count,
            "warning": "Telegram may limit/omit members. This is not proof of a complete subscriber list."
        })
    except Exception as e:
        error_note(folder, "members", e)


async def story_archive(client: TelegramClient, channel_input: Any, folder: Path,
                        args: argparse.Namespace, peer: Any) -> None:
    story_map = {}
    for mode, request_cls in (
        ("archive", functions.stories.GetStoriesArchiveRequest),
        ("pinned", functions.stories.GetPinnedStoriesRequest),
    ):
        offset = 0
        while True:
            try:
                response = await client(request_cls(peer=channel_input, offset_id=offset, limit=100))
            except Exception as e:
                error_note(folder, f"stories_{mode}", e)
                break
            stories = getattr(response, "stories", None) or []
            if not stories:
                break
            for story in stories:
                if getattr(story, "id", None) is not None:
                    story_map[story.id] = story
            new_offset = getattr(stories[-1], "id", 0)
            if not new_offset or new_offset == offset or len(stories) < 100:
                break
            offset = new_offset
    try:
        response = await client(functions.stories.GetPeerStoriesRequest(peer=channel_input))
        for story in getattr(getattr(response, "stories", None), "stories", []) or []:
            if getattr(story, "id", None) is not None:
                story_map[story.id] = story
    except Exception as e:
        error_note(folder, "stories_active", e)
    target = folder / "stories.jsonl"
    retire(target, folder)
    in_range_stories = 0
    for story_id in sorted(story_map):
        story = story_map[story_id]
        if not within_period(getattr(story, "date", None), args):
            continue
        in_range_stories += 1
        media_path = None
        if not args.skip_media and getattr(story, "media", None):
            directory = folder / "stories_media" / str(story_id)
            directory.mkdir(parents=True, exist_ok=True)
            try:
                downloaded = await client.download_media(story.media, file=str(directory) + os.sep)
                media_path = (str(Path(downloaded).resolve().relative_to(folder.resolve()))
                              if isinstance(downloaded, str) else None)
            except Exception as e:
                error_note(folder, "story_media", e, story_id)
        append_jsonl(target, {"story_id": story_id, "raw": story, "media_path": media_path})
        if not args.fast:
            try:
                stats = await telegram_request(client, functions.stats.GetStoryStatsRequest(
                    peer=channel_input, id=story_id), args.stats_dc)
                charts = await unpack_graphs(client, stats, args.stats_dc, folder, f"story_{story_id}")
                write_json(folder / "story_stats" / f"{story_id}.json",
                           {"raw": stats, "graphs_resolved": charts})
            except Exception as e:
                error_note(folder, "story_stats", e, story_id)
            if not args.skip_public_forwards:
                try:
                    await collect_story_forwards(client, channel_input, story_id, folder,
                                                 args.stats_dc, args.max_public_forwards)
                except Exception as e:
                    error_note(folder, "story_public_forwards", e, story_id)
        if args.delay:
            await asyncio.sleep(args.delay)
    LOG.info("Stories retrieved for selected dates: %s (available in archive: %s)",
             in_range_stories, len(story_map))


async def export_scheduled(client: TelegramClient, peer: Any, folder: Path,
                           args: argparse.Namespace) -> None:
    if args.skip_scheduled:
        return
    target = folder / "scheduled_posts.jsonl"
    retire(target, folder)
    try:
        response = await telegram_request(client, functions.messages.GetScheduledHistoryRequest(
            peer=peer, hash=0))
        records = getattr(response, "messages", []) or []
        for msg in records:
            media_path = None
            if not args.skip_media:
                media_path = await media_download(client, msg,
                                                  folder / "scheduled_media" / str(msg.id),
                                                  None, False, args.max_media_mb)
            append_jsonl(target, {"raw": msg, "media_path": media_path,
                                  "retrieved_at_utc": dt(datetime.now(timezone.utc))})
        write_json(folder / "scheduled_export_status.json", {
            "state": "ok", "count": len(records),
            "note": "Not yet published; not included in the publication date range or post statistics."})
    except Exception as exc:
        error_note(folder, "scheduled_posts", exc)
        write_json(folder / "scheduled_export_status.json", {
            "state": "unavailable", "error": f"{type(exc).__name__}: {exc}"})


def save_channel_snapshot(conn: sqlite3.Connection, folder: Path, run_id: str,
                          entity: Any, member_count: int | None,
                          stats_available: bool) -> None:
    now = dt(datetime.now(timezone.utc))
    statistics = read_json_if_exists(folder / "channel_statistics.json")
    period = ((statistics or {}).get("raw") or {}).get("period") or {}
    start = period.get("min_date") if isinstance(period, dict) else None
    end = period.get("max_date") if isinstance(period, dict) else None
    conn.execute("""INSERT OR REPLACE INTO channel_snapshots
                   (run_id, recorded_at_utc, subscribers, channel_id, channel_title,
                    stats_available, stats_period_start, stats_period_end)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                 (run_id, now, member_count, entity.id, entity.title,
                  int(stats_available), str(start) if start is not None else None,
                  str(end) if end is not None else None))
    conn.commit()
    channel_root = folder.parent if folder.name.startswith("period_") else folder
    master_path = channel_root / "audience_history.sqlite3"
    with sqlite3.connect(master_path) as master:
        master.execute("""CREATE TABLE IF NOT EXISTS channel_snapshots (
          run_id TEXT PRIMARY KEY, recorded_at_utc TEXT NOT NULL,
          subscribers INTEGER, channel_id INTEGER, channel_title TEXT,
          stats_available INTEGER, stats_period_start TEXT, stats_period_end TEXT
        )""")
        master.execute("""INSERT OR REPLACE INTO channel_snapshots VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                       (run_id, now, member_count, entity.id, entity.title,
                        int(stats_available), str(start) if start is not None else None,
                        str(end) if end is not None else None))
        master.commit()
        master.row_factory = sqlite3.Row
        history = list(master.execute("SELECT * FROM channel_snapshots ORDER BY recorded_at_utc"))
    with (folder / "audience_snapshots.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = safe_csv_writer(f)
        writer.writerow(["run_id", "recorded_at_utc", "subscribers", "change_since_previous_snapshot"])
        previous = None
        for entry in history:
            value = entry["subscribers"]
            diff = value - previous if value is not None and previous is not None else None
            writer.writerow([entry["run_id"], entry["recorded_at_utc"], value, diff])
            if value is not None:
                previous = value


async def avatar_archive(client: TelegramClient, entity: Any, folder: Path) -> None:
    directory = folder / "channel_profile_photos"
    try:
        async for p in client.iter_profile_photos(entity):
            destination = directory / f"photo_{p.id}.jpg"
            if not destination.exists():
                directory.mkdir(parents=True, exist_ok=True)
                await client.download_media(p, file=str(destination))
    except Exception as e:
        error_note(folder, "profile_photos", e)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Експорт Telegram-каналу: пости, аналітика, звіти (HTML/XLSX/MD) і дані для BI")
    parser.add_argument("--config", default=None,
                        help="Шлях до config.toml (за замовчуванням шукається config.toml поруч зі скриптом або в поточній папці)")
    parser.add_argument("--channel", nargs="+", default=None,
                        help="@channel_name, https://t.me/name або ID; можна кілька каналів поспіль")
    parser.add_argument("--check", action="store_true",
                        help="Лише перевірити доступ і оцінити обсяг запитів; нічого не експортувати")
    parser.add_argument("--resume", action="store_true",
                        help="Продовжити останній перерваний/невдалий запуск: пропустити пости з уже зібраними деталями")
    parser.add_argument("--from-date", default=FROM_DATE,
                        help="Початок: YYYY-MM-DD, Nd (останні N днів, напр. 90d) або 'none' для всієї історії")
    parser.add_argument("--to-date", default=TO_DATE,
                        help="Кінець (включно): YYYY-MM-DD, 'today' або 'none'")
    parser.add_argument("--out", default=EXPORT_DIR, help="Папка для експорту")
    parser.add_argument("--session", default=SESSION_FILE, help="Шлях до сесії Telegram (тримайте приватною)")
    parser.add_argument("--auth", choices=("qr", "phone"), default=AUTH_METHOD, help="Спосіб входу, якщо сесії ще немає")
    parser.add_argument("--fast", action="store_true", default=FAST_MODE, help="Без повільних запитів деталей по постах і сторіс")
    parser.add_argument("--skip-media", action="store_true", default=not DOWNLOAD_MEDIA)
    parser.add_argument("--skip-discussion-media", action="store_true", default=False,
                        help="Не завантажувати медіа з чату обговорення")
    parser.add_argument("--verify-media", action="store_true", default=False,
                        help="Перевірити sha256/розмір уже завантажених файлів і перезавантажити пошкоджені")
    parser.add_argument("--skip-post-graphs", action="store_true", default=not DOWNLOAD_POST_GRAPHS)
    parser.add_argument("--skip-public-forwards", action="store_true", default=not DOWNLOAD_PUBLIC_FORWARDS)
    parser.add_argument("--skip-admin-log", action="store_true", default=not DOWNLOAD_ADMIN_LOG)
    parser.add_argument("--skip-discussion", action="store_true", default=not DOWNLOAD_DISCUSSION)
    parser.add_argument("--skip-stories", action="store_true", default=not DOWNLOAD_STORIES)
    parser.add_argument("--include-members", action="store_true", default=INCLUDE_MEMBERS,
                        help="Експортувати видимих учасників; список може бути неповним")
    parser.add_argument("--limit", type=int, default=MESSAGE_LIMIT, help="Тестовий режим: макс. повідомлень; 0 = усі")
    parser.add_argument("--max-media-mb", type=int, default=MAX_MEDIA_MB, help="Пропускати файли більші за N МБ (0 = без обмежень)")
    parser.add_argument("--max-public-forwards", type=int, default=MAX_PUBLIC_FORWARDS, help="Ліміт публічних пересилань на пост (0 = усі)")
    parser.add_argument("--history-wait", type=float, default=HISTORY_WAIT_SECONDS, help="Пауза між сторінками історії, с")
    parser.add_argument("--delay", type=float, default=DETAIL_REQUEST_DELAY_SECONDS, help="Пауза після кожного запиту деталей, с")
    parser.add_argument("--skip-invite-links", action="store_true", default=not DOWNLOAD_INVITE_ANALYTICS)
    parser.add_argument("--skip-boosts", action="store_true", default=not DOWNLOAD_BOOST_ANALYTICS)
    parser.add_argument("--skip-monetization", action="store_true", default=not DOWNLOAD_REVENUE_ANALYTICS)
    parser.add_argument("--skip-zoom-graphs", action="store_true", default=not DOWNLOAD_GRAPH_ZOOMS)
    parser.add_argument("--include-invite-users", action="store_true", default=INCLUDE_INVITE_USERS)
    parser.add_argument("--max-zoom-points", type=int, default=MAX_ZOOM_POINTS,
                        help="0 = усі точки зуму; додатне число обмежує запити на графік")
    parser.add_argument("--max-total-zoom-requests", type=int, default=MAX_TOTAL_ZOOM_REQUESTS,
                        help="Загальний ліміт запитів зуму за запуск; 0 = без ліміту")
    parser.add_argument("--max-post-stats", type=int, default=MAX_POST_STAT_REQUESTS,
                        help="Макс. запитів детальної статистики постів за запуск; 0 = без ліміту")
    parser.add_argument("--refresh-days", type=int, default=REFRESH_DAYS,
                        help="Пости молодші за N днів оновлюються щоразу; старі з уже наявними деталями пропускаються")
    parser.add_argument("--detail-min-interval-hours", type=float, default=DETAIL_MIN_INTERVAL_HOURS,
                        help="Не оновлювати деталі поста частіше, ніж раз на N годин")
    parser.add_argument("--full-refresh", action="store_true", default=False,
                        help="Ігнорувати кеш деталей і запитати все знову (в межах ліміту)")
    parser.add_argument("--skip-scheduled", action="store_true", default=not EXPORT_SCHEDULED,
                        help="Не експортувати заплановані, але неопубліковані пости")
    parser.add_argument("--report-formats", default=REPORT_FORMATS,
                        help="Звіти: html,xlsx,md (через кому) або none")
    parser.add_argument("--skip-bi", action="store_true", default=False,
                        help="Не створювати папку bi/ (плоскі CSV/Parquet для BI)")
    parser.add_argument("--redact", action="store_true", default=False,
                        help="Додатково створити consolidated_redacted.json без інвайтів, транзакцій, адмін-логу тощо")
    parser.add_argument("--timezone", default=TIMEZONE, help="Часовий пояс для аналітики (IANA)")
    return parser


def get_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = build_parser()
    pre, _ = parser.parse_known_args(argv)
    config_path = Path(pre.config) if pre.config else None
    if config_path is None:
        for candidate in (Path.cwd() / "config.toml", APP_DIR / "config.toml"):
            if candidate.is_file():
                config_path = candidate
                break
    if config_path is not None:
        try:
            config = settings.load_config(config_path)
        except Exception as exc:
            parser.error(f"config.toml: {exc}")
        for key in settings.apply_config_defaults(parser, config):
            print(f"Попередження: невідомий ключ у конфігурації ігнорується: {key}", file=sys.stderr)
    result = parser.parse_args(argv)
    channels = result.channel
    if isinstance(channels, str):
        channels = [channels]
    result.channels = [part.strip() for item in (channels or []) for part in str(item).split(",") if part.strip()]
    if not result.channels:
        parser.error("Вкажіть --channel (або ключ channel у config.toml)")
    if result.max_zoom_points < 0 or result.max_total_zoom_requests < 0 or result.max_post_stats < 0:
        parser.error("Ліміти запитів мають бути нулем або додатними")
    if result.limit < 0 or result.max_media_mb < 0 or result.max_public_forwards < 0:
        parser.error("Ліміти мають бути нулем або додатними")
    if result.refresh_days < 0 or result.detail_min_interval_hours < 0:
        parser.error("--refresh-days і --detail-min-interval-hours мають бути нулем або додатними")
    formats = result.report_formats
    if isinstance(formats, str):
        formats = [] if formats.strip().lower() in ("", "none") else [f.strip().lower() for f in formats.split(",")]
    unknown = [f for f in formats if f not in ("html", "xlsx", "md")]
    if unknown:
        parser.error(f"--report-formats: невідомі формати {unknown}; доступні html, xlsx, md, none")
    result.report_formats = formats
    return result


def read_json_if_exists(path: Path) -> Any:
    if not path.is_file():
        return None
    with path.open("r", encoding="utf-8") as stream:
        return json.load(stream)


def iter_jsonl_records(path: Path):
    if not path.is_file():
        return
    with path.open("r", encoding="utf-8") as stream:
        for line_number, line in enumerate(stream, 1):
            if line.strip():
                try:
                    yield json.loads(line)
                except json.JSONDecodeError as exc:
                    yield {"source_line": line_number, "parse_error": str(exc), "raw_line": line.rstrip("\n")}


def iter_csv_records(path: Path):
    if not path.is_file():
        return
    numeric_int = {
        "posts", "views_snapshot_total", "forwards_snapshot_total",
        "comments_snapshot_total", "reactions_snapshot_total",
        "post_units", "items_in_unit", "message_id", "rank",
            "views", "forwards", "reactions", "comments", "subscribers",
            "change_since_previous_snapshot",
        "max_views_in_unit", "max_reactions_in_unit",
        "max_forwards_in_unit", "max_comments_in_unit",
    }
    numeric_float = {"views_average_per_post", "interactions_per_100_views"}
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            for key in numeric_int | numeric_float:
                val = row.get(key)
                if val not in (None, ""):
                    try:
                        row[key] = int(val) if key in numeric_int else float(val)
                    except ValueError:
                        pass
            for key, value in row.items():
                if isinstance(value, str):
                    row[key] = csv_unsafe(value)
            yield row


def iter_database_rows(conn: sqlite3.Connection, sql: str, params: tuple = ()):
    for row in conn.execute(sql, params):
        yield dict(row)


def iter_consolidated_posts(folder: Path, conn: sqlite3.Connection,
                            args: argparse.Namespace, run_id: str):
    sql = """SELECT p.* FROM posts AS p
             INNER JOIN snapshots AS s ON s.message_id=p.message_id
             WHERE s.run_id=? ORDER BY p.message_id"""
    include_details = bool(not args.fast and getattr(args, "can_view_stats", False)
                           and not args.skip_post_graphs)
    include_forwards = bool(not args.fast and not args.skip_public_forwards)
    for row in conn.execute(sql, (run_id,)):
        post = {key: row[key] for key in POST_COLUMNS if key not in ("raw_json", "reactions_breakdown")}
        post["reactions_breakdown"] = json.loads(row["reactions_breakdown"] or "{}")
        post["telegram_raw"] = json.loads(row["raw_json"]) if row["raw_json"] else None
        media_path = folder / post["media_path"] if post["media_path"] else None
        post["media_exists"] = media_path.is_file() if media_path else False
        message_id = row["message_id"]
        post["detailed_statistics"] = (read_json_if_exists(folder / "post_graphs" / f"{message_id}.json")
                                       if include_details else None)
        post["detailed_statistics_from_current_run"] = (
            post["detailed_statistics"].get("run_id") == run_id
            if isinstance(post["detailed_statistics"], dict) else None)
        post["public_forwards"] = (read_json_if_exists(folder / "public_forwards" / f"{message_id}.json")
                                   if include_forwards else None)
        post["poll_statistics"] = (read_json_if_exists(folder / "poll_stats" / f"{message_id}.json")
                                   if not args.fast and post["is_poll"] else None)
        post["poll_results"] = (read_json_if_exists(folder / "poll_results" / f"{message_id}.json")
                                if post["is_poll"] else None)
        yield post


def iter_consolidated_stories(folder: Path, args: argparse.Namespace):
    include_details = not args.fast
    include_forwards = not args.fast and not args.skip_public_forwards
    for story in iter_jsonl_records(folder / "stories.jsonl"):
        story_id = story.get("story_id")
        if story_id is not None:
            story["detailed_statistics"] = (read_json_if_exists(folder / "story_stats" / f"{story_id}.json")
                                             if include_details else None)
            story["public_forwards"] = (read_json_if_exists(folder / "story_public_forwards" / f"{story_id}.json")
                                        if include_forwards else None)
            media_path = folder / story["media_path"] if story.get("media_path") else None
            story["media_exists"] = media_path.is_file() if media_path else False
        yield story


def iter_export_files(folder: Path, exclude: set[str]):
    for root, dirs, names in os.walk(folder):
        dirs.sort()
        for name in sorted(names):
            path = Path(root) / name
            relative = path.relative_to(folder).as_posix()
            if (relative in exclude or relative.startswith("previous/")
                    or name.endswith((".sqlite3-wal", ".sqlite3-shm", ".tmp"))):
                continue
            if path.is_file():
                stat = path.stat()
                yield {"relative_path": relative, "size_bytes": stat.st_size}


def build_export_coverage(folder: Path, conn: sqlite3.Connection,
                          args: argparse.Namespace, run_id: str) -> dict:
    run = conn.execute("SELECT status FROM runs WHERE run_id=?", (run_id,)).fetchone()
    run_status = run[0] if run else "unknown"
    errors_this_run = [item for item in iter_jsonl_records(folder / "errors.jsonl")
                       if item.get("run_id") == run_id]
    by_stage = dict(Counter(item.get("stage", "unknown") for item in errors_this_run))
    files = {
        "channel_info": "channel_info.json",
        "channel_statistics": "channel_statistics.json",
        "audience_analytics": "audience_analytics.json",
        "invitation_analytics": "invite_analytics.json",
        "boost_status": "boost_status.json",
        "monetization": "monetization_access.json",
        "scheduled_posts": "scheduled_export_status.json",
        "admin_log": "admin_log.jsonl",
        "discussion_messages": "discussion_messages.jsonl",
        "stories": "stories.jsonl",
        "post_stats_budget": "post_stat_request_status.json",
        "graph_zoom_budget": "graph_zoom_status.json",
        "extended_analytics": "extended_analytics.json",
        "post_growth": "post_growth.csv",
        "media_manifest": "media_manifest.csv",
        "report_html": "report.html",
        "report_xlsx": "report.xlsx",
    }
    states = {key: ("generated" if (folder / name).exists() else "absent")
              for key, name in files.items()}
    for key, skipped in (("invitation_analytics", args.skip_invite_links),
                         ("boost_status", args.skip_boosts),
                         ("monetization", args.skip_monetization),
                         ("scheduled_posts", args.skip_scheduled),
                         ("admin_log", args.skip_admin_log),
                         ("discussion_messages", args.skip_discussion),
                         ("stories", args.skip_stories)):
        if skipped:
            states[key] = "skipped_by_configuration"
    post_count = conn.execute("SELECT COUNT(*) FROM snapshots WHERE run_id=?", (run_id,)).fetchone()[0]
    return {
        "run_id": run_id,
        "run_status": run_status,
        "post_scan_complete": run_status in ("ok", "ok_with_errors") and not bool(args.limit),
        "post_records_this_run": post_count,
        "api_error_count_current_run": len(errors_this_run),
        "api_errors_by_stage": by_stage,
        "api_errors_by_severity": dict(Counter(item.get("severity", "error") for item in errors_this_run)),
        "output_files": states,
        "notes": [
            "'generated' describes the file presence, not a guarantee of complete or authoritative Telegram data.",
            "Some Telegram API methods can return partial data or silently restrict periods.",
            "Consult errors, individual section status files and settings before interpreting absent data.",
        ],
    }


def create_consolidated_json(folder: Path, conn: sqlite3.Connection,
                             args: argparse.Namespace, run_id: str, redact: bool = False) -> Path:
    target = folder / ("consolidated_redacted.json" if redact else "consolidated.json")
    temporary = folder / (target.name + ".tmp")
    coverage = build_export_coverage(folder, conn, args, run_id)
    write_json(folder / "export_coverage.json", coverage)
    metadata = {
        "schema_version": "1.3",
        "generated_at_utc": dt(datetime.now(timezone.utc)),
        "run_id": run_id,
        "requested_channel": args.channel,
        "redacted": redact,
        "period": read_json_if_exists(folder / "date_range.json"),
        "settings": {
            "fast_mode": args.fast,
            "download_media": not args.skip_media,
            "download_post_graphs": not args.skip_post_graphs and not args.fast,
            "download_public_forwards": not args.skip_public_forwards and not args.fast,
            "download_admin_log": not args.skip_admin_log,
            "download_discussion": not args.skip_discussion,
            "download_stories": not args.skip_stories,
            "include_members": args.include_members,
            "include_invite_users": args.include_invite_users,
            "invite_analytics": not args.skip_invite_links,
            "boost_analytics": not args.skip_boosts,
            "monetization": not args.skip_monetization,
            "graph_zoom": not args.skip_zoom_graphs,
            "max_zoom_points": args.max_zoom_points,
            "max_total_zoom_requests": args.max_total_zoom_requests,
            "message_limit": args.limit,
            "max_post_stats": args.max_post_stats,
            "scheduled_posts": not args.skip_scheduled,
        },
        "important_notes": [
            "Current-run errors and earlier-run error history are separate arrays.",
            "The audience snapshot history includes prior runs and may cover different publication periods.",
            "Post views, reactions, forwards and comments are counters at export time, not events restricted to the selected publication dates.",
            "Telegram channel-level analytics can cover a Telegram-defined timeframe different from the selected message range.",
            "Media binaries are not embedded in JSON; media_path and file_manifest refer to files alongside this document.",
            "Some API information can be unavailable or restricted even for channel administrators; consult errors and null fields.",
            "Historical run snapshots remain available separately and may contain records from earlier exports.",
            "Invite links are private credentials; consolidated.json may contain privileged invite URLs and transaction data.",
            "Current audience/boost/invite/revenue stats are snapshots or Telegram-defined periods, not controlled by the requested publication-date range.",
            "Scheduled posts have not been published yet and are not filtered by publication date.",
            "A per-post detailed statistics file may be from a previous run; check retrieved_at_utc.",
        ],
    }
    with temporary.open("w", encoding="utf-8") as stream:
        stream.write("{\n")
        first_field = True

        def write_prefix(name: str) -> None:
            nonlocal first_field
            if not first_field:
                stream.write(",\n")
            first_field = False
            stream.write("  " + json.dumps(name, ensure_ascii=False) + ": ")

        def emit_value(name: str, value: Any) -> None:
            write_prefix(name)
            value = jsonable(value)
            if redact:
                value = None if name in REDACTED_SECTIONS else redact_obj(value)
            stream.write(json.dumps(value, ensure_ascii=False, allow_nan=False))

        def emit_array(name: str, records) -> None:
            write_prefix(name)
            if redact:
                records = () if name in REDACTED_SECTIONS else (redact_obj(jsonable(r)) for r in records)
            stream.write("[\n")
            first_record = True
            for record in records:
                if not first_record:
                    stream.write(",\n")
                first_record = False
                stream.write("    " + json.dumps(jsonable(record), ensure_ascii=False, allow_nan=False))
            if not first_record:
                stream.write("\n")
            stream.write("  ]")

        emit_value("metadata", metadata)
        emit_value("export_coverage", coverage)
        emit_value("channel_info", read_json_if_exists(folder / "channel_info.json"))
        emit_value("channel_statistics", read_json_if_exists(folder / "channel_statistics.json"))
        emit_value("graph_zoom_status", read_json_if_exists(folder / "graph_zoom_status.json"))
        emit_value("post_stat_request_status", read_json_if_exists(folder / "post_stat_request_status.json"))
        emit_value("scheduled_export_status", read_json_if_exists(folder / "scheduled_export_status.json"))
        emit_value("audience_analytics", read_json_if_exists(folder / "audience_analytics.json"))
        emit_value("invite_analytics", read_json_if_exists(folder / "invite_analytics.json"))
        emit_value("invites_by_admin", read_json_if_exists(folder / "invites_by_admin.json"))
        emit_value("boost_status", read_json_if_exists(folder / "boost_status.json"))
        emit_value("boost_analytics", read_json_if_exists(folder / "boost_analytics.json"))
        emit_value("monetization_access", read_json_if_exists(folder / "monetization_access.json"))
        for label in ("stars", "ton"):
            for suffix in ("revenue", "balance", "transactions_meta"):
                emit_value(f"{label}_{suffix}", read_json_if_exists(folder / f"{label}_{suffix}.json"))
        emit_value("summary", read_json_if_exists(folder / "summary.json"))
        emit_value("extended_analytics", read_json_if_exists(folder / "extended_analytics.json"))
        emit_value("discussion_info", (read_json_if_exists(folder / "discussion_info.json")
                                       if not args.skip_discussion else None))
        emit_value("members_export_meta", (read_json_if_exists(folder / "members_export_meta.json")
                                           if args.include_members else None))
        for field, filename in (
            ("audience_daily", "audience_daily.csv"),
            ("audience_snapshots", "audience_snapshots.csv"),
            ("analytics_monthly", "analytics_monthly.csv"),
            ("analytics_daily", "analytics_daily.csv"),
            ("analytics_by_format", "analytics_by_format.csv"),
            ("analytics_posting_hours", "analytics_posting_hours.csv"),
            ("analytics_weekdays", "analytics_weekdays.csv"),
            ("analytics_post_units", "analytics_post_units.csv"),
            ("top_posts", "top_posts.csv"),
            ("analytics_periods", "analytics_periods.csv"),
            ("analytics_heatmap", "analytics_heatmap.csv"),
            ("post_growth", "post_growth.csv"),
            ("media_manifest", "media_manifest.csv"),
        ):
            emit_array(field, iter_csv_records(folder / filename))
        emit_array("posts", iter_consolidated_posts(folder, conn, args, run_id))
        emit_array("scheduled_posts", (iter_jsonl_records(folder / "scheduled_posts.jsonl")
                                        if not args.skip_scheduled else ()))
        emit_array("discussion_messages", (iter_jsonl_records(folder / "discussion_messages.jsonl")
                                           if not args.skip_discussion else ()))
        emit_array("stories", (iter_consolidated_stories(folder, args)
                               if not args.skip_stories else ()))
        emit_array("invite_links", (iter_jsonl_records(folder / "invite_links.jsonl")
                                     if not args.skip_invite_links else ()))
        emit_array("invite_importers", (iter_jsonl_records(folder / "invite_importers.jsonl")
                                         if args.include_invite_users and not args.skip_invite_links else ()))
        emit_array("boosts", (iter_jsonl_records(folder / "boosts.jsonl")
                              if not args.skip_boosts else ()))
        emit_array("gift_boosts", (iter_jsonl_records(folder / "boosts_from_gifts.jsonl")
                                   if not args.skip_boosts else ()))
        emit_array("stars_transactions", (iter_jsonl_records(folder / "stars_transactions.jsonl")
                                          if not args.skip_monetization else ()))
        emit_array("ton_transactions", (iter_jsonl_records(folder / "ton_transactions.jsonl")
                                        if not args.skip_monetization else ()))
        emit_array("admins", iter_jsonl_records(folder / "admins.jsonl"))
        emit_array("accessible_members", (iter_jsonl_records(folder / "accessible_members.jsonl")
                                          if args.include_members else ()))
        emit_array("admin_log", (iter_jsonl_records(folder / "admin_log.jsonl")
                                 if not args.skip_admin_log else ()))
        emit_array("deleted_messages_from_admin_log",
                   (iter_jsonl_records(folder / "deleted_messages_from_log.jsonl")
                    if not args.skip_admin_log else ()))
        emit_array("snapshot_history", iter_database_rows(
            conn, "SELECT * FROM snapshots ORDER BY recorded_at_utc, message_id"))
        emit_array("run_history", iter_database_rows(
            conn, "SELECT * FROM runs ORDER BY started_at_utc"))
        emit_array("channel_snapshot_history", iter_database_rows(
            conn, "SELECT * FROM channel_snapshots ORDER BY recorded_at_utc"))
        emit_array("cross_period_audience_history", iter_csv_records(folder / "audience_snapshots.csv"))
        emit_array("errors", (record for record in iter_jsonl_records(folder / "errors.jsonl")
                              if record.get("run_id") == run_id))
        emit_array("error_history", iter_jsonl_records(folder / "errors.jsonl"))
        emit_array("file_manifest", iter_export_files(folder, {"consolidated.json", "consolidated.json.tmp", "consolidated_redacted.json"}))
        stream.write("\n}\n")
    temporary.replace(target)
    return target


async def finish_two_step_verification(client: TelegramClient) -> None:
    print("\nTelegram запитує пароль двоетапної перевірки (2FA).")
    print("Введіть пароль Telegram у цьому вікні PowerShell; символи пароля не відображатимуться.")
    for attempt in range(1, 4):
        try:
            secret = getpass.getpass("Пароль двоетапної перевірки Telegram: ")
        except (EOFError, KeyboardInterrupt) as exc:
            raise RuntimeError("Введення пароля 2FA було перервано") from exc
        if not secret:
            print("Порожній пароль. Спробуйте ще раз.")
            continue
        try:
            await client.sign_in(password=secret)
        except errors.PasswordHashInvalidError:
            print(f"Невірний пароль двоетапної перевірки ({attempt}/3).")
            continue
        finally:
            del secret
        if await client.is_user_authorized():
            LOG.info("Telegram 2FA authorization successful; session saved")
            return
        raise RuntimeError("Telegram прийняв пароль, але авторизація сесії не завершилася")
    raise RuntimeError("Не вдалося ввести правильний пароль 2FA за три спроби")


async def authorize_client(client: TelegramClient, args: argparse.Namespace) -> None:
    if await client.is_user_authorized():
        LOG.info("Telegram session is authorized; no new code is needed")
        return
    if args.auth == "phone":
        print("Авторизація телефоном: перевірте офіційний чат Telegram на інших пристроях.")
        try:
            await client.start(phone=PHONE_NUMBER if PHONE_NUMBER.strip() else lambda: input("Номер телефону у форматі +380...: ").strip())
        except errors.SessionPasswordNeededError:
            await finish_two_step_verification(client)
        except EOFError as exc:
            raise RuntimeError("Ввід коду перерваний (EOF). Спробуйте авторизацію через QR: --auth qr") from exc
        return
    print("\nQR-авторизація: відкрийте Telegram на телефоні → Налаштування → Пристрої → Підключити пристрій.")
    print("Відскануйте QR-код із файлу, який відкриється на комп'ютері, та підтвердьте вхід.")
    print("QR-код тимчасовий. Якщо його термін мине, наступний з'явиться автоматично.\n")
    try:
        qr = await client.qr_login()
    except errors.SessionPasswordNeededError:
        await finish_two_step_verification(client)
        return
    temp_files = []
    try:
        for attempt in range(1, MAX_QR_ATTEMPTS + 1):
            if attempt != 1:
                try:
                    await qr.recreate()
                except errors.SessionPasswordNeededError:
                    await finish_two_step_verification(client)
                    return
            image_path = Path(args.session).parent / f"telegram_login_qr_{attempt}.png"
            encoded = qrcode.QRCode(box_size=9, border=4, error_correction=qrcode.constants.ERROR_CORRECT_M)
            encoded.add_data(qr.url)
            encoded.make(fit=True)
            encoded.make_image(fill_color="black", back_color="white").save(image_path)
            temp_files.append(image_path)
            print(f"QR-код {attempt}/{MAX_QR_ATTEMPTS}: {image_path.resolve()}")
            if sys.platform == "win32":
                try:
                    os.startfile(str(image_path.resolve()))
                except OSError:
                    print("Не вдалося відкрити зображення автоматично. Відкрийте файл вручну.")
            try:
                await qr.wait()
                LOG.info("QR authorization successful")
                break
            except asyncio.TimeoutError:
                print("Термін QR-коду минув. Створюється новий код.")
            except errors.SessionPasswordNeededError:
                await finish_two_step_verification(client)
                return
        else:
            raise RuntimeError("Не вдалося завершити QR-вхід. Запустіть скрипт знову для нових QR-кодів.")
        if not await client.is_user_authorized():
            raise RuntimeError("Telegram не підтвердив авторизацію; повторіть QR-вхід")
    finally:
        for old_file in temp_files:
            try:
                old_file.unlink(missing_ok=True)
            except OSError:
                pass


class ExportAbort(Exception):
    """Канал не можна експортувати (неправильна адреса тощо); решта каналів продовжують."""


def count_run_errors(folder: Path, run_id: str | None) -> tuple[int, int]:
    """(справжні помилки, очікувана недоступність) поточного запуску."""
    real = unavailable = 0
    for item in iter_jsonl_records(folder / "errors.jsonl"):
        if item.get("run_id") != run_id:
            continue
        if item.get("severity") == "unavailable":
            unavailable += 1
        else:
            real += 1
    return real, unavailable


def finalize_status(folder: Path, run_id: str) -> str:
    return "ok_with_errors" if count_run_errors(folder, run_id)[0] else "ok"


async def prepare_channel(client: TelegramClient, channel_ref: str) -> Any:
    ref: Any = channel_ref.strip()
    if ref.lstrip("-").isdigit():
        ref = int(ref)
    entity = await client.get_entity(ref)
    if not isinstance(entity, types.Channel) or not getattr(entity, "broadcast", False):
        raise ExportAbort(f"{channel_ref}: вказана адреса не є Telegram-каналом (broadcast channel).")
    return entity


async def check_channel(client: TelegramClient, args: argparse.Namespace, channel_ref: str) -> None:
    """Режим --check: доступи й орієнтовний обсяг запитів, без запису експорту."""
    entity = await prepare_channel(client, channel_ref)
    channel_input = await client.get_input_entity(entity)
    full = await client(functions.channels.GetFullChannelRequest(channel_input))
    data = full.full_chat
    total = None
    try:
        probe = await client.get_messages(entity, limit=0)
        total = getattr(probe, "total", None)
    except Exception as exc:
        LOG.warning("Не вдалося порахувати повідомлення: %s", exc)
    is_admin = bool(getattr(entity, "creator", False) or getattr(entity, "admin_rights", None))
    can_stats = bool(getattr(data, "can_view_stats", False))
    budget = args.max_post_stats or (total or 0)
    estimate = min(total, budget) if total and can_stats and not args.fast else 0
    seconds = round(estimate * (args.delay + 0.7))
    yes = lambda value: "так" if value else "ні"
    ui.print_table(f"Перевірка: {entity.title}", ["Параметр", "Значення"], [
        ["Підписники", getattr(data, "participants_count", None)],
        ["Ви адміністратор", yes(is_admin)],
        ["Детальна статистика (can_view_stats)", yes(can_stats)],
        ["Дохід Stars / TON", f"{yes(getattr(data, 'can_view_stars_revenue', False))} / {yes(getattr(data, 'can_view_revenue', False))}"],
        ["Чат обговорення", getattr(data, "linked_chat_id", None) or "немає"],
        ["Повідомлень у каналі (за весь час)", total],
        ["Період експорту", f"{args.from_day or 'початок'} — {args.to_day or 'сьогодні'}"],
        ["Верхня оцінка запитів деталей постів", estimate],
        ["Орієнтовний час на деталі, с", seconds],
    ])
    print("Оцінка груба: кількість постів у періоді менша за загальну, а пости з наявними деталями пропускаються.")


def parse_report_formats(args: argparse.Namespace) -> list[str]:
    formats = getattr(args, "report_formats", [])
    if isinstance(formats, str):
        formats = [] if formats.strip().lower() in ("", "none") else [f.strip() for f in formats.split(",")]
    return list(formats)


def build_derived_outputs(folder: Path, conn: sqlite3.Connection, args: argparse.Namespace, run_id: str,
                          entity: Any, member_count: int | None, status: str, complete: bool) -> None:
    """Розширена аналітика, динаміка постів, BI-таблиці, реєстр медіа та звіти. Кожен крок ізольований."""
    units, ext, growth = None, None, None
    try:
        units = load_units(conn, run_id, args.timezone)
        ext = build_extended(units, member_count, args.timezone)
        write_extended(folder, ext)
    except Exception as exc:
        error_note(folder, "derived_extended_analytics", exc)
    try:
        growth = export_post_growth(conn, folder, run_id)
    except Exception as exc:
        error_note(folder, "derived_post_growth", exc)
    try:
        export_media_manifest(conn, folder)
    except Exception as exc:
        error_note(folder, "derived_media_manifest", exc)
    if not getattr(args, "skip_bi", False):
        try:
            export_bi(conn, folder, run_id, args.timezone)
        except Exception as exc:
            error_note(folder, "derived_bi", exc)
    formats = parse_report_formats(args)
    if not formats or ext is None or units is None:
        return
    try:
        coverage = build_export_coverage(folder, conn, args, run_id)
        errors_current = [r for r in iter_jsonl_records(folder / "errors.jsonl") if r.get("run_id") == run_id]
        username = getattr(entity, "username", None)
        meta = {
            "title": entity.title, "link": f"https://t.me/{username}" if username else None,
            "period": f"{args.from_day or 'початок'} — {args.to_day or 'сьогодні'}",
            "timezone": args.timezone, "status": status, "run_id": run_id,
            "complete": bool(complete and status in ("ok", "ok_with_errors")),
            "member_count": member_count,
            "generated_at": datetime.now(ZoneInfo(args.timezone)).strftime("%Y-%m-%d %H:%M"),
        }
        data = collect_report_data(folder, units, ext, growth, coverage, errors_current, meta)
    except Exception as exc:
        error_note(folder, "derived_report_data", exc)
        return
    builders = {"html": ("report.html", build_html_report), "xlsx": ("report.xlsx", build_xlsx_report),
                "md": ("report.md", build_markdown_report)}
    for fmt in formats:
        name, builder = builders[fmt]
        if builder is None:
            LOG.warning("Звіт %s пропущено: потрібна бібліотека openpyxl (pip install openpyxl)", fmt)
            continue
        try:
            builder(data, folder / name)
            LOG.info("Звіт створено: %s", folder / name)
        except Exception as exc:
            error_note(folder, f"report_{fmt}", exc)


async def run_channel(client: TelegramClient, args: argparse.Namespace, channel_ref: str) -> dict:
    """Повний експорт одного каналу. Повертає словник-підсумок (статус, шляхи, лічильники)."""
    global CURRENT_RUN_ID
    entity = await prepare_channel(client, channel_ref)
    channel_input = await client.get_input_entity(entity)
    args.channel_input = channel_input
    args.channel = channel_ref
    folder = Path(args.out).expanduser().resolve() / safe_label(getattr(entity, "username", None) or str(entity.id))
    if args.date_range_folder:
        folder = folder / args.date_range_folder
    folder.mkdir(parents=True, exist_ok=True)
    ui.attach_file(folder / "export.log")
    conn = sqlite3.connect(folder / "channel.sqlite3")
    result = {"channel": entity.title, "ref": channel_ref, "folder": str(folder), "status": "failed",
              "error": None, "posts": 0, "errors": 0, "unavailable": 0, "consolidated": None}
    run_id = None
    try:
        init_db(conn)
        started = datetime.now(timezone.utc)
        run_id = started.strftime("%Y%m%dT%H%M%S_%fZ")
        resumed = False
        if args.resume:
            previous = conn.execute("""SELECT run_id, started_at_utc FROM runs
                                       WHERE status IN ('running', 'failed', 'interrupted')
                                       ORDER BY started_at_utc DESC LIMIT 1""").fetchone()
            if previous:
                run_id, resumed = previous["run_id"], True
                started = datetime.fromisoformat(previous["started_at_utc"])
                LOG.info("Відновлення запуску %s: пости з уже зібраними деталями буде пропущено", run_id)
            else:
                LOG.info("--resume: немає перерваного запуску, починаємо новий")
        args.resume_active = resumed
        CURRENT_RUN_ID = run_id
        for stale_name in STALE_FILES:
            retire(folder / stale_name, folder)
        LOG.info("Period: %s to %s inclusive (timezone %s)",
                 args.from_day or "first available post", args.to_day or "latest", args.timezone)
        write_json(folder / "date_range.json", {
            "from_inclusive_local": args.from_day.isoformat() if args.from_day else None,
            "to_inclusive_local": args.to_day.isoformat() if args.to_day else None,
            "timezone": args.timezone,
            "from_inclusive_utc": dt(args.from_utc),
            "to_exclusive_utc": dt(args.end_exclusive_utc),
            "policy": "Posts, stories and admin log events are selected by event publication date. "
                      "Channel-wide stats are Telegram-defined and may cover a different period. "
                      "Current post counters are snapshots, not views accrued only inside the date range.",
        })
        if resumed:
            conn.execute("UPDATE runs SET status='running', finished_at_utc=NULL WHERE run_id=?", (run_id,))
        else:
            conn.execute("INSERT OR REPLACE INTO runs VALUES (?, ?, ?, ?, ?, ?)",
                         (run_id, dt(started), None, entity.id, entity.title, "running"))
        conn.commit()
        member_count = None
        try:
            full = await client(functions.channels.GetFullChannelRequest(channel_input))
            data = full.full_chat
            args.stats_dc = getattr(data, "stats_dc", None)
            args.can_view_stats = bool(getattr(data, "can_view_stats", False))
            args.can_view_stars_revenue = bool(getattr(data, "can_view_stars_revenue", False))
            args.can_view_revenue = bool(getattr(data, "can_view_revenue", False))
            if not args.can_view_stats:
                LOG.warning("Telegram does not expose detailed channel stats (can_view_stats=False). "
                            "Exporting regular post counters instead.")
                args.skip_post_graphs = True
            member_count = getattr(data, "participants_count", None)
            write_json(folder / "channel_info.json", {
                "export_time_utc": dt(started),
                "channel": entity, "full_channel": data,
                "stats_enabled": getattr(data, "can_view_stats", None),
                "linked_discussion_chat_id": getattr(data, "linked_chat_id", None),
                "chats": full.chats,
            })
            LOG.info("Channel: %s (ID %s); subscribers: %s; stats enabled: %s",
                     entity.title, entity.id, member_count, getattr(data, "can_view_stats", None))
            await get_stats_safe(client, entity, folder, args.stats_dc)
            save_channel_snapshot(conn, folder, run_id, entity, member_count, args.can_view_stats)
            await export_one_off_analytics(client, channel_input, folder, args, member_count)
            await export_users(client, entity, folder, args.include_members)
            if not args.skip_media:
                await avatar_archive(client, entity, folder)
            await export_messages(client, entity, folder, conn, args, run_id)
            export_posts(conn, folder, run_id)
            make_summary(conn, folder, member_count, args.timezone, run_id,
                         export_complete=not args.limit)
            await export_scheduled(client, channel_input, folder, args)
            if not args.skip_admin_log:
                await export_admin_log(client, entity, folder, args)
            linked_chat_id = getattr(data, "linked_chat_id", None)
            if linked_chat_id and not args.skip_discussion:
                try:
                    linked = next((ch for ch in full.chats if getattr(ch, "id", None) == linked_chat_id), None)
                    if linked is None:
                        linked = await client.get_entity(int(linked_chat_id))
                    write_json(folder / "discussion_info.json", linked)
                    await export_messages(client, linked, folder, conn, args, run_id, kind="discussion")
                except FloodAbort:
                    raise
                except Exception as e:
                    error_note(folder, "linked_discussion", e, linked_chat_id)
            if not args.skip_stories:
                await story_archive(client, channel_input, folder, args, entity)
            status = finalize_status(folder, run_id)
            conn.execute("UPDATE runs SET finished_at_utc=?, status=? WHERE run_id=?",
                         (dt(datetime.now(timezone.utc)), status, run_id))
            conn.commit()
            build_derived_outputs(folder, conn, args, run_id, entity, member_count, status, not args.limit)
            consolidated_path = create_consolidated_json(folder, conn, args, run_id)
            LOG.info("Consolidated JSON generated: %s", consolidated_path)
            if args.redact:
                redacted_path = create_consolidated_json(folder, conn, args, run_id, redact=True)
                LOG.info("Redacted consolidated JSON generated: %s", redacted_path)
            LOG.info("EXPORT COMPLETE: %s", folder)
            result.update(status=status, consolidated=str(consolidated_path))
        except BaseException as e:
            interrupted = isinstance(e, (KeyboardInterrupt, asyncio.CancelledError))
            conn.execute("UPDATE runs SET finished_at_utc=?, status=? WHERE run_id=?",
                         (dt(datetime.now(timezone.utc)), "interrupted" if interrupted else "failed", run_id))
            conn.commit()
            try:
                export_posts(conn, folder, run_id)
                make_summary(conn, folder, member_count, args.timezone, run_id, export_complete=False)
                build_derived_outputs(folder, conn, args, run_id, entity, member_count,
                                      "interrupted" if interrupted else "failed", False)
                partial_path = create_consolidated_json(folder, conn, args, run_id)
                LOG.warning("Partial consolidated JSON generated: %s", partial_path)
                if args.redact:
                    create_consolidated_json(folder, conn, args, run_id, redact=True)
            except Exception as finalize_exc:
                LOG.warning("Could not generate partial consolidated JSON: %s", finalize_exc)
            if not interrupted:
                LOG.exception("Export stopped: %s", e)
            if not isinstance(e, Exception):
                raise
            result.update(status="failed", error=f"{type(e).__name__}: {e}")
            if isinstance(e, FloodAbort):
                result["error"] += " — повторіть пізніше з --resume"
    finally:
        try:
            result["posts"] = conn.execute("SELECT COUNT(*) FROM snapshots WHERE run_id=?", (run_id,)).fetchone()[0]
        except sqlite3.Error:
            pass
        result["errors"], result["unavailable"] = count_run_errors(folder, run_id)
        conn.close()
        ui.detach_file()
    return result


def channel_comparison_rows(results: list[dict]) -> list[dict]:
    rows = []
    for result in results:
        folder = Path(result["folder"]) if result.get("folder") else None
        summary = read_json_if_exists(folder / "summary.json") if folder else None
        ext = read_json_if_exists(folder / "extended_analytics.json") if folder else None
        overall = (summary or {}).get("overall", summary) or {}
        dist = (ext or {}).get("views_distribution") or {}
        rows.append({
            "channel": result.get("channel") or result.get("ref"), "status": result.get("status"),
            "posts": (ext or {}).get("units_count", result.get("posts")),
            "views_avg": dist.get("mean"), "views_median": dist.get("median"),
            "subscribers": overall.get("member_count_snapshot") or ((ext or {}).get("reach") or {}).get("member_count"),
            "reach_pct": ((ext or {}).get("reach") or {}).get("median_views_pct_of_subscribers"),
            "err_median": ((ext or {}).get("interactions_per_100_views") or {}).get("median"),
            "folder": result.get("folder")})
    return rows


def write_channel_comparison(out_dir: Path, results: list[dict]) -> tuple[Path, Path]:
    rows = channel_comparison_rows(results)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / f"comparison_{stamp}.csv"
    keys = ["channel", "status", "posts", "views_avg", "views_median", "subscribers",
            "reach_pct", "err_median", "folder"]
    with csv_path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = safe_csv_writer(stream)
        writer.writerow(keys)
        writer.writerows([[row[k] for k in keys] for row in rows])
    html_path = build_comparison_html(rows, out_dir / f"comparison_{stamp}.html",
                                      datetime.now().strftime("%Y-%m-%d %H:%M"))
    return csv_path, html_path


def exit_code_for(results: list[dict]) -> int:
    if any(r.get("status") == "failed" for r in results):
        return 1
    if any(r.get("status") == "ok_with_errors" for r in results):
        return 2
    return 0


async def main(argv: list[str] | None = None) -> int:
    args = get_args(argv)
    try:
        ZoneInfo(args.timezone)
        configure_date_range(args)
    except Exception as exc:
        print(f"Помилка налаштування дат або часового поясу: {exc}", file=sys.stderr)
        return 1
    try:
        api_id, api_hash = settings.resolve_credentials(API_ID, API_HASH, APP_DIR)
    except ValueError as exc:
        print(f"Помилка облікових даних: {exc}", file=sys.stderr)
        return 1
    if api_id <= 0 or not api_hash:
        print("Укажіть API_ID і API_HASH (https://my.telegram.org): змінні середовища TG_API_ID/TG_API_HASH "
              "або файл .env поруч зі скриптом (див. .env.example).", file=sys.stderr)
        return 1
    Path(args.session).parent.mkdir(parents=True, exist_ok=True)
    client = TelegramClient(args.session, api_id, api_hash, flood_sleep_threshold=120, request_retries=5)
    try:
        await client.connect()
        await authorize_client(client, args)
    except BaseException:
        if client.is_connected():
            await client.disconnect()
        raise
    results: list[dict] = []
    async with client:
        if args.check:
            for ref in args.channels:
                try:
                    await check_channel(client, args, ref)
                except Exception as exc:
                    print(f"{ref}: {exc}", file=sys.stderr)
            return 0
        for ref in args.channels:
            channel_args = copy.copy(args)
            try:
                results.append(await run_channel(client, channel_args, ref))
            except ExportAbort as exc:
                results.append({"channel": None, "ref": ref, "folder": None, "status": "failed",
                                "error": str(exc), "posts": 0, "errors": 0, "unavailable": 0})
    ui.summary(results)
    for result in results:
        if result.get("consolidated"):
            print(f"Готово. Файли: {result['folder']}")
            print(f"Консолідований JSON: {result['consolidated']}")
    if len(results) > 1:
        csv_path, html_path = write_channel_comparison(Path(args.out).expanduser().resolve(), results)
        print(f"Порівняння каналів: {html_path}\n                   {csv_path}")
    return exit_code_for(results)


def cli() -> None:
    ui.setup_logging()
    try:
        if sys.platform == "win32":
            asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
        code = asyncio.run(main())
    except KeyboardInterrupt:
        print("\nЗупинено користувачем. Існуючі дані SQLite збережено; продовжити можна з --resume.")
        code = 130
    except (EOFError, RuntimeError) as exc:
        print(f"\nПомилка роботи експортера: {exc}", file=sys.stderr)
        code = 1
    sys.exit(code)


if __name__ == "__main__":
    cli()
