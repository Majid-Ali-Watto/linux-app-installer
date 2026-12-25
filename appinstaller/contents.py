"""Shows what is inside a package without installing it."""
import re
import subprocess
import tarfile
from io import BytesIO
from pathlib import Path

from .detect import MAX_LISTED, elf_end, output

MAX_SCRIPT = 200_000


def look(pkg):
    """([(script name, text)], [file lines])"""
    scripts, listing = READERS.get(pkg.kind, lambda p: ([], ""))(pkg)
    lines = [line for line in listing.splitlines() if line.strip()]
    if len(lines) > MAX_LISTED:
        lines = [*lines[:MAX_LISTED], f"… and {len(lines) - MAX_LISTED} more"]
    return [(name, text[:MAX_SCRIPT]) for name, text in scripts], lines


def deb(pkg):
    path = str(pkg.path)
    data = subprocess.run(["dpkg-deb", "--ctrl-tarfile", path], capture_output=True).stdout
    scripts = []
    if data:
        with tarfile.open(fileobj=BytesIO(data)) as control:
            for member in control:
                name = Path(member.name).name
                if member.isfile() and name in ("preinst", "postinst", "prerm", "postrm", "config"):
                    scripts.append((name, control.extractfile(member).read().decode(errors="replace")))
    return scripts, re.sub(r"^(\S+)\s+\S+\s+(\d+)\s+\S+\s+\S+\s+", r"\1 \2 ", output("dpkg-deb", "-c", path), flags=re.M)


def rpm(pkg):
    path = str(pkg.path)
    script = output("rpm", "-qp", "--scripts", path)
    return ([("install scripts", script)] if script.strip() else []), \
        output("rpm", "-qpl", path) or output("bsdtar", "-tf", path)


def squashfs(pkg):
    offset = str(elf_end(pkg.path)) if pkg.kind == "appimage" else "0"
    listing = output("unsquashfs", "-o", offset, "-ll", "-d", "", str(pkg.path))
    hooks = re.findall(r"(meta/hooks/\S+)$", listing, re.M) if pkg.kind == "snap" else []
    return [(h, output("unsquashfs", "-cat", str(pkg.path), h)) for h in hooks], listing


def archive(pkg):
    return [], output("unzip", "-Z1", str(pkg.path)) or output("tar", "-tf", str(pkg.path))


def script(pkg):
    with open(pkg.path, errors="replace") as f:  # self-extracting ones carry a large archive after the script
        return [(pkg.path.name, f.read(MAX_SCRIPT))], ""


READERS = {"deb": deb, "rpm": rpm, "snap": squashfs, "appimage": squashfs, "archive": archive, "source": archive,
           "pacman": archive, "docker": archive, "script": script, "flatpakref": script}
