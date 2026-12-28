"""The rows and small pieces the pages of Settings are made of."""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping

from ..config import Command
from ..i18n import t
from .common import Adw, Gtk, buffer_text, idle


def combo(title: str, labels: list[str], selected: int, on_change: Callable[[int], None],
          subtitle: str = "") -> Adw.ComboRow:
    row = Adw.ComboRow(title=title, subtitle=subtitle, model=Gtk.StringList.new(labels))
    row.set_selected(max(0, selected))
    row.connect("notify::selected", lambda r, _p: on_change(r.get_selected()))
    return row


def entry(title: str, text: str, on_change: Callable[[str], None]) -> Adw.EntryRow:
    row = Adw.EntryRow(title=title, text=text)
    row.connect("changed", lambda r: on_change(r.get_text()))
    return row


def switch(title: str, active: bool, on_change: Callable[[bool], None], subtitle: str = "") -> Adw.SwitchRow:
    row = Adw.SwitchRow(title=title, subtitle=subtitle, active=active)
    row.connect("notify::active", lambda r, _p: on_change(r.get_active()))
    return row


def number(title: str, subtitle: str, value, default: int, low: int, high: int,
           on_change: Callable[[int], None]) -> Adw.SpinRow:
    row = Adw.SpinRow.new_with_range(low, high, 1)
    row.set_title(title)
    row.set_subtitle(subtitle)
    row.set_value(value if isinstance(value, int) else default)
    row.connect("notify::value", lambda r, _p: on_change(int(r.get_value())))
    return row


def text_area(text: str, on_change: Callable[[str], None], height: int = 160) -> Gtk.Widget:
    view = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, top_margin=10, bottom_margin=10,
                        left_margin=12, right_margin=12, monospace=True)
    view.get_buffer().set_text(text)
    view.get_buffer().connect("changed", lambda *_: on_change(buffer_text(view)))
    scroller = Gtk.ScrolledWindow(child=view, min_content_height=height,
                                  hscrollbar_policy=Gtk.PolicyType.NEVER)
    frame = Gtk.Frame(child=scroller)
    frame.add_css_class("view")
    return frame


def button_row(title: str, icon: str, on_click: Callable[[], None]) -> Adw.ButtonRow:
    row = Adw.ButtonRow(title=title, start_icon_name=icon)
    row.connect("activated", lambda *_: on_click())
    return row


def icon_button(icon: str, tooltip: str, on_click: Callable[[], None]) -> Gtk.Button:
    button = Gtk.Button(icon_name=icon, tooltip_text=tooltip, valign=Gtk.Align.CENTER, css_classes=["flat"])
    button.connect("clicked", lambda *_: on_click())
    return button


class EntryApplyRow:
    """An entry for a value that has to be complete to make sense. `apply` takes what was
    typed and returns what was kept; its ValueError is shown and nothing changes."""

    def __init__(self, title: str, text: str, apply: Callable[[str], str]):
        self.row = Adw.EntryRow(title=title, text=text, show_apply_button=True)
        self.reason = Gtk.Label(xalign=0, wrap=True, css_classes=["error", "caption"], margin_start=12,
                                margin_end=12, margin_top=8, margin_bottom=8)
        self.reason_row = Adw.PreferencesRow(child=self.reason, activatable=False, focusable=False,
                                             visible=False)
        self._apply = apply
        self.row.connect("apply", self._applied)

    def _applied(self, row: Adw.EntryRow) -> None:
        try:
            row.set_text(self._apply(row.get_text()))
        except ValueError as err:
            self.reason.set_label(sentence(err))
            row.add_css_class("error")
            self.reason_row.set_visible(True)
            return
        row.remove_css_class("error")
        self.reason_row.set_visible(False)


class CommandRow:
    """A dropdown over the commands: as spoken first, then each with its provider. A command
    that no longer exists stays listed, and says so, until another one is picked."""

    def __init__(self, title: str, current: str, commands: Mapping[str, Command],
                 on_change: Callable[[], None]):
        self.value = current
        self._on_change, self._filling, self._ids = on_change, False, []
        self.row = Adw.ComboRow(title=title, use_markup=False)
        self.row.connect("notify::selected", self._picked)
        self.fill(commands)

    def fill(self, commands: Mapping[str, Command]) -> None:
        labels = {"": t("As spoken"), **{command_id: c.label for command_id, c in commands.items()}}
        labels.setdefault(self.value, t("{name} (does not exist)", name=self.value))
        self._ids, self._filling = list(labels), True
        self.row.set_model(Gtk.StringList.new(list(labels.values())))
        self.row.set_selected(self._ids.index(self.value))
        self._filling = False

    def _picked(self, row: Adw.ComboRow, _param) -> None:
        if not self._filling and row.get_selected() < len(self._ids):
            self.value = self._ids[row.get_selected()]
            self._on_change()


def sentence(reason: object) -> str:
    text = str(reason)
    return text[:1].upper() + text[1:]


def confirm(parent: Gtk.Widget, heading: str, body: str, action: str, on_answer: Callable[[bool], None],
            destructive: bool = False) -> None:
    """Ask before doing it. Closing the question is a no."""
    dialog = Adw.AlertDialog(heading=heading, body=body)
    dialog.add_response("cancel", t("Cancel"))
    dialog.add_response("yes", action)
    dialog.set_response_appearance("yes", Adw.ResponseAppearance.DESTRUCTIVE if destructive
                                   else Adw.ResponseAppearance.SUGGESTED)
    dialog.set_default_response("cancel")
    dialog.set_close_response("cancel")
    dialog.connect("response", lambda _d, response: on_answer(response == "yes"))
    dialog.present(parent)


def in_background(work: Callable, done: Callable) -> None:
    """`done` gets what `work` returns, on the main loop."""
    threading.Thread(target=lambda: idle(done)(work()), daemon=True).start()
