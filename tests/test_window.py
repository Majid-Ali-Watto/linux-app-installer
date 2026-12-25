"""Tests of the window itself. It is built but never shown, and nothing is installed."""
import sys
import time
import unittest
import warnings
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from appinstaller import apps, detect, download, history, methods, stores  # noqa: E402
from tests.test_installer import TempCase  # noqa: E402

try:
    from appinstaller import app, runpage, ui
    from appinstaller.ui import Adw, GLib, Gtk
    READY = Gtk.init_check()
except (ImportError, ValueError):
    READY = False


def widgets(root, kind):
    found, child = [root] if isinstance(root, kind) else [], root.get_first_child()
    while child:
        found += widgets(child, kind)
        child = child.get_next_sibling()
    return found


@unittest.skipUnless(READY, "needs GTK 4, libadwaita and a display")
class WindowCase(TempCase):
    def setUp(self):
        super().setUp()
        warnings.filterwarnings("ignore", category=DeprecationWarning, module="gi")
        Adw.init()
        self.listed = [apps.Installed("Alpha", ("apt", "alpha"), []), apps.Installed("Beta", ("apt", "beta"), [])]
        self.records = []
        self.dialogs, self.spoken = [], []
        speak = ui.spoken
        for target, name, new in ((apps, "everything", lambda: list(self.listed)), (apps, "is_installed", lambda *_: True),
                                  (history, "load", lambda: list(self.records)), (history, "save", lambda _r: None),
                                  (ui, "spoken", lambda w, text: (self.spoken.append(text), speak(w, text))),
                                  (Adw.AlertDialog, "present", lambda dialog, _parent: self.dialogs.append(dialog))):
            patch = mock.patch.object(target, name, new)
            patch.start()
            self.addCleanup(patch.stop)
        self.window = app.Window(None)
        self.addCleanup(self.window.destroy)
        self.wait(lambda: self.window.installed.rows)

    def wait(self, condition, seconds=10):
        end = time.time() + seconds
        while not condition():
            self.assertLess(time.time(), end, "it took too long")
            GLib.MainContext.default().iteration(False)
            time.sleep(0.002)

    def labels(self):
        return "\n".join(w.get_label() for w in widgets(self.window.nav.get_visible_page(), Gtk.Label))

    def script(self, name):
        return str(self.file(name, "#!/bin/sh\n"))


class Opening(WindowCase):
    def test_errors_are_shown_in_a_dialog(self):
        self.window.open_path(self.file("setup.exe", b"MZ"))
        self.wait(lambda: self.dialogs)
        self.assertIn("run it with Wine or Bottles.", self.dialogs[0].get_body())

    def test_files_opened_one_by_one_are_joined(self):
        opened = []
        self.window.show_batch = lambda plan, skipped, warnings: opened.append([name for name, _ in skipped])
        for name in ("a.sh", "b.sh", "b.sh", "c.sh"):
            self.window.open_files([app.Gio.File.new_for_path(self.script(name))])
        self.wait(lambda: opened)
        self.assertEqual(opened, [["a.sh", "b.sh", "c.sh"]])

    def test_a_silent_store_is_not_an_empty_one(self):
        for answer, words in ((([], ["Snap"]), "No answer from Snap"), (([], []), "No app named")):
            self.dialogs.clear()
            with mock.patch.object(stores, "search", return_value=answer):
                self.window.open_text("vlc")
                self.wait(lambda: self.dialogs)
            self.assertIn(words, self.dialogs[0].get_body())
        self.window.show_matches("vlc", [methods.Method("APT: vlc", "", [["true"]])], ["Snap"])
        self.assertIn("No answer from Snap", self.labels())

    def test_download_result_is_on_the_page(self):
        remote = download.Remote("https://a", source={"url": "https://a"}, verified="Matches it", warning="Careful")
        self.window.open_path(self.script("a.sh"), remote)
        self.wait(lambda: not self.window.busy)
        self.assertIn("Matches it", self.labels())
        self.assertIn("Careful", self.labels())

    def test_update_warns_when_it_would_add_a_second_copy(self):
        self.program("tool/tool")
        path = self.tar("tool-2.0.tar.gz", "tool")
        for slug, words in (("tool", "This is how it is installed now"), ("other", "remove that one first")):
            record = {"method": "For all users", "undo": [*methods.HELPER, "remove", slug, "--system"]}
            with mock.patch.object(download, "fetch", return_value=path):  # what the Update button starts
                self.window.download(download.Remote("https://a", source={"url": "https://a"}), record)
                self.wait(lambda: not self.window.running and not self.window.busy)
            self.assertIn(words, self.labels())

    def test_batch_names_a_downgrade(self):
        pkg = detect.Package(self.dir / "a.deb", "deb", "demo", version="1.0")
        plan = app.batch.Batch([(pkg, methods.Method("APT", "", [["true"]], action="Downgrade"))])
        self.window.show_batch(plan, [], [])
        self.assertIn("APT · Downgrade", self.labels())

    def test_buttons_have_their_own_names(self):
        self.window.method_group("x", "x", [methods.Method("APT", "", [["true"]]), methods.Method("GDebi", "", [["true"]])])
        self.assertLess({"Install: APT", "Install: GDebi"}, set(self.spoken) | {""})


