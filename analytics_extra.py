"""Розширена аналітика: медіани, теплова карта, хештеги, аномалії, динаміка постів між запусками."""
from __future__ import annotations

import csv
import json
import re
import sqlite3
import statistics
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from safe_io import csv_unsafe, safe_csv_writer

HASHTAG_RE = re.compile(r"(?<![\w#])#(\w+)", re.UNICODE)
URL_RE = re.compile(r"(?:https?://|t\.me/|www\.)\S+", re.IGNORECASE)
WEEKDAYS_UA = ("Понеділок", "Вівторок", "Середа", "Четвер", "П’ятниця", "Субота", "Неділя")
LENGTH_BUCKETS = (("без тексту", 0, 0), ("1–100", 1, 100), ("101–300", 101, 300),
                  ("301–600", 301, 600), ("601–1000", 601, 1000), ("1001+", 1001, 10 ** 9))
GROWTH_TARGET_HOURS = (24, 72, 168)


def parse_iso(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def r2(value: float | None) -> float | None:
    return None if value is None else round(float(value), 2)


def quantile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    data = sorted(values)
    if len(data) == 1:
        return float(data[0])
    pos = (len(data) - 1) * q
    low = int(pos)
    high = min(low + 1, len(data) - 1)
    return data[low] + (data[high] - data[low]) * (pos - low)


def describe(values: list[float | None]) -> dict:
    vals = [v for v in values if v is not None]
    if not vals:
        return {"n": 0, "mean": None, "median": None, "p25": None, "p75": None,
                "p90": None, "min": None, "max": None}
    return {"n": len(vals), "mean": r2(statistics.fmean(vals)), "median": r2(quantile(vals, .5)),
            "p25": r2(quantile(vals, .25)), "p75": r2(quantile(vals, .75)),
            "p90": r2(quantile(vals, .9)), "min": min(vals), "max": max(vals)}


def pct_change(previous: float | None, current: float | None) -> float | None:
    if previous in (None, 0) or current is None:
        return None
    return round((current - previous) / previous * 100, 1)


def load_units(conn: sqlite3.Connection, run_id: str, tz_name: str) -> list[dict]:
    """Публікації поточного запуску. Альбом (grouped_id) рахується як одна публікація."""
    conn.row_factory = sqlite3.Row
    zone = ZoneInfo(tz_name)
    rows = conn.execute(
        """SELECT p.message_id, p.date_utc, p.text, p.views, p.forwards, p.comments,
                  p.reactions, p.media_type, p.grouped_id, p.link
           FROM posts AS p INNER JOIN snapshots AS s ON s.message_id = p.message_id
           WHERE s.run_id = ? AND p.is_service = 0 ORDER BY p.message_id""", (run_id,)).fetchall()
    groups: dict[str, list] = {}
    for row in rows:
        key = f"album:{row['grouped_id']}" if row["grouped_id"] else f"post:{row['message_id']}"
        groups.setdefault(key, []).append(row)
    units = []
    for items in groups.values():
        first = items[0]
        published = parse_iso(first["date_utc"])
        if published is None:
            continue
        text = next((i["text"] for i in items if i["text"]), "") or ""
        views = max((i["views"] or 0) for i in items)
        forwards = max((i["forwards"] or 0) for i in items)
        comments = max((i["comments"] or 0) for i in items)
        reactions = max((i["reactions"] or 0) for i in items)
        media = [i["media_type"] for i in items if i["media_type"]]
        fmt = "album" if len(items) > 1 and media else (media[0] if media else "text")
        units.append({
            "id": first["message_id"], "message_ids": [i["message_id"] for i in items],
            "published": published, "local": published.astimezone(zone),
            "date_utc": first["date_utc"], "views": views, "forwards": forwards,
            "comments": comments, "reactions": reactions, "text": text, "text_len": len(text),
            "has_link": bool(URL_RE.search(text)),
            "hashtags": sorted({m.lower() for m in HASHTAG_RE.findall(text)}),
            "format": fmt, "items": len(items), "link": first["link"],
            "err": ((forwards + comments + reactions) / views * 100) if views else None,
        })
    return units


def _group_stats(group: list[dict]) -> dict:
    views = [u["views"] for u in group]
    errs = [u["err"] for u in group if u["err"] is not None]
    return {"posts": len(group), "views_avg": r2(statistics.fmean(views)) if views else None,
            "views_median": r2(quantile(views, .5)),
            "err_avg": r2(statistics.fmean(errs)) if errs else None}


def _period_rows(units: list[dict], key_fn) -> list[dict]:
    groups: dict[str, list[dict]] = defaultdict(list)
    for unit in units:
        groups[key_fn(unit)].append(unit)
    rows, previous = [], None
    for key in sorted(groups):
        group = groups[key]
        views = [u["views"] for u in group]
        total = sum(views)
        interactions = sum(u["forwards"] + u["comments"] + u["reactions"] for u in group)
        row = {"period": key, "posts": len(group), "views_total": total,
               "views_avg": r2(statistics.fmean(views)), "views_median": r2(quantile(views, .5)),
               "interactions_per_100_views": r2(interactions / total * 100) if total else None,
               "delta_posts": None, "delta_views_avg_pct": None}
        if previous is not None:
            row["delta_posts"] = row["posts"] - previous["posts"]
            row["delta_views_avg_pct"] = pct_change(previous["views_avg"], row["views_avg"])
        rows.append(row)
        previous = row
    return rows


def build_extended(units: list[dict], member_count: int | None, tz_name: str,
                   now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    views = [u["views"] for u in units]
    dist = describe(views)
    errs = [u["err"] for u in units if u["err"] is not None]
    reach = {"member_count": member_count, "median_views_pct_of_subscribers": None,
             "mean_views_pct_of_subscribers": None,
             "note": "Відносно ПОТОЧНОЇ кількості підписників, тому для давніх постів оцінка приблизна."}
    if member_count and dist["n"]:
        reach["median_views_pct_of_subscribers"] = r2(dist["median"] / member_count * 100)
        reach["mean_views_pct_of_subscribers"] = r2(dist["mean"] / member_count * 100)

    slot_views: dict[tuple[int, int], list[int]] = defaultdict(list)
    for u in units:
        slot_views[(u["local"].weekday(), u["local"].hour)].append(u["views"])
    heatmap = [{"weekday_num": wd + 1, "weekday": WEEKDAYS_UA[wd], "hour": hour, "posts": len(v),
                "views_avg": r2(statistics.fmean(v)), "views_median": r2(quantile(v, .5))}
               for (wd, hour), v in sorted(slot_views.items())]
    best_slots = sorted((h for h in heatmap if h["posts"] >= 2),
                        key=lambda h: (-h["views_median"], -h["posts"]))[:5]

    by_hour: dict[int, list[int]] = defaultdict(list)
    by_weekday: dict[int, list[int]] = defaultdict(list)
    for u in units:
        by_hour[u["local"].hour].append(u["views"])
        by_weekday[u["local"].weekday()].append(u["views"])
    best_hours = sorted(({"hour": h, "posts": len(v), "views_median": r2(quantile(v, .5))}
                         for h, v in by_hour.items() if len(v) >= 3),
                        key=lambda x: -x["views_median"])[:3]
    best_weekdays = sorted(({"weekday": WEEKDAYS_UA[d], "posts": len(v), "views_median": r2(quantile(v, .5))}
                            for d, v in by_weekday.items() if len(v) >= 2),
                           key=lambda x: -x["views_median"])[:3]

    length_rows = []
    for label, low, high in LENGTH_BUCKETS:
        group = [u for u in units if low <= u["text_len"] <= high]
        if group:
            length_rows.append({"bucket": label, **_group_stats(group)})

    features = (("has_link", "Є посилання", lambda u: u["has_link"]),
                ("has_hashtag", "Є хештег", lambda u: bool(u["hashtags"])),
                ("has_media", "Є медіа", lambda u: u["format"] != "text"),
                ("is_album", "Альбом", lambda u: u["items"] > 1),
                ("long_text", "Довгий текст (600+ символів)", lambda u: u["text_len"] >= 600))
    feature_rows = []
    for key, label, predicate in features:
        with_, without = [u for u in units if predicate(u)], [u for u in units if not predicate(u)]
        wv, ov = [u["views"] for u in with_], [u["views"] for u in without]
        w_med, o_med = quantile(wv, .5), quantile(ov, .5)
        lift = None
        if len(wv) >= 3 and len(ov) >= 3 and o_med:
            lift = round((w_med / o_med - 1) * 100, 1)
        feature_rows.append({
            "feature": key, "label": label, "with_posts": len(wv),
            "with_views_median": r2(w_med), "with_views_avg": r2(statistics.fmean(wv)) if wv else None,
            "without_posts": len(ov), "without_views_median": r2(o_med),
            "without_views_avg": r2(statistics.fmean(ov)) if ov else None, "median_lift_pct": lift})

    tag_groups: dict[str, list[dict]] = defaultdict(list)
    for u in units:
        for tag in u["hashtags"]:
            tag_groups[tag].append(u)
    hashtags = sorted(({"hashtag": "#" + tag, **_group_stats(group)} for tag, group in tag_groups.items()),
                      key=lambda r: (-r["posts"], -(r["views_avg"] or 0)))[:50]

    format_groups: dict[str, list[dict]] = defaultdict(list)
    for u in units:
        format_groups[u["format"]].append(u)
    formats = sorted(({"format": fmt, **_group_stats(group)} for fmt, group in format_groups.items()),
                     key=lambda r: -(r["views_median"] or 0))

    daily_groups: dict[str, list[int]] = defaultdict(list)
    for u in units:
        daily_groups[u["local"].date().isoformat()].append(u["views"])
    daily = [{"date": d, "posts": len(v), "views_total": sum(v), "views_avg": r2(statistics.fmean(v))}
             for d, v in sorted(daily_groups.items())]

    weekly = _period_rows(units, lambda u: "%d-W%02d" % u["local"].isocalendar()[:2])
    monthly = _period_rows(units, lambda u: u["local"].strftime("%Y-%m"))

    outliers: dict[str, Any] = {"method": "Тьюкі: перегляди > Q3 + 1.5·IQR — «вірусні»; "
                                "перегляди < 0.4·медіани для постів старше 48 год — «слабкі».",
                                "high_fence": None, "viral": [], "weak": []}
    if len(units) >= 8:
        q1, q3 = quantile(views, .25), quantile(views, .75)
        fence = q3 + 1.5 * (q3 - q1)
        median = quantile(views, .5)
        outliers["high_fence"] = r2(fence)

        def entry(u: dict) -> dict:
            return {"id": u["id"], "date": u["local"].strftime("%Y-%m-%d %H:%M"), "views": u["views"],
                    "multiple_of_median": r2(u["views"] / median) if median else None,
                    "link": u["link"], "text_preview": " ".join(u["text"].split())[:120]}
        outliers["viral"] = [entry(u) for u in sorted(units, key=lambda x: -x["views"]) if u["views"] > fence][:20]
        outliers["weak"] = [entry(u) for u in sorted(units, key=lambda x: x["views"])
                            if median and u["views"] < 0.4 * median
                            and (now - u["published"]).total_seconds() >= 48 * 3600][:20]

    return {"timezone": tz_name, "units_count": len(units),
            "unit_definition": "Альбом (grouped_id) рахується як одна публікація; значення — максимум по елементах.",
            "views_distribution": dist,
            "interactions_per_100_views": describe(errs), "reach": reach,
            "heatmap": heatmap, "best_slots": best_slots, "best_hours": best_hours,
            "best_weekdays": best_weekdays, "length_buckets": length_rows,
            "content_features": feature_rows, "hashtags": hashtags, "formats": formats,
            "daily": daily, "weekly": weekly, "monthly": monthly, "outliers": outliers}


def _write_csv(path: Path, headers: list[str], rows: list[list[Any]]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = safe_csv_writer(stream)
        writer.writerow(headers)
        writer.writerows(rows)


def write_extended(folder: Path, ext: dict) -> None:
    _write_csv(folder / "analytics_heatmap.csv",
               ["weekday_num", "weekday", "hour", "posts", "views_avg", "views_median"],
               [[h["weekday_num"], h["weekday"], h["hour"], h["posts"], h["views_avg"], h["views_median"]]
                for h in ext["heatmap"]])
    _write_csv(folder / "analytics_length_buckets.csv",
               ["bucket", "posts", "views_avg", "views_median", "err_avg"],
               [[r["bucket"], r["posts"], r["views_avg"], r["views_median"], r["err_avg"]]
                for r in ext["length_buckets"]])
    keys = ["feature", "label", "with_posts", "with_views_median", "with_views_avg",
            "without_posts", "without_views_median", "without_views_avg", "median_lift_pct"]
    _write_csv(folder / "analytics_content_features.csv", keys,
               [[r[k] for k in keys] for r in ext["content_features"]])
    _write_csv(folder / "analytics_hashtags.csv",
               ["hashtag", "posts", "views_avg", "views_median", "err_avg"],
               [[r["hashtag"], r["posts"], r["views_avg"], r["views_median"], r["err_avg"]]
                for r in ext["hashtags"]])
    period_keys = ["period", "posts", "views_total", "views_avg", "views_median",
                   "interactions_per_100_views", "delta_posts", "delta_views_avg_pct"]
    rows = [[kind] + [r[k] for k in period_keys]
            for kind, source in (("week", ext["weekly"]), ("month", ext["monthly"])) for r in source]
    _write_csv(folder / "analytics_periods.csv", ["period_type"] + period_keys, rows)
    out_rows = [[kind, r["id"], r["date"], r["views"], r["multiple_of_median"], r["link"], r["text_preview"]]
                for kind in ("viral", "weak") for r in ext["outliers"][kind]]
    _write_csv(folder / "analytics_outliers.csv",
               ["kind", "message_id", "date_local", "views", "multiple_of_median", "link", "text_preview"],
               out_rows)
    (folder / "extended_analytics.json").write_text(
        json.dumps(ext, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")


def export_post_growth(conn: sqlite3.Connection, folder: Path, run_id: str) -> dict:
    """Динаміка лічильників кожного поста за всіма запусками, збереженими в базі."""
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        """SELECT s.run_id, s.message_id, s.recorded_at_utc, s.views, s.forwards, s.comments,
                  s.reactions, p.date_utc, p.link
           FROM snapshots AS s INNER JOIN posts AS p ON p.message_id = s.message_id
           WHERE p.is_service = 0 AND s.message_id IN
                 (SELECT message_id FROM snapshots WHERE run_id = ?)
           ORDER BY s.message_id, s.recorded_at_utc""", (run_id,)).fetchall()
    series: dict[int, list[dict]] = defaultdict(list)
    for row in rows:
        published, recorded = parse_iso(row["date_utc"]), parse_iso(row["recorded_at_utc"])
        if published is None or recorded is None:
            continue
        series[row["message_id"]].append({
            "run_id": row["run_id"], "recorded": recorded, "published": published,
            "age_hours": round((recorded - published).total_seconds() / 3600, 2),
            "views": row["views"] or 0, "forwards": row["forwards"] or 0,
            "comments": row["comments"] or 0, "reactions": row["reactions"] or 0,
            "link": row["link"]})
    with (folder / "post_snapshots.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = safe_csv_writer(stream)
        writer.writerow(["message_id", "link", "published_utc", "recorded_at_utc", "age_hours",
                         "views", "forwards", "comments", "reactions", "run_id"])
        for message_id, points in series.items():
            for p in points:
                writer.writerow([message_id, p["link"], p["published"].isoformat(),
                                 p["recorded"].isoformat(), p["age_hours"], p["views"], p["forwards"],
                                 p["comments"], p["reactions"], p["run_id"]])
    growth_rows, multi = [], 0
    for message_id, points in series.items():
        first, last = points[0], points[-1]
        hours = round((last["recorded"] - first["recorded"]).total_seconds() / 3600, 2)
        delta = last["views"] - first["views"]
        if len(points) > 1:
            multi += 1
        row = {"message_id": message_id, "link": first["link"],
               "published_utc": first["published"].isoformat(), "snapshots_count": len(points),
               "first_recorded_utc": first["recorded"].isoformat(), "first_age_hours": first["age_hours"],
               "first_views": first["views"], "last_recorded_utc": last["recorded"].isoformat(),
               "last_age_hours": last["age_hours"], "last_views": last["views"],
               "views_delta": delta if len(points) > 1 else None,
               "hours_between": hours if len(points) > 1 else None,
               "views_per_day_between": round(delta / hours * 24, 2) if len(points) > 1 and hours > 0 else None,
               "growth_pct": pct_change(first["views"], last["views"]) if len(points) > 1 else None}
        for target in GROWTH_TARGET_HOURS:
            near = [p for p in points if abs(p["age_hours"] - target) <= target * 0.35]
            best = min(near, key=lambda p: abs(p["age_hours"] - target)) if near else None
            row[f"views_at_{target}h"] = best["views"] if best else None
        growth_rows.append(row)
    keys = ["message_id", "link", "published_utc", "snapshots_count", "first_recorded_utc",
            "first_age_hours", "first_views", "last_recorded_utc", "last_age_hours", "last_views",
            "views_delta", "hours_between", "views_per_day_between", "growth_pct",
            "views_at_24h", "views_at_72h", "views_at_168h"]
    _write_csv(folder / "post_growth.csv", keys, [[r[k] for k in keys] for r in growth_rows])
    return {"posts": len(series), "posts_with_history": multi,
            "snapshots": sum(len(p) for p in series.values()),
            "runs": len({p["run_id"] for pts in series.values() for p in pts}),
            "note": "Для динаміки потрібно ≥2 запусків; запускайте експорт за розкладом."}


def read_csv_rows(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        return [{k: csv_unsafe(v) for k, v in row.items()} for row in csv.DictReader(stream)]


def to_number(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def collect_report_data(folder: Path, units: list[dict], ext: dict, growth: dict | None,
                        coverage: dict | None, errors_current: list[dict], meta: dict) -> dict:
    """Збирає все, що потрібно звітам (HTML/XLSX/MD), в одну структуру."""
    summary = {}
    summary_path = folder / "summary.json"
    if summary_path.is_file():
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
    audience = []
    for row in read_csv_rows(folder / "audience_snapshots.csv"):
        moment, subs = parse_iso(row.get("recorded_at_utc")), to_number(row.get("subscribers"))
        if moment and subs is not None:
            audience.append({"moment": moment, "subscribers": int(subs)})
    audience.sort(key=lambda r: r["moment"])
    graph = []
    for row in read_csv_rows(folder / "audience_daily.csv"):
        subs = to_number(row.get("subscribers_graph"))
        if row.get("date_local") and subs is not None:
            graph.append({"date": row["date_local"], "subscribers": int(subs)})
    growth_rows = []
    for row in read_csv_rows(folder / "post_growth.csv"):
        value = to_number(row.get("views_per_day_between"))
        if value is not None:
            growth_rows.append({**row, "views_per_day_between": value})
    growth_rows.sort(key=lambda r: -r["views_per_day_between"])
    return {"meta": meta, "summary": summary, "ext": ext, "units": units,
            "audience": audience, "audience_graph": graph, "growth_rows": growth_rows[:20],
            "growth_status": growth or {}, "coverage": coverage or {}, "errors": errors_current}
