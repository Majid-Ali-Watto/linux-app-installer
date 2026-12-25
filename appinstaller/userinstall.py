#!/usr/bin/env python3
"""Installs what no package manager tracks; each app gets one marked directory, so it can be removed cleanly.

Runs as a child process of the app: userinstall.py <command> ... (see main()).
"""
import argparse
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

MARKER = ".linux-app-installer"
CACHE = Path.home() / ".cache/linux-app-installer"
SYSTEM_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/usr/games:/snap/bin"
SKIP_SUFFIXES = {".so", ".node", ".o", ".a", ".debug", ".ko"}
NOT_THE_PROGRAM = re.compile(r"install|setup|configure|crashpad|sandbox|updater", re.I)
VERSION_TAIL = re.compile(
    r"[-_. ]+(v?\d|(linux|x86|x64|amd64|i[36]86|arm64|armhf|aarch64|setup|installer)(?![a-z])).*", re.I)
ARCHIVE_SUFFIX = re.compile(
    r"\.(appimage|deb|rpm|snap|flatpak(ref)?|run|sh|bin|zip|t[gx]z|tbz2?|(pkg\.)?(tar|cpio)(\.\w+)?)$", re.I)

ROOT_COPY = """set -e
rm -rf -- "$2"; mkdir -p "$(dirname "$2")"; cp -r -- "$1" "$2"
chown -R root:root "$2"; chmod -R u+rwX,go+rX,go-w "$2"
[ -z "$3" ] || install -Dm644 "$3" "$4"
shift 4; mkdir -p /usr/local/bin
for target; do ln -sfn "$target" "/usr/local/bin/${target##*/}"; done
"""


class InstallError(Exception):
    pass


def slugify(filename):
    """'Obsidian-1.5.3-x86_64.AppImage' -> 'obsidian', so a newer download replaces the older one."""
    stem = VERSION_TAIL.sub("", ARCHIVE_SUFFIX.sub("", filename))
    return re.sub(r"[^a-z0-9+]+", "-", stem.lower()).strip("-+") or "app"


def places(system):
    if system:
        return Path("/opt"), Path("/usr/local/share/applications"), Path("/usr/local/bin")
    local = Path.home() / ".local"
    return local / "opt", local / "share/applications", local / "bin"


def clear_old_cache(days=1):
    """Delete unpacked copies left behind by a crash or a power cut."""
    for folder in CACHE.glob("tmp*"):
        if folder.stat().st_mtime < time.time() - days * 86400:
            shutil.rmtree(folder, ignore_errors=True)


def app_dir(slug, system):
    if not re.fullmatch(r"[a-z0-9][a-z0-9+-]*", slug):
        raise InstallError(f"Invalid app name: {slug}")
    return places(system)[0] / slug


def check_free(final):
    if final.exists() and not (final / MARKER).exists():
        raise InstallError(f"{final} already exists and was not made by this app; it was left alone.")


def is_elf(path):
    with open(path, "rb") as f:
        return f.read(4) == b"\x7fELF"


def is_script(path):
    with open(path, "rb") as f:
        return f.read(2) == b"#!"


def resolve_in(root, token):
    """Find the file a package calls `token`, following links as if `root` were /."""
    path = root / token.lstrip("/") if token.startswith("/") else root / "usr/bin" / token
    for _ in range(10):
        if not path.is_symlink():
            break
        link = os.readlink(path)
        path = root / link.lstrip("/") if link.startswith("/") else path.parent / link
    if path.is_file() and path.resolve().is_relative_to(root.resolve()):
        return Path(os.path.normpath(path))
    return next((p for p in sorted(root.rglob(Path(token).name)) if p.is_file() and not p.is_symlink()), None)


def guess_program(tree, slug):
    best, best_score = None, None
    for path in tree.rglob("*"):
        if not path.is_file() or not path.resolve().is_relative_to(tree.resolve()):
            continue
        name = path.name.lower()
        if path.suffix in SKIP_SUFFIXES or ".so." in name or NOT_THE_PROGRAM.search(name):
            continue
        near_top = path.parent == tree or path.parent.name == "bin"
        elf = is_elf(path)
        if not elf and not (near_top and os.access(path, os.X_OK) and is_script(path)):
            continue
        related = name.startswith(slug) or (len(name) > 1 and slug.startswith(path.stem.lower()))
        score = (name == slug, related, near_top, elf, -len(path.parts), path.stat().st_size)
        if best is None or score > best_score:
            best, best_score = path, score
    return best


