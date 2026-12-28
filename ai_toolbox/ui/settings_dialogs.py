"""The dialogs of the Dictation page that write one hotword, one snippet or one app rule.
Save stays off, and the reason in sight, for as long as the page would refuse it."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from .. import cli, desktop
from ..config import Command
from ..dictation_form import where
from ..i18n import t
from ..snippets import Snippet
from ..styles import AppRule
from .common import Adw, Gtk, shortcut
from .rows import CommandRow, combo, entry, in_background, sentence, text_area


class Editor:
    """`value` reads what is written, `check` raises a ValueError when it will not do."""

    def __init__(self, title: str, rows: list[Gtk.Widget], value: Callable[[], Any],
                 check: Callable[[Any], None], save: Callable[[Any], None]):
        self._value, self._check, self._save = value, check, save
        cancel = Gtk.Button(label=t("Cancel"))
        self.save_button = Gtk.Button(label=t("Save"), css_classes=["suggested-action"],
                                      tooltip_text="Ctrl+Enter")
        header = Adw.HeaderBar(show_start_title_buttons=False, show_end_title_buttons=False)
        header.pack_start(cancel)
        header.pack_end(self.save_button)
        group = Adw.PreferencesGroup()
        for row in rows:
            group.add(row)
        self.reason = Gtk.Label(xalign=0, wrap=True, css_classes=["error"])
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_start=18, margin_end=18,
                       margin_top=6, margin_bottom=18)
        body.append(group)
        body.append(self.reason)
        view = Adw.ToolbarView(content=body)
        view.add_top_bar(header)
        self.dialog = Adw.Dialog(title=title, content_width=560, child=view)
        cancel.connect("clicked", lambda *_: self.dialog.close())
        self.save_button.connect("clicked", lambda *_: self.finish())
        shortcut(self.dialog, "<Control>Return", self.finish)
        self.dialog.set_default_widget(self.save_button)

    def changed(self, *_) -> None:
        reason = ""
        try:
            self._check(self._value())
        except ValueError as err:
            reason = sentence(err)
        self.reason.set_label(reason)
        self.reason.set_visible(bool(reason))
        self.save_button.set_sensitive(not reason)

    def finish(self) -> None:
        self.changed()
        if self.save_button.get_sensitive():
            value = self._value()
            self.dialog.close()
            self._save(value)

    def present(self, parent: Gtk.Widget, focus: Gtk.Widget) -> Editor:
        self.changed()
        self.dialog.set_focus(focus)
        self.dialog.present(parent)
        return self


def _line(title: str, text: str) -> Adw.EntryRow:
    return Adw.EntryRow(title=title, text=text, activates_default=True)


def edit_terms(parent: Gtk.Widget, term: str | None, check: Callable, save: Callable) -> Editor:
    """One term, or several new ones separated by commas."""
    line = _line(t("Terms (comma separated)") if term is None else t("Term"), term or "")
    editor = Editor(t("Add hotwords") if term is None else t("Edit hotword"), [line],
                    lambda: line.get_text().split(",") if term is None else [line.get_text()], check, save)
    line.connect("changed", editor.changed)
    return editor.present(parent, line)


def edit_snippet(parent: Gtk.Widget, snippet: Snippet | None, check: Callable, save: Callable) -> Editor:
    before = snippet or Snippet("", "")
    # The text goes back as it was unless somebody typed in it: not every character that
    # config.toml can hold survives a text view.
    written = {"text": before.text}
    line = _line(t("When I say exactly this"), before.trigger)

    def typed(text: str) -> None:
        written["text"] = text
        editor.changed()

    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_top=10, margin_bottom=10,
                  margin_start=12, margin_end=12)
    box.append(Gtk.Label(label=t("Paste this text, as it is"), xalign=0,
                         css_classes=["dim-label", "caption"]))
    box.append(text_area(before.text, typed, height=220))
    editor = Editor(t("New snippet") if snippet is None else t("Edit snippet"),
                    [line, Adw.PreferencesRow(child=box, activatable=False, focusable=False)],
                    lambda: Snippet(line.get_text(), written["text"], before.enabled), check, save)
    line.connect("changed", editor.changed)
    return editor.present(parent, line)


def _open_windows(pick: Callable[[str], None]) -> Adw.ComboRow:
    """Fills in the name of a window that is open now. Hidden where the desktop does not say."""
    names: list[str] = []
    row = combo(t("Or pick a window that is open now"), [], 0,
                lambda index: pick(names[index - 1]) if 0 < index <= len(names) else None)
    row.set_visible(False)

    def show(found: list[str]) -> None:
        names[:] = [name for name in found if name != cli.APP_ID]
        row.set_model(Gtk.StringList.new([t("Choose…"), *names]))
        row.set_visible(bool(names))

    in_background(desktop.detect().app_ids, show)
    return row


def edit_rule(parent: Gtk.Widget, rule: AppRule | None, commands: Mapping[str, Command], check: Callable,
              save: Callable) -> Editor:
    before = rule or AppRule("", "")
    app = entry(t("App: app_id or class of the window, * for any text"), before.app, lambda _text: changed())
    app.set_activates_default(True)
    command = CommandRow(t("Command"), before.command, commands, lambda: changed())

    def changed() -> None:
        found = commands.get(command.value)
        command.row.set_subtitle(where(found) if found else "")
        editor.changed()

    def checked(value: AppRule) -> None:
        check(value)
        if value.command and value.command not in commands:
            raise ValueError(t("The command '{name}' does not exist", name=value.command))

    editor = Editor(t("New rule") if rule is None else t("Edit rule"),
                    [app, _open_windows(app.set_text), command.row],
                    lambda: AppRule(app.get_text(), command.value, before.enabled), checked, save)
    changed()
    return editor.present(parent, app)
