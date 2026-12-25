"""What this app installed, so it can be removed again."""
import json
import os
from datetime import date
from pathlib import Path

from .apps import target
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


def add(name, method, source=None):
    if method.undo:
        record = {"name": name, "method": method.title, "date": date.today().isoformat(), "undo": method.undo}
        if source:
            record["source"] = source
        save([record] + [r for r in load() if target(r["undo"]) != target(method.undo)])


def prefer(choices, record):
    """Recommend the method that replaces the installed copy; False when none of them does."""
    same = [m for m in choices if m.undo and not m.blocked and target(m.undo) == target(record["undo"])]
    if not same:
        return False
    best = next((m for m in same if m.title == record["method"]), same[0])
    for method in choices:
        method.recommended = method is best
    best.action = "Update"
    best.about = f"This is how it is installed now. {best.about}"
    choices.sort(key=lambda m: (bool(m.blocked), not m.recommended))
    return True


def discard(removed):
    save([r for r in load() if target(r["undo"]) != tuple(removed)])
