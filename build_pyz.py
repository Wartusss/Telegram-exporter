"""Збирає один виконуваний файл export_channel.pyz (zipapp) з усіх модулів проєкту.

Використання:  python build_pyz.py [шлях/до/export_channel.pyz]
Залежності (Telethon тощо) у файл не входять: їх встановлюють через pip install -r requirements.txt.
"""
from __future__ import annotations

import shutil
import sys
import tempfile
import zipapp
from pathlib import Path

MODULES = ("export_channel", "safe_io", "settings", "console_ui", "analytics_extra",
           "bi_export", "report_html", "report_xlsx", "report_md")


def build(target: Path) -> Path:
    root = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory() as tmp:
        staging = Path(tmp)
        for name in MODULES:
            shutil.copy(root / f"{name}.py", staging / f"{name}.py")
        target.parent.mkdir(parents=True, exist_ok=True)
        zipapp.create_archive(staging, target, interpreter="/usr/bin/env python3",
                              main="export_channel:cli", compressed=True)
    return target


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("dist") / "export_channel.pyz"
    print(f"Створено: {build(out.resolve())}")
