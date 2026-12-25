#!/usr/bin/env python3
"""Really installs, checks and removes software with the app's own commands. Only for throwaway machines.

    LAI_THROWAWAY=1 python3 tests/real_installs.py deb rpm snap ...     needs sudo without a password
"""
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from appinstaller import apps, detect, failures, methods  # noqa: E402

FLATPAK_APP = "org.gnome.Chess"
ALPINE = "https://dl-cdn.alpinelinux.org/alpine/v3.21/releases/x86_64/alpine-virt-3.21.3-x86_64.iso"


def run(*command, **options):
    print("$", *command, flush=True)
    return subprocess.run([str(c) for c in command], check=True, **options)


def choose(path, title):
    pkg = detect.inspect(path)
    method = next(m for m in methods.methods_for(pkg) if m.title == title)
    assert not method.blocked, method.blocked
    return pkg, method


def cycle(path, title, works):
    """Install with one method, check that it works, remove it, check that it is gone."""
    print(f"\n== {path.name}: {title}", flush=True)
    _pkg, method = choose(path, title)
    for step in method.steps:
        run(*step)
    works()
    if method.undo:
        source = apps.target(method.undo)
        assert apps.is_installed(*source), source
        run(*method.undo)
        assert not apps.is_installed(*source), source


def command(name, *args):
    folders = f"{Path.home()}/.local/bin:/usr/local/bin:/snap/bin:{os.environ['PATH']}"
    return lambda: run(shutil.which(name, path=folders), *args)


def fetch(url, folder):
    path = folder / url.rsplit("/", 1)[-1]
    urllib.request.urlretrieve(url, path)
    return path


def demo_rpm(folder):
    (folder / "demo.spec").write_text(
        "Name: lai-demo\nVersion: 1.0\nRelease: 1\nSummary: Demo\nLicense: MIT\nBuildArch: noarch\n%description\nDemo\n"
        "%install\nmkdir -p %{buildroot}/usr/bin\nprintf '#!/bin/sh\\necho demo works\\n' > %{buildroot}/usr/bin/lai-demo\n"
        "chmod 755 %{buildroot}/usr/bin/lai-demo\n%files\n/usr/bin/lai-demo\n")
    run("rpmbuild", "-bb", "--define", f"_topdir {folder}", folder / "demo.spec", stdout=subprocess.DEVNULL)
    return next(folder.glob("RPMS/*/*.rpm"))


def deb(folder):
    run("apt-get", "download", "hello", cwd=folder)
    path = next(folder.glob("hello*.deb"))
    for title in ("APT", "dpkg, then repair", "GDebi", "Only for me, no password"):
        cycle(path, title, command("hello"))


def rpm(folder):
    path = demo_rpm(folder)
    works = command("lai-demo")
    if methods.manager() == "apt-get":
        cycle(path, "Convert with Alien", works)
        run("sudo", "apt-get", "remove", "-y", "lai-demo")
    else:
        cycle(path, methods.manager().upper(), works)
        unsigned = subprocess.run(["rpm", "-U", "--test", path], capture_output=True, text=True).stderr
        if "no signature" in unsigned:  # Fedora 45 and newer refuse it, so the app must explain why
            assert "not signed" in failures.explain(unsigned).message
        else:
            cycle(path, "rpm", works)
    cycle(path, "Only for me, no password", works)


def appimage(folder):
    path = fetch("https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage", folder)
    for title in ("Unpack and add to my apps", "For all users"):
        cycle(path, title, command("appimagetool", "--version"))
    _pkg, method = choose(path, "Add to my apps")
    run(*method.steps[-1])  # starting it needs FUSE, which containers do not have
    run(*method.undo)


def archive(folder):
    path = fetch("https://github.com/BurntSushi/ripgrep/releases/download/14.1.1/"
                 "ripgrep-14.1.1-x86_64-unknown-linux-musl.tar.gz", folder)
    for title in ("Only for me, no password", "For all users"):
        cycle(path, title, command("rg", "--version"))


def snap(folder):
    run("snap", "download", "hello-world", cwd=folder)
    path = next(folder.glob("*.snap"))
    for title in ("Snap, sandboxed", "Snap, developer mode"):
        cycle(path, title, command("hello-world"))


def flatpak(folder):
    path = folder / "app.flatpakref"
    urllib.request.urlretrieve(f"https://dl.flathub.org/repo/appstream/{FLATPAK_APP}.flatpakref", path)
    bundle = folder / "app.flatpak"

    def works():
        run("flatpak", "info", "--user", FLATPAK_APP)
        assert apps.launcher("flatpak-user", FLATPAK_APP), "no menu entry"
        run("flatpak", "build-bundle", Path.home() / ".local/share/flatpak/repo", bundle, FLATPAK_APP, "stable")
    cycle(path, "Only for me", works)
    cycle(bundle, "Only for me", lambda: run("flatpak", "info", "--user", FLATPAK_APP))


def docker(folder):
    path = folder / "image.tar"
    run("docker", "pull", "-q", "hello-world")
    run("docker", "save", "-o", path, "hello-world")
    run("docker", "rmi", "-f", "hello-world")
    cycle(path, "Load into Docker", lambda: run("docker", "run", "--rm", "--pull", "never", "hello-world"))


def disk(folder):
    """Both methods open a window, so this only checks that they start and stay open."""
    path = fetch(ALPINE, folder)
    for title in ("Try it in a virtual machine", "Write to a USB stick"):
        print(f"\n== {path.name}: {title}", flush=True)
        _pkg, method = choose(path, title)
        for step in method.steps[:-1]:
            run(*step)
        print("$", *method.steps[-1], flush=True)
        window = subprocess.Popen(method.steps[-1])
        time.sleep(15)
        assert window.poll() is None, f"it closed with exit code {window.returncode}"
        window.terminate()


CHECKS = {f.__name__: f for f in (deb, rpm, appimage, archive, snap, flatpak, docker, disk)}

if __name__ == "__main__":
    if not os.environ.get("LAI_THROWAWAY"):
        sys.exit("This installs and removes real software. Set LAI_THROWAWAY=1 on a machine made for testing.")
    for name in sys.argv[1:]:
        with tempfile.TemporaryDirectory() as tmp:
            CHECKS[name](Path(tmp))
        print(f"\nOK: {name}", flush=True)
