"""Консольний інтерфейс: журнал, індикатор прогресу та підсумкові таблиці (rich — необов'язково)."""
from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import Any

try:
    from rich.console import Console
    from rich.logging import RichHandler
    from rich.progress import Progress, SpinnerColumn, TextColumn, TimeElapsedColumn
    from rich.table import Table
    RICH_AVAILABLE = True
except ImportError:
    RICH_AVAILABLE = False

LOG_FORMAT = "%(asctime)s | %(levelname)s | %(message)s"
STATUS_LABELS = {
    "ok": "успішно",
    "ok_with_errors": "з помилками",
    "failed": "невдало",
}


class ConsoleUI:
    def __init__(self) -> None:
        self.console = None
        self.use_rich = False
        self._progress = None
        self._task = None
        self._file_handler: logging.Handler | None = None

    def setup_logging(self, level: int = logging.INFO) -> None:
        root = logging.getLogger()
        for handler in list(root.handlers):
            root.removeHandler(handler)
        root.setLevel(level)
        self.use_rich = bool(RICH_AVAILABLE and sys.stdout.isatty() and not os.environ.get("NO_RICH"))
        if self.use_rich:
            self.console = Console()
            handler: logging.Handler = RichHandler(
                console=self.console, show_path=False, markup=False, log_time_format="%H:%M:%S")
        else:
            handler = logging.StreamHandler()
            handler.setFormatter(logging.Formatter(LOG_FORMAT))
        root.addHandler(handler)

    def attach_file(self, path: Path) -> None:
        self.detach_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        handler = logging.FileHandler(path, encoding="utf-8")
        handler.setFormatter(logging.Formatter(LOG_FORMAT))
        logging.getLogger().addHandler(handler)
        self._file_handler = handler

    def detach_file(self) -> None:
        if self._file_handler is not None:
            logging.getLogger().removeHandler(self._file_handler)
            self._file_handler.close()
            self._file_handler = None

    def scan_start(self, label: str) -> None:
        if not self.use_rich:
            return
        self.scan_stop()
        self._progress = Progress(SpinnerColumn(), TextColumn("{task.description}"),
                                  TimeElapsedColumn(), console=self.console, transient=True)
        self._progress.start()
        self._task = self._progress.add_task(label, total=None)

    def scan_update(self, label: str) -> None:
        if self._progress is not None:
            self._progress.update(self._task, description=label)

    def scan_stop(self) -> None:
        if self._progress is not None:
            self._progress.stop()
            self._progress = None
            self._task = None

    def print_table(self, title: str, columns: list[str], rows: list[list[Any]]) -> None:
        if self.use_rich and self.console is not None:
            table = Table(title=title, show_lines=False)
            for column in columns:
                table.add_column(column)
            for row in rows:
                table.add_row(*["" if v is None else str(v) for v in row])
            self.console.print(table)
            return
        print(f"\n{title}")
        for row in rows:
            print("  " + " | ".join(f"{c}: {'' if v is None else v}" for c, v in zip(columns, row)))

    def summary(self, results: list[dict]) -> None:
        rows = [[r.get("channel") or r.get("ref"),
                 STATUS_LABELS.get(r.get("status"), r.get("status")),
                 r.get("posts"), r.get("errors"), r.get("unavailable"),
                 r.get("folder")] for r in results]
        self.print_table("Підсумок експорту",
                         ["Канал", "Статус", "Постів", "Помилок", "Недоступно", "Папка"], rows)
        for r in results:
            if r.get("error"):
                print(f"  ! {r.get('ref')}: {r['error']}")


ui = ConsoleUI()
