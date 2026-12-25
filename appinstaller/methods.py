"""Every way to install a package, as plain commands the user can read before running them."""
import os
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

HELPER = [sys.executable, str(Path(__file__).with_name("userinstall.py"))]
APT = ["pkexec", "env", "DEBIAN_FRONTEND=noninteractive", "apt-get", "-o", "DPkg::Lock::Timeout=60",
       "-o", "Dpkg::Use-Pty=0"]
FLATHUB = ["flatpak", "remote-add", "--user", "--if-not-exists", "flathub",
           "https://dl.flathub.org/repo/flathub.flatpakrepo"]
MANAGERS = {
    "apt-get": [*APT, "install", "-y"],
    "dnf": ["pkexec", "dnf", "install", "-y"],
    "zypper": ["pkexec", "zypper", "--non-interactive", "install"],
    "pacman": ["pkexec", "pacman", "-S", "--noconfirm", "--needed"],
}
# tool -> packages that provide it; "" is the name used by every other package manager
TOOLS = {
    "flatpak": {"": ["flatpak"]},
    "snap": {"apt-get": ["snapd"], "dnf": ["snapd"]},
    "alien": {"apt-get": ["alien"], "dnf": ["alien"]},
    "gdebi": {"apt-get": ["gdebi-core"]},
    "bsdtar": {"apt-get": ["libarchive-tools"], "pacman": ["libarchive"], "": ["bsdtar"]},
    "dpkg-deb": {"": ["dpkg"]},
    "docker": {"apt-get": ["docker.io"], "dnf": ["moby-engine"], "": ["docker"]},
    "unzip": {"": ["unzip"]},
    "make": {"apt-get": ["build-essential"], "": ["make", "gcc"]},
    "cmake": {"apt-get": ["cmake", "build-essential"], "": ["cmake", "make", "gcc-c++"]},
    "meson": {"apt-get": ["meson", "build-essential"], "": ["meson", "gcc"]},
    "bwrap": {"": ["bubblewrap"]},
    "gnome-disks": {"": ["gnome-disk-utility"]},
    "qemu-system-x86_64": {"apt-get": ["qemu-system-x86"], "": ["qemu"]},
    "libfuse2": {"apt-get": ["libfuse2t64"], "dnf": ["fuse-libs"], "": ["fuse2"]},
}


@dataclass
class Method:
    title: str
    about: str
    steps: list                                     # commands, run in order until one fails
    needs: tuple = ()                               # tools; missing ones are installed first
    undo: list = field(default_factory=list)        # command that removes it again
    shows: str = ""                                 # plain description, for steps run by our helper
    blocked: str = ""                               # why it cannot be used here
    recommended: bool = False
    action: str = "Install"

    @property
    def root(self):
        return any("pkexec" in step or "--system" in step for step in self.steps)

    @property
    def preview(self):
        return "\n".join(shlex.join(s) for s in self.steps if s[:2] != HELPER) + \
            ("\n" if self.shows and any(s[:2] != HELPER for s in self.steps) else "") + self.shows


def manager():
    return next((m for m in MANAGERS if shutil.which(m)), None)


def libfuse2_package(packages):
    """The package was renamed in Ubuntu 24.04 / Debian 13."""
    from .detect import output
    return packages if output("apt-cache", "show", packages[0]) else ["libfuse2"]


def prepare(methods):
    """Add the install step for missing tools, or say why a method cannot be used; one method is recommended."""
    current = manager()
    for method in methods:
        missing = [t for t in method.needs if t == "libfuse2" or not shutil.which(t)]
        packages = []
        for tool in missing:
            known = TOOLS.get(tool, {})
            found = known.get(current) or known.get("")
            if not current or not found:
                method.blocked = f"Needs {tool}, which is not available on this system."
                break
            packages += libfuse2_package(found) if tool == "libfuse2" and current == "apt-get" else found
        if packages and not method.blocked:
            method.steps = [[*MANAGERS[current], *packages], *method.steps]
            method.about += f" Also installs {', '.join(packages)}."
    usable = [m for m in methods if not m.blocked]
    if usable:
        best = next((m for m in usable if m.recommended), usable[0])
        for method in methods:
            method.recommended = method is best
    return sorted(methods, key=lambda m: (bool(m.blocked), not m.recommended))


def place_files(pkg, kind, title, about, system=False, needs=(), recommended=False):
    """A method that copies files into the app's own directory."""
    flag = ["--system"] if system else []
    where = f"/opt/{pkg.slug}" if system else f"~/.local/opt/{pkg.slug}"
    bin_dir = "/usr/local/bin" if system else "~/.local/bin"
    return Method(title, about, [[*HELPER, "install", kind, str(pkg.path), pkg.slug, *flag]], needs,
                  [*HELPER, "remove", pkg.slug, *flag], recommended=recommended,
                  shows=f"Puts the files in {where}\nAdds a menu entry if it is a desktop app\n"
                        f"Adds a terminal command in {bin_dir}")


