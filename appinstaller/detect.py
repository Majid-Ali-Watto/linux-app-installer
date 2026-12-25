"""Works out what a file is from its content (not only its extension) and reads its details."""
import platform
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from . import verify
from .userinstall import slugify

KINDS = {
    "deb": "Debian package", "rpm": "RPM package", "appimage": "AppImage", "snap": "Snap package",
    "flatpak": "Flatpak bundle", "flatpakref": "Flatpak reference", "pacman": "Arch package",
    "archive": "Program archive", "source": "Source code archive", "script": "Installer script",
    "binary": "Linux program", "docker": "Container image", "diskimage": "Disk image (operating system)",
}
MACHINES = {0x3E: "x86_64", 0xB7: "aarch64", 0x03: "i386", 0x28: "arm"}
COMPRESSED = (b"\x1f\x8b", b"\xfd7zXZ\x00", b"BZh", b"\x28\xb5\x2f\xfd")
MAX_LISTED = 3000


class Unsupported(Exception):
    pass


@dataclass
class Package:
    path: Path
    kind: str
    name: str
    version: str = ""
    facts: list = field(default_factory=list)      # (label, value) rows
    warnings: list = field(default_factory=list)
    installed: str = ""                            # version already on this system
    order: str = ""                                # this file against it: newer, same or older
    build: str = ""                                # build tool a source archive needs
    needs_fuse2: bool = False
    classic: bool = False                          # snap that needs classic confinement
    installer: bool = False                        # a program that is itself an installer
    damaged: str = ""                              # failed checksum or signature; blocks installing
    source: dict = field(default_factory=dict)     # where it was downloaded, to look for updates

    @property
    def slug(self):
        return slugify(self.name if self.kind in ("deb", "rpm") else self.path.name)


def output(*command, timeout=60, strict=False):
    """Command output, or '' when it is missing or fails; strict raises the error instead."""
    try:
        done = subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        if strict:
            raise
        return ""
    if strict:
        done.check_returncode()
    return done.stdout if done.returncode == 0 else ""


def archive_names(path, head):
    command = ["unzip", "-Z1", path] if head.startswith(b"PK") else ["tar", "-tf", path]
    names = []
    try:
        with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                              errors="replace") as process:
            for line in process.stdout:
                names.append(line.strip().removeprefix("./"))
                if len(names) >= MAX_LISTED:
                    process.kill()
                    break
    except FileNotFoundError as error:
        raise Unsupported(f"{error.filename} is needed to read this archive. Install it and try again.")
    return names


def archive_kind(names):
    top = set(names)
    if ".PKGINFO" in top:
        return "pacman", ""
    if "manifest.json" in top or {"oci-layout", "index.json"} <= top:
        return "docker", ""
    near_top = {n.rsplit("/", 1)[-1]: n for n in reversed(names) if n.count("/") <= 1}
    for file, tool in (("configure", "make"), ("meson.build", "meson"), ("CMakeLists.txt", "cmake"),
                       ("Makefile", "make")):
        if file in near_top:
            return "source", tool
    return "archive", ""


def identify(path):
    """(kind, first bytes, build tool) for a file; raises Unsupported with a message for the user."""
    with open(path, "rb") as f:
        head = f.read(1 << 20)
        f.seek(32769)
        iso = f.read(5) == b"CD001"
    name = path.name.lower()
    if head.startswith(b"!<arch>\ndebian-binary"):
        return "deb", head, ""
    if head.startswith(b"\xed\xab\xee\xdb"):
        return "rpm", head, ""
    if head.startswith(b"\x7fELF"):
        return ("appimage" if head[8:10] == b"AI" else "binary"), head, ""
    if head.startswith(b"flatpak\0"):
        return "flatpak", head, ""
    if head.lstrip().startswith(b"[Flatpak Ref]"):
        return "flatpakref", head, ""
    if head.startswith(b"hsqs") and name.endswith(".snap"):
        return "snap", head, ""
    if head.startswith(b"#!"):
        return "script", head, ""
    if iso or re.search(r"\.(iso|img)(\.(xz|gz|zst|bz2))?$", name):
        return "diskimage", head, ""
    if head.startswith((b"PK\x03\x04", *COMPRESSED)) or head[257:262] == b"ustar":
        if name.endswith((".apk", ".jar", ".xpi", ".whl", ".docx", ".xlsx")):
            raise Unsupported(f"{path.suffix} files are not Linux desktop software.")
        names = archive_names(path, head)
        if names:
            kind, tool = archive_kind(names)
            return kind, head, tool
        raise Unsupported("This compressed file is damaged or holds no files to install.")
    if head.startswith(b"MZ") or name.endswith((".exe", ".msi")):
        raise Unsupported("This is a Windows program. Look for a Linux version, or run it with Wine or Bottles.")
    if name.endswith((".dmg", ".pkg")):
        raise Unsupported("This is a macOS package and cannot run on Linux.")
    if name.endswith((".sh", ".run")):
        return "script", head, ""
    raise Unsupported("This file is not a Linux package, program or archive this app knows.")


