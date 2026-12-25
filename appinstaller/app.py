"""The window: choose files, a link or a name, pick a method, and install."""
import re
from pathlib import Path
from types import SimpleNamespace

from . import VERSION, apps, batch, contents, detect, download, history, methods, stores, userinstall, verify
from .installed import InstalledTab, open_app
from .runpage import RunPage
from .ui import (CSS, Adw, Gio, GLib, GObject, Gtk, button, clamp, command_text, esc, in_background, notice, page,
                 text_view, vbox)

import gi  # noqa: E402

gi.require_version("Gdk", "4.0")
from gi.repository import Gdk  # noqa: E402

APP_ID = "org.linuxappinstaller.App"
LINK = re.compile(r"https?://|(www\.)?github\.com/", re.I)


def downloads_folder():
    return GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DOWNLOAD) or str(Path.home())


class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Linux App Installer", default_width=760, default_height=720,
                         width_request=320, height_request=360)
        self.running = None      # the RunPage or download in progress; has stoppable and cancel()
        self.closing = False     # hidden, and closed for good when the running task ends
        self.busy = False
        self.opening = []        # files being looked at
        self.arrived = []        # files opened meanwhile, e.g. several sent one by one by the file manager
        self.nav = Adw.NavigationView()
        self.toasts = Adw.ToastOverlay(child=self.nav)
        self.set_content(self.toasts)
        self.nav.add(self.home())
        self.connect("close-request", self.on_close)

    def toast(self, text):
        self.toasts.add_toast(Adw.Toast(title=esc(text), timeout=5))

    def problem(self, text, heading="That Did Not Work"):
        """An error the user has to read: unlike a toast it is shown in full and stays."""
        dialog = Adw.AlertDialog(heading=heading, body=str(text))
        dialog.add_response("close", "Close")
        dialog.present(self)

    def on_close(self, _window):
        if not self.running or self.closing:
            return False
        stoppable = self.running.stoppable
        dialog = Adw.AlertDialog(
            heading="Cancel and Close?" if stoppable else "Close While It Is Working?",
            body="The running task will be cancelled." if stoppable else
            "An administrator step cannot be stopped from here. It goes on in the background, and you get a "
            "notification when it ends. Open the app again to follow it.")
        dialog.add_response("stay", "Keep Open")
        dialog.add_response("close", "Cancel and Close" if stoppable else "Close Anyway")
        dialog.set_response_appearance("close", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.connect("response", lambda _d, answer: answer == "close" and self.close_later())
        dialog.present(self)
        return True

    def close_later(self):
        """Hide now and close when the task ends: without its reader, a root step could break half-way."""
        if not self.running:
            self.close()
            return
        self.closing = True
        if self.running.stoppable:
            self.running.cancel()
        self.set_visible(False)

    def task_done(self, title, result):
        """result: '' when the user cancelled, which needs no notification."""
        if not self.closing:
            return
        if result:
            note = Gio.Notification.new(title)
            note.set_body(result)
            self.get_application().send_notification(None, note)
        self.destroy()

    # Home

    def home(self):
        self.stack = Adw.ViewStack()
        self.installed = InstalledTab(self)
        self.stack.add_titled_with_icon(self.install_tab(), "install", "Install", "folder-download-symbolic")
        self.stack.add_titled_with_icon(self.installed, "installed", "Installed", "view-list-symbolic")
        self.stack.connect("notify::visible-child-name", lambda *_: self.stack.get_visible_child_name() == "installed"
                           and self.installed.check_updates())
        switcher = Adw.ViewSwitcher(stack=self.stack, policy=Adw.ViewSwitcherPolicy.WIDE)
        header = Adw.HeaderBar(title_widget=switcher)
        self.bottom_tabs = Adw.ViewSwitcherBar(stack=self.stack)  # revealed when the window is narrow

        def narrow(_breakpoint, on):
            self.bottom_tabs.set_reveal(on)
            header.set_title_widget(None if on else switcher)
        self.narrow = point = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 500sp"))
        point.connect("apply", narrow, True)
        point.connect("unapply", narrow, False)
        self.add_breakpoint(point)
        about = Gtk.Button(icon_name="help-about-symbolic", tooltip_text="About")
        about.connect("clicked", lambda _b: Adw.AboutDialog(
            application_name="Linux App Installer", application_icon=APP_ID, version=VERSION,
            website="https://github.com/Majid-Ali-Watto/linux-app-installer",
            comments="Install any Linux package file, and choose how.").present(self))
        header.pack_end(about)
        home = page("Linux App Installer", self.stack, header)
        home.set_tag("home")
        home.get_child().add_bottom_bar(self.bottom_tabs)
        return home

    def install_tab(self):
        zone = vbox(Gtk.Image(icon_name="package-x-generic-symbolic", pixel_size=64, css_classes=["dim-label"]),
                    Gtk.Label(label="Drop downloaded files here", css_classes=["title-2"], wrap=True),
                    Gtk.Label(label=".deb · .rpm · AppImage · Snap · Flatpak · .tar.gz · .zip · .run · .sh · .iso",
                              css_classes=["dim-label"], wrap=True, justify=Gtk.Justification.CENTER),
                    button("Choose Files…", self.browse, "pill", "suggested-action", halign=Gtk.Align.CENTER,
                           margin_top=6, tooltip_text="Ctrl+O"), spacing=12, css_classes=["drop-zone"])
        drop = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        drop.connect("drop", lambda _t, files, _x, _y: self.open_files(files.get_files()))
        zone.add_controller(drop)

        group = Adw.PreferencesGroup(title="Or type it", description="A file path, a download link, a GitHub project "
                                     "such as github.com/owner/app, or an app name such as vlc")
        self.entry = Adw.EntryRow(title="Path, link or app name")
        self.entry.connect("entry-activated", lambda e: self.open_text(e.get_text()))
        self.go = Gtk.Button(icon_name="go-next-symbolic", tooltip_text="Continue", valign=Gtk.Align.CENTER,
                             css_classes=["flat"])
        self.go.connect("clicked", lambda _b: self.open_text(self.entry.get_text()))
        self.entry.add_suffix(self.go)
        group.add(self.entry)
        self.spinner = Gtk.Spinner(visible=False, spinning=True, height_request=32)
        return clamp(vbox(zone, group, self.spinner))

    def focus_entry(self):
        self.go_to("install")
        self.entry.grab_focus()

    def focus_search(self):
        self.go_to("installed")
        self.installed.search.grab_focus()

    def go_to(self, tab):
        if not self.running:
            self.nav.pop_to_tag("home")
            self.stack.set_visible_child_name(tab)

    def browse(self):
        def chosen(dialog, result):
            try:
                self.open_files(list(dialog.open_multiple_finish(result)))
            except GLib.Error:
                pass  # closed without choosing
        Gtk.FileDialog(title="Choose packages, programs or archives",
                       initial_folder=Gio.File.new_for_path(downloads_folder())).open_multiple(self, None, chosen)

    def open_files(self, files):
        paths = [f.get_path() for f in files if f.get_path()]
        if self.busy and self.opening:
            self.arrived += paths  # joined with those being looked at
        else:
            self.open_paths(paths)
        return bool(paths)

    def open_paths(self, paths):
        paths = list(dict.fromkeys(paths))
        if len(paths) == 1:
            self.open_path(paths[0])
        elif paths:
            self.open_batch(paths)

    def open_text(self, text):
        text = text.strip().strip("'\"")
        if not text:
            return
        if text.startswith("file://"):
            text = Gio.File.new_for_uri(text).get_path() or text
        if LINK.match(text) and not Path(text).exists():
            self.wait_for(lambda: download.resolve(text), self.show_remotes)
        elif "/" in text or Path(text).is_file():
            self.open_path(text)
        else:
            self.wait_for(lambda: stores.search(text), lambda found: self.show_matches(text, *found))

    def open_path(self, path, remote=None, record=None):
        """remote: where it was just downloaded from. record: the installed app it updates."""
        def look():
            pkg = detect.inspect(path, remote and remote.source)
            choices = methods.methods_for(pkg)
            if remote:
                pkg.facts.append(("Download", remote.verified))
                if remote.warning:
                    pkg.warnings.insert(0, remote.warning)
            if record and not history.prefer(choices, record):
                pkg.warnings.append(f"No method here replaces the copy you have ({record['method']}). To avoid having it "
                                    "twice, remove that one first.")
            return pkg, choices
        self.wait_for(look, lambda found: self.show_package(*found), [path])

    def wait_for(self, work, show, opening=()):
        if self.busy or self.running:
            self.toast("Still working on the previous request.")
            return
        self.busy, self.opening = True, list(opening)
        self.nav.pop_to_tag("home")
        self.stack.set_visible_child_name("install")

        def done(result, error):
            self.busy = False
            self.spinner.set_visible(False)
            self.go.set_sensitive(True)
            if self.arrived:
                paths, self.arrived = [*self.opening, *self.arrived], []
                self.open_paths(paths)
            elif error:
                self.problem(error)
            else:
                show(result)
        self.spinner.set_visible(True)
        self.go.set_sensitive(False)
        in_background(work, done)

    # Downloading

    def show_remotes(self, remotes):
        if len(remotes) == 1:
            self.download(remotes[0])
            return
        source = remotes[0].source
        group = Adw.PreferencesGroup(title=esc(f"{source['repo']} {source['tag']}"),
                                     description="Files of this release that suit your computer")
        for n, remote in enumerate(remotes):
            check = "checksum published" if remote.sha256 or remote.sums else "no checksum published"
            row = Adw.ActionRow(title=esc(remote.name), subtitle=f"{detect.human_size(remote.size)} · {check}")
            if n == 0:
                row.add_suffix(Gtk.Label(label="Recommended", valign=Gtk.Align.CENTER, css_classes=["recommended"]))
            row.add_suffix(button("Download", lambda r=remote: self.download(r), *(["suggested-action"] if n == 0 else []),
                                  speak=f"Download {remote.name}"))
            group.add(row)
        self.nav.push(page(source["repo"], clamp(group)))

    def download(self, remote, record=None):
        if self.running:
            self.toast("Still working on the previous request.")
            return
        state = {"cancelled": False, "shown": 0}
        bar = Gtk.ProgressBar(show_text=True, text="Connecting…")
        cancel = button("Cancel", lambda: state.update(cancelled=True), halign=Gtk.Align.CENTER)
        view = page("Downloading", vbox(Gtk.Label(label=remote.name or remote.url, wrap=True, css_classes=["title-4"]),
                                        bar, cancel, valign=Gtk.Align.CENTER, margin_start=48, margin_end=48))
        view.set_can_pop(False)
        self.nav.push(view)
        self.running = SimpleNamespace(stoppable=True, cancel=lambda: state.update(cancelled=True))

        def progress(done, total):
            if done - state["shown"] > 1 << 20 or done == total:
                state["shown"] = done
                GLib.idle_add(show, done, total)

        def show(done, total):
            bar.set_text(detect.human_size(done) + (f" of {detect.human_size(total)}" if total else ""))
            bar.set_fraction(min(done / total, 1)) if total else bar.pulse()

        def finished(path, error):
            self.running = None
            if self.closing:
                self.destroy()
                return
            view.set_can_pop(True)
            self.nav.pop()
            if error:
                self.problem(error, "The Download Failed")
            elif path:
                self.open_path(str(path), remote, record)
        in_background(lambda: download.fetch(remote, downloads_folder(), progress, lambda: state["cancelled"]), finished)

    # Choosing a method

    def show_package(self, pkg, choices):
        box = vbox(*(notice(w) for w in pkg.warnings))
        group = self.method_group("Choose how to install", pkg.name, choices, pkg.source)
        box.append(group)
        if pkg.kind in contents.READERS:
            box.append(button("Read the Script" if pkg.kind == "script" else "Look Inside",
                              lambda: self.look_inside(pkg), halign=Gtk.Align.START))
        details = Adw.PreferencesGroup(title="Details")
        for label, value in pkg.facts:
            if value:
                details.add(Adw.ActionRow(title=label, subtitle=esc(value), subtitle_selectable=True,
                                          css_classes=["property"]))
        check = Adw.EntryRow(title="Paste the published SHA-256 or SHA-512 to check this file", show_apply_button=True)
        check.connect("apply", lambda e: self.check_sum(pkg, e, group))
        details.add(check)
        box.append(details)
        self.nav.push(page(pkg.name, clamp(box)))

    def check_sum(self, pkg, entry, group):
        expected = verify.find_sum(entry.get_text().strip(), pkg.path.name, only_file=True)
        if not expected:
            self.toast("This is not a SHA-256 or SHA-512 checksum.")
            return

        def done(matches, error):
            entry.set_css_classes(["success" if matches else "error"])
            entry.set_title("The checksum matches: this is the published file" if matches else
                            "The checksum does NOT match. Do not install this file.")
            group.set_sensitive(bool(matches))
        in_background(lambda: verify.matches(pkg.path, expected), done)

    def look_inside(self, pkg):
        def show(found, error):
            scripts, files = found or ([], [])
            text = "".join(f"━━ {name} ━━\n{body.rstrip()}\n\n" for name, body in scripts)
            text += "━━ Files ━━\n" + "\n".join(files) if files else ""
            content = vbox(spacing=12, margin_top=12, margin_bottom=16, margin_start=16, margin_end=16)
            if scripts and pkg.kind in ("deb", "rpm", "snap"):
                content.append(notice("These scripts run as administrator when you install or remove it: "
                                      + ", ".join(name for name, _ in scripts)))
            content.append(Gtk.ScrolledWindow(child=text_view(text or "The content could not be listed. A tool for "
                                                              "this file type may be missing."),
                                              vexpand=True, css_classes=["card"]))
            self.nav.push(page(f"Inside {pkg.name}", content))
        in_background(lambda: contents.look(pkg), show)

    def show_matches(self, term, choices, silent=()):
        """silent: stores that gave no answer, which is not the same as having no such app."""
        missing = f"No answer from {' and '.join(silent)}. Check your internet connection and try again." if silent else ""
        if not choices:
            self.problem(missing or f"No app named “{term}” in the software sources of this system.", "Nothing Found")
            return
        group = self.method_group(f"Sources for “{term}”", None, choices)
        self.nav.push(page(term, clamp(vbox(*([notice(missing)] if missing else []), group))))

    def method_group(self, title, name, choices, source=None):
        group = Adw.PreferencesGroup(title=esc(title), description="Open a row to see exactly what it will do.")
        for method in choices:
            row = Adw.ExpanderRow(title=esc(method.title), subtitle=esc(method.blocked or method.about))
            end = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER, margin_top=8, margin_bottom=8)
            if method.recommended:
                end.append(Gtk.Label(label="Recommended", valign=Gtk.Align.CENTER, css_classes=["recommended"]))
            end.append(button(method.action, lambda m=method: self.install(name or m.title, m, source),
                              *(["suggested-action"] if method.recommended else []), sensitive=not method.blocked,
                              speak=f"{method.action}: {method.title}"))
            self.bottom_tabs.bind_property(  # stacked in a narrow window, to leave room for the description
                "reveal", end, "orientation", GObject.BindingFlags.SYNC_CREATE,
                lambda _b, narrow: Gtk.Orientation.VERTICAL if narrow else Gtk.Orientation.HORIZONTAL)
            row.add_suffix(end)
            row.add_row(command_text(method.preview))
            group.add(row)
        return group

    def install(self, name, method, source):
        def success(run):
            history.add(name, method, source)
            self.installed.refresh()
            desktop_file = apps.launcher(*apps.target(method.undo)) if method.undo else ""
            if desktop_file:
                run.add_button("Open", lambda: open_app(desktop_file), suggested=True)
        if not self.running:
            RunPage(self, f"{method.action}: {name}", method.steps, success,
                    session=method.action in ("Try", "Start"))

    # Several files

    def open_batch(self, paths):
        def look():
            ready, skipped = [], []
            for path in paths:
                try:
                    pkg = detect.inspect(path, simulate=False)
                    method = batch.recommended(methods.methods_for(pkg))
                    if method:
                        ready.append((pkg, method))
                    else:
                        skipped.append((Path(path).name, pkg.damaged or "Open this one on its own, to choose how to run it."))
                except detect.Unsupported as problem:
                    skipped.append((Path(path).name, str(problem)))
            plan = batch.Batch(ready) if ready else None
            return plan, skipped, plan.warnings() if plan else []
        self.wait_for(look, lambda found: self.show_batch(*found), paths)

    def show_batch(self, plan, skipped, warnings):
        box = vbox(*(notice(w) for w in warnings))
        if plan:
            count = len(plan.items)
            group = Adw.PreferencesGroup(title=f"{count} files to install" if count > 1 else "1 file to install",
                                         description="Each with its recommended method, and one password prompt for "
                                                     "all administrator steps")
            group.set_header_suffix(button("Install All", lambda: self.install_batch(plan), "suggested-action"))
            for pkg, method in plan.items:
                row = Adw.ActionRow(title=esc(f"{pkg.name} {pkg.version}".strip()),
                                    subtitle=esc(f"{detect.KINDS[pkg.kind]} · {method.title}"
                                                 + (f" · {method.action}" if method.action != "Install" else "")))
                group.add(row)
            what = Adw.ExpanderRow(title="What it will do")
            what.add_row(command_text(plan.preview))
            group.add(what)
            box.append(group)
        if skipped:
            group = Adw.PreferencesGroup(title="Not included")
            for name, reason in skipped:
                group.add(Adw.ActionRow(title=esc(name), subtitle=esc(reason)))
            box.append(group)
        self.nav.push(page("Several files", clamp(box)))

    def install_batch(self, plan):
        def finished(_run, failed):
            for n, (pkg, method) in enumerate(plan.items):
                if n not in failed:
                    history.add(pkg.name, method, pkg.source)
            self.installed.refresh()
        if not self.running:
            RunPage(self, "Install several files", plan.steps, finished, batch=plan)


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
        for name, key, run in (("open", "<Ctrl>o", Window.browse), ("search", "<Ctrl>f", Window.focus_search),
                               ("type", "<Ctrl>l", Window.focus_entry)):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", lambda _a, _p, run=run: run(self.window()))
            self.add_action(action)
            self.set_accels_for_action(f"app.{name}", [key])
        self.set_accels_for_action("window.close", ["<Ctrl>w", "<Ctrl>q"])
        in_background(userinstall.clear_old_cache, lambda *_: None)

    def window(self):
        return next((w for w in self.get_windows() if isinstance(w, Window)), None) or Window(self)

    def do_activate(self):
        window = self.window()
        window.closing = False  # opened again while a task was going on in the background
        window.present()

    def do_open(self, files, _count, _hint):
        self.do_activate()
        self.window().open_files(files)
