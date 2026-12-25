"""The window: choose a file or search a name, pick a method, watch it run, remove it later."""
import os
import re
import shlex
import signal
import subprocess
import threading
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

from . import VERSION, detect, history, methods, stores  # noqa: E402

APP_ID = "org.linuxappinstaller.App"
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
CSS = """
.drop-zone { border: 2px dashed alpha(currentColor, 0.25); border-radius: 18px; padding: 36px 24px; }
.drop-zone:drop(active) { border-color: @accent_color; background: alpha(@accent_bg_color, 0.12); }
.recommended { background: alpha(@success_bg_color, 0.2); color: @success_color;
               border-radius: 99px; padding: 2px 10px; font-size: 0.8em; font-weight: bold; }
.command { font-family: monospace; font-size: 0.9em; padding: 12px; }
.log { font-size: 0.9em; }
"""


def esc(text):
    return GLib.markup_escape_text(str(text))


def in_background(work, done):
    """Run work() in a thread, then done(result, error) in the interface."""
    def run():
        try:
            result, error = work(), None
        except Exception as problem:  # shown to the user by done()
            result, error = None, problem
        GLib.idle_add(done, result, error)
    threading.Thread(target=run, daemon=True).start()


def clamp(child, top=24):
    box = Adw.Clamp(child=child, maximum_size=720, margin_top=top, margin_bottom=24, margin_start=16, margin_end=16)
    return Gtk.ScrolledWindow(child=box, hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)


def page(title, content, header=None):
    view = Adw.ToolbarView(content=content)
    view.add_top_bar(header or Adw.HeaderBar())
    return Adw.NavigationPage(title=title, child=view)


