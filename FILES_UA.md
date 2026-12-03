# Файли експорту та обмеження

Папка експорту: `exports/<канал>/period_<період>/` (для всієї історії — `exports/<канал>/`).

## Звіти й аналітика

- `report.html`, `report.xlsx`, `report.md` — готові звіти.
- `summary.json`, `top_posts.csv`, `analytics_daily.csv`, `analytics_monthly.csv`, `analytics_by_format.csv`, `analytics_posting_hours.csv`, `analytics_weekdays.csv`, `analytics_post_units.csv` — базова аналітика.
- `extended_analytics.json` та `analytics_heatmap.csv`, `analytics_length_buckets.csv`, `analytics_content_features.csv`, `analytics_hashtags.csv`, `analytics_periods.csv` (тижні й місяці з приростом), `analytics_outliers.csv` — розширена аналітика (медіани, теплова карта, фактори, аномалії).
- `post_snapshots.csv`, `post_growth.csv` — динаміка лічильників постів між запусками.
- `bi/` — плоскі таблиці для BI.

## Дані

- `consolidated.json` — головний повний звіт; `consolidated_redacted.json` — версія без приватних даних (з `--redact`).
- `posts.csv`, `posts_full.jsonl`, `channel.sqlite3`, `channel_info.json`, `channel_statistics.json`, `audience_daily.csv`, `audience_snapshots.csv` (історія підписників між запусками), `post_graphs/`, `public_forwards/`, `poll_results/`, `poll_stats/`.
- `media/`, `discussion_media/`, `media_manifest.csv` (sha256 і розміри завантажених файлів).
- Stories, журнал адмін-дій, запрошення, бусти, монетизація (за наявності прав).

## Службові

- `export_coverage.json` — повнота за блоками та кількість помилок за етапами (з розбивкою на «помилки» і «очікувану недоступність»).
- `errors.jsonl` — історія помилок (поле `severity`: `error` або `unavailable`).
- `export.log` — журнал запуску.
- `post_stat_request_status.json` — скільки детальних запитів зроблено, пропущено через ліміт, пропущено як свіжі/зрілі.
- `previous/` — попередні версії файлів, які перезаписуються кожним запуском (зберігається лише остання).

## Як працює кеш детальної статистики

Для кожного поста файл деталей (`post_graphs/<id>.json`) пропускається, якщо його отримали менш ніж `--detail-min-interval-hours` (6 год) тому, або якщо його отримали вже після того, як пост «дозрів» (минуло `--refresh-days`, 7 днів). Молоді пости оновлюються щоразу, бо їхні лічильники ще зростають. Старі пости отримують деталі один раз, тож ліміт `--max-post-stats` просувається до давніших публікацій. Для примусового оновлення — `--full-refresh`. Перевірка свіжості спирається на `retrieved_at_utc` у файлі або, якщо поля немає, на час зміни файлу.

## Обмеження Telegram

`--from-date` / `--to-date` фільтрують **дату публікації**, а не час отримання переглядів, реакцій чи підписок. Вбудовані графіки підписників мають період, який задає сервер Telegram. Чиста зміна кількості підписників не є окремим числом входів і виходів. Журнал Recent Actions охоплює переважно останні 48 годин. Частина блоків недоступна без прав адміністратора. Списків осіб, які відреагували або проголосували в каналі, API не надає.
