"""Finds an app by name in the software sources this system has, one method per match."""
import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor

from .detect import output
from .methods import APT, FLATHUB, Method

PER_STORE = 4


def closest(rows, term):
    """Exact names first, then names that start with the term, then the rest, shortest first."""
    term = term.lower()
    return sorted(rows, key=lambda r: (r[0].lower() != term, not r[0].lower().startswith(term), len(r[0])))[:PER_STORE]


def apt(term):
    text = output("apt-cache", "search", "--names-only", "--", re.escape(term.lower()).replace(r"\ ", "-"),
                  strict=True)
    rows = [line.split(" - ", 1) for line in text.splitlines() if " - " in line]
    return [Method(f"APT: {name}", about, [[*APT, "install", "-y", name]], undo=[*APT, "remove", "-y", name])
            for name, about in closest(rows, term.replace(" ", "-"))]


def snap(term):
    text = output("snap", "find", "--", term, strict=True)
    rows = [re.split(r"\s{2,}", line.strip(), maxsplit=4) for line in text.splitlines()[1:]]
    methods = []
    for name, version, publisher, notes, about in closest([r for r in rows if len(r) == 5], term.replace(" ", "-")):
        flags = ["--classic"] if "classic" in notes else []
        verified = " (verified)" if publisher.endswith("**") else ""
        methods.append(Method(f"Snap: {name} {version}", f"{about}. By {publisher.rstrip('*')}{verified}.",
                              [["pkexec", "snap", "install", *flags, name]], undo=["pkexec", "snap", "remove", name]))
    return methods


def flatpak(term):
    text = output("flatpak", "search", "--columns=name,application,version,description", "--", term, strict=True)
    rows = [line.split("\t") for line in text.splitlines()]
    return [Method(f"Flatpak: {name} {version}".strip(), f"{about} ({app})",
                   [FLATHUB, ["flatpak", "install", "--user", "-y", "flathub", app]],
                   undo=["flatpak", "uninstall", "--user", "-y", app])
            for name, app, version, about in closest([r for r in rows if len(r) == 4], term)]


def search(term):
    """(methods, names of the stores that did not answer)"""
    stores = [(name, find) for tool, name, find in (("apt-cache", "APT", apt), ("snap", "Snap", snap),
                                                    ("flatpak", "Flatpak", flatpak)) if shutil.which(tool)]

    def ask(store):
        try:
            return store[1](term), None
        except (OSError, subprocess.SubprocessError):
            return [], store[0]
    with ThreadPoolExecutor() as pool:
        answers = list(pool.map(ask, stores))
    return [m for found, _ in answers for m in found], [name for _, name in answers if name]
