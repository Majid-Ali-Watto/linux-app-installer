"""Small pieces shared by the pages of the window."""
import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, GObject, Gtk, Pango  # noqa: E402, F401 (shared with the pages)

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


def vbox(*children, spacing=24, **properties):
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=spacing, **properties)
    for child in children:
        box.append(child)
    return box


def clamp(child, top=24):
    box = Adw.Clamp(child=child, maximum_size=720, margin_top=top, margin_bottom=24, margin_start=16, margin_end=16)
    return Gtk.ScrolledWindow(child=box, hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)


def page(title, content, header=None):
    view = Adw.ToolbarView(content=content)
    view.add_top_bar(header or Adw.HeaderBar())
    return Adw.NavigationPage(title=title or " ", child=view)


def spoken(widget, text):
    """The name screen readers use, for buttons whose label repeats on every row."""
    widget.update_property([Gtk.AccessibleProperty.LABEL], [text])


def button(label, on_click, *classes, speak="", **properties):
    widget = Gtk.Button(label=label, valign=Gtk.Align.CENTER, css_classes=list(classes), **properties)
    if speak:
        spoken(widget, speak)
    widget.connect("clicked", lambda _b: on_click())
    return widget


def icon_button(icon, tooltip, on_click):
    widget = Gtk.Button(icon_name=icon, tooltip_text=tooltip, valign=Gtk.Align.CENTER, css_classes=["flat"])
    widget.connect("clicked", lambda _b: on_click())
    return widget


def notice(text, icon="dialog-warning-symbolic", style="warning"):
    row = Gtk.Box(spacing=12, css_classes=["card"])
    row.append(Gtk.Image(icon_name=icon, css_classes=[style], margin_start=14))
    row.append(Gtk.Label(label=text, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, xalign=0, hexpand=True,
                         margin_top=12, margin_bottom=12, margin_end=14))
    return row


def command_text(text):
    return Gtk.Label(label=text, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, xalign=0, selectable=True,
                     css_classes=["command"])


def text_view(text=""):
    view = Gtk.TextView(editable=False, monospace=True, cursor_visible=False, wrap_mode=Gtk.WrapMode.WORD_CHAR,
                        left_margin=12, right_margin=12, top_margin=12, bottom_margin=12, css_classes=["log"])
    view.get_buffer().set_text(text)
    return view