def elf_sections(path):
    """[(name, offset, size)] and the end of the section table."""
    with open(path, "rb") as f:
        header = f.read(64)
        wide = header[4] == 2
        number = lambda data, at, size: int.from_bytes(data[at:at + size], "little")  # noqa: E731
        table = number(header, 0x28, 8) if wide else number(header, 0x20, 4)
        entry, count, names = (number(header, (0x3A if wide else 0x2E) + i * 2, 2) for i in range(3))
        sections = []
        for i in range(count):
            f.seek(table + i * entry)
            row = f.read(entry)
            offset, size = (number(row, 0x18, 8), number(row, 0x20, 8)) if wide else (number(row, 0x10, 4), number(row, 0x14, 4))
            sections.append((number(row, 0, 4), offset, size))
        if not names < len(sections):
            return [], table + entry * count
        f.seek(sections[names][1])
        text = f.read(sections[names][2])
    return [(text[name:].split(b"\0")[0].decode(errors="replace"), offset, size) for name, offset, size in sections], \
        table + entry * count


def elf_end(path):
    """Where the program part of an AppImage ends and its file system starts."""
    return elf_sections(path)[1]


def appimage_source(path):
    """The GitHub repository an AppImage says it is updated from."""
    for name, offset, size in elf_sections(path)[0]:
        if name == ".upd_info":
            with open(path, "rb") as f:
                f.seek(offset)
                parts = f.read(min(size, 4096)).strip(b"\0").decode(errors="replace").split("|")
            if parts[0] == "gh-releases-zsync" and len(parts) == 5 and parts[3] == "latest":
                return {"repo": f"{parts[1]}/{parts[2]}", "asset": path.name, "glob": parts[4].removesuffix(".zsync"),
                        "sha256": verify.digest(path)}
    return {}


def human_size(size):
    for unit in ("B", "KB", "MB"):
        if size < 1000:
            return f"{size:.0f} {unit}"
        size /= 1000
    return f"{size:.1f} GB"


def inspect(path, source=None, simulate=True):
    """simulate=False skips the slow APT trial run, for a batch that does one for all its files."""
    path = Path(path).expanduser().resolve()
    if path.is_dir():
        raise Unsupported("This is a folder. Choose the package file inside it.")
    if not path.is_file():
        raise Unsupported(f"No file at {path}")
    try:
        kind, head, build = identify(path)
    except PermissionError:
        raise Unsupported(f"You have no permission to read {path}")
    pkg = Package(path, kind, path.name, build=build, source=source or {})
    pkg.facts = [("File", str(path)), ("Type", KINDS[kind]), ("Size", human_size(path.stat().st_size))]
    if head.startswith(b"\x7fELF"):
        check_machine(pkg, int.from_bytes(head[18:20], "little"))
    {"deb": lambda p: read_deb(p, simulate), "rpm": read_rpm, "snap": read_snap}.get(kind, lambda p: None)(pkg)
    if kind == "flatpak":
        match = re.search(rb"app/([\w.-]+)/\w+/[\w.-]+", head)
        pkg.name = match.group(1).decode() if match else pkg.name
    elif kind == "flatpakref":
        match = re.search(rb"^Name=(.+)$", head, re.M)
        pkg.name = match.group(1).decode().strip() if match else pkg.name
    elif kind == "appimage":
        pkg.source = pkg.source or appimage_source(path)
        pkg.needs_fuse2 = b"libfuse.so.2" in head and "libfuse.so.2" not in output("/sbin/ldconfig", "-p")
        if pkg.needs_fuse2:
            pkg.warnings.append("This AppImage needs FUSE 2, which is not installed. The unpacked method works without it.")
    elif kind == "binary":
        pkg.installer = bool(re.search(r"\.(run|bin)$|install|setup", path.name, re.I))
    elif kind == "script":
        pkg.warnings.append("A script can do anything your account can. Read it first, and run it only if you trust its source.")
    verify.check(pkg)
    return pkg


