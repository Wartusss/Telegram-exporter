"""Короткий Markdown-звіт (для Notion, листа або передачі в LLM)."""
from __future__ import annotations

from pathlib import Path

from report_html import STATUS_UA, fmt_name, num, pct, preview


def render_markdown(data: dict) -> str:
    meta, ext, units = data["meta"], data["ext"], data["units"]
    dist = ext["views_distribution"]
    lines = [f"# Звіт: {meta.get('title') or 'канал'}", "",
             f"- Період: {meta.get('period')}",
             f"- Статус запуску: {STATUS_UA.get(meta.get('status'), meta.get('status'))}",
             f"- Підписники: {num(meta.get('member_count'))}",
             f"- Публікацій (альбом = 1): {num(len(units))}",
             f"- Перегляди: середнє {num(dist['mean'])}, медіана {num(dist['median'])}, P90 {num(dist['p90'])}",
             f"- Охоплення (медіана): {pct(ext['reach']['median_views_pct_of_subscribers'])} від підписників",
             f"- Взаємодії на 100 переглядів (медіана): {num(ext['interactions_per_100_views']['median'], 2)}", ""]
    if not meta.get("complete", True):
        lines += ["> ⚠️ Експорт неповний — цифри можуть не охоплювати весь період.", ""]
    lines += ["## Топ-5 постів", ""]
    for i, u in enumerate(sorted(units, key=lambda x: -x["views"])[:5], 1):
        lines.append(f"{i}. {num(u['views'])} перегл. · {u['local'].strftime('%Y-%m-%d')} · "
                     f"{fmt_name(u['format'])} · {preview(u['text'], 100) or '(без тексту)'} {u['link'] or ''}".rstrip())
    lines += ["", "## Коли публікувати", ""]
    for h in ext["best_hours"]:
        lines.append(f"- Година {h['hour']:02d}:00 — медіана {num(h['views_median'])} ({h['posts']} постів)")
    for d in ext["best_weekdays"]:
        lines.append(f"- {d['weekday']} — медіана {num(d['views_median'])} ({d['posts']} постів)")
    if not ext["best_hours"] and not ext["best_weekdays"]:
        lines.append("- Замало даних для рекомендацій.")
    lines += ["", "## Формати (за медіаною переглядів)", ""]
    for f in ext["formats"][:6]:
        lines.append(f"- {fmt_name(f['format'])}: {num(f['views_median'])} (n={f['posts']})")
    out = ext["outliers"]
    lines += ["", "## Аномалії", "", f"- «Вірусних» постів: {len(out['viral'])}; «слабких»: {len(out['weak'])}", ""]
    return "\n".join(lines)


def build_markdown_report(data: dict, path: Path) -> Path:
    path.write_text(render_markdown(data), encoding="utf-8")
    return path
