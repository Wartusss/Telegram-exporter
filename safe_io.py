"""Безпечні утиліти вводу-виводу: CSV без формул, хеші файлів, маскування секретів."""
from __future__ import annotations

import csv
import hashlib
import re
from pathlib import Path
from typing import Any

CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")

INVITE_RE = re.compile(
    r"(?:https?://)?(?:t|telegram)\.me/(?:\+|joinchat/)[A-Za-z0-9_\-]+", re.IGNORECASE)
INVITE_MASK = "[invite-link-redacted]"


def csv_safe(value: Any) -> Any:
    """Екранує текст, який Excel/Sheets могли б сприйняти як формулу."""
    if isinstance(value, str) and value.startswith(CSV_FORMULA_PREFIXES):
        return "'" + value
    return value


def csv_unsafe(value: Any) -> Any:
    """Зворотна операція до csv_safe (для читання власних CSV назад)."""
    if isinstance(value, str) and len(value) > 1 and value[0] == "'" and value[1] in "=+-@\t\r":
        return value[1:]
    return value


class SafeCsvWriter:
    """Обгортка над csv.writer, що екранує кожне текстове значення."""

    def __init__(self, stream, **kwargs: Any) -> None:
        self._writer = csv.writer(stream, **kwargs)

    def writerow(self, row) -> Any:
        return self._writer.writerow([csv_safe(v) for v in row])

    def writerows(self, rows) -> None:
        for row in rows:
            self.writerow(row)


def safe_csv_writer(stream, **kwargs: Any) -> SafeCsvWriter:
    return SafeCsvWriter(stream, **kwargs)


def sha256_file(path: Path, chunk_size: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        while True:
            block = stream.read(chunk_size)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def mask_invites(text: str) -> str:
    return INVITE_RE.sub(INVITE_MASK, text)


def redact_obj(obj: Any) -> Any:
    """Рекурсивно маскує приватні інвайт-посилання у вкладених структурах."""
    if isinstance(obj, str):
        return mask_invites(obj)
    if isinstance(obj, list):
        return [redact_obj(item) for item in obj]
    if isinstance(obj, dict):
        return {key: redact_obj(value) for key, value in obj.items()}
    return obj