class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Linux App Installer", default_width=760, default_height=720)
        self.running = None
        self.busy = False
        self.nav = Adw.NavigationView()
        self.toasts = Adw.ToastOverlay(child=self.nav)
        self.set_content(self.toasts)
        self.nav.add(self.home())
        self.connect("close-request", self.on_close)

    def toast(self, text):
        self.toasts.add_toast(Adw.Toast(title=esc(text), timeout=5))

    def on_close(self, _window):
        if self.running:
            self.toast("Wait for the running task to finish, or cancel it, before closing.")
        return bool(self.running)

    # Home

    def home(self):
        self.stack = Adw.ViewStack()
        self.stack.add_titled_with_icon(self.install_tab(), "install", "Install", "folder-download-symbolic")
        self.stack.add_titled_with_icon(self.installed_tab(), "installed", "Installed", "view-list-symbolic")
        header = Adw.HeaderBar(title_widget=Adw.ViewSwitcher(stack=self.stack, policy=Adw.ViewSwitcherPolicy.WIDE))
        about = Gtk.Button(icon_name="help-about-symbolic", tooltip_text="About")
        about.connect("clicked", lambda _b: Adw.AboutDialog(
            application_name="Linux App Installer", application_icon=APP_ID, version=VERSION,
            comments="Install any Linux package file, and choose how.").present(self))
        header.pack_end(about)
        home = page("Linux App Installer", self.stack, header)
        home.set_tag("home")
        return home

    def install_tab(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24)
        zone = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, css_classes=["drop-zone"])
        zone.append(Gtk.Image(icon_name="package-x-generic-symbolic", pixel_size=64, css_classes=["dim-label"]))
        zone.append(Gtk.Label(label="Drop a downloaded file here", css_classes=["title-2"], wrap=True))
        zone.append(Gtk.Label(label=".deb · .rpm · AppImage · Snap · Flatpak · .tar.gz · .zip · .run · .sh · .iso",
                              css_classes=["dim-label"], wrap=True, justify=Gtk.Justification.CENTER))
        browse = Gtk.Button(label="Choose a File…", halign=Gtk.Align.CENTER, margin_top=6,
                            css_classes=["pill", "suggested-action"])
        browse.connect("clicked", self.on_browse)
        zone.append(browse)
        drop = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        drop.connect("drop", self.on_drop)
        zone.add_controller(drop)
        box.append(zone)

        group = Adw.PreferencesGroup(title="Or type it")
        self.entry = Adw.EntryRow(title="File path or app name, e.g. ~/Downloads/app.deb or vlc")
        self.go = Gtk.Button(icon_name="go-next-symbolic", tooltip_text="Continue", valign=Gtk.Align.CENTER,
                             css_classes=["flat"])
        self.go.connect("clicked", lambda _b: self.open_text(self.entry.get_text()))
        self.entry.connect("entry-activated", lambda e: self.open_text(e.get_text()))
        self.entry.add_suffix(self.go)
        group.add(self.entry)
        box.append(group)
        self.spinner = Gtk.Spinner(visible=False, spinning=True, height_request=32)
        box.append(self.spinner)
        return clamp(box)

    def on_browse(self, _button):
        def chosen(dialog, result):
            try:
                self.open_path(dialog.open_finish(result).get_path())
            except GLib.Error:
                pass  # closed without choosing
        dialog = Gtk.FileDialog(title="Choose a package, program or archive")
        downloads = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DOWNLOAD)
        if downloads:
            dialog.set_initial_folder(Gio.File.new_for_path(downloads))
        dialog.open(self, None, chosen)

    def on_drop(self, _target, files, _x, _y):
        paths = [f.get_path() for f in files.get_files() if f.get_path()]
        if paths:
            self.open_path(paths[0])
        return bool(paths)

    def open_text(self, text):
        text = text.strip().strip("'\"")
        if not text:
            return
        if text.startswith("file://"):
            text = Gio.File.new_for_uri(text).get_path() or text
        if "/" in text or Path(text).is_file():
            self.open_path(text)
        else:
            self.wait_for(lambda: stores.search(text), lambda found: self.show_matches(text, found))

    def open_path(self, path):
        def look():
            pkg = detect.inspect(path)
            return pkg, methods.methods_for(pkg)
        self.wait_for(look, lambda found: self.show_package(*found))

    def wait_for(self, work, show):
        if self.busy or self.running:
            self.toast("Still working on the previous request.")
            return
        self.busy = True
        self.nav.pop_to_tag("home")
        self.stack.set_visible_child_name("install")

        def done(result, error):
            self.busy = False
            self.spinner.set_visible(False)
            self.go.set_sensitive(True)
            if error:
                self.toast(error)
            else:
                show(result)
        self.spinner.set_visible(True)
        self.go.set_sensitive(False)
        in_background(work, done)

    # Choosing a method

    def show_package(self, pkg, choices):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24)
        for warning in pkg.warnings:
            row = Gtk.Box(spacing=12, css_classes=["card"])
            row.append(Gtk.Image(icon_name="dialog-warning-symbolic", css_classes=["warning"], margin_start=14))
            row.append(Gtk.Label(label=warning, wrap=True, xalign=0, hexpand=True, margin_top=12, margin_bottom=12,
                                 margin_end=14))
            box.append(row)
        box.append(self.method_group("Choose how to install", pkg.name, choices))
        details = Adw.PreferencesGroup(title="Details")
        for label, value in pkg.facts:
            if value:
                details.add(Adw.ActionRow(title=label, subtitle=esc(value), subtitle_selectable=True,
                                          css_classes=["property"]))
        if pkg.kind == "script":
            read = Gtk.Button(label="Read the Script", halign=Gtk.Align.START)
            read.connect("clicked", self.on_read, pkg.path)
            box.append(read)
        box.append(details)
        self.nav.push(page(pkg.name, clamp(box)))

    def on_read(self, _button, path):
        editor = Gio.AppInfo.get_default_for_type("text/plain", False)
        if editor:
            editor.launch([Gio.File.new_for_path(str(path))], None)
        else:
            self.toast("No text editor was found.")

    def show_matches(self, term, choices):
        if not choices:
            self.toast(f"No app named “{term}” in the software sources of this system.")
            return
        self.nav.push(page(term, clamp(self.method_group(f"Sources for “{term}”", None, choices))))

    def method_group(self, title, name, choices):
        group = Adw.PreferencesGroup(title=esc(title), description="Open a row to see exactly what it will do.")
        for method in choices:
            row = Adw.ExpanderRow(title=esc(method.title), subtitle=esc(method.blocked or method.about))
            end = Gtk.Box(spacing=10)
            if method.recommended:
                end.append(Gtk.Label(label="Recommended", valign=Gtk.Align.CENTER, css_classes=["recommended"]))
            button = Gtk.Button(label=method.action, valign=Gtk.Align.CENTER, sensitive=not method.blocked,
                                css_classes=["suggested-action"] if method.recommended else [])
            button.connect("clicked", lambda _b, m=method: self.run(
                f"{m.action}: {name or m.title}", m.steps, m.root,
                lambda m=m: history.add(name or m.title, m), m.action))
            end.append(button)
            row.add_suffix(end)
            row.add_row(Gtk.Label(label=method.preview, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, xalign=0, selectable=True,
                                  css_classes=["command"]))
            group.add(row)
        return group

    # Running

    def run(self, title, steps, root, on_success, action):
        if self.running:
            return
        log = Gtk.TextView(editable=False, monospace=True, cursor_visible=False, wrap_mode=Gtk.WrapMode.WORD_CHAR,
                           left_margin=12, right_margin=12, top_margin=12, bottom_margin=12, css_classes=["log"])
        scroll = Gtk.ScrolledWindow(child=log, vexpand=True, css_classes=["card"])
        state = Gtk.Box(spacing=12)
        spinner = Gtk.Spinner(spinning=True)
        icon = Gtk.Image(visible=False, pixel_size=24)
        status = Gtk.Label(label="Working… enter your password if asked." if root else "Working…",
                           wrap=True, xalign=0, hexpand=True, css_classes=["heading"])
        button = Gtk.Button(label="Cancel", valign=Gtk.Align.CENTER, visible=not root)
        for widget in (spinner, icon, status, button):
            state.append(widget)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16, margin_top=16, margin_bottom=16,
                      margin_start=16, margin_end=16)
        box.append(state)
        box.append(scroll)
        view = page(title, box)
        view.set_can_pop(False)
        self.nav.push(view)
        self.running = run = {"process": None, "cancelled": False}

        def write(text):
            buffer = log.get_buffer()
            buffer.insert(buffer.get_end_iter(), ANSI.sub("", text))
            adjustment = scroll.get_vadjustment()
            GLib.idle_add(lambda: adjustment.set_value(adjustment.get_upper()) and False)

        def work():
            for step in steps:
                if step[:2] != methods.HELPER:
                    GLib.idle_add(write, f"$ {shlex.join(step)}\n")
                process = subprocess.Popen(step, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                           stderr=subprocess.STDOUT, text=True, errors="replace", bufsize=1,
                                           start_new_session=True, cwd=Path.home())
                run["process"] = process
                if run["cancelled"]:
                    cancel()
                for line in process.stdout:
                    GLib.idle_add(write, line)
                if process.wait():
                    return process.returncode, step
            return 0, None

        def cancel(_button=None):
            run["cancelled"] = True
            if run["process"] and run["process"].poll() is None:
                os.killpg(run["process"].pid, signal.SIGTERM)

        def done(result, error):
            code, step = result or (1, None)
            self.running = None
            view.set_can_pop(True)
            spinner.set_visible(False)
            icon.set_visible(True)
            button.disconnect(handler)
            button.set_visible(True)
            if code == 0 and not error:
                on_success()
                self.refresh_installed()
                icon.set_from_icon_name("object-select-symbolic")
                icon.add_css_class("success")
                status.set_label("Finished")
                button.set_label("Done")
                button.connect("clicked", lambda _b: self.nav.pop_to_tag("home"))
            else:
                icon.set_from_icon_name("dialog-error-symbolic")
                icon.add_css_class("error")
                status.set_label(failure(code, step, error, run["cancelled"]))
                button.set_label("Back" if action == "Remove" else "Try Another Way")
                button.connect("clicked", lambda _b: self.nav.pop())
        handler = button.connect("clicked", cancel)
        in_background(work, done)

    # Installed

    def installed_tab(self):
        self.installed = Adw.Bin()
        self.refresh_installed()
        return self.installed

    def refresh_installed(self):
        records = history.load()
        if not records:
            self.installed.set_child(Adw.StatusPage(
                icon_name="view-list-symbolic", title="Nothing Installed Yet",
                description="Software you install with this app is listed here, so you can remove it later."))
            return
        group = Adw.PreferencesGroup(title="Installed with this app")
        for record in records:
            row = Adw.ActionRow(title=esc(record["name"]), subtitle=esc(f"{record['method']} · {record['date']}"))
            remove = Gtk.Button(icon_name="user-trash-symbolic", tooltip_text="Remove", valign=Gtk.Align.CENTER,
                                css_classes=["flat"])
            remove.connect("clicked", self.on_remove, record)
            row.add_suffix(remove)
            group.add(row)
        self.installed.set_child(clamp(group))

    def on_remove(self, _button, record):
        undo = record["undo"]
        what = f"Its files in the app folder “{undo[3]}” are deleted." if undo[:2] == methods.HELPER else shlex.join(undo)
        dialog = Adw.AlertDialog(heading=f"Remove {record['name']}?", body=what)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("remove", "Remove")
        dialog.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)

        def answered(_dialog, response):
            if response == "remove":
                self.run(f"Remove: {record['name']}", [undo], "pkexec" in undo or "--system" in undo,
                         lambda: history.discard(record), "Remove")
            elif response == "forget":
                history.discard(record)
                self.refresh_installed()
        dialog.add_response("forget", "Only Remove from List")
        dialog.connect("response", answered)
        dialog.present(self)


def failure(code, step, error, cancelled):
    if cancelled:
        return "Cancelled"
    if error:
        return f"It could not start: {error}"
    if step and step[0] == "pkexec" and code in (126, 127):
        return "The password prompt was closed or refused, so nothing was changed."
    return f"It failed with exit code {code}. The reason is usually in the last lines below."


class App(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_OPEN)

    def do_startup(self):
        Adw.Application.do_startup(self)
        css = Gtk.CssProvider()
        css.load_from_string(CSS)
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        Gtk.IconTheme.get_for_display(Gdk.Display.get_default()).add_search_path(
            str(Path(__file__).resolve().parent.parent / "assets"))

    def do_activate(self):
        window = self.props.active_window or Window(self)
        window.present()
        return window

    def do_open(self, files, _count, _hint):
        window = self.props.active_window or Window(self)
        window.present()
        if files[0].get_path():
            window.open_path(files[0].get_path())
