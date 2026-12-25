"""The apps on this computer: where they came from, how to open them, how to remove them."""
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .detect import output
from .methods import APT, HELPER, manager
from .userinstall import MARKER, desktop_value, places

HOME = Path.home()
SNAP_MENU = Path("/var/lib/snapd/desktop/applications")
FLATPAK_MENUS = {"flatpak-user": HOME / ".local/share/flatpak/exports/share/applications",
                 "flatpak-system": Path("/var/lib/flatpak/exports/share/applications")}
SOURCES = {"apt": "APT", "rpm": "RPM", "snap": "Snap", "flatpak-user": "Flatpak, only for me",
           "flatpak-system": "Flatpak", "files": "Unpacked, only for me", "files-system": "Unpacked in /opt"}
SHARED_FOLDERS = {"applications", "autostart", "backgrounds", "dconf", "desktopdirectories", "flatpak", "fontconfig",
                  "fonts", "gtk30", "gtk40", "icons", "keyrings", "local", "config", "cache", "mime", "sounds",
                  "systemd", "themes", "trash", "user", "ssh", "gnupg", "bash", "fish"}


@dataclass
class Installed:
    name: str
    target: tuple                 # (source, id), as returned by target()
    undo: list
    version: str = ""
    launcher: str = ""            # .desktop file
    icon: str = ""


def target(undo):
    """What a removal command removes, as (source, id)."""
    if undo[1:2] and undo[1].endswith("userinstall.py"):
        return ("files-system" if "--system" in undo else "files"), undo[3]
    if "flatpak" in undo:
        return ("flatpak-user" if "--user" in undo else "flatpak-system"), undo[-1]
    if "snap" in undo:
        return "snap", undo[-1]
    return ("apt" if "apt-get" in undo else "rpm"), undo[-1]


def removal(source, name):
    return {
        "apt": [*APT, "remove", "-y", name],
        "rpm": ["pkexec", "zypper" if manager() == "zypper" else "dnf", "remove", "-y", name],
        "snap": ["pkexec", "snap", "remove", name],
        "flatpak-user": ["flatpak", "uninstall", "--user", "-y", name],
        "flatpak-system": ["pkexec", "flatpak", "uninstall", "--system", "-y", name],
        "files": [*HELPER, "remove", name],
        "files-system": [*HELPER, "remove", name, "--system"],
    }[source]


def visible(path):
    """Text of a .desktop file that shows in the menu, else ''."""
    try:
        text = Path(path).read_text(errors="replace")
    except OSError:
        return ""
    main = text.split("\n[Desktop Action")[0]
    hidden = re.search(r"^(NoDisplay|Hidden)\s*=\s*true", main, re.M | re.I)
    return "" if hidden or desktop_value(main, "Type") != "Application" or not desktop_value(main, "Exec") else main


def menu_files(source, name):
    if source == "apt":
        paths = output("dpkg", "-L", name).splitlines()
    elif source == "rpm":
        paths = output("rpm", "-ql", name).splitlines()
    elif source == "snap":
        paths = [str(p) for p in SNAP_MENU.glob(f"{name}_*.desktop")]
    elif source in FLATPAK_MENUS:
        paths = [str(p) for p in FLATPAK_MENUS[source].glob(f"{name}*.desktop")]
    else:
        paths = [str(places(source == "files-system")[1] / f"lai-{name}.desktop")]
    return [p for p in paths if p.endswith(".desktop") and "/applications/" in p]


def launcher(source, name):
    """The .desktop file that opens an installed app, or ''."""
    return min((p for p in menu_files(source, name) if visible(p)), key=len, default="")


def is_installed(source, name):
    if source == "apt":
        return output("dpkg-query", "-W", "-f=${db:Status-Status}", name) == "installed"
    if source == "rpm":
        return bool(output("rpm", "-q", name))
    if source == "snap":
        return any(Path(p, name).exists() for p in ("/snap", "/var/lib/snapd/snap"))
    if source.startswith("files"):
        return (places(source == "files-system")[0] / name / MARKER).exists()
    return bool(output("flatpak", "info", "--user" if source == "flatpak-user" else "--system", name))


