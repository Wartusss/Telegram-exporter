"""Облікові дані та конфігурація: змінні середовища, .env і config.toml."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import Any

try:
    import tomllib
except ImportError:
    tomllib = None


def parse_dotenv(text: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        result[key.strip()] = value
    return result


def load_dotenv(paths: list[Path]) -> dict[str, str]:
    """Читає перший наявний .env; значення зі справжнього середовища мають пріоритет."""
    loaded: dict[str, str] = {}
    for path in paths:
        if path.is_file():
            loaded = parse_dotenv(path.read_text(encoding="utf-8-sig"))
            break
    return loaded


def resolve_credentials(default_id: int, default_hash: str,
                        base_dir: Path | None = None) -> tuple[int, str]:
    """API_ID/API_HASH: env (TG_API_ID/TG_API_HASH) > .env > значення в скрипті."""
    folders = [Path.cwd()] + ([base_dir] if base_dir else [])
    dotenv = load_dotenv([folder / ".env" for folder in folders])

    def pick(*names: str) -> str | None:
        for name in names:
            if os.environ.get(name):
                return os.environ[name]
        for name in names:
            if dotenv.get(name):
                return dotenv[name]
        return None

    raw_id = pick("TG_API_ID", "TELEGRAM_API_ID")
    raw_hash = pick("TG_API_HASH", "TELEGRAM_API_HASH")
    try:
        api_id = int(raw_id) if raw_id else int(default_id)
    except ValueError as exc:
        raise ValueError("TG_API_ID має бути числом") from exc
    return api_id, (raw_hash or default_hash or "").strip()


def load_config(path: Path) -> dict[str, Any]:
    if tomllib is None:
        raise RuntimeError("Для config.toml потрібен Python 3.11+ (або пакет tomli)")
    with path.open("rb") as stream:
        data = tomllib.load(stream)
    if isinstance(data.get("export"), dict):
        data = data["export"]
    return {str(key).replace("-", "_"): value for key, value in data.items()}


def apply_config_defaults(parser: argparse.ArgumentParser, config: dict[str, Any]) -> list[str]:
    """Застосовує значення з config.toml як типові; повертає невідомі ключі."""
    known = {action.dest for action in parser._actions}
    unknown = [key for key in config if key not in known]
    parser.set_defaults(**{key: value for key, value in config.items() if key in known})
    return unknown
