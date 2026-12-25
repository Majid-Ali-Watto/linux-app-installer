"""The window: choose files, a link or a name, pick a method, and install."""
import re
from pathlib import Path

from . import VERSION, apps, batch, contents, detect, download, history, methods, stores, verify
from .installed import InstalledTab, open_app
from .runpage import RunPage
from .ui import (CSS, Adw, Gio, GLib, Gtk, button, clamp, command_text, esc, in_background, notice, page, text_view,
                 vbox)

import gi  # noqa: E402

gi.require_version("Gdk", "4.0")
from gi.repository import Gdk  # noqa: E402

APP_ID = "org.linuxappinstaller.App"
LINK = re.compile(r"https?://|(www\.)?github\.com/", re.I)


def downloads_folder():
    return GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DOWNLOAD) or str(Path.home())


class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Linux App Installer", default_width=760, default_height=720)
        self.running = None      # the RunPage or download in progress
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
        self.installed = InstalledTab(self)
        self.stack.add_titled_with_icon(self.install_tab(), "install", "Install", "folder-download-symbolic")
        self.stack.add_titled_with_icon(self.installed, "installed", "Installed", "view-list-symbolic")
        self.stack.connect("notify::visible-child-name", lambda *_: self.stack.get_visible_child_name() == "installed"
                           and self.installed.check_updates())
        header = Adw.HeaderBar(title_widget=Adw.ViewSwitcher(stack=self.stack, policy=Adw.ViewSwitcherPolicy.WIDE))
        about = Gtk.Button(icon_name="help-about-symbolic", tooltip_text="About")
        about.connect("clicked", lambda _b: Adw.AboutDialog(
            application_name="Linux App Installer", application_icon=APP_ID, version=VERSION,
            website="https://github.com/Majid-Ali-Watto/linux-app-installer",
            comments="Install any Linux package file, and choose how.").present(self))
        header.pack_end(about)
        home = page("Linux App Installer", self.stack, header)
        home.set_tag("home")
        return home

    def install_tab(self):
        zone = vbox(Gtk.Image(icon_name="package-x-generic-symbolic", pixel_size=64, css_classes=["dim-label"]),
                    Gtk.Label(label="Drop downloaded files here", css_classes=["title-2"], wrap=True),
                    Gtk.Label(label=".deb · .rpm · AppImage · Snap · Flatpak · .tar.gz · .zip · .run · .sh · .iso",
                              css_classes=["dim-label"], wrap=True, justify=Gtk.Justification.CENTER),
                    button("Choose Files…", self.browse, "pill", "suggested-action", halign=Gtk.Align.CENTER,
                           margin_top=6), spacing=12, css_classes=["drop-zone"])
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
        if len(paths) == 1:
            self.open_path(paths[0])
        elif paths:
            self.open_batch(paths)
        return bool(paths)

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
            self.wait_for(lambda: stores.search(text), lambda found: self.show_matches(text, found))

    def open_path(self, path, source=None):
        def look():
            pkg = detect.inspect(path, source)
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
            row.add_suffix(button("Download", lambda r=remote: self.download(r), *(["suggested-action"] if n == 0 else [])))
            group.add(row)
        self.nav.push(page(source["repo"], clamp(group)))

    def download(self, remote):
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
        self.running = view

        def progress(done, total):
            if done - state["shown"] > 1 << 20 or done == total:
                state["shown"] = done
                GLib.idle_add(show, done, total)

        def show(done, total):
            bar.set_text(detect.human_size(done) + (f" of {detect.human_size(total)}" if total else ""))
            bar.set_fraction(min(done / total, 1)) if total else bar.pulse()

        def finished(path, error):
            self.running = None
            view.set_can_pop(True)
            self.nav.pop()
            if error:
                self.toast(error)
            elif path:
                self.open_path(str(path), remote.source)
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

    def show_matches(self, term, choices):
        if not choices:
            self.toast(f"No app named “{term}” in the software sources of this system.")
            return
        self.nav.push(page(term, clamp(self.method_group(f"Sources for “{term}”", None, choices))))

    def method_group(self, title, name, choices, source=None):
        group = Adw.PreferencesGroup(title=esc(title), description="Open a row to see exactly what it will do.")
        for method in choices:
            row = Adw.ExpanderRow(title=esc(method.title), subtitle=esc(method.blocked or method.about))
            end = Gtk.Box(spacing=10)
            if method.recommended:
                end.append(Gtk.Label(label="Recommended", valign=Gtk.Align.CENTER, css_classes=["recommended"]))
            end.append(button(method.action, lambda m=method: self.install(name or m.title, m, source),
                              *(["suggested-action"] if method.recommended else []), sensitive=not method.blocked))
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
            RunPage(self, f"{method.action}: {name}", method.steps, success)

    # Several files

    def open_batch(self, paths):
        def look():
            ready, skipped = [], []
            for path in paths:
                try:
                    pkg = detect.inspect(path)
                    method = batch.recommended(methods.methods_for(pkg))
                    if method:
                        ready.append((pkg, method))
                    else:
                        skipped.append((Path(path).name, pkg.damaged or "Open this one on its own, to choose how to run it."))
                except detect.Unsupported as problem:
                    skipped.append((Path(path).name, str(problem)))
            plan = batch.Batch(ready) if ready else None
            return plan, skipped, plan.warnings() if plan else []
        self.wait_for(look, lambda found: self.show_batch(*found))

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
                                    subtitle=esc(f"{detect.KINDS[pkg.kind]} · {method.title}"))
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

    def do_activate(self):
        (self.props.active_window or Window(self)).present()

    def do_open(self, files, _count, _hint):
        self.do_activate()
        self.props.active_window.open_files(files)