def check_machine(pkg, machine):
    arch = MACHINES.get(machine, "unknown")
    pkg.facts.append(("Architecture", arch))
    host = platform.machine()
    if arch != host and not (arch == "i386" and host == "x86_64"):
        pkg.warnings.append(f"Built for {arch}, but this computer is {host}. It will not run here.")


def read_deb(pkg, simulate=True):
    text = output("dpkg-deb", "-f", str(pkg.path))
    if not text:
        if shutil.which("dpkg-deb"):
            raise Unsupported("This .deb file is damaged. Download it again.")
        return
    fields = dict(re.findall(r"^([\w-]+): (.*)$", text, re.M))
    pkg.name, pkg.version = fields.get("Package", pkg.name), fields.get("Version", "")
    arch = fields.get("Architecture", "")
    pkg.facts += [("Package", f"{pkg.name} {pkg.version}"), ("Description", fields.get("Description", "")),
                  ("Publisher", fields.get("Maintainer", "")), ("Architecture", arch)]
    if not shutil.which("apt-get"):
        return
    native = output("dpkg", "--print-architecture").split() + output("dpkg", "--print-foreign-architectures").split()
    if arch not in ("all", *native):
        pkg.warnings.append(f"Built for {arch}, but this computer is {native[0]}. It cannot be installed here.")
        return
    status, _, current = output("dpkg-query", "-W", "-f=${db:Status-Status} ${Version}", pkg.name).partition(" ")
    if status == "installed":
        pkg.installed = current
        for order, operator in (("newer", "gt"), ("same", "eq"), ("older", "lt")):
            if subprocess.run(["dpkg", "--compare-versions", pkg.version, operator, current]).returncode == 0:
                pkg.order = order
        pkg.facts.append(("Installed now", f"{current} (this file is {'the same' if pkg.order == 'same' else pkg.order})"))
    problem, extra, removed = simulate_apt([str(pkg.path)]) if simulate else ("", [], [])
    if problem:
        pkg.warnings.append(problem)
    extra = [p for p in extra if p != pkg.name]
    if extra:
        more = f" and {len(extra) - 8} more" if len(extra) > 8 else ""
        pkg.facts.append(("Also installs", ", ".join(extra[:8]) + more))
    if removed:
        pkg.warnings.append("Installing this REMOVES: " + ", ".join(removed))


def simulate_apt(paths):
    """(problem, packages installed, packages removed) if apt installed these files now."""
    paths = [p for p in paths if p.endswith(".deb")]  # apt takes other names for package names
    if not paths:
        return "", [], []
    command = ["apt-get", "-s", "install", "--allow-downgrades", *paths]
    done = subprocess.run(command, capture_output=True, text=True, env={"LC_ALL": "C", "PATH": "/usr/sbin:/usr/bin:/sbin:/bin"})
    if done.returncode:
        reasons = re.findall(r"(Depends: .+|Conflicts: .+|Breaks: .+)", done.stdout)
        return "apt cannot satisfy the dependencies" + (": " + "; ".join(reasons[:3]) if reasons else "."), [], []
    return "", *(sorted(set(re.findall(rf"^{word} (\S+)", done.stdout, re.M))) for word in ("Inst", "Remv"))


def read_rpm(pkg):
    text = output("rpm", "-qp", "--qf", "%{NAME}\n%{VERSION}\n%{SUMMARY}\n%{ARCH}", str(pkg.path))
    if text:
        pkg.name, pkg.version, summary, arch = text.split("\n")[:4]
        pkg.facts += [("Package", f"{pkg.name} {pkg.version}"), ("Description", summary), ("Architecture", arch)]


def read_snap(pkg):
    text = output("unsquashfs", "-cat", str(pkg.path), "meta/snap.yaml")
    fields = dict(re.findall(r"^(\w+): *['\"]?(.+?)['\"]?$", text, re.M))
    pkg.name, pkg.version = fields.get("name", slugify(pkg.path.name)), fields.get("version", "")
    pkg.classic = fields.get("confinement") == "classic"
    pkg.facts += [("Package", f"{pkg.name} {pkg.version}".strip()), ("Description", fields.get("summary", ""))]