def find_desktop(root):
    for path in sorted(root.rglob("*.desktop"), key=lambda p: (len(p.parts), p.name)):
        if path.is_file():
            text = path.read_text(errors="replace")
            if re.search(r"^Exec=", text, re.M) and not re.search(r"^NoDisplay=true", text, re.M | re.I):
                return text
    return None


def desktop_value(text, key):
    match = re.search(rf"^{key}\s*=\s*(.+)$", text or "", re.M)
    return match.group(1).strip() if match else ""


def program_index(tokens):
    """Position of the program in an Exec line, after any `env NAME=value` prefix."""
    return next((i for i, t in enumerate(tokens) if t != "env" and not re.match(r"\w+=", t)), 0)


def split_exec(value):
    try:
        return shlex.split(value)
    except ValueError:
        return value.split()


def find_icon(root, name, slug):
    inside = root.resolve()  # a link could point at any file of the user
    images = [p for p in root.rglob("*") if p.suffix.lower() in (".png", ".svg", ".xpm") and p.is_file()
              and p.resolve().is_relative_to(inside)]
    wanted = re.sub(r"\.(png|svg|xpm)$", "", Path(name).name) if name else ""
    exact = [p for p in images if wanted and p.stem == wanted]
    if exact:
        return max(exact, key=lambda p: (p.suffix == ".svg", p.stat().st_size))
    own = root / ".DirIcon"
    if own.is_file() and own.resolve().is_relative_to(inside):
        return own
    guesses = [p for p in images if p.stem.lower().startswith(slug)
               or p.stem.lower() in ("icon", "logo", "app_icon", "default128", "default256")]
    return max(guesses, key=lambda p: (p.stem.lower().startswith(slug), p.stat().st_size), default=None)


def icon_suffix(path):
    if path.suffix.lower() in (".png", ".svg", ".xpm"):
        return path.suffix.lower()
    return ".png" if path.read_bytes()[:4] == b"\x89PNG" else ".svg"


def quote_exec(token):
    if re.fullmatch(r"[\w@%+=:,./-]+", token):
        return token
    return '"' + re.sub(r'(["`$\\])', r"\\\1", token) + '"'


def desktop_text(original, name, program, icon):
    """The app's own menu entry pointed at its new location, or a minimal one."""
    if not original:
        original = f"[Desktop Entry]\nType=Application\nName={name}\nExec=app\nIcon=app\n"
    program = str(program).replace("%", "%%")
    lines = []
    for line in original.splitlines():
        key, _, value = line.partition("=")
        key = key.strip()
        if key in ("TryExec", "DBusActivatable", "Path"):
            continue
        if key == "Exec":
            tokens = split_exec(value) or ["app"]
            tokens[program_index(tokens)] = program
            line = "Exec=" + " ".join(quote_exec(t) for t in tokens)
        elif key == "Icon":
            line = f"Icon={icon}" if icon else line
        lines.append(line)
    return "\n".join(lines) + "\n"


def flatten(tree):
    """Skip wrapper directories: app-1.2/<files> -> <files>."""
    while True:
        entries = [p for p in tree.iterdir() if p.name != "__MACOSX"]
        if len(entries) != 1 or not entries[0].is_dir() or entries[0].is_symlink() or entries[0].name == "bin":
            return tree
        tree = entries[0]


def unpack(kind, file, into):
    into.mkdir(parents=True)
    if kind == "deb":
        command = ["dpkg-deb", "-x", file, into]
    elif kind == "rpm":
        command = ["bsdtar", "-xf", file, "-C", into]
    elif file.suffix.lower() == ".zip":
        command = ["unzip", "-q", file, "-d", into]
    else:
        command = ["tar", "-xf", file, "-C", into, "--no-same-owner"]
    print("Unpacking", file.name)
    subprocess.run(command, check=True)


def unpack_appimage(appimage, workdir):
    print("Unpacking", appimage.name)
    done = subprocess.run([appimage, "--appimage-extract"], cwd=workdir, stdout=subprocess.DEVNULL)
    root = workdir / "squashfs-root"
    return root if done.returncode == 0 and root.is_dir() else None


def programs_beside(program):
    return [p for p in sorted(program.parent.iterdir()) if p.is_file() and os.access(p, os.X_OK)]


