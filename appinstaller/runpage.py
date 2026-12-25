"""The page that runs commands: live log, result, and a repair for known failures."""
import os
import re
import shlex
import signal
import subprocess
import threading
from pathlib import Path

from . import failures, methods
from .ui import GLib, Gtk, in_background, page, text_view, vbox

ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
REFUSED = (126, 127)  # pkexec: the password prompt was closed, or access was denied
FLUSH_MS = 50  # log lines are shown in groups, so a chatty build cannot freeze the window
ENGLISH = {"LC_ALL": "C.UTF-8", "LANG": "C.UTF-8", "LANGUAGE": ""}  # so failures.py can recognise the messages


class RunPage:
    """session: the steps end in an app the user closes when done, so stopping it is not a failure."""

    def __init__(self, window, title, steps, on_success=None, batch=None, back="Try Another Way", session=False):
        self.window, self.steps, self.on_success, self.batch, self.back = window, steps, on_success, batch, back
        self.title, self.session = title, session
        self.pending, self.lock = [], threading.Lock()
        self.view = text_view()
        self.scroll = Gtk.ScrolledWindow(child=self.view, vexpand=True, css_classes=["card"])
        self.spinner = Gtk.Spinner(spinning=True)
        self.icon = Gtk.Image(visible=False, pixel_size=24)
        self.status = Gtk.Label(wrap=True, xalign=0, hexpand=True, css_classes=["heading"])
        self.buttons = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
        state = Gtk.Box(spacing=12)
        for widget in (self.spinner, self.icon, self.status, self.buttons):
            state.append(widget)
        self.notes = vbox(spacing=12)
        self.page = page(title, vbox(state, self.notes, self.scroll, spacing=16, margin_top=16, margin_bottom=16,
                                     margin_start=16, margin_end=16))
        window.nav.push(self.page)
        self.start()

    def start(self, repair=()):
        self.window.running = self
        self.stoppable = False
        self.cancelled, self.refused, self.process, self.log = False, False, None, []
        self.page.set_can_pop(False)
        self.spinner.set_visible(True)
        self.icon.set_visible(False)
        self.icon.set_css_classes([])
        self.clear(self.buttons)
        self.clear(self.notes)
        self.stop_button = self.add_button("Stop" if self.session else "Cancel", self.cancel)
        self.step_started(any("pkexec" in s or "--system" in s for s in [*repair, *self.steps][:1]))
        in_background(lambda: self.work(repair), self.done)

    def step_started(self, root):
        """A root process cannot be stopped from here, so there is no button for it."""
        self.stop_button.set_visible(not root)
        self.status.set_label("Working… enter your password if asked." if root else
                              "Running… close the app, or press Stop, when you are done." if self.session else "Working…")

    @staticmethod
    def clear(box):
        while child := box.get_first_child():
            box.remove(child)

    def add_button(self, label, action, suggested=False):
        button = Gtk.Button(label=label, css_classes=["suggested-action"] if suggested else [])
        button.connect("clicked", lambda _b: action())
        self.buttons.append(button)
        return button

    def write(self, text):
        self.log.append(text)
        with self.lock:
            self.pending.append(text)
            if len(self.pending) == 1:
                GLib.timeout_add(FLUSH_MS, self.flush)

    def flush(self):
        with self.lock:
            text, self.pending = "".join(self.pending), []
        if not text:
            return
        buffer = self.view.get_buffer()
        buffer.insert(buffer.get_end_iter(), text)
        adjustment = self.scroll.get_vadjustment()
        GLib.idle_add(lambda: adjustment.set_value(adjustment.get_upper()) and False)

    def work(self, repair):
        """Exit codes of the steps; stops at the first failure, except in a batch, where each item stands alone."""
        for step in repair:
            if self.run_step(step) in REFUSED or self.cancelled:
                self.refused = not self.cancelled
                return [1]
        codes = []
        for step in self.steps:
            skip = self.batch and self.batch.skip("".join(self.log), codes)
            codes.append(1 if skip else self.run_step(step))
            self.refused = step[0] == "pkexec" and codes[-1] in REFUSED and not self.batch
            if codes[-1] and not self.batch or self.cancelled:
                break
        return codes

    def run_step(self, step):
        if step[:2] != methods.HELPER:
            self.write(f"$ {shlex.join(step)}\n")
        try:
            return self.run_command(step)
        except OSError as error:
            self.write(f"{step[0]} could not start: {error.strerror}\n")
            return 1

    def run_command(self, step):
        if self.cancelled:
            return 1
        root = "pkexec" in step or "--system" in step
        self.stoppable = not root
        GLib.idle_add(self.step_started, root)
        env = {**os.environ, **(ENGLISH if step[0] == "pkexec" else {})}
        self.process = subprocess.Popen(step, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                        stderr=subprocess.STDOUT, text=True, errors="replace", bufsize=1,
                                        start_new_session=True, cwd=Path.home(), env=env)
        if self.cancelled:
            self.cancel()
        for line in self.process.stdout:
            self.write(ANSI.sub("", line))
        return self.process.wait()

    def cancel(self):
        self.cancelled = True
        if self.stoppable and self.process and self.process.poll() is None:
            os.killpg(self.process.pid, signal.SIGTERM)

    def done(self, codes, error):
        self.flush()
        self.finish(codes, error)
        self.window.task_done(self.title, "" if self.cancelled else self.status.get_label())

    def finish(self, codes, error):
        self.window.running = None
        self.page.set_can_pop(True)
        self.spinner.set_visible(False)
        self.icon.set_visible(True)
        self.clear(self.buttons)
        log = "".join(self.log)
        if error:
            return self.failed(f"It could not start: {error}", None)
        failed = self.batch.failed(log, codes) if self.batch else set()
        if self.batch and self.on_success:
            self.on_success(self, failed)  # those that worked are recorded even when others failed
        if self.cancelled and not self.session:
            return self.failed("Cancelled", None)
        if self.cancelled or not any(codes) and not failed:
            self.icon.set_from_icon_name("object-select-symbolic")
            self.icon.add_css_class("success")
            self.status.set_label("Stopped" if self.cancelled else "Finished")
            if self.on_success and not self.batch and not self.cancelled:
                self.on_success(self)
            self.add_button("Done", lambda: self.window.nav.pop_to_tag("home"))
            return None
        if self.refused:
            return self.failed("The password prompt was closed or refused, so nothing was changed.", None)
        fix = failures.explain(log)
        if failed:
            names = ", ".join(self.batch.items[n][0].name for n in sorted(failed))
            text = f"{len(self.batch.items) - len(failed)} of {len(self.batch.items)} installed. Failed: {names}."
        else:
            text = f"It failed with exit code {codes[-1]}. The reason is usually in the last lines below."
        return self.failed(f"{text} {fix.message}" if fix and failed else fix.message if fix else text, fix)

    def failed(self, text, fix):
        self.icon.set_from_icon_name("dialog-error-symbolic")
        self.icon.add_css_class("error")
        self.status.set_label(text)
        self.add_button("Back" if self.batch else self.back, self.window.nav.pop)
        if fix and fix.label:
            self.add_button(fix.label, lambda: self.start(fix.steps), suggested=True)