@lru_cache
def sandbox_problem():
    """Ubuntu 24.04 and some other systems forbid sandboxes made by normal users."""
    if shutil.which("bwrap") and subprocess.run(["bwrap", "--ro-bind", "/", "/", "--unshare-all", "--proc", "/proc", "true"],
                                                capture_output=True).returncode:
        return "The security settings of this system do not allow sandboxes for normal users."
    return ""


def try_in_sandbox(pkg, kind, needs=()):
    return Method("Try it in a sandbox", "Starts it without installing, and without access to your files. Nothing is "
                  "kept after you close it.", [[*HELPER, "sandbox", kind, str(pkg.path)]], ("bwrap", *needs),
                  blocked=sandbox_problem(), action="Try",
                  shows="It can use: the internet, the screen and the graphics card\n"
                        "It cannot see: your files, your passwords or other programs\n"
                        "On X11, apps can still watch each other's windows")


def for_deb(pkg):
    path, name = str(pkg.path), pkg.name
    flags = {"older": ["--allow-downgrades"], "same": ["--reinstall"]}.get(pkg.order, [])
    action = {"older": "Downgrade", "same": "Reinstall", "newer": "Update"}.get(pkg.order, "Install")
    remove = [*APT, "remove", "-y", name]
    fix = ('dpkg -i "$1" || apt-get install -f -y; '
           '[ "$(dpkg-query -W -f=\'${db:Status-Status}\' "$2")" = installed ]')
    return [
        Method("APT", "Installs it with everything it depends on. It is updated and removed like other system software.",
               [[*APT, "install", "-y", *flags, path]], ("apt-get",), remove, recommended=True, action=action),
        Method("dpkg, then repair", "Installs the file first, then lets APT add what is missing. Useful when APT refuses the file.",
               [["pkexec", "sh", "-c", fix, "sh", path, name]], ("dpkg", "apt-get"), remove, action=action),
        Method("GDebi", "A small installer made for single .deb files; it resolves dependencies itself.",
               [["pkexec", "gdebi", "-n", path]], ("gdebi",), remove, action=action),
        place_files(pkg, "deb", "Only for me, no password",
                    "Unpacks it in your home folder. Works for self-contained apps; dependencies are not installed "
                    "and it does not update itself.", needs=("dpkg-deb",)),
        try_in_sandbox(pkg, "deb", ("dpkg-deb",)),
    ]


def for_rpm(pkg):
    path = str(pkg.path)
    unpacked = place_files(pkg, "rpm", "Only for me, no password",
                           "Unpacks it in your home folder. Works for self-contained apps; dependencies are not installed.",
                           needs=("bsdtar",))
    if manager() in ("dnf", "zypper"):
        command = {"dnf": ["pkexec", "dnf", "install", "-y", path],
                   "zypper": ["pkexec", "zypper", "--non-interactive", "install", "--allow-unsigned-rpm", path]}[manager()]
        undo = ["pkexec", manager(), "remove", "-y", pkg.name]
        return [
            Method(manager().upper(), "Installs it with everything it depends on.", [command], (), undo, recommended=True),
            Method("rpm", "Installs only this file and fails if a dependency is missing.",
                   [["pkexec", "rpm", "-Uvh", path]], ("rpm",), undo),
            unpacked,
        ]
    return [
        Method("Convert with Alien", "Turns the RPM into a package for this system and installs it. Usually fine for "
               "apps, risky for system parts. If a .deb exists, prefer that.",
               [["pkexec", "alien", "--install", path]], ("alien",), recommended=True),
        unpacked,
    ]


def for_appimage(pkg):
    fuse = ("libfuse2",) if pkg.needs_fuse2 else ()
    return [
        place_files(pkg, "appimage", "Add to my apps", "Keeps the AppImage as one file and adds it to your menu.",
                    needs=fuse, recommended=not pkg.needs_fuse2),
        place_files(pkg, "appimage-unpacked", "Unpack and add to my apps",
                    "Works without FUSE and starts faster, but takes more disk space.", recommended=pkg.needs_fuse2),
        place_files(pkg, "appimage-unpacked", "For all users", "Unpacks it in /opt, for every account on this computer.",
                    system=True),
        Method("Run once", "Starts it without installing anything.",
               [["chmod", "u+x", str(pkg.path)], ["env", "APPIMAGE_EXTRACT_AND_RUN=1", str(pkg.path)]], action="Run"),
        try_in_sandbox(pkg, "appimage-unpacked"),
    ]


def for_snap(pkg):
    base, path = ["pkexec", "snap", "install", "--dangerous"], str(pkg.path)
    undo = ["pkexec", "snap", "remove", pkg.name]
    return [
        Method("Snap, sandboxed", "Installs with the normal Snap restrictions. A local file is not signed by the store "
               "and gets no updates.", [[*base, path]], ("snap",), undo, recommended=not pkg.classic),
        Method("Snap, classic", "No sandbox: full access like a normal program. For apps that ask for it, such as code "
               "editors.", [[*base, "--classic", path]], ("snap",), undo, recommended=pkg.classic),
        Method("Snap, developer mode", "Restrictions are only logged. For testing a snap that fails when sandboxed.",
               [[*base, "--devmode", path]], ("snap",), undo),
    ]


