"""Excel-звіт (openpyxl): окремі аркуші, закріплені заголовки, фільтри, умовне форматування, діаграми."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.chart import BarChart, LineChart, Reference
from openpyxl.formatting.rule import ColorScaleRule, DataBarRule
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from report_html import STATUS_UA, WEEKDAYS_SHORT, fmt_name

ILLEGAL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
HEADER_FILL = PatternFill("solid", fgColor="2A7FFF")
HEADER_FONT = Font(bold=True, color="FFFFFF")


def xl_value(value: Any) -> Any:
    if isinstance(value, str):
        return ILLEGAL.sub("", value)[:32000]
    return value


def put(ws, row: int, col: int, value: Any, number_format: str | None = None):
    cell = ws.cell(row=row, column=col, value=xl_value(value))
    if isinstance(cell.value, str) and cell.value.startswith("="):
        cell.data_type = "s"
    if number_format:
        cell.number_format = number_format
    return cell


def write_table(ws, headers: list[str], rows: list[list[Any]], formats: dict[int, str] | None = None,
                widths: dict[int, int] | None = None, start_row: int = 1, filter_: bool = True) -> int:
    for i, name in enumerate(headers, 1):
        cell = put(ws, start_row, i, name)
        cell.fill, cell.font = HEADER_FILL, HEADER_FONT
        cell.alignment = Alignment(wrap_text=True, vertical="center")
    for r, row in enumerate(rows, start_row + 1):
        for c, value in enumerate(row, 1):
            put(ws, r, c, value, (formats or {}).get(c))
    for i in range(1, len(headers) + 1):
        ws.column_dimensions[get_column_letter(i)].width = (widths or {}).get(i, 16)
    ws.freeze_panes = ws.cell(row=start_row + 1, column=1)
    if filter_ and rows:
        ws.auto_filter.ref = f"A{start_row}:{get_column_letter(len(headers))}{start_row + len(rows)}"
    return start_row + len(rows)


def add_chart(ws, chart, anchor: str, title: str, cats: Reference, data: Reference) -> None:
    chart.title = title
    chart.add_data(data, titles_from_data=True)
    chart.set_categories(cats)
    chart.height, chart.width = 8, 18
    ws.add_chart(chart, anchor)


def build_xlsx_report(data: dict, path: Path) -> Path:
    meta, ext, units = data["meta"], data["ext"], data["units"]
    wb = Workbook()
    ws = wb.active
    ws.title = "Огляд"
    dist, reach = ext["views_distribution"], ext["reach"]
    lines = [
        ("Канал", meta.get("title")), ("Період", meta.get("period")),
        ("Статус запуску", STATUS_UA.get(meta.get("status"), meta.get("status"))),
        ("Створено", meta.get("generated_at")), ("Підписники", meta.get("member_count")),
        ("Публікацій (альбом = 1)", len(units)), ("Сума переглядів", sum(u["views"] for u in units)),
        ("Середні перегляди", dist["mean"]), ("Медіана переглядів", dist["median"]), ("P90 переглядів", dist["p90"]),
        ("Охоплення (медіана), % підписників", reach["median_views_pct_of_subscribers"]),
        ("Взаємодії на 100 переглядів (медіана)", ext["interactions_per_100_views"]["median"]),
    ]
    put(ws, 1, 1, "Звіт про канал").font = Font(bold=True, size=16)
    for i, (label, value) in enumerate(lines, 3):
        put(ws, i, 1, label).font = Font(bold=True)
        put(ws, i, 2, value, "#,##0.##" if isinstance(value, (int, float)) else None).alignment = Alignment(horizontal="left")
    put(ws, len(lines) + 5, 1, "Лічильники — знімок на момент експорту. ER/100 = (реакції+пересилання+коментарі)/перегляди×100.")
    ws.column_dimensions["A"].width = 44
    ws.column_dimensions["B"].width = 38

    posts = wb.create_sheet("Пости")
    rows = [[u["id"], u["local"].replace(tzinfo=None), fmt_name(u["format"]), u["items"], u["views"], u["forwards"],
             u["comments"], u["reactions"], round(u["err"], 2) if u["err"] is not None else None, u["text_len"],
             " ".join("#" + t for t in u["hashtags"]), "так" if u["has_link"] else "ні",
             " ".join(u["text"].split())[:300], u["link"]] for u in sorted(units, key=lambda x: x["published"])]
    last = write_table(posts, ["ID", "Дата", "Формат", "Елементів", "Перегляди", "Пересилання", "Коментарі", "Реакції",
                               "ER/100", "Довжина", "Хештеги", "Посилання в тексті", "Текст", "Лінк"], rows,
                       {2: "yyyy-mm-dd hh:mm", 5: "#,##0", 6: "#,##0", 7: "#,##0", 8: "#,##0", 9: "0.00"},
                       {1: 12, 2: 18, 3: 14, 13: 70, 14: 34})
    if rows:
        posts.conditional_formatting.add(f"E2:E{last}", DataBarRule(start_type="min", end_type="max", color="2A7FFF"))
        for r in range(2, last + 1):
            link = posts.cell(row=r, column=14).value
            if isinstance(link, str) and link.startswith("https://t.me/"):
                posts.cell(row=r, column=14).hyperlink = link

    top = wb.create_sheet("Топ-50")
    top_rows = [[i, u["local"].replace(tzinfo=None), u["views"], round(u["err"], 2) if u["err"] is not None else None,
                 u["reactions"], u["forwards"], u["comments"], fmt_name(u["format"]), " ".join(u["text"].split())[:200], u["link"]]
                for i, u in enumerate(sorted(units, key=lambda x: -x["views"])[:50], 1)]
    write_table(top, ["#", "Дата", "Перегляди", "ER/100", "Реакції", "Пересилання", "Коментарі", "Формат", "Текст", "Лінк"],
                top_rows, {2: "yyyy-mm-dd hh:mm", 3: "#,##0", 4: "0.00"}, {1: 6, 2: 18, 9: 70, 10: 34})

    daily = wb.create_sheet("По днях")
    d_rows = [[d["date"], d["posts"], d["views_total"], d["views_avg"]] for d in ext["daily"]]
    write_table(daily, ["Дата", "Постів", "Сума переглядів", "Середнє"], d_rows, {3: "#,##0", 4: "#,##0.0"})
    if len(d_rows) > 1:
        add_chart(daily, BarChart(), "F2", "Сума переглядів по днях",
                  Reference(daily, min_col=1, min_row=2, max_row=len(d_rows) + 1),
                  Reference(daily, min_col=3, min_row=1, max_row=len(d_rows) + 1))

    for sheet_name, key, title in (("Тижні", "weekly", "Середнє по тижнях"), ("Місяці", "monthly", "Середнє по місяцях")):
        sheet = wb.create_sheet(sheet_name)
        p_rows = [[p["period"], p["posts"], p["views_total"], p["views_avg"], p["views_median"],
                   p["interactions_per_100_views"], p["delta_posts"], p["delta_views_avg_pct"]] for p in ext[key]]
        write_table(sheet, ["Період", "Постів", "Сума переглядів", "Середнє", "Медіана", "ER/100", "Δ постів", "Δ середнього, %"],
                    p_rows, {3: "#,##0", 4: "#,##0.0", 5: "#,##0.0", 6: "0.00", 8: "0.0"})
        if len(p_rows) > 1:
            add_chart(sheet, BarChart(), "J2", title,
                      Reference(sheet, min_col=1, min_row=2, max_row=len(p_rows) + 1),
                      Reference(sheet, min_col=4, min_row=1, max_row=len(p_rows) + 1))

    fm = wb.create_sheet("Формати")
    f_rows = [[fmt_name(f["format"]), f["posts"], f["views_avg"], f["views_median"], f["err_avg"]] for f in ext["formats"]]
    write_table(fm, ["Формат", "Постів", "Середнє", "Медіана", "ER/100"], f_rows, {3: "#,##0.0", 4: "#,##0.0", 5: "0.00"})
    if f_rows:
        add_chart(fm, BarChart(), "H2", "Медіана переглядів за форматом",
                  Reference(fm, min_col=1, min_row=2, max_row=len(f_rows) + 1),
                  Reference(fm, min_col=4, min_row=1, max_row=len(f_rows) + 1))

    hm = wb.create_sheet("Теплова карта")
    put(hm, 1, 1, "Медіана переглядів: день тижня × година").font = Font(bold=True)
    for hour in range(24):
        cell = put(hm, 2, hour + 2, hour)
        cell.fill, cell.font = HEADER_FILL, HEADER_FONT
        hm.column_dimensions[get_column_letter(hour + 2)].width = 7
    lookup = {(c["weekday_num"] - 1, c["hour"]): c["views_median"] for c in ext["heatmap"]}
    for wd in range(7):
        put(hm, wd + 3, 1, WEEKDAYS_SHORT[wd]).font = Font(bold=True)
        for hour in range(24):
            put(hm, wd + 3, hour + 2, lookup.get((wd, hour)), "#,##0")
    hm.conditional_formatting.add("B3:Y9", ColorScaleRule(start_type="min", start_color="FFFFFF", end_type="max", end_color="2A7FFF"))

    tags = wb.create_sheet("Хештеги")
    write_table(tags, ["Хештег", "Постів", "Середнє", "Медіана", "ER/100"],
                [[t["hashtag"], t["posts"], t["views_avg"], t["views_median"], t["err_avg"]] for t in ext["hashtags"]],
                {3: "#,##0.0", 4: "#,##0.0", 5: "0.00"}, {1: 28})

    feat = wb.create_sheet("Фактори")
    end = write_table(feat, ["Фактор", "З ним: постів", "Медіана", "Середнє", "Без нього: постів", "Медіана", "Середнє", "Різниця медіан, %"],
                      [[f["label"], f["with_posts"], f["with_views_median"], f["with_views_avg"], f["without_posts"],
                        f["without_views_median"], f["without_views_avg"], f["median_lift_pct"]] for f in ext["content_features"]],
                      {3: "#,##0", 4: "#,##0", 6: "#,##0", 7: "#,##0", 8: "0.0"}, {1: 34}, filter_=False)
    write_table(feat, ["Довжина тексту", "Постів", "Середнє", "Медіана", "ER/100"],
                [[b["bucket"], b["posts"], b["views_avg"], b["views_median"], b["err_avg"]] for b in ext["length_buckets"]],
                {3: "#,##0.0", 4: "#,##0.0", 5: "0.00"}, start_row=end + 3, filter_=False)
    feat.freeze_panes = "A2"

    growth = wb.create_sheet("Динаміка")
    write_table(growth, ["Пост", "Було", "Стало", "Годин між", "Перегляди/добу", "Лінк"],
                [[g["message_id"], g.get("first_views"), g.get("last_views"), g.get("hours_between"),
                  g.get("views_per_day_between"), g.get("link")] for g in data.get("growth_rows", [])],
                widths={6: 34})

    out = wb.create_sheet("Аномалії")
    o_rows = [[label, o["date"], o["views"], o["multiple_of_median"], o["text_preview"], o["link"]]
              for key, label in (("viral", "вірусний"), ("weak", "слабкий")) for o in ext["outliers"][key]]
    write_table(out, ["Тип", "Дата", "Перегляди", "До медіани", "Текст", "Лінк"], o_rows, {3: "#,##0", 4: "0.0"}, {5: 70, 6: 34})

    aud = wb.create_sheet("Аудиторія")
    a_rows = [[a["moment"].replace(tzinfo=None), a["subscribers"]] for a in data.get("audience", [])]
    write_table(aud, ["Момент знімка (UTC)", "Підписники"], a_rows, {1: "yyyy-mm-dd hh:mm", 2: "#,##0"}, {1: 22})
    if len(a_rows) > 1:
        add_chart(aud, LineChart(), "E2", "Підписники між запусками",
                  Reference(aud, min_col=1, min_row=2, max_row=len(a_rows) + 1),
                  Reference(aud, min_col=2, min_row=1, max_row=len(a_rows) + 1))

    cov = wb.create_sheet("Покриття")
    coverage = data.get("coverage") or {}
    c_rows = [["Статус запуску", STATUS_UA.get(meta.get("status"), meta.get("status"))]]
    c_rows += [[f"Етап (помилки): {k}", v] for k, v in (coverage.get("api_errors_by_stage") or {}).items()]
    c_rows += [[f"Файл: {k}", v] for k, v in (coverage.get("output_files") or {}).items()]
    write_table(cov, ["Параметр", "Значення"], c_rows, widths={1: 44, 2: 30}, filter_=False)
    wb.save(path)
    return path