def install(kind, file, slug, system):
    final = app_dir(slug, system)
    check_free(final)
    CACHE.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=CACHE, ignore_cleanup_errors=True) as tmp:
        tmp = Path(tmp)
        tree, lookup, original = tmp / slug, None, None
        if kind in ("appimage", "binary"):
            tree.mkdir()
            program = tree / slug
            shutil.copyfile(file, program)
            program.chmod(0o755)
            if kind == "appimage":
                lookup = unpack_appimage(program, tmp)
        elif kind == "appimage-unpacked":
            copy = tmp / "app.AppImage"
            shutil.copyfile(file, copy)
            copy.chmod(0o755)
            root = unpack_appimage(copy, tmp)
            if not root:
                raise InstallError("This AppImage cannot be unpacked; try the menu entry method.")
            copy.unlink()
            tree = lookup = root
            program = tree / "AppRun"
        else:
            unpack(kind, file, tree)
            tree = lookup = flatten(tree) if kind == "archive" else tree
            program = None

        if lookup:
            original = find_desktop(lookup)
        if program is None:
            tokens = split_exec(desktop_value(original, "Exec")) if original else []
            program = resolve_in(tree, tokens[program_index(tokens)]) if tokens else None
            program = program or guess_program(tree, slug)
            if program is None:
                raise InstallError("No program was found inside, so nothing was installed.")
            program.chmod(program.stat().st_mode | 0o755)

        icon = find_icon(lookup, desktop_value(original, "Icon"), slug) if lookup else None
        final_icon = None
        if icon:
            final_icon = final / f"app-icon{icon_suffix(icon)}"
            shutil.copyfile(icon, tmp / "icon")
            os.replace(tmp / "icon", tree / final_icon.name)  # replaces a planted link instead of writing through it
        in_menu = bool(original or icon or kind.startswith("appimage"))
        if program.name == "AppRun":
            links = [slug]
            if not (tree / slug).exists():
                (tree / slug).symlink_to("AppRun")
            else:
                links = []
        elif program.parent.name == "bin" and not in_menu:
            links = [str(p.relative_to(tree)) for p in programs_beside(program)]
        else:
            links = [str(program.relative_to(tree))]

        entry = desktop_text(original, slug.replace("-", " ").title(),
                             final / program.relative_to(tree), final_icon) if in_menu else None
        (tree / MARKER).unlink(missing_ok=True)
        (tree / MARKER).touch()
        place(tree, final, slug, system, entry, [final / link for link in links], tmp)
    print(f"Installed in {final}")


def place(tree, final, slug, system, entry, targets, tmp):
    _, menu, bin_dir = places(system)
    menu_file = menu / f"lai-{slug}.desktop"
    targets = [t for t in targets if link_is_free(bin_dir / t.name, final, slug)]
    if system:
        source = tmp / "entry.desktop"
        if entry:
            source.write_text(entry)
        subprocess.run(["pkexec", "sh", "-c", ROOT_COPY, "sh", tree, final, source if entry else "", menu_file,
                        *targets], check=True)
    else:
        if tree != final:
            shutil.rmtree(final, ignore_errors=True)
            final.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(tree, final)
        if entry:
            menu.mkdir(parents=True, exist_ok=True)
            menu_file.write_text(entry)
            refresh_menu(menu)
        bin_dir.mkdir(parents=True, exist_ok=True)
        for target in targets:
            (bin_dir / target.name).unlink(missing_ok=True)
            (bin_dir / target.name).symlink_to(target)
    if entry:
        print("Added to the applications menu")
    if targets:
        print("Terminal command:", ", ".join(t.name for t in targets))
        if str(bin_dir) not in os.environ.get("PATH", "").split(":"):
            print(f"Note: {bin_dir} is not in your PATH yet; log out and in, or add it.")


def points_into(link, final):
    return link.is_symlink() and Path(os.readlink(link)).is_relative_to(final)


def link_is_free(link, final, slug):
    if points_into(link, final):
        return True
    if link.exists() or link.is_symlink():
        print(f"Kept the existing {link}; no terminal command was added for it.")
        return False
    hidden = shutil.which(link.name, path=SYSTEM_PATH)
    if hidden and link.name != slug:  # only the app itself may come before a system command, not what it carries along
        print(f"No terminal command {link.name} was added, because it would hide {hidden}.")
        return False
    if hidden:
        print(f"Note: {link.name} in a terminal now runs this app instead of {hidden}.")
    return True


def refresh_menu(menu):
    if shutil.which("update-desktop-database"):
        subprocess.run(["update-desktop-database", "-q", menu])


