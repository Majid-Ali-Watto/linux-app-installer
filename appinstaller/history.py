"""What this app installed, so it can be removed again."""
import json
import os
from datetime import date
from pathlib import Path

from .methods import HELPER

FILE = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "linux-app-installer/installed.json"


def load():
    try:
        records = json.loads(FILE.read_text())
    except (OSError, ValueError):
        return []
    for record in records:
        # the app may have moved since, e.g. from a source folder to the installed package
        if record["undo"][1].endswith("userinstall.py"):
            record["undo"][:2] = HELPER
    return records


def save(records):
    FILE.parent.mkdir(parents=True, exist_ok=True)
    FILE.write_text(json.dumps(records, indent=2))


def add(name, method):
    if method.undo:
        record = {"name": name, "method": method.title, "date": date.today().isoformat(), "undo": method.undo}
        save([record] + [r for r in load() if r["undo"] != method.undo])


def discard(record):
    save([r for r in load() if r != record])
