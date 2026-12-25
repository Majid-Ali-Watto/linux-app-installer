"""The Installed tab: open, update and remove apps, wherever they came from."""
import shlex
import subprocess
from pathlib import Path

from . import apps, history, updates
from .runpage import RunPage
from .ui import Adw, Gio, Gtk, button, clamp, esc, icon_button, in_background, vbox


def open_app(desktop_file):
    subprocess.Popen(["gio", "launch", desktop_file], start_new_session=True, cwd=Path.home(),
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class InstalledTab(Adw.Bin):
    def __init__(self, window):
        super().__init__()
        self.window = window
        self.updates, self.checked = {}, False      # target -> Remote
        self.rows = []
        self.search = Gtk.SearchEntry(placeholder_text="Search your apps")
        self.search.connect("search-changed", lambda _e: self.filter())
        self.lists = vbox()
        self.page = clamp(vbox(self.search, self.lists))  # kept on a refresh, with the search and scroll position
        self.set_child(Gtk.Spinner(spinning=True))
        self.refresh()

    def refresh(self):
        def look():
            found = {app.target: app for app in apps.everything()}
            mine = []
            for record in history.load():
                source = apps.target(record["undo"])
                if apps.is_installed(*source):
                    mine.append((record, found.pop(source, None) or apps.entry(*source)))
            return mine, list(found.values())
        in_background(look, self.show)

    def show(self, result, error):
        if error:
            self.set_child(Adw.StatusPage(icon_name="dialog-error-symbolic", title="The Apps Could Not Be Listed",
                                          description=esc(error)))
            return
        mine, others = result
        self.records = [record for record, _ in mine]
        self.rows = []
        while old := self.lists.get_first_child():
            self.lists.remove(old)
        if mine:
            group = Adw.PreferencesGroup(title="Installed with this app")
            if any(r.get("source") for r in self.records):
                group.set_header_suffix(button("Check for Updates", lambda: self.check_updates(True), "flat"))
            for record, app in mine:
                group.add(self.row(app, f"{record['method']} · {record['date']}", record))
            self.lists.append(group)
        group = Adw.PreferencesGroup(title="Other apps on this computer")
        for app in others:
            group.add(self.row(app, f"{apps.SOURCES[app.target[0]]} · {app.version}".rstrip(" ·")))
        self.lists.append(group)
        self.filter()
        if self.get_child() is not self.page:
            self.set_child(self.page)

    def row(self, app, subtitle, record=None):
        name = app.name if app.launcher or not record else record["name"]
        row = Adw.ActionRow(title=esc(name), subtitle=esc(subtitle), subtitle_lines=1)
        image = Gtk.Image(icon_name="application-x-executable", pixel_size=32)
        if app.icon.startswith("/"):
            image.set_from_file(app.icon)
        elif app.icon and Gtk.IconTheme.get_for_display(self.window.get_display()).has_icon(app.icon):
            image.set_from_icon_name(app.icon)
        row.add_prefix(image)
        remote = self.updates.get(app.target)
        if remote:
            row.add_suffix(button("Update", lambda: self.window.download(remote, record), "suggested-action",
                                  speak=f"Update {name}"))
        if app.launcher:
            row.add_suffix(button("Open", lambda: open_app(app.launcher), "flat", speak=f"Open {name}"))
        row.add_suffix(icon_button("user-trash-symbolic", f"Remove {name}", lambda: self.ask_remove(app, name)))
        self.rows.append((f"{name} {app.target[1]}".lower(), row))
        return row

    def filter(self):
        wanted = self.search.get_text().strip().lower()
        for words, row in self.rows:
            row.set_visible(wanted in words)

    def check_updates(self, asked=False):
        """Automatically once, when the tab is first opened, and whenever the user asks."""
        records = [r for r in getattr(self, "records", []) if r.get("source")]
        if not records or (self.checked and not asked):
            return
        self.checked = True

        def done(result, error):
            found, failed = result or ([], len(records))
            self.updates = {apps.target(record["undo"]): remote for record, remote in found}
            if found:
                self.refresh()
            if asked or found:
                text = f"{len(found)} updates found" if len(found) != 1 else "1 update found"
                self.window.toast(text + (f"; {failed} could not be checked" if failed else ""))
        in_background(lambda: updates.check(records), done)

    # Removing

    def ask_remove(self, app, name):
        if self.window.running:
            self.window.toast("Wait for the running task to finish.")
            return
        helper = app.target[0].startswith("files")
        body = f"Its files in the app folder “{app.target[1]}” are deleted." if helper else shlex.join(app.undo)
        dialog = Adw.AlertDialog(heading=f"Remove {name}?", body=f"Checking what else would be removed…\n\n{body}")
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("remove", "Remove")
        dialog.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_response_enabled("remove", False)
        folders = []

        def checked(found, error):
            others, left = found or ([], [])
            folders.extend(left)
            dialog.set_body(f"This also removes: {', '.join(others)}\n\n{body}" if others else body)
            dialog.set_response_enabled("remove", not error)
        dialog.connect("response", lambda _d, answer: answer == "remove" and self.remove(app, name, folders))
        dialog.present(self.window)
        in_background(lambda: (apps.also_removed(*app.target), apps.leftovers(app)), checked)

    def remove(self, app, name, folders):
        def success(run):
            history.discard(app.target)
            self.updates.pop(app.target, None)
            self.refresh()
            left = [f for f in folders if f.exists()]
            if left:
                run.notes.append(self.leftovers_group(left))
        RunPage(self.window, f"Remove: {name}", [app.undo], success, back="Back")

    def leftovers_group(self, folders):
        group = Adw.PreferencesGroup(title="Leftover settings and data",
                                     description="Keep these if you plan to install the app again.")
        for folder in folders:
            row = Adw.ActionRow(title=esc(str(folder).replace(str(Path.home()), "~", 1)))
            row.add_suffix(button("Move to Trash", lambda f=folder, r=row: self.trash(f, r),
                                  speak=f"Move {folder.name} to the trash"))
            group.add(row)
        return group

    def trash(self, folder, row):
        try:
            Gio.File.new_for_path(str(folder)).trash()
            row.set_sensitive(False)
            row.set_subtitle("Moved to the trash")
        except Exception as error:
            self.window.toast(error)