def build(file, slug):
    """Compile a source archive with its own build system, into the app's own directory."""
    final = app_dir(slug, False)
    check_free(final)
    CACHE.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=CACHE, ignore_cleanup_errors=True) as tmp:
        unpack("archive", file, Path(tmp) / "src")
        src = flatten(Path(tmp) / "src")
        make = ["make", f"-j{os.cpu_count() or 1}"]
        if (src / "configure").exists():
            steps, last = [["sh", "./configure", f"--prefix={final}"], make], ["make", "install"]
        elif (src / "meson.build").exists():
            steps = [["meson", "setup", "_build", f"--prefix={final}"], ["meson", "compile", "-C", "_build"]]
            last = ["meson", "install", "-C", "_build"]
        elif (src / "CMakeLists.txt").exists():
            steps = [["cmake", "-B", "_build", "-DCMAKE_BUILD_TYPE=Release", f"-DCMAKE_INSTALL_PREFIX={final}"],
                     ["cmake", "--build", "_build", "--parallel"]]
            last = ["cmake", "--install", "_build"]
        else:
            steps, last = [make], ["make", "install", f"PREFIX={final}", f"prefix={final}"]
        for step in steps:
            print("$", shlex.join(step))
            subprocess.run(step, cwd=src, check=True)
        shutil.rmtree(final, ignore_errors=True)
        final.mkdir(parents=True)
        (final / MARKER).touch()
        print("$", shlex.join(last))
        subprocess.run(last, cwd=src, check=True)
        if len(list(final.iterdir())) == 1:
            shutil.rmtree(final)
            raise InstallError("The build finished, but its install step put nothing in the app directory.")
        original = find_desktop(final)
        entry = None
        if original:
            tokens = split_exec(desktop_value(original, "Exec"))
            program = resolve_in(final, tokens[program_index(tokens)]) or guess_program(final, slug)
            icon = find_icon(final, desktop_value(original, "Icon"), slug)
            entry = desktop_text(original, slug, program, icon) if program else None
        targets = programs_beside(final / "bin" / "x") if (final / "bin").is_dir() else []
        place(final, final, slug, False, entry, targets, Path(tmp))
    print(f"Installed in {final}")


def remove(slug, system):
    final = app_dir(slug, system)
    _, menu, bin_dir = places(system)
    if not (final / MARKER).exists():
        raise InstallError(f"{final} is not there or was not made by this app.")
    links = [p for p in bin_dir.iterdir() if points_into(p, final)] if bin_dir.is_dir() else []
    menu_file = menu / f"lai-{slug}.desktop"
    if system:
        subprocess.run(["pkexec", "rm", "-rf", "--", final, menu_file, *links], check=True)
    else:
        shutil.rmtree(final)
        for path in (menu_file, *links):
            path.unlink(missing_ok=True)
        refresh_menu(menu)
    print(f"Removed {final}")


def sandbox(kind, file):
    """Run a program that sees the system read-only, an empty home folder and nothing else of the user's."""
    CACHE.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=CACHE, ignore_cleanup_errors=True) as tmp:
        tmp = Path(tmp)
        tree = tmp / "app"
        if kind in ("binary", "appimage-unpacked"):
            tree.mkdir()
            program = tree / "program"
            shutil.copyfile(file, program)
            program.chmod(0o755)
        else:
            unpack(kind, file, tree)
            tree = flatten(tree) if kind == "archive" else tree
            original = find_desktop(tree)
            tokens = split_exec(desktop_value(original, "Exec")) if original else []
            program = (resolve_in(tree, tokens[program_index(tokens)]) if tokens else None) or \
                guess_program(tree, slugify(file.name))
            if program is None:
                raise InstallError("No program was found inside.")
            program.chmod(program.stat().st_mode | 0o755)
        command = sandbox_command(tree, program.relative_to(tree))
        print("Started in the sandbox. Close the app, or press Stop here, when you are done.")
        return subprocess.run(command).returncode


