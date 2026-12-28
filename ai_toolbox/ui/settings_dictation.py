"""The Dictation page of Settings: the engine, hotwords, snippets, a command per app, a box
to try them, and the statistics."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .. import config, dictation, preview, providers, stats
from ..i18n import t
from .common import Adw, Gtk, Pango, idle
from .rows import button_row, confirm, entry, in_background, number, switch
from .settings_engine import EngineGroup, WhisperGroup
from .settings_lists import HotwordsGroup, RuleList, SnippetList


class TryGroup:
    """What a dictation would do with a made-up sentence, worked out here as it is typed."""

    def __init__(self, page: DictationPage):
        self.page = page
        self.group = Adw.PreferencesGroup(title=t("Try it"), description=t(
            "Write what you would say and see what happens to it. Writing here sends nothing."))
        self.spoken = entry(t("Sentence"), "", lambda _text: self.refresh())
        self.app = entry(t("App: app_id or class of the window"), "", lambda _text: self.refresh())
        self.result = Adw.ActionRow(use_markup=False, title_lines=0, subtitle_lines=0)
        self.text = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, selectable=True,
                              css_classes=["monospace"], margin_start=12, margin_end=12, margin_top=10,
                              margin_bottom=10)
        self.text_row = Adw.PreferencesRow(activatable=False, focusable=False, child=self.text)
        self.run = button_row("", "media-playback-start-symbolic", self._run)
        self.run.set_use_markup(False)
        for row in (self.spoken, self.app, self.result, self.text_row, self.run):
            self.group.add(row)
        self._found = preview.Preview("empty")
        self._request = None  # the one under way; compared by identity
        self._handle = None  # what cancels it

    def refresh(self) -> None:
        settings, problem = self.page.settings()
        found = preview.preview(self.spoken.get_text(), self.app.get_text(), settings, self.page.commands())
        if found != self._found:
            self.stop()  # the answer would be to another question
        self._found = found
        if problem:
            self._show(t("Dictation does not start until this is fixed"), problem)
            self.run.set_visible(False)
            return
        if self._request is None:
            is_text = found.kind == "snippet"
            self._show(preview.title(found), "" if is_text else preview.detail(found),
                       preview.detail(found) if is_text else "")
        if found.command:
            model = found.command.model
            self.run.set_title(t("Run it on this text: sends it to {provider} · {model}"
                                 if model.external else "Run it on this text with {provider} · {model}",
                                 provider=model.provider, model=model.model))
        self.run.set_visible(found.command is not None and self._request is None)

    def _show(self, title: str, detail: str, text: str = "") -> None:
        self.result.set_title(title)
        self.result.set_subtitle(detail)
        self.text.set_label(text.replace("\0", "␀"))
        self.text_row.set_visible(bool(text))

    def _run(self) -> None:
        """Only here, and only on a click, does the sentence go to a provider."""
        found, request, chunks = self._found, object(), []

        def done(error: str | None) -> None:
            if request is not self._request:
                return
            self._request = None
            reply = "".join(chunks).strip()
            error = error or ("" if reply else t("empty reply"))
            self.refresh()
            if error:
                self._show(t("{name} failed: {err}", name=found.command.name, err=error), "")
            else:
                self._show(t("Would paste this"), found.command.label, reply)

        model = found.command.model
        prompt = preview.request(found.command, found.text, self.page.glossary(), self.page.context())
        self._request = request
        self._handle = providers.stream_in_thread(model, *prompt, chunks.append, idle(done))
        self._show(t("Waiting for {provider}…", provider=model.provider), "")
        self.run.set_visible(False)

    def stop(self) -> None:
        """Drop the request under way, if there is one."""
        if self._request is not None:
            self._request = None
            self._handle.cancel()


class StatsGroup:
    def __init__(self, page: DictationPage):
        self.page = page
        table = page.stats
        self.group = Adw.PreferencesGroup(title=t("Statistics"), description=t(
            "Daily totals on this computer: numbers, languages, engines and commands. Never your words."))
        self.group.add(switch(t("Count my dictations"), table.get("enabled", True) is True,
                              lambda on: page.set("enabled", on, page.stats)))
        self.speed = number(t("My typing speed"), t("In words per minute, to work out the time saved"),
                            table.get("typing_wpm"), config.Stats().typing_wpm, 1, config.MAX_TYPING_WPM,
                            lambda speed: page.set("typing_wpm", speed, page.stats))
        self.group.add(self.speed)
        self.open = Adw.ActionRow(title=t("Dictation statistics"), activatable=True)
        self.open.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
        self.open.connect("activated", lambda *_: page.open_stats())
        self.group.add(self.open)
        self.reset = button_row(t("Start again from zero"), "user-trash-symbolic", self._ask)
        self.reset.add_css_class("destructive-action")
        self.group.add(self.reset)

    def _ask(self) -> None:
        confirm(self.page.widget, t("Start the statistics again?"),
                t("Every number goes back to zero. The history stays. This cannot be undone."),
                t("Start again"), self._answered, destructive=True)

    def _answered(self, yes: bool) -> None:
        if not yes:
            return
        try:
            stats.reset()
            message = t("The statistics start again from zero.")
        except OSError as err:
            message = str(err)
        self.page.toast(Adw.Toast(title=message, use_markup=False))


class DictationPage:
    """`data` is config.toml as Settings edits it; `save` says that it changed. `commands`
    are the ones of the Commands page, as they are now."""

    def __init__(self, data: dict, *, save: Callable[[], None],
                 commands: Callable[[], dict[str, config.Command]], context: Callable[[], str],
                 toast: Callable[[Adw.Toast], None], open_stats: Callable[[], None]):
        self._data, self._save = data, save
        self.commands, self.context, self.toast, self.open_stats = commands, context, toast, open_stats
        self.spec: dict = data.setdefault("dictation", {})
        self.stats: dict = data.setdefault("stats", {})
        self.whisper_checked = False
        self.whisper_takes_hotwords: bool | None = None  # None: not installed, or not checked yet
        self.widget = Adw.PreferencesPage()
        self.engine, self.whisper = EngineGroup(self), WhisperGroup(self)
        self.hotwords, self.snippets, self.rules = HotwordsGroup(self), SnippetList(self), RuleList(self)
        self.trial, self.totals = TryGroup(self), StatsGroup(self)
        for part in (self.engine, self.whisper, self.hotwords, self.snippets, self.rules, self.trial,
                     self.totals):
            self.widget.add(part.group)
        self.snippets.fill()
        self.rules.fill()
        self.hotwords.list.fill()
        self.refresh()

    def glossary(self) -> tuple[str, ...]:
        return tuple(str(term) for term in self._data.get("glossary", ()) if str(term).strip())

    def settings(self) -> tuple[config.Dictation, str]:
        """[dictation] as a dictation would read it, or the defaults with the engine in it and
        the reason why no dictation would start."""
        try:
            return config.dictation_settings(self.spec), ""
        except config.ConfigError as err:
            folder = self.spec.get("parakeet_dir", "")
            return config.Dictation(engine=self.spec.get("engine", "whisper"),
                                    parakeet_dir=folder if isinstance(folder, str) else ""), str(err)

    def set(self, key: str, value: Any, table: dict | None = None) -> None:
        """An empty text leaves the key out, like the rest of Settings."""
        table = self.spec if table is None else table
        if value == "":
            table.pop(key, None)
        else:
            table[key] = value
        self._save()
        self.refresh()

    def refresh(self) -> None:
        """What follows from the settings. The lists follow their own edits."""
        for part in (self.engine, self.hotwords, self.trial):
            part.refresh()

    def shown(self) -> None:
        """The page comes to the front: the commands may be others by now."""
        self.engine.shown()
        self.rules.fill()
        self.refresh()
        if not self.whisper_checked:
            in_background(dictation.whisper_hotwords, self._whisper_known)  # it starts a Python: slow

    def _whisper_known(self, takes_hotwords: bool | None) -> None:
        self.whisper_checked, self.whisper_takes_hotwords = True, takes_hotwords
        self.refresh()

    def close(self) -> None:
        self.engine.close()
        self.trial.stop()
