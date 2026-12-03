"""Плоскі таблиці для BI (Power BI, Looker Studio): CSV і, за наявності pyarrow, Parquet."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from analytics_extra import HASHTAG_RE, URL_RE, parse_iso, read_csv_rows, to_number
from safe_io import safe_csv_writer

try:
    import pyarrow as pa
    import pyarrow.parquet as pq
except ImportError:
    pa = pq = None


def _write(folder: Path, name: str, rows: list[dict]) -> list[str]:
    written = []
    if not rows:
        return written
    headers = list(rows[0].keys())
    with (folder / f"{name}.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = safe_csv_writer(stream)
        writer.writerow(headers)
        writer.writerows([[row.get(h) for h in headers] for row in rows])
    written.append(f"{name}.csv")
    if pq is not None:
        pq.write_table(pa.Table.from_pylist(rows), folder / f"{name}.parquet")
        written.append(f"{name}.parquet")
    return written


def export_bi(conn: sqlite3.Connection, folder: Path, run_id: str, tz_name: str) -> dict:
    from zoneinfo import ZoneInfo
    conn.row_factory = sqlite3.Row
    zone = ZoneInfo(tz_name)
    target = folder / "bi"
    target.mkdir(parents=True, exist_ok=True)
    posts, reactions = [], []
    query = """SELECT p.* FROM posts AS p INNER JOIN snapshots AS s ON s.message_id = p.message_id
               WHERE s.run_id = ? ORDER BY p.message_id"""
    for row in conn.execute(query, (run_id,)):
        published = parse_iso(row["date_utc"])
        local = published.astimezone(zone) if published else None
        text = row["text"] or ""
        posts.append({
            "message_id": row["message_id"], "grouped_id": row["grouped_id"],
            "published_utc": row["date_utc"],
            "published_local": local.strftime("%Y-%m-%d %H:%M:%S") if local else None,
            "weekday_num": local.isoweekday() if local else None,
            "hour_local": local.hour if local else None,
            "media_type": row["media_type"], "text_length": len(text),
            "has_link": int(bool(URL_RE.search(text))),
            "hashtags": " ".join(sorted({m.lower() for m in HASHTAG_RE.findall(text)})),
            "link": row["link"], "is_service": row["is_service"], "is_poll": row["is_poll"],
            "reply_to_msg_id": row["reply_to_msg_id"], "is_current": row["is_current"],
            "views": row["views"], "forwards": row["forwards"], "comments": row["comments"],
            "reactions": row["reactions"]})
        try:
            breakdown = json.loads(row["reactions_breakdown"] or "{}")
        except json.JSONDecodeError:
            breakdown = {}
        for emoji, count in (breakdown or {}).items():
            reactions.append({"message_id": row["message_id"], "reaction": emoji, "count": count})
    snapshots = [dict(r) for r in conn.execute(
        """SELECT s.run_id, s.message_id, s.recorded_at_utc, s.views, s.forwards, s.comments, s.reactions
           FROM snapshots AS s WHERE s.message_id IN (SELECT message_id FROM snapshots WHERE run_id = ?)
           ORDER BY s.message_id, s.recorded_at_utc""", (run_id,))]
    audience = []
    for row in read_csv_rows(folder / "audience_snapshots.csv"):
        subs = to_number(row.get("subscribers"))
        audience.append({"recorded_at_utc": row.get("recorded_at_utc"),
                         "subscribers": int(subs) if subs is not None else None,
                         "run_id": row.get("run_id")})
    files = []
    for name, rows in (("dim_posts", posts), ("fact_post_snapshots", snapshots),
                       ("fact_reactions", reactions), ("fact_audience", audience)):
        files += [f"bi/{item}" for item in _write(target, name, rows)]
    return {"files": files, "parquet": pq is not None}