def sandbox_command(tree, program):
    env, home = os.environ, str(Path.home())
    runtime = env.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    command = ["bwrap", "--unshare-all", "--share-net", "--die-with-parent", "--new-session", "--clearenv",
               "--ro-bind", "/usr", "/usr", "--ro-bind", "/etc", "/etc", "--proc", "/proc", "--dev", "/dev",
               "--tmpfs", "/tmp", "--tmpfs", "/run", "--perms", "0700", "--dir", runtime, "--dir", home,
               "--dev-bind-try", "/dev/dri", "/dev/dri", "--ro-bind-try", "/sys/dev/char", "/sys/dev/char",
               "--ro-bind-try", "/sys/devices", "/sys/devices",
               "--ro-bind-try", "/run/systemd/resolve", "/run/systemd/resolve"]
    for name in ("/bin", "/sbin", "/lib", "/lib64"):
        command += ["--symlink", os.readlink(name), name] if os.path.islink(name) else ["--ro-bind-try", name, name]
    # packages look for their files in /opt; a link could point at the user's home folder
    if (tree / "opt").is_dir() and not (tree / "opt").is_symlink():
        command += ["--ro-bind", tree / "opt", "/opt"]
    passed = {"HOME": home, "XDG_RUNTIME_DIR": runtime, "PATH": "/usr/bin:/bin", "APPIMAGE_EXTRACT_AND_RUN": "1",
              "LANG": env.get("LANG", "C.UTF-8"), "ELECTRON_OZONE_PLATFORM_HINT": "auto"}
    if env.get("WAYLAND_DISPLAY"):
        socket = os.path.join(runtime, env["WAYLAND_DISPLAY"])
        command += ["--ro-bind-try", socket, socket]
        passed["WAYLAND_DISPLAY"] = env["WAYLAND_DISPLAY"]
    if env.get("DISPLAY"):
        command += ["--ro-bind-try", "/tmp/.X11-unix", "/tmp/.X11-unix"]
        passed["DISPLAY"] = env["DISPLAY"]
        if env.get("XAUTHORITY"):
            command += ["--ro-bind-try", env["XAUTHORITY"], "/run/xauthority"]
            passed["XAUTHORITY"] = "/run/xauthority"
    for name, value in passed.items():
        command += ["--setenv", name, value]
    return [*command, "--ro-bind", tree, "/app", "--chdir", home, "--", Path("/app") / program]


IN_TERMINAL = """status=130
trap 'echo $status > "$0.tmp"; mv "$0.tmp" "$0"' EXIT
trap 'exit 130' HUP INT TERM
cd "$1"; shift
"$@"; status=$?
printf '\\n[Finished with exit code %s. Press Enter to close]' "$status"; read -r _
"""


def terminal(cwd, command):
    """Run in the user's terminal, so prompts can be answered, and wait for the real exit code."""
    emulators = (["xdg-terminal-exec"], ["ptyxis", "--"], ["gnome-terminal", "--"], ["kgx", "--"], ["konsole", "-e"],
                 ["xfce4-terminal", "-x"], ["x-terminal-emulator", "-e"], ["xterm", "-e"])
    emulator = next((e for e in emulators if shutil.which(e[0])), None)
    if not emulator:
        raise InstallError("No terminal program was found.")
    with tempfile.TemporaryDirectory() as tmp:
        status = Path(tmp) / "status"
        print("Continue in the terminal window that just opened")
        opened = subprocess.Popen([*emulator, "sh", "-c", IN_TERMINAL, status, cwd, *command])
        while not status.exists():
            if opened.poll():
                raise InstallError("The terminal could not be opened.")
            time.sleep(0.3)
        return int(status.read_text())


def stop(*_):
    """Leave through the usual cleanup when the app cancels us, so no unpacked copy stays behind."""
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    sys.exit(143)


def main():
    signal.signal(signal.SIGTERM, stop)
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    p = commands.add_parser("install")
    p.add_argument("kind", choices=["appimage", "appimage-unpacked", "binary", "archive", "deb", "rpm"])
    p.add_argument("file", type=Path)
    p.add_argument("slug")
    p.add_argument("--system", action="store_true")
    p = commands.add_parser("build")
    p.add_argument("file", type=Path)
    p.add_argument("slug")
    p = commands.add_parser("remove")
    p.add_argument("slug")
    p.add_argument("--system", action="store_true")
    p = commands.add_parser("sandbox")
    p.add_argument("kind", choices=["appimage-unpacked", "binary", "archive", "deb"])
    p.add_argument("file", type=Path)
    p = commands.add_parser("terminal")
    p.add_argument("cwd")
    p.add_argument("argv", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    sys.stdout.reconfigure(line_buffering=True)
    try:
        if args.command == "install":
            install(args.kind, args.file, args.slug, args.system)
        elif args.command == "build":
            build(args.file, args.slug)
        elif args.command == "remove":
            remove(args.slug, args.system)
        elif args.command == "sandbox":
            return sandbox(args.kind, args.file)
        else:
            return terminal(args.cwd, args.argv)
    except InstallError as error:
        print(error)
        return 1
    except subprocess.CalledProcessError as error:
        print(f"{Path(str(error.cmd[0])).name} failed with exit code {error.returncode}")
        return error.returncode if error.returncode > 0 else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