def entry(source, name, path="", version=""):
    path = path or launcher(source, name)
    text = visible(path) if path else ""
    return Installed(desktop_value(text, "Name") or name, (source, name), removal(source, name), version, path,
                     desktop_value(text, "Icon"))


def packaged():
    """APT or RPM packages that put an app in the menu."""
    paths = sorted((str(p) for p in Path("/usr/share/applications").glob("*.desktop") if visible(p)), key=len)
    owners = {}
    if not paths:
        return []
    if shutil.which("dpkg-query") and manager() == "apt-get":
        source = "apt"
        for line in output_even_if_partial("dpkg", "-S", *paths).splitlines():
            package, _, path = line.rpartition(": ")
            owners.setdefault(package.split(",")[0].split(":")[0], path)
        versions = output("dpkg-query", "-W", "-f=${Package} ${Version}\n")
    elif shutil.which("rpm"):
        source = "rpm"
        names = output_even_if_partial("rpm", "-qf", "--qf", "%{NAME}\n", *paths).splitlines()
        if len(names) != len(paths):  # a file with several owners has several lines, so ask one by one
            names = [output("rpm", "-qf", "--qf", "%{NAME}", path) for path in paths]
        for name, path in zip(names, paths):
            owners.setdefault("" if " " in name else name, path)  # "file ... is not owned by any package"
        versions = output("rpm", "-qa", "--qf", "%{NAME} %{VERSION}\n")
    else:
        return []
    versions = dict(line.split(" ", 1) for line in versions.splitlines() if " " in line)
    return [entry(source, package, path, versions.get(package, "")) for package, path in owners.items()
            if package and not package.startswith("diversion by")]


def output_even_if_partial(*command):
    """dpkg -S fails when one file has no owner, but still lists the others."""
    return subprocess.run(command, capture_output=True, text=True, env={**os.environ, "LC_ALL": "C"}).stdout


def snaps():
    rows = [line.split() for line in output("snap", "list").splitlines()[1:]] if shutil.which("snap") else []
    return [entry("snap", r[0], version=r[1]) for r in rows
            if not set(r[-1].split(",")) & {"base", "core", "snapd", "disabled", "kernel", "gadget"}
            and (launcher("snap", r[0]) or list(Path("/snap/bin").glob(f"{r[0]}*")))]


def flatpaks():
    text = output("flatpak", "list", "--app", "--columns=installation,application,version") if shutil.which("flatpak") else ""
    rows = [(line.split("\t") + ["", ""])[:3] for line in text.splitlines()]
    return [entry("flatpak-user" if where == "user" else "flatpak-system", app, version=version)
            for where, app, version in rows if app]


def unpacked():
    found = []
    for source in ("files", "files-system"):
        folder = places(source == "files-system")[0]
        found += [entry(source, p.parent.name) for p in folder.glob(f"*/{MARKER}")]
    return found


def everything():
    return sorted([*packaged(), *snaps(), *flatpaks(), *unpacked()], key=lambda a: a.name.lower())


def also_removed(source, name):
    """Other packages that leave with this one."""
    if source != "apt":
        return []
    return sorted(set(re.findall(r"^Remv (\S+)", output("apt-get", "-s", "remove", name), re.M)) - {name})


def plain(name):
    return re.sub(r"[^a-z0-9]", "", name.lower())


def leftovers(app):
    """Settings and data folders named exactly like the app. Call before removing it: the names come from its files."""
    source, name = app.target
    known = (name, re.sub(r"-(stable|bin|desktop)$", "", name), app.name, Path(app.launcher).stem.removeprefix("lai-"))
    names = {plain(n) for n in known}
    names = {n for n in names if len(n) > 2} - SHARED_FOLDERS
    local = HOME / ".local"
    folders = [HOME / ".config", local / "share", local / "state", HOME / ".cache"]
    found = [p for f in folders if f.is_dir() for p in f.iterdir() if p.is_dir() and plain(p.name) in names]
    found += [p for p in HOME.glob(".*") if p.is_dir() and plain(p.name) in names]
    if source.startswith("flatpak") and (HOME / ".var/app" / name).is_dir():
        found.append(HOME / ".var/app" / name)
    if source == "snap" and (HOME / "snap" / name).is_dir():
        found.append(HOME / "snap" / name)
    return sorted(set(found))
