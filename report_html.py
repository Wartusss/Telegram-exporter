"""Самодостатній HTML-звіт: один файл без зовнішніх бібліотек, графіки — вбудований SVG."""
from __future__ import annotations

import html
from datetime import datetime
from pathlib import Path
from typing import Any

FORMAT_UA = {"text": "Текст", "photo": "Фото", "video": "Відео", "video_note": "Відеокружечки",
             "gif": "GIF", "voice": "Голосові", "audio": "Аудіо", "sticker": "Стікери",
             "document": "Документи", "poll": "Опитування", "album": "Альбом",
             "webpage": "Вебсторінка"}
WEEKDAYS_SHORT = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Нд")
STATUS_UA = {"ok": "успішно", "ok_with_errors": "завершено з помилками",
             "failed": "невдало", "interrupted": "перервано", "running": "виконується"}

CSS = """
:root{--bg:#f6f7f9;--card:#fff;--text:#1c2330;--muted:#667085;--border:#e3e7ee;--accent:#2a7fff;
--accent2:#f5a524;--good:#17a34a;--bad:#d92d20;--grid:#e8ebf0;color-scheme:light}
@media (prefers-color-scheme:dark){:root{--bg:#10141b;--card:#181e28;--text:#e8ecf3;--muted:#9aa5b8;
--border:#262e3b;--accent:#5b9dff;--accent2:#ffbe4d;--good:#4ade80;--bad:#f87171;--grid:#2a3342;color-scheme:dark}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);
font:15px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,Arial,sans-serif}
.wrap{max-width:1040px;margin:0 auto;padding:24px 16px 48px}
header h1{margin:0 0 4px;font-size:26px}header h1 a{color:inherit;text-decoration:none}header h1 a:hover{text-decoration:underline}header .sub{color:var(--muted)}
nav{display:flex;flex-wrap:wrap;gap:8px;margin:16px 0}
nav a{color:var(--accent);text-decoration:none;border:1px solid var(--border);background:var(--card);
padding:4px 10px;border-radius:999px;font-size:13px}
.badge{display:inline-block;padding:2px 10px;border-radius:999px;font-size:12px;font-weight:600;
border:1px solid var(--border);margin-left:8px;vertical-align:middle}
.badge.ok{color:var(--good)}.badge.warn{color:var(--accent2)}.badge.bad{color:var(--bad)}
.banner{background:var(--card);border:1px solid var(--accent2);border-radius:10px;padding:10px 14px;margin:12px 0}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:12px;margin:16px 0}
.kpi{background:var(--card);border:1px solid var(--border);border-radius:12px;padding:12px 14px}
.kpi .v{font-size:24px;font-weight:700}.kpi .l{color:var(--muted);font-size:12px;text-transform:uppercase;letter-spacing:.04em}
.kpi .v.sm{font-size:17px;line-height:1.5}.kpi .h{color:var(--muted);font-size:12px;margin-top:2px}
section{background:var(--card);border:1px solid var(--border);border-radius:14px;padding:16px 18px;margin:18px 0}
section h2{margin:0 0 4px;font-size:19px}.note{color:var(--muted);font-size:13px;margin:0 0 12px}
.cols{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:18px}
table{border-collapse:collapse;width:100%;font-size:14px}th,td{padding:6px 8px;border-bottom:1px solid var(--border);text-align:left;vertical-align:top}
th{color:var(--muted);font-weight:600;font-size:12px}td.n,th.n{text-align:right;font-variant-numeric:tabular-nums}td.nw{white-space:nowrap}
.scroll{overflow-x:auto}a{color:var(--accent)}.empty{color:var(--muted);font-style:italic;padding:12px 0}
svg{width:100%;height:auto;display:block}.axis{stroke:var(--grid)}.tick{fill:var(--muted);font-size:11px}
.line{fill:none;stroke:var(--accent);stroke-width:2}.dot{fill:var(--accent)}.bar{fill:var(--accent)}
.bar2{fill:var(--accent2)}.pt{fill:var(--accent);fill-opacity:.7}.pt.hot{fill:var(--accent2);fill-opacity:1}
.hm{fill:var(--accent)}.hm0{fill:var(--grid)}.lbl{fill:var(--text);font-size:12px}
.up{color:var(--good)}.down{color:var(--bad)}footer{color:var(--muted);font-size:12px;margin-top:24px}
@media print{nav{display:none}body{background:#fff}section{break-inside:avoid}}
"""


