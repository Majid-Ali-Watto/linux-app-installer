#!/usr/bin/env python3
"""Drives the real window through the main flows. Installs software, so only for throwaway machines:

    LAI_THROWAWAY=1 xvfb-run python3 tests/ui_smoke.py [screenshot folder]     needs sudo without a password
"""
import os
import shutil
import subprocess
import sys
import tempfile
import traceback
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from appinstaller import app, download, history  # noqa: E402
from appinstaller.ui import Adw, GLib, Gtk  # noqa: E402

shots = Path(sys.argv[1]) if len(sys.argv) > 1 else None
folder = Path(tempfile.mkdtemp())
app.downloads_folder = lambda: str(folder)
messages = []  # brief messages the app showed; printed when a check fails
result = {"error": "it did not finish in time"}


class SignIn(urllib.request.BaseHandler):
    """GitHub's shared runners often use up the hourly limit for anonymous API requests."""
    def https_request(self, request):
        if request.host == "api.github.com" and os.environ.get("GITHUB_TOKEN"):
            request.add_unredirected_header("Authorization", f"Bearer {os.environ['GITHUB_TOKEN']}")
        return request


def make_files():
    subprocess.run(["apt-get", "download", "hello", "sl"], cwd=folder, check=True, stdout=subprocess.DEVNULL)
    (folder / "tool/bin").mkdir(parents=True)
    shutil.copy("/usr/bin/true", folder / "tool/bin/smoketool")
    subprocess.run(["tar", "-czf", "smoketool-1.0.tar.gz", "tool"], cwd=folder, check=True)
    (folder / "setup.sh").write_text("#!/bin/sh\necho hi\n")
    (folder / "lock.sh").write_text("#!/bin/sh\n[ -e /tmp/retried ] && exit 0\ntouch /tmp/retried\n"
                                    "echo 'E: Could not get lock /var/lib/dpkg/lock'\nexit 100\n")
    return next(folder.glob("hello*.deb")), next(folder.glob("sl*.deb"))


def widgets(root, kind=Gtk.Widget):
    found, todo = [], [root]
    while todo:
        widget = todo.pop(0)
        if isinstance(widget, kind) and widget.get_mapped():
            found.append(widget)
        child = widget.get_first_child()
        while child:
            todo.append(child)
            child = child.get_next_sibling()
    return found


def flows(window):
    """A generator: each yield lets the interface run for that many milliseconds."""
    hello, sl = make_files()
    show_message, show_problem = window.toast, window.problem
    window.toast = lambda words: (messages.append(str(words)), show_message(words))
    window.problem = lambda words, *more: (messages.append(str(words)), show_problem(words, *more))
    download.opener.add_handler(SignIn())

    def shown():
        return window.nav.get_visible_page()

    def text():
        return "\n".join(w.get_label() for w in widgets(shown(), Gtk.Label))

    def see(words):
        assert words in text(), f"'{words}' is not on the page:\n{text()}\nMessages: {messages}"

    def click(label):
        found = [b for b in widgets(shown(), Gtk.Button) if b.get_label() == label and b.get_sensitive()]
        assert found, f"no button '{label}' on the page:\n{text()}"
        found[0].emit("clicked")

    def settle():
        yield 300
        while window.busy or window.running:
            yield 100
        yield 700

    def shot(name):
        if shots:
            subprocess.run(["import", "-window", "root", shots / f"{name}.png"])

    yield 1200
    shot("home")

    print("a .deb: look inside, wrong checksum, install, remove")
    window.open_text(str(hello))
    yield from settle()
    see("Try it in a sandbox")
    shot("package")
    click("Look Inside")
    yield 900
    shot("inside")
    window.nav.pop()
    yield 600
    entry = [w for w in widgets(shown(), Adw.EntryRow)][0]
    entry.set_text("0" * 64)
    entry.emit("apply")
    yield 600
    see("does NOT match")
    window.open_text(str(hello))
    yield from settle()
    click("Install")
    yield from settle()
    see("Finished")
    shot("finished")
    assert shutil.which("hello")

    print("several files at once, one of them unsuitable")
    window.open_batch([str(sl), str(folder / "smoketool-1.0.tar.gz"), str(folder / "setup.sh")])
    yield from settle()
    see("2 files to install")
    see("Not included")
    shot("batch")
    click("Install All")
    yield from settle()
    see("Finished")
    assert Path("/usr/games/sl").exists() and (Path.home() / ".local/bin/smoketool").exists()
    assert len(history.load()) == 3

    print("a known failure is explained and repaired")
    window.open_text(str(folder / "lock.sh"))
    yield from settle()
    [b for b in widgets(shown(), Gtk.Button) if b.get_label() == "Run" and b.get_sensitive()][-1].emit("clicked")
    yield from settle()
    see("Another program is installing software")
    shot("failure")
    click("Try Again")
    yield from settle()
    see("Finished")

    print("a GitHub link: choose a file, download, checksum")
    window.open_text("https://github.com/BurntSushi/ripgrep")
    yield from settle()
    see("Recommended")
    shot("release")
    click("Download")
    yield from settle()
    yield from settle()
    see("Choose how to install")
    click("Install")
    yield from settle()
    see("Finished")
    assert history.load()[0]["source"]["repo"] == "BurntSushi/ripgrep"

    print("the Installed tab: list, update check, remove with leftovers")
    window.nav.pop_to_tag("home")
    window.stack.set_visible_child_name("installed")
    yield 4000
    see("Installed with this app")
    see("Check for Updates")
    shot("installed")
    settings = Path.home() / ".config/smoketool"
    settings.mkdir(parents=True)
    tab = window.installed
    for name in ("smoketool", "hello"):
        row = next(row for words, row in tab.rows if name in words)
        [b for b in widgets(row, Gtk.Button) if (b.get_tooltip_text() or "").startswith("Remove")][0].emit("clicked")
        yield 500
        dialog = window.get_visible_dialog()
        assert dialog, f"no dialog to remove {name}"
        while not dialog.get_response_enabled("remove"):
            yield 200
        shot(f"remove-{name}")
        dialog.emit("response", "remove")
        dialog.force_close()
        yield from settle()
        see("Finished")
        if name == "smoketool":
            shot("leftovers")
            click("Move to Trash")
            yield 500
            assert not settings.exists()
        window.nav.pop_to_tag("home")
        yield 800
    assert not shutil.which("hello") and not (Path.home() / ".local/opt/smoketool").exists()
    assert len(history.load()) == 2


def main():
    application = app.App()

    def begin(_app):
        steps = flows(application.props.active_window)

        def step():
            try:
                GLib.timeout_add(next(steps), step)
            except StopIteration:
                result.clear()
                application.quit()
            except Exception:
                result["error"] = traceback.format_exc()
                application.quit()
            return False
        GLib.timeout_add(100, step)
        GLib.timeout_add_seconds(100, application.quit)
    application.connect_after("activate", begin)
    application.run([])
    print(result.get("error", "OK"))
    return 1 if result else 0


if __name__ == "__main__":
    if not os.environ.get("LAI_THROWAWAY"):
        sys.exit("This installs and removes real software. Set LAI_THROWAWAY=1 on a machine made for testing.")
    sys.exit(main())
