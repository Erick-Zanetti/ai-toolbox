"""The lists of the Dictation page: hotwords, snippets and a command per app. Each change is
checked before it reaches config.toml, and what was removed can be put back."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import TYPE_CHECKING

from .. import history, hotwords
from .. import dictation_form as form
from ..i18n import t
from ..styles import AppRule
from .common import Adw, GLib, Gtk
from .rows import button_row, confirm, icon_button, sentence, switch
from .settings_dialogs import edit_rule, edit_snippet, edit_terms

if TYPE_CHECKING:
    from .settings_dictation import DictationPage


class EditableList:
    """Rows that are made again after each change, and a last one that adds. `rows` are
    their widgets by name ("edit", "remove"...), to give the focus back to the same one."""

    key = ""  # in [dictation]
    add_label = ""

    def __init__(self, page: DictationPage, container: Adw.PreferencesGroup | Adw.ExpanderRow):
        self.page = page
        self.rows: list[dict[str, Gtk.Widget]] = []
        self._add = container.add_row if isinstance(container, Adw.ExpanderRow) else container.add
        self._drop = container.remove
        self._shown: list[Gtk.Widget] = []

    @property
    def raw(self) -> list:
        """The list in config.toml, or an empty one when what is there is no list."""
        found = self.page.spec.get(self.key, [])
        return found if isinstance(found, list) else []

    def store(self, raw: list, focus: tuple[int, str] | None = None) -> None:
        self.page.set(self.key, raw)
        self.fill(focus)

    def remove(self, index: int, name: str) -> None:
        before = self.raw
        self.store([*before[:index], *before[index + 1:]], (min(index, len(before) - 2), "remove"))
        toast = Adw.Toast(title=t("Removed: {name}", name=history.preview(name, 40)), use_markup=False,
                          button_label=t("Undo"), timeout=8)
        after = self.raw

        def undo(*_) -> None:
            if self.raw is after:  # nothing else changed since
                self.store(before, (index, "remove"))

        toast.connect("button-clicked", undo)
        self.page.toast(toast)

    def fill(self, focus: tuple[int, str] | None = None) -> None:
        for widget in self._shown:
            self._drop(widget)
        self.rows, self._shown = [], []
        for widget in self.make():
            self._add(widget)
            self._shown.append(widget)
        adder = button_row(self.add_label, "list-add-symbolic", lambda: self.edit(None))
        adder.set_sensitive(isinstance(self.page.spec.get(self.key, []), list))
        self._add(adder)
        self._shown.append(adder)
        if focus:
            index, name = focus
            named = self.rows[index] if 0 <= index < len(self.rows) else {}
            wanted = [named[n] for n in (name, "up", "down", "edit", "remove") if n in named]
            next(widget for widget in (*wanted, adder) if widget.get_sensitive()).grab_focus()

    def make(self) -> list[Gtk.Widget]:
        raise NotImplementedError

    def edit(self, index: int | None) -> None:
        raise NotImplementedError

    def _edit_button(self, index: int) -> Gtk.Button:
        return icon_button("document-edit-symbolic", t("Edit"), lambda: self.edit(index))

    def _remove_button(self, index: int, name: str) -> Gtk.Button:
        return icon_button("user-trash-symbolic", t("Remove"), lambda: self.remove(index, name))

    def _row(self, title: str, subtitle: str, problem: str, suffixes: dict[str, Gtk.Widget]) -> Adw.ActionRow:
        row = Adw.ActionRow(use_markup=False, title=title, subtitle=sentence(problem) or subtitle,
                            title_lines=1, subtitle_lines=3 if problem else 1)
        if problem:
            row.add_prefix(Gtk.Image(icon_name="dialog-warning-symbolic", css_classes=["warning"]))
        for widget in suffixes.values():
            row.add_suffix(widget)
        self.rows.append(suffixes)
        return row


# ── Hotwords ───────────────────────────────────────────────────────────────

class HotwordList(EditableList):
    key = "hotwords"

    def __init__(self, page: DictationPage, container: Adw.ExpanderRow):
        super().__init__(page, container)
        self.add_label = t("Add hotwords")

    def make(self) -> list[Gtk.Widget]:
        def row(index: int, term) -> Gtk.Widget:
            problem = ""
            try:
                hotwords.clean([term])
            except ValueError as err:
                problem = str(err)
            return self._row(str(term), "", problem, {
                "edit": self._edit_button(index), "remove": self._remove_button(index, str(term))})

        return [row(index, term) for index, term in enumerate(self.raw)]

    def edit(self, index: int | None) -> None:
        def save(terms: list[str]) -> None:
            self.store(form.put_terms(self.raw, index, terms), None if index is None else (index, "edit"))

        edit_terms(self.page.widget, None if index is None else str(self.raw[index]),
                   lambda terms: form.put_terms(self.raw, index, terms), save)


class HotwordsGroup:
    def __init__(self, page: DictationPage):
        self.page = page
        spec = page.spec
        self.group = Adw.PreferencesGroup(title=t("Hotwords"), description=t(
            "Names and jargon to expect. They are hints: the engine may still write something else."))
        self.group.add(switch(t("Use the hotwords"), spec.get("hotwords_enabled", True) is True,
                              lambda on: page.set("hotwords_enabled", on)))
        self.expander = Adw.ExpanderRow(title=t("Hotwords"), use_markup=False)
        self.group.add(self.expander)
        self.list = HotwordList(page, self.expander)
        self.group.add(switch(t("Also use the personal dictionary"),
                              spec.get("hotwords_from_glossary", False) is True,
                              lambda on: page.set("hotwords_from_glossary", on),
                              t("The terms in General, which commands never change")))
        self.note = Gtk.Label(xalign=0, wrap=True, css_classes=["warning"], margin_start=12, margin_end=12,
                              margin_top=10, margin_bottom=10)
        self.note_row = Adw.PreferencesRow(child=self.note, activatable=False, focusable=False)
        self.group.add(self.note_row)

    def refresh(self) -> None:
        spec, terms = self.page.spec, ()
        try:
            terms = hotwords.clean(self.list.raw)
            problem = "" if isinstance(spec.get("hotwords", []), list) else t("the hotwords must be a list")
        except ValueError as err:
            problem = str(err)
        used = hotwords.effective(terms, self.page.glossary(), spec.get("hotwords_enabled", True) is True,
                                  spec.get("hotwords_from_glossary", False) is True)
        if problem:
            subtitle = sentence(problem)
        elif len(used) == 1:
            subtitle = t("1 term goes to the engine")
        else:
            subtitle = t("{n} terms go to the engine", n=len(used))
        self.expander.set_subtitle(subtitle)
        note = form.hotwords_note(self.page.settings()[0], len(used), self.page.whisper_takes_hotwords)
        self.note.set_label(note)
        self.note_row.set_visible(bool(note))


# ── Snippets and app rules ─────────────────────────────────────────────────

class TableList(EditableList):
    """A list of tables, each with a switch."""

    kind: form.Kind

    def make(self) -> list[Gtk.Widget]:
        raw = self.page.spec.get(self.key, [])
        if wrong := form.wrong_list(self.kind, raw):
            return [Adw.ActionRow(use_markup=False, title=sentence(wrong), css_classes=["warning"])]
        return [self._item_row(index, item) for index, item in enumerate(form.items(self.kind, raw))]

    def _item_row(self, index: int, item: form.Item) -> Gtk.Widget:
        title, subtitle, problem = self.describe(item)
        suffixes = {}
        if item.value is not None:
            suffixes = {**self.movers(index), "edit": self._edit_button(index)}
        suffixes["remove"] = self._remove_button(index, title)
        if item.value is not None:
            toggle = Gtk.Switch(active=item.value.enabled, valign=Gtk.Align.CENTER, tooltip_text=t("In use"))
            toggle.connect("notify::active", lambda s, _p: self._switched(index, item.value, s.get_active()))
            suffixes["switch"] = toggle
        return self._row(title, subtitle, problem, suffixes)

    def describe(self, item: form.Item) -> tuple[str, str, str]:
        """Title, subtitle and what is wrong with it."""
        raise NotImplementedError

    def movers(self, _index: int) -> dict[str, Gtk.Widget]:
        return {}

    def dialog(self, value, check: Callable, save: Callable) -> None:
        raise NotImplementedError

    def _switched(self, index: int, value, on: bool) -> None:
        self.change(index, value, replace(value, enabled=on), "switch")

    def edit(self, index: int | None) -> None:
        value = None if index is None else form.items(self.kind, self.raw)[index].value
        self.dialog(value, lambda new: form.put(self.kind, self.raw, index, new),
                    lambda new: self.change(index, value, new, "edit"))

    def change(self, index: int | None, _before, value, focus: str) -> None:
        """Write `value` in its place. When it will not do, say why and show what is there."""
        place = (len(self.raw) if index is None else index, focus)
        try:
            self.store(form.put(self.kind, self.raw, index, value), place)
        except ValueError as err:
            self.page.toast(Adw.Toast(title=sentence(err), use_markup=False))
            GLib.idle_add(lambda: (self.fill(place), False)[1])  # not while its switch is still turning


class SnippetList(TableList):
    key, kind = "snippets", form.SNIPPETS

    def __init__(self, page: DictationPage):
        self.group = Adw.PreferencesGroup(title=t("Snippets"), description=t(
            "Say a phrase, and nothing else, to paste a saved text exactly as it is. No command runs on it."))
        super().__init__(page, self.group)
        self.add_label = t("Add a snippet")

    def describe(self, item: form.Item) -> tuple[str, str, str]:
        if item.value is None:
            return t("A snippet that cannot be read"), "", item.problem
        return item.value.trigger, history.preview(item.value.text), item.problem

    def dialog(self, value, check: Callable, save: Callable) -> None:
        edit_snippet(self.page.widget, value, check, save)


class RuleList(TableList):
    key, kind = "apps", form.RULES

    def __init__(self, page: DictationPage):
        self.group = Adw.PreferencesGroup(title=t("A command per app"), description=t(
            "The first rule in use that matches the window decides, whatever “After transcribing” "
            "says. AI Toolbox only knows the window: not which site or program is inside it."))
        super().__init__(page, self.group)
        self.add_label = t("Add a rule")

    def describe(self, item: form.Item) -> tuple[str, str, str]:
        rule = item.value
        if rule is None:
            return t("A rule that cannot be read"), "", item.problem
        command = self.page.commands().get(rule.command)
        if command:
            return rule.app, f"{command.label} · {command.model.model}", item.problem
        gone = t("The command '{name}' does not exist", name=rule.command) if rule.command else ""
        return rule.app, t("As spoken"), item.problem or gone

    def movers(self, index: int) -> dict[str, Gtk.Widget]:
        def button(name: str, icon: str, tooltip: str, step: int) -> Gtk.Button:
            made = icon_button(icon, tooltip, lambda: self.store(form.moved(self.raw, index, step),
                                                                 (index + step, name)))
            made.set_sensitive(0 <= index + step < len(self.raw))
            return made

        return {"up": button("up", "go-up-symbolic", t("Move up"), -1),
                "down": button("down", "go-down-symbolic", t("Move down"), 1)}

    def dialog(self, value, check: Callable, save: Callable) -> None:
        edit_rule(self.page.widget, value, self.page.commands(), check, save)

    def change(self, index: int | None, before: AppRule | None, value: AppRule, focus: str) -> None:
        """A rule that sends the words out of this computer waits, switched off, for a yes."""
        command = form.to_confirm(before, value, self.page.commands())
        if command is None:
            super().change(index, before, value, focus)
            return

        def answered(yes: bool) -> None:
            super(RuleList, self).change(index, before, replace(value, enabled=yes), focus)

        effect = t("What you dictate into {app} goes through “{command}”.", app=value.app,
                   command=command.name)
        confirm(self.page.widget, t("Use this rule?"), f"{effect}\n\n{form.where(command)}",
                t("Use the rule"), answered)