def esc(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def num(value: Any, digits: int = 0) -> str:
    if value is None or value == "":
        return "—"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return esc(value)
    text = f"{number:,.{digits}f}".replace(",", "\u00a0")
    return text


def pct(value: Any, digits: int = 1) -> str:
    return "—" if value is None else f"{num(value, digits)}%"


def delta_cell(value: Any) -> str:
    if value is None:
        return "<td class='n'>—</td>"
    cls = "up" if value > 0 else ("down" if value < 0 else "")
    sign = "+" if value > 0 else ""
    return f"<td class='n {cls}'>{sign}{num(value, 1)}%</td>"


def safe_href(link: Any) -> str | None:
    return link if isinstance(link, str) and link.startswith("https://t.me/") else None


def post_link(unit_link: Any, text: str) -> str:
    href = safe_href(unit_link)
    return f"<a href='{esc(href)}' target='_blank' rel='noopener noreferrer'>{esc(text)}</a>" if href else esc(text)


def fmt_name(key: str) -> str:
    return FORMAT_UA.get(key, key)


def preview(text: str, size: int = 140) -> str:
    flat = " ".join((text or "").split())
    return flat if len(flat) <= size else flat[:size - 1] + "…"


def table(headers: list[tuple[str, bool]], rows: list[str], empty: str = "Немає даних.") -> str:
    if not rows:
        return f"<div class='empty'>{esc(empty)}</div>"
    head = "".join(f"<th class='{'n' if numeric else ''}'>{esc(name)}</th>" for name, numeric in headers)
    return f"<div class='scroll'><table><thead><tr>{head}</tr></thead><tbody>{''.join(rows)}</tbody></table></div>"


def svg_line(points: list[tuple[float, float, str]], width: int = 760, height: int = 240) -> str:
    if len(points) < 2:
        return ""
    left, right, top, bottom = 58, 14, 12, 28
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    if y0 == y1:
        y0, y1 = y0 - 1, y1 + 1
    pad = (y1 - y0) * 0.08
    y0, y1 = y0 - pad, y1 + pad

    def px(x: float) -> float:
        return left + (0 if x1 == x0 else (x - x0) / (x1 - x0)) * (width - left - right)

    def py(y: float) -> float:
        return top + (1 - (y - y0) / (y1 - y0)) * (height - top - bottom)
    parts = [f"<svg viewBox='0 0 {width} {height}' role='img'>"]
    for i in range(5):
        value = y0 + (y1 - y0) * i / 4
        y = py(value)
        parts.append(f"<line class='axis' x1='{left}' x2='{width - right}' y1='{y:.1f}' y2='{y:.1f}'/>"
                     f"<text class='tick' x='{left - 6}' y='{y + 4:.1f}' text-anchor='end'>{num(value)}</text>")
    path = " ".join(("M" if i == 0 else "L") + f"{px(x):.1f} {py(y):.1f}" for i, (x, y, _) in enumerate(points))
    parts.append(f"<path class='line' d='{path}'/>")
    if len(points) <= 60:
        for x, y, label in points:
            parts.append(f"<circle class='dot' cx='{px(x):.1f}' cy='{py(y):.1f}' r='3'><title>{esc(label)}: {num(y)}</title></circle>")
    for index in sorted({0, len(points) // 2, len(points) - 1}):
        x, _, label = points[index]
        anchor = "start" if index == 0 else ("end" if index == len(points) - 1 else "middle")
        parts.append(f"<text class='tick' x='{px(x):.1f}' y='{height - 8}' text-anchor='{anchor}'>{esc(label)}</text>")
    parts.append("</svg>")
    return "".join(parts)


def svg_bars(items: list[tuple[str, float, str]], width: int = 760, height: int = 220, css: str = "bar") -> str:
    if not items:
        return ""
    left, right, top, bottom = 58, 10, 10, 28
    peak = max(v for _, v, _ in items) or 1
    slot = (width - left - right) / len(items)
    parts = [f"<svg viewBox='0 0 {width} {height}' role='img'>"]
    for i in range(5):
        value = peak * i / 4
        y = top + (1 - i / 4) * (height - top - bottom)
        parts.append(f"<line class='axis' x1='{left}' x2='{width - right}' y1='{y:.1f}' y2='{y:.1f}'/>"
                     f"<text class='tick' x='{left - 6}' y='{y + 4:.1f}' text-anchor='end'>{num(value)}</text>")
    step = max(1, len(items) // 8)
    for i, (label, value, tip) in enumerate(items):
        bar_h = value / peak * (height - top - bottom)
        x = left + i * slot + slot * 0.12
        parts.append(f"<rect class='{css}' x='{x:.1f}' y='{height - bottom - bar_h:.1f}' "
                     f"width='{max(1.0, slot * 0.76):.1f}' height='{bar_h:.1f}'><title>{esc(tip)}</title></rect>")
        if i % step == 0:
            parts.append(f"<text class='tick' x='{x + slot * 0.38:.1f}' y='{height - 8}' text-anchor='middle'>{esc(label)}</text>")
    parts.append("</svg>")
    return "".join(parts)


def svg_hbars(items: list[tuple[str, float, str]], width: int = 440) -> str:
    if not items:
        return ""
    row_h, label_w = 30, 110
    peak = max(v for _, v, _ in items) or 1
    height = row_h * len(items) + 6
    parts = [f"<svg viewBox='0 0 {width} {height}' role='img'>"]
    for i, (label, value, shown) in enumerate(items):
        y = i * row_h + 4
        bar_w = value / peak * (width - label_w - 120)
        parts.append(f"<text class='lbl' x='0' y='{y + 16}'>{esc(preview(label, 22))}</text>"
                     f"<rect class='bar' x='{label_w}' y='{y + 3}' width='{max(1.0, bar_w):.1f}' height='16' rx='3'/>"
                     f"<text class='lbl' x='{label_w + bar_w + 6:.1f}' y='{y + 16}'>{esc(shown)}</text>")
    parts.append("</svg>")
    return "".join(parts)


def svg_scatter(units: list[dict], fence: float | None, width: int = 760, height: int = 260) -> str:
    if len(units) < 2:
        return ""
    import math
    left, right, top, bottom = 58, 14, 12, 28
    stamps = [u["published"].timestamp() for u in units]
    views = [max(u["views"], 1) for u in units]
    x0, x1, peak = min(stamps), max(stamps), max(views)
    ordered = sorted(views)
    median = ordered[len(ordered) // 2]
    use_log = peak > 8 * median
    low = min(views)
    lo_exp = math.floor(math.log10(low)) if use_log else 0
    hi_exp = math.ceil(math.log10(peak)) if use_log else 0

    def ypos(value: float) -> float:
        if use_log:
            frac = (math.log10(max(value, 1)) - lo_exp) / ((hi_exp - lo_exp) or 1)
        else:
            frac = value / peak
        return top + (1 - frac) * (height - top - bottom)
    parts = [f"<svg viewBox='0 0 {width} {height}' role='img'>"]
    ticks = ([10 ** e for e in range(lo_exp, hi_exp + 1)] if use_log else [peak * i / 4 for i in range(5)])
    for tick in ticks:
        y = ypos(tick)
        parts.append(f"<line class='axis' x1='{left}' x2='{width - right}' y1='{y:.1f}' y2='{y:.1f}'/>"
                     f"<text class='tick' x='{left - 6}' y='{y + 4:.1f}' text-anchor='end'>{num(tick)}</text>")
    for u, stamp in zip(units, stamps):
        x = left + (0 if x1 == x0 else (stamp - x0) / (x1 - x0)) * (width - left - right)
        y = ypos(max(u["views"], 1))
        hot = fence is not None and u["views"] > fence
        circle = (f"<circle class='pt{' hot' if hot else ''}' cx='{x:.1f}' cy='{y:.1f}' r='{4 if hot else 3}'>"
                  f"<title>{esc(u['local'].strftime('%Y-%m-%d %H:%M'))} · {num(u['views'])} перегл. · "
                  f"{esc(preview(u['text'], 60))}</title></circle>")
        href = safe_href(u["link"])
        parts.append(f"<a href='{esc(href)}' target='_blank'>{circle}</a>" if href else circle)
    first, last = min(units, key=lambda u: u["published"]), max(units, key=lambda u: u["published"])
    parts.append(f"<text class='tick' x='{left}' y='{height - 8}'>{first['local'].strftime('%Y-%m-%d')}</text>"
                 f"<text class='tick' x='{width - right}' y='{height - 8}' text-anchor='end'>{last['local'].strftime('%Y-%m-%d')}</text>")
    parts.append("</svg>")
    return "".join(parts)


def svg_heatmap(cells: list[dict], width: int = 760) -> str:
    if not cells:
        return ""
    left, top, cell_w, cell_h = 34, 18, (width - 34) / 24, 22
    lookup = {(c["weekday_num"] - 1, c["hour"]): c for c in cells}
    medians = sorted(c["views_median"] or 0 for c in cells)
    peak = medians[int(0.9 * (len(medians) - 1))] or medians[-1] or 1
    height = top + 7 * cell_h + 4
    parts = [f"<svg viewBox='0 0 {width} {height}' role='img'>"]
    for hour in range(0, 24, 2):
        parts.append(f"<text class='tick' x='{left + hour * cell_w + cell_w / 2:.1f}' y='12' text-anchor='middle'>{hour}</text>")
    for wd in range(7):
        y = top + wd * cell_h
        parts.append(f"<text class='tick' x='0' y='{y + 15}'>{WEEKDAYS_SHORT[wd]}</text>")
        for hour in range(24):
            cell = lookup.get((wd, hour))
            x = left + hour * cell_w
            if cell is None:
                parts.append(f"<rect class='hm0' x='{x + 1:.1f}' y='{y + 1}' width='{cell_w - 2:.1f}' height='{cell_h - 2}' rx='3' fill-opacity='.45'/>")
            else:
                opacity = 0.15 + 0.85 * min(1.0, (cell["views_median"] or 0) / peak)
                parts.append(f"<rect class='hm' x='{x + 1:.1f}' y='{y + 1}' width='{cell_w - 2:.1f}' height='{cell_h - 2}' rx='3' "
                             f"fill-opacity='{opacity:.2f}'><title>{cell['weekday']}, {hour:02d}:00 — постів: {cell['posts']}, "
                             f"медіана переглядів: {num(cell['views_median'])}</title></rect>")
    parts.append("</svg>")
    return "".join(parts)


def section(anchor: str, title: str, body: str, note: str = "") -> str:
    note_html = f"<p class='note'>{esc(note)}</p>" if note else ""
    return f"<section id='{anchor}'><h2>{esc(title)}</h2>{note_html}{body}</section>"


def kpi(label: str, value: str, hint: str = "", small: bool = False) -> str:
    hint_html = f"<div class='h'>{esc(hint)}</div>" if hint else ""
    cls = "v sm" if small else "v"
    return f"<div class='kpi'><div class='l'>{esc(label)}</div><div class='{cls}'>{value}</div>{hint_html}</div>"


def render_report(data: dict) -> str:
    meta, ext, units = data["meta"], data["ext"], data["units"]
    dist = ext["views_distribution"]
    status = meta.get("status") or "unknown"
    badge_cls = "ok" if status == "ok" else ("warn" if status == "ok_with_errors" else "bad")
    banner = ""
    if not meta.get("complete", True):
        banner = ("<div class='banner'>Експорт неповний: статус запуску — "
                  f"{esc(STATUS_UA.get(status, status))}. Цифри нижче можуть не охоплювати весь період.</div>")
    members = meta.get("member_count")
    reach = ext["reach"]
    total_views = sum(u["views"] for u in units)
    kpis = "".join([
        kpi("Підписники", num(members), "на момент експорту"),
        kpi("Публікацій", num(len(units)), "альбом = 1 публікація"),
        kpi("Сума переглядів", num(total_views)),
        kpi("Середні перегляди", num(dist["mean"]), "на публікацію"),
        kpi("Медіана переглядів", num(dist["median"]), f"P90: {num(dist['p90'])}"),
        kpi("Охоплення (медіана)", pct(reach["median_views_pct_of_subscribers"]), "від підписників"),
        kpi("Взаємодії на 100 переглядів", num(ext["interactions_per_100_views"]["median"], 2), "медіана"),
        kpi("Реакції / пересилання / коментарі",
            f"{num(sum(u['reactions'] for u in units))} / {num(sum(u['forwards'] for u in units))} / {num(sum(u['comments'] for u in units))}",
            small=True),
    ])

    audience = data.get("audience") or []
    aud_body = ""
    if len(audience) >= 2:
        pts = [(a["moment"].timestamp(), a["subscribers"], a["moment"].strftime("%Y-%m-%d")) for a in audience]
        aud_body += "<h3>Знімки між запусками</h3>" + svg_line(pts)
    graph = data.get("audience_graph") or []
    if len(graph) >= 2:
        pts = [(float(i), g["subscribers"], g["date"]) for i, g in enumerate(graph)]
        aud_body += "<h3>Графік підписників від Telegram</h3>" + svg_line(pts)
    if not aud_body:
        aud_body = ("<div class='empty'>Поки що недостатньо даних: потрібно щонайменше два запуски "
                    "(кожен зберігає знімок кількості підписників) або доступ до статистики каналу.</div>")

    daily = ext["daily"]
    scatter = svg_scatter(units, ext["outliers"]["high_fence"])
    bars = svg_bars([(d["date"][5:], d["views_total"], f"{d['date']}: {num(d['views_total'])} перегл., постів: {d['posts']}")
                     for d in daily]) if len(daily) > 1 else ""
    month_rows = [f"<tr><td>{esc(m['period'])}</td><td class='n'>{m['posts']}</td><td class='n'>{num(m['views_total'])}</td>"
                  f"<td class='n'>{num(m['views_avg'])}</td><td class='n'>{num(m['views_median'])}</td>"
                  f"<td class='n'>{num(m['interactions_per_100_views'], 2)}</td>{delta_cell(m['delta_views_avg_pct'])}</tr>"
                  for m in ext["monthly"]]
    views_body = ("<h3>Кожен пост за датою</h3>" + ("<p class='note'>Помаранчеві — «вірусні» пости. Якщо розкид великий, вертикальна шкала логарифмічна.</p>" if scatter else "") + (scatter or "<div class='empty'>Мало постів для графіка.</div>")
                  + "<h3>Сума переглядів по днях</h3>" + (bars or "<div class='empty'>Мало днів для графіка.</div>")
                  + "<h3>По місяцях</h3>"
                  + table([("Місяць", False), ("Постів", True), ("Перегляди", True), ("Середнє", True),
                           ("Медіана", True), ("Взаємодії/100", True), ("Δ середнього", True)], month_rows))
    weekly_items = [(w["period"][-3:], w["views_avg"] or 0, f"{w['period']}: середнє {num(w['views_avg'])}, постів {w['posts']}")
                    for w in ext["weekly"]]
    if len(weekly_items) > 1:
        views_body += "<h3>Середні перегляди по тижнях</h3>" + svg_bars(weekly_items, css="bar2")

    top = sorted(units, key=lambda u: -u["views"])[:10]
    top_rows = [f"<tr><td class='n'>{i}</td><td class='nw'>{esc(u['local'].strftime('%Y-%m-%d'))}</td>"
                f"<td class='n'>{num(u['views'])}</td><td class='n'>{num(u['err'], 2)}</td>"
                f"<td class='n'>{num(u['reactions'])}</td><td class='n'>{num(u['forwards'])}</td>"
                f"<td class='n'>{num(u['comments'])}</td><td>{esc(fmt_name(u['format']))}</td>"
                f"<td>{post_link(u['link'], preview(u['text']) or '(без тексту)')}</td></tr>"
                for i, u in enumerate(top, 1)]
    top_body = table([("#", True), ("Дата", False), ("Перегляди", True), ("ER/100", True), ("Реакції", True),
                      ("Перес.", True), ("Комент.", True), ("Формат", False), ("Текст", False)], top_rows)

    fmt_items = [(fmt_name(f["format"]), f["views_median"] or 0, f"{num(f['views_median'])} (n={f['posts']})")
                 for f in ext["formats"]]
    fmt_rows = [f"<tr><td>{esc(fmt_name(f['format']))}</td><td class='n'>{f['posts']}</td><td class='n'>{num(f['views_avg'])}</td>"
                f"<td class='n'>{num(f['views_median'])}</td><td class='n'>{num(f['err_avg'], 2)}</td></tr>" for f in ext["formats"]]
    fmt_body = ("<div class='cols'><div>" + (svg_hbars(fmt_items) or "") + "</div><div>"
                + table([("Формат", False), ("Постів", True), ("Середнє", True), ("Медіана", True), ("ER/100", True)], fmt_rows)
                + "</div></div>")

    def best_list(items: list[str]) -> str:
        return "<ul>" + "".join(items) + "</ul>" if items else ""
    hours_li = [f"<li>{h['hour']:02d}:00 — медіана {num(h['views_median'])} ({h['posts']} постів)</li>" for h in ext["best_hours"]]
    days_li = [f"<li>{esc(d['weekday'])} — медіана {num(d['views_median'])} ({d['posts']} постів)</li>" for d in ext["best_weekdays"]]
    slots_li = [f"<li>{esc(s['weekday'])}, {s['hour']:02d}:00 — медіана {num(s['views_median'])} ({s['posts']} постів)</li>"
                for s in ext["best_slots"]]
    when_body = svg_heatmap(ext["heatmap"]) or "<div class='empty'>Немає даних.</div>"
    if hours_li or days_li:
        when_body += ("<div class='cols'><div><h3>Найкращі години (≥3 постів)</h3>" + best_list(hours_li)
                      + "</div><div><h3>Найкращі дні тижня (≥2 постів)</h3>" + best_list(days_li) + "</div></div>")
    else:
        when_body += "<div class='empty'>Для рекомендацій потрібно більше постів (≥3 на годину, ≥2 на день тижня).</div>"
    if slots_li:
        when_body += "<h3>Окремі слоти день × година (мала вибірка, ≥2 постів — сприймайте обережно)</h3>" + best_list(slots_li)

    feat_rows = [f"<tr><td>{esc(f['label'])}</td><td class='n'>{f['with_posts']}</td><td class='n'>{num(f['with_views_median'])}</td>"
                 f"<td class='n'>{f['without_posts']}</td><td class='n'>{num(f['without_views_median'])}</td>{delta_cell(f['median_lift_pct'])}</tr>"
                 for f in ext["content_features"]]
    len_rows = [f"<tr><td>{esc(b['bucket'])}</td><td class='n'>{b['posts']}</td><td class='n'>{num(b['views_avg'])}</td>"
                f"<td class='n'>{num(b['views_median'])}</td></tr>" for b in ext["length_buckets"]]
    tag_rows = [f"<tr><td>{esc(t['hashtag'])}</td><td class='n'>{t['posts']}</td><td class='n'>{num(t['views_avg'])}</td>"
                f"<td class='n'>{num(t['views_median'])}</td></tr>" for t in ext["hashtags"][:15]]
    content_body = ("<h3>Фактори (порівняння медіан; показано, якщо в обох групах ≥3 постів)</h3>"
                    + table([("Фактор", False), ("З ним, постів", True), ("Медіана", True), ("Без нього, постів", True),
                             ("Медіана", True), ("Різниця", True)], feat_rows)
                    + "<div class='cols'><div><h3>Довжина тексту</h3>"
                    + table([("Символів", False), ("Постів", True), ("Середнє", True), ("Медіана", True)], len_rows)
                    + "</div><div><h3>Хештеги</h3>"
                    + table([("Хештег", False), ("Постів", True), ("Середнє", True), ("Медіана", True)], tag_rows,
                            "Хештегів не знайдено.") + "</div></div>")

    growth_rows = [f"<tr><td>{post_link(g.get('link'), '#' + str(g['message_id']))}</td><td class='n'>{num(g.get('first_views'))}</td>"
                   f"<td class='n'>{num(g.get('last_views'))}</td><td class='n'>{num(g.get('hours_between'), 1)}</td>"
                   f"<td class='n'>{num(g.get('views_per_day_between'), 1)}</td></tr>" for g in data.get("growth_rows", [])[:10]]
    gstatus = data.get("growth_status") or {}
    growth_note = (f"Запусків у базі: {gstatus.get('runs', '—')}; постів з історією: {gstatus.get('posts_with_history', 0)}. "
                   "Динаміка з’являється, коли той самий пост зафіксовано у ≥2 запусках.")
    growth_body = table([("Пост", False), ("Було", True), ("Стало", True), ("Годин між", True), ("Перегляди/добу", True)],
                        growth_rows, "Поки що жоден пост не зафіксовано двічі — запустіть експорт повторно.")

    out = ext["outliers"]
    def out_rows(items: list[dict]) -> list[str]:
        return [f"<tr><td class='nw'>{esc(o['date'])}</td><td class='n'>{num(o['views'])}</td><td class='n'>{num(o['multiple_of_median'], 1)}×</td>"
                f"<td>{post_link(o['link'], o['text_preview'] or '(без тексту)')}</td></tr>" for o in items[:8]]
    out_head = [("Дата", False), ("Перегляди", True), ("До медіани", True), ("Текст", False)]
    out_body = (f"<p class='note'>{esc(out['method'])}</p><h3>«Вірусні»</h3>"
                + table(out_head, out_rows(out["viral"]), "Не виявлено (або мало постів: потрібно ≥8).")
                + "<h3>«Слабкі»</h3>" + table(out_head, out_rows(out["weak"]), "Не виявлено."))

    coverage = data.get("coverage") or {}
    problems = [k for k, v in (coverage.get("output_files") or {}).items() if v == "absent"]
    errs = coverage.get("api_errors_by_stage") or {}
    cov_items = [f"<li>Статус запуску: <b>{esc(STATUS_UA.get(status, status))}</b></li>"]
    if errs:
        cov_items.append("<li>Помилки/недоступність за етапами: " + ", ".join(f"{esc(k)} ×{v}" for k, v in errs.items()) + "</li>")
    if problems:
        cov_items.append("<li>Не сформовано: " + ", ".join(esc(p) for p in problems) + "</li>")
    cov_items.append("<li>Деталі — у <code>consolidated.json → export_coverage</code> та <code>errors.jsonl</code>.</li>")
    cov_body = f"<ul>{''.join(cov_items)}</ul>"

    nav = "".join(f"<a href='#{a}'>{esc(t)}</a>" for a, t in (
        ("audience", "Аудиторія"), ("views", "Перегляди"), ("top", "Топ постів"), ("formats", "Формати"),
        ("when", "Коли публікувати"), ("content", "Контент"), ("growth", "Динаміка"),
        ("outliers", "Аномалії"), ("coverage", "Покриття")))
    title = meta.get("title") or "Канал"
    link = safe_href(meta.get("link"))
    title_html = (f"<a href='{esc(link)}' target='_blank' rel='noopener noreferrer'>{esc(title)}</a>" if link else esc(title))
    body = "".join([
        section("audience", "Аудиторія", aud_body),
        section("views", "Перегляди й публікації", views_body,
                "Лічильники — знімок на момент експорту; свіжі пости ще набирають перегляди."),
        section("top", "Топ-10 постів за переглядами", top_body),
        section("formats", "Формати контенту", fmt_body, "Порівнюйте за медіаною: середнє спотворюють поодинокі вірусні пости."),
        section("when", "Коли публікувати", when_body, f"Теплова карта: медіана переглядів за днем тижня та годиною ({esc(meta.get('timezone'))})."),
        section("content", "Що впливає на перегляди", content_body,
                "Це кореляції, а не причинність: на результат впливають тема, час і вік поста."),
        section("growth", "Динаміка постів між запусками", growth_body, growth_note),
        section("outliers", "Аномалії", out_body),
        section("coverage", "Повнота даних", cov_body),
    ])
    generated = meta.get("generated_at") or datetime.now().strftime("%Y-%m-%d %H:%M")
    return (f"<!doctype html><html lang='uk'><head><meta charset='utf-8'>"
            f"<meta name='viewport' content='width=device-width, initial-scale=1'>"
            f"<title>Звіт: {esc(title)}</title><style>{CSS}</style></head><body><div class='wrap'>"
            f"<header><h1>{title_html}<span class='badge {badge_cls}'>{esc(STATUS_UA.get(status, status))}</span></h1>"
            f"<div class='sub'>Період: {esc(meta.get('period'))} · створено {esc(generated)} · запуск {esc(meta.get('run_id'))}</div></header>"
            f"{banner}<nav>{nav}</nav><div class='kpis'>{kpis}</div>{body}"
            f"<footer>ER/100 = (реакції + пересилання + коментарі) / перегляди × 100. Охоплення = перегляди / поточна кількість підписників. "
            f"Альбом рахується як один пост. Згенеровано telegram_channel_exporter.</footer></div></body></html>")


def build_html_report(data: dict, path: Path) -> Path:
    path.write_text(render_report(data), encoding="utf-8")
    return path


def build_comparison_html(rows: list[dict], path: Path, generated: str) -> Path:
    head = [("Канал", False), ("Статус", False), ("Постів", True), ("Середнє", True), ("Медіана", True),
            ("Підписники", True), ("Охоплення", True), ("ER/100", True), ("Папка", False)]
    body = [f"<tr><td>{esc(r.get('channel'))}</td><td>{esc(STATUS_UA.get(r.get('status'), r.get('status')))}</td>"
            f"<td class='n'>{num(r.get('posts'))}</td><td class='n'>{num(r.get('views_avg'))}</td>"
            f"<td class='n'>{num(r.get('views_median'))}</td><td class='n'>{num(r.get('subscribers'))}</td>"
            f"<td class='n'>{pct(r.get('reach_pct'))}</td><td class='n'>{num(r.get('err_median'), 2)}</td>"
            f"<td>{esc(r.get('folder'))}</td></tr>" for r in rows]
    page = (f"<!doctype html><html lang='uk'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width, initial-scale=1'>"
            f"<title>Порівняння каналів</title><style>{CSS}</style></head><body><div class='wrap'><header><h1>Порівняння каналів</h1>"
            f"<div class='sub'>створено {esc(generated)}</div></header>"
            f"{section('cmp', 'Ключові показники', table(head, body))}</div></body></html>")
    path.write_text(page, encoding="utf-8")
    return path