class Tabs(WindowCase):
    def test_update_button_passes_the_installed_app_on(self):
        self.records = [{"name": "Alpha", "method": "APT", "date": "2026-01-01", "undo": ["pkexec", "apt-get", "remove", "alpha"]}]
        tab, remote, started = self.window.installed, download.Remote("https://a"), []
        tab.updates = {("apt", "alpha"): remote}
        self.window.download = lambda *args: started.append(args)
        old = tab.rows
        tab.refresh()
        self.wait(lambda: tab.rows is not old)
        next(b for b in widgets(tab.lists, Gtk.Button) if b.get_label() == "Update").emit("clicked")
        self.assertEqual(started, [(remote, self.records[0])])
        self.assertLess({"Update Alpha"}, set(self.spoken) | {""})

    def test_narrow_window_moves_the_tabs_and_stacks_the_buttons(self):
        method = methods.Method("APT", "", [["true"]], recommended=True)
        group = self.window.method_group("x", "x", [method])
        end = next(b for b in widgets(group, Gtk.Button) if b.get_label() == "Install").get_parent()
        self.assertEqual(end.get_orientation(), Gtk.Orientation.HORIZONTAL)
        self.window.narrow.emit("apply")
        self.assertTrue(self.window.bottom_tabs.get_reveal())
        self.assertEqual(end.get_orientation(), Gtk.Orientation.VERTICAL)
        self.window.narrow.emit("unapply")
        self.assertFalse(self.window.bottom_tabs.get_reveal())

    def test_search_stays_after_a_refresh(self):
        tab = self.window.installed
        tab.search.set_text("alp")
        self.wait(lambda: not tab.rows[1][1].get_visible())
        old = tab.rows
        tab.refresh()
        self.wait(lambda: tab.rows is not old)
        self.assertEqual(tab.search.get_text(), "alp")
        self.assertEqual([row.get_visible() for _, row in tab.rows], [True, False])

    def test_shortcuts(self):
        self.window.focus_search()
        self.assertEqual(self.window.stack.get_visible_child_name(), "installed")
        self.window.focus_entry()
        self.assertEqual(self.window.stack.get_visible_child_name(), "install")
        application = app.App()
        application.set_flags(app.Gio.ApplicationFlags.NON_UNIQUE)
        with mock.patch.object(app.userinstall, "clear_old_cache"):
            application.register(None)
        for action, key in (("app.open", "<Control>o"), ("app.search", "<Control>f"), ("window.close", "<Control>q")):
            self.assertIn(key, application.get_accels_for_action(action))


class Running(WindowCase):
    def run_page(self, *steps, **options):
        page = runpage.RunPage(self.window, "Demo", [list(s) for s in steps], **options)
        return page

    def test_long_logs_are_shown_in_groups(self):
        page = self.run_page()
        self.wait(lambda: not self.window.running)
        inserts = []
        page.view.get_buffer().connect("insert-text", lambda *_: inserts.append(1))
        for n in range(5000):
            page.write(f"line {n}\n")
        page.flush()
        self.assertEqual(len(inserts), 1)
        buffer = page.view.get_buffer()
        self.assertTrue(buffer.get_text(*buffer.get_bounds(), False).endswith("line 4999\n"))

    def test_the_whole_log_is_there_when_it_ends(self):
        page = self.run_page(["seq", "3000"])
        self.wait(lambda: not self.window.running)
        buffer = page.view.get_buffer()
        self.assertEqual(buffer.get_text(*buffer.get_bounds(), False), "$ seq 3000\n" + "".join(f"{n}\n" for n in range(1, 3001)))

    def test_stopping_a_sandbox_is_not_an_error(self):
        for session, button, status in ((True, "Stop", "Stopped"), (False, "Cancel", "Cancelled")):
            recorded = []
            page = self.run_page(["sleep", "30"], session=session, on_success=recorded.append)
            self.assertEqual(page.stop_button.get_label(), button)
            self.wait(lambda: page.process)
            page.cancel()
            self.wait(lambda: not self.window.running)
            self.assertEqual((page.status.get_label(), page.icon.has_css_class("error"), recorded), (status, not session, []))

    def test_an_administrator_step_can_only_be_left_in_the_background(self):
        tools = self.dir / "bin"
        self.file("bin/pkexec", "#!/bin/sh\nexec \"$@\"\n").chmod(0o755)
        with mock.patch.dict("os.environ", PATH=f"{tools}:/usr/bin:/bin"):
            done = []
            page = self.run_page(["pkexec", "sleep", "1"], on_success=done.append)
            self.wait(lambda: page.process)
            self.assertFalse(page.stop_button.get_visible())
            self.assertTrue(self.window.on_close(None))
            self.assertIn("goes on in the background", self.dialogs[0].get_body())
            with mock.patch.object(self.window, "get_application") as application, \
                    mock.patch.object(self.window, "destroy") as destroy:
                self.dialogs[0].emit("response", "close")
                destroy.assert_not_called()
                self.wait(lambda: not self.window.running)
                application().send_notification.assert_called_once()
                destroy.assert_called_once()
        self.assertEqual((len(done), page.status.get_label()), (1, "Finished"))

    def test_closing_cancels_what_can_be_cancelled(self):
        page = self.run_page(["sleep", "30"])
        self.wait(lambda: page.stoppable and page.process)
        self.window.on_close(None)
        self.assertIn("will be cancelled", self.dialogs[0].get_body())
        with mock.patch.object(self.window, "get_application") as application, \
                mock.patch.object(self.window, "destroy") as destroy:
            self.dialogs[0].emit("response", "close")
            self.wait(lambda: not self.window.running)
            destroy.assert_called_once()
            application().send_notification.assert_not_called()


if __name__ == "__main__":
    unittest.main()