def for_flatpak(pkg):
    source = "--from" if pkg.kind == "flatpakref" else "--bundle"
    known = pkg.name != pkg.path.name
    system_hub = ["pkexec", *(a for a in FLATHUB if a != "--user"), ]
    return [
        Method("Only for me", "Installs in your account, without admin rights. Missing runtimes come from Flathub.",
               [FLATHUB, ["flatpak", "install", "--user", "-y", source, str(pkg.path)]], ("flatpak",),
               ["flatpak", "uninstall", "--user", "-y", pkg.name] if known else [], recommended=True),
        Method("For all users", "Installs for every account on this computer.",
               [system_hub, ["pkexec", "flatpak", "install", "--system", "-y", source, str(pkg.path)]], ("flatpak",),
               ["pkexec", "flatpak", "uninstall", "--system", "-y", pkg.name] if known else []),
    ]


def for_archive(pkg):
    needs = ("unzip",) if pkg.path.suffix.lower() == ".zip" else ()
    return [
        place_files(pkg, "archive", "Only for me, no password", "Unpacks it in your home folder and finds its program.",
                    needs=needs, recommended=True),
        place_files(pkg, "archive", "For all users", "Unpacks it in /opt, for every account on this computer.",
                    system=True, needs=needs),
        try_in_sandbox(pkg, "archive", needs),
    ]


def for_source(pkg):
    build = Method("Build from source", "Compiles it on this computer. Development libraries it needs must already be "
                   "installed; the log names any that are missing.",
                   [[*HELPER, "build", str(pkg.path), pkg.slug]], (pkg.build, "make"),
                   [*HELPER, "remove", pkg.slug], recommended=True, action="Build",
                   shows=f"Runs its configure, build and install steps\nPuts the result in ~/.local/opt/{pkg.slug}\n"
                         "Adds its commands in ~/.local/bin")
    ready = for_archive(pkg)[0]
    ready.recommended = False
    ready.title, ready.about = "Use it as it is", "For archives that already hold a ready-made program."
    return [build, ready]


def in_terminal(pkg, *command):
    return [*HELPER, "terminal", str(pkg.path.parent), *command]


def for_program(pkg):
    path = str(pkg.path)
    allow = ["chmod", "u+x", path]
    runs = [
        Method("Run in a terminal", "Best for installers: you can read and answer its questions.",
               [allow, in_terminal(pkg, path)], shows=f"Opens a terminal and runs {path}", action="Run",
               recommended=pkg.kind == "script" or pkg.installer),
        Method("Run in a terminal as administrator", "For installers that must change the system. Asks for your password "
               "in the terminal.", [allow, in_terminal(pkg, "sudo", path)],
               shows=f"Opens a terminal and runs sudo {path}", action="Run"),
        Method("Run here", "Shows the output in this window. Only for installers that ask no questions.",
               [allow, [path]], action="Run"),
    ]
    if pkg.kind == "script":
        return runs
    return [
        place_files(pkg, "binary", "Add as a command, only for me", "For a single ready-to-use program.",
                    recommended=not pkg.installer),
        place_files(pkg, "binary", "Add as a command for all users", "For every account on this computer.", system=True),
        *([] if pkg.installer else [try_in_sandbox(pkg, "binary")]),
        *runs,
    ]


def for_docker(pkg):
    root = [] if os.access("/var/run/docker.sock", os.W_OK) else ["pkexec"]
    return [Method("Load into Docker", "Adds the image to Docker; then start it with docker run.",
                   [[*root, "docker", "load", "-i", str(pkg.path)]], ("docker",), action="Load")]


def for_pacman(pkg):
    return [Method("pacman", "Installs it with its dependencies.",
                   [["pkexec", "pacman", "-U", "--noconfirm", str(pkg.path)]],
                   blocked="" if shutil.which("pacman") else "Only works on Arch Linux and systems based on it.")]


def for_diskimage(pkg):
    path = str(pkg.path)
    methods = [Method("Write to a USB stick", "Opens Disks, where you choose the USB stick to start the computer from. "
                      "Everything on that stick is erased.",
                      [["gnome-disks", f"--restore-disk-image={path}"]], ("gnome-disks",), action="Open",
                      recommended=True)]
    if path.lower().endswith((".iso", ".img")):
        drive = ["-cdrom", path] if path.lower().endswith(".iso") else ["-snapshot", "-hda", path]
        methods.append(Method("Try it in a virtual machine", "Starts it in a window, without changing this computer.",
                              [["qemu-system-x86_64", "-accel", "kvm", "-accel", "tcg", "-m", "4096", *drive]],
                              ("qemu-system-x86_64",), action="Start"))
    return methods


BUILDERS = {
    "deb": for_deb, "rpm": for_rpm, "appimage": for_appimage, "snap": for_snap, "flatpak": for_flatpak,
    "flatpakref": for_flatpak, "archive": for_archive, "source": for_source, "script": for_program,
    "binary": for_program, "docker": for_docker, "pacman": for_pacman, "diskimage": for_diskimage,
}


def methods_for(pkg):
    choices = BUILDERS[pkg.kind](pkg)
    for method in choices:
        method.blocked = pkg.damaged or method.blocked
    return prepare(choices)
