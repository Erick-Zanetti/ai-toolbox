"""Settings window: General, Dictation (settings_dictation.py), Commands, Translate, Context.
Changes save on their own (debounced) and are validated by loading the config back."""

from __future__ import annotations

from collections.abc import Callable

from .. import config, desktop, models
from ..drafts import Drafts
from ..i18n import t
from ..store import Store
from .choice import ChoiceRow, choice_row
from .common import Adw, GLib, Gtk, idle, run_window
from .rows import combo as _combo
from .rows import entry as _entry
from .rows import text_area as _text_area
from .settings_dictation import DictationPage

SAVE_DEBOUNCE_MS = 600
NOTIFICATION_LEVELS = ("all", "errors", "off")
OUTPUT_MODES = ("window", "replace")
PROVIDER_KINDS = {
    "claude": "Claude Code CLI · Claude subscription",
    "codex": "Codex CLI · ChatGPT subscription",
    "gemini": "Antigravity CLI · Google account",
    "openai": "OpenAI-compatible server",
}
DEFAULT_PROMPT = "Rewrite the text ...\n\n<text>\n{selection}\n</text>\n"


class Settings:
    def __init__(self, app: Adw.Application):
        self.store = Store()
        self.drafts = Drafts(self.store)
        self.data, self.commands = self.drafts.data, self.drafts.commands
        self.timer = 0
        self.catalog = models.Catalog(post=lambda fn: idle(fn)())
        self.default_followers: list[Callable[[], None]] = []  # rows on the "Default" provider

        self.win = Adw.ApplicationWindow(application=app, title=f"AI Toolbox · {t('Settings')}",
                                         default_width=860, default_height=720)
        self.toasts = Adw.ToastOverlay()
        self.dictation = DictationPage(
            self.data, save=lambda: self._changed("config"),
            commands=lambda: config.resolve(*self.drafts.current()), context=lambda: self.drafts.context,
            toast=self.toasts.add_toast, open_stats=lambda: self._open_stats(app))
        self.stack = stack = Adw.ViewStack()
        stack.add_titled_with_icon(self._general_page(), "general", t("General"),
                                   "preferences-system-symbolic")
        stack.add_titled_with_icon(self.dictation.widget, "dictation", t("Dictation"),
                                   "audio-input-microphone-symbolic")
        stack.add_titled_with_icon(self._commands_page(), "commands", t("Commands"),
                                   "view-list-bullet-symbolic")
        stack.add_titled_with_icon(self._translate_page(), "translate", t("Translate"),
                                   "preferences-desktop-locale-symbolic")
        stack.add_titled_with_icon(self._context_page(), "context", t("Context"),
                                   "user-info-symbolic")
        header = Adw.HeaderBar(title_widget=Adw.ViewSwitcher(
            stack=stack, policy=Adw.ViewSwitcherPolicy.WIDE))
        toolbar = Adw.ToolbarView(content=stack)
        toolbar.add_top_bar(header)
        self.toasts.set_child(toolbar)
        self.win.set_content(self.toasts)
        stack.connect("notify::visible-child", lambda *_: self._page_shown())
        self.win.connect("close-request", lambda *_: self._closing())
        self.drafts.settle()

    def _page_shown(self) -> None:
        if self.stack.get_visible_child() is self.dictation.widget:
            self.dictation.shown()

    def _open_stats(self, app: Adw.Application) -> None:
        from .stats import open_window

        table = self.data.get("stats", {})
        try:
            settings = config.stats_settings(table)
        except config.ConfigError:
            settings = config.Stats()
        open_window(app, settings, config.resolve(self.data, self.commands)).present()

    # ── Saving ────────────────────────────────────────────────────────────

    def _changed(self, what: str) -> None:
        self.drafts.changed(what)
        if self.timer:
            GLib.source_remove(self.timer)
        self.timer = GLib.timeout_add(SAVE_DEBOUNCE_MS, self._flush)

    def _flush(self) -> bool:
        self.timer = 0
        if not self.drafts.pending:
            return False
        if reason := self.drafts.save():
            self._show_error(t("Not saved: {err}", err=reason))
            return False
        try:
            config.load(self.store.dir)
        except config.ConfigError as err:
            self._show_error(t("Config error: {err}", err=err))
        return False

    def _show_error(self, message: str) -> None:
        self.toasts.add_toast(Adw.Toast(title=message, use_markup=False, timeout=6))

    def _closing(self) -> bool:
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = 0
        self.dictation.close()
        if reason := self.drafts.save():  # nobody would see it in the window
            desktop.notify(t("Settings not saved: {err}", err=reason), urgency="critical")
        return False

    def _set(self, table: dict, key: str, value, what: str = "config") -> None:
        if value in ("", None):
            table.pop(key, None)
        else:
            table[key] = value
        self._changed(what)

    # ── Pages ─────────────────────────────────────────────────────────────

    def _providers(self) -> list[str]:
        return list(self.data.get("providers", {}))

    def _default_provider(self) -> str:
        names = self._providers()
        return self.data.get("default_provider", names[0] if names else "")

    def _request_models(self, name: str | None, answer: Callable[[list[str]], None]) -> None:
        """Models of provider `name` (None: the default provider), maybe later."""
        name = name or self._default_provider()
        self.catalog.request(name, self.data.get("providers", {}).get(name, {}), answer)

    def _model_rows(self, table: dict, set_value: Callable[[str, object], None]) -> list[Gtk.Widget]:
        """Provider and model dropdowns for a command or a translation mode. The
        model list follows the provider picked beside it."""
        names = [t("Default"), *self._providers()]
        provider = table.get("provider")
        model = ChoiceRow(t("Model"), table.get("model", ""), lambda v: set_value("model", v),
                          empty_label=t("Provider default"))
        asked: list[str | None] = [None]

        def load(name: str | None, keep_unknown: bool = True) -> None:
            asked[0] = name

            def answer(known: list[str]) -> None:
                if asked[0] == name:  # ignore a late answer for a provider no longer picked
                    model.set_known(known, keep_unknown)

            self._request_models(name, answer)

        def pick(index: int) -> None:
            name = None if index == 0 else names[index]
            set_value("provider", name)
            load(name, keep_unknown=False)

        def follow_default() -> None:
            if asked[0] is None:
                load(None)

        self.default_followers.append(follow_default)
        load(provider if provider in names[1:] else None)
        return [_combo(t("Provider"), names, names.index(provider) if provider in names else 0, pick),
                model.row]

    def _general_page(self) -> Adw.PreferencesPage:
        page = Adw.PreferencesPage()

        behavior = Adw.PreferencesGroup(title=t("Behavior"))
        level = self.data.get("notifications", "all")
        behavior.add(_combo(
            t("Notifications"),
            [t("All"), t("Errors only"), t("Off")],
            NOTIFICATION_LEVELS.index(level) if level in NOTIFICATION_LEVELS else 0,
            lambda i: self._set(self.data, "notifications", NOTIFICATION_LEVELS[i]),
            t("Progress and results of commands that replace text directly"),
        ))
        fallback = Adw.SwitchRow(title=t("Copy when nothing is highlighted"),
                                 subtitle=t("Sends Ctrl+C to the app (never to terminals)"),
                                 active=bool(self.data.get("copy_fallback", False)))
        fallback.connect("notify::active",
                         lambda r, _p: self._set(self.data, "copy_fallback", r.get_active()))
        behavior.add(fallback)
        kept = self.data.setdefault("history", {})
        keep = Adw.SwitchRow(title=t("Keep a history"),
                             subtitle=t("Recent results, under History in the palette. "
                                        "Stays on this computer."),
                             active=bool(kept.get("enabled", True)))
        keep.connect("notify::active", lambda r, _p: self._set(kept, "enabled", r.get_active()))
        behavior.add(keep)
        page.add(behavior)

        words = Adw.PreferencesGroup(
            title=t("Personal dictionary"),
            description=t("Product names, acronyms and jargon that commands and "
                          "translations must never change."))
        words.add(_entry(t("Terms (comma separated)"), ", ".join(self.data.get("glossary", [])),
                         lambda v: self._set(self.data, "glossary",
                                             [x.strip() for x in v.split(",") if x.strip()] or None)))
        page.add(words)

        accounts = Adw.PreferencesGroup(
            title=t("AI accounts"),
            description=t("claude, codex and gemini use your logged-in CLIs; openai is any "
                          "OpenAI-compatible server such as Ollama."))
        names = self._providers()
        default = self._default_provider()

        def pick_default(index: int) -> None:
            self._set(self.data, "default_provider", names[index])
            for follow in self.default_followers:
                follow()

        accounts.add(_combo(t("Default provider"), names,
                            names.index(default) if default in names else 0, pick_default))
        for name, provider in self.data.get("providers", {}).items():
            accounts.add(self._provider_row(name, provider))
        if not any(p.get("type") == "openai" for p in self.data.get("providers", {}).values()):
            add = Adw.ButtonRow(title=t("Add local models (Ollama)"),
                                start_icon_name="list-add-symbolic")
            add.connect("activated", lambda *_: self._add_ollama())
            accounts.add(add)
        page.add(accounts)
        return page

    def _provider_row(self, name: str, provider: dict) -> Adw.ExpanderRow:
        kind = provider.get("type", name)
        row = Adw.ExpanderRow(title=name)
        reasoning = None

        def subtitle() -> None:
            row.set_subtitle(f"{t(PROVIDER_KINDS.get(kind, kind))}  ·  {provider.get('model', '')}")

        def pick_model(value: str) -> None:
            self._set(provider, "model", value)
            subtitle()
            if reasoning is not None:
                reasoning.set_known(models.codex_reasoning(value))

        subtitle()
        model = ChoiceRow(t("Default model"), provider.get("model", ""), pick_model)
        self.catalog.request(name, provider, model.set_known)
        row.add_row(model.row)
        if kind == "codex":
            reasoning = choice_row(t("Reasoning effort"), provider.get("reasoning", ""),
                                   models.codex_reasoning(provider.get("model", "")),
                                   lambda v: self._set(provider, "reasoning", v),
                                   empty_label=t("Model default"))
            row.add_row(reasoning.row)
        if kind == "openai":
            row.add_row(_entry(t("Server URL"), provider.get("base_url", ""),
                               lambda v: self._set(provider, "base_url", v)))
            row.add_row(_entry(t("API key variable (optional)"), provider.get("api_key_env", ""),
                               lambda v: self._set(provider, "api_key_env", v)))
        return row

    def _add_ollama(self) -> None:
        self.data.setdefault("providers", {})["ollama"] = {
            "type": "openai", "base_url": "http://localhost:11434/v1", "model": "llama3.2"}
        self._changed("config")
        self._flush()
        self.toasts.add_toast(Adw.Toast(title=t("Added. Reopen settings to edit it."), timeout=4))

    def _command_row(self, command_id: str, group: Adw.PreferencesGroup) -> Adw.ExpanderRow:
        cmd = self.commands[command_id]
        what = f"cmd:{command_id}"
        row = Adw.ExpanderRow(title=cmd.get("name", command_id))

        def subtitle() -> str:
            mode = t("Replaces directly") if cmd.get("output") == "replace" else t("Shows a window")
            provider = cmd.get("provider", self.data.get("default_provider", ""))
            model = cmd.get("model", "")
            return f"{mode}  ·  {provider}{' · ' + model if model else ''}"

        def update(key: str, value) -> None:
            self._set(cmd, key, value, what)
            row.set_subtitle(subtitle())
            if key == "name":
                row.set_title(value or command_id)

        row.set_subtitle(subtitle())
        row.add_row(_entry(t("Name"), cmd.get("name", ""), lambda v: update("name", v)))
        output = cmd.get("output", "window")
        row.add_row(_combo(
            t("Result"), [t("Show a window"), t("Replace directly")],
            OUTPUT_MODES.index(output) if output in OUTPUT_MODES else 0,
            lambda i: update("output", OUTPUT_MODES[i])))
        for widget in self._model_rows(cmd, update):
            row.add_row(widget)
        row.add_row(_entry(t("Icon name"), cmd.get("icon", ""), lambda v: update("icon", v)))

        prompt = Adw.PreferencesRow(activatable=False)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_top=10,
                      margin_bottom=10, margin_start=12, margin_end=12)
        box.append(Gtk.Label(label=t("Prompt  ·  {selection} {clipboard} {context}"),
                             xalign=0, css_classes=["dim-label", "caption"]))
        box.append(_text_area(cmd.get("prompt", ""), lambda v: update("prompt", v)))
        prompt.set_child(box)
        row.add_row(prompt)

        delete = Adw.ButtonRow(title=t("Delete command"), start_icon_name="user-trash-symbolic")
        delete.add_css_class("destructive-action")

        def remove(*_) -> None:
            self.commands.pop(command_id, None)
            self.drafts.pending.discard(what)
            self.store.delete_command(command_id)
            group.remove(row)

        delete.connect("activated", remove)
        row.add_row(delete)
        return row

    def _commands_page(self) -> Adw.PreferencesPage:
        page = Adw.PreferencesPage()
        group = Adw.PreferencesGroup(
            title=t("Commands"),
            description=t("Each command runs a prompt on the selected text."))
        add = Gtk.Button(icon_name="list-add-symbolic", tooltip_text=t("New command"),
                         css_classes=["flat"])
        group.set_header_suffix(add)
        for command_id in self.commands:
            group.add(self._command_row(command_id, group))

        def new(*_) -> None:
            name = t("New command")
            command_id = self.store.new_command_id(name)
            self.commands[command_id] = {"name": name, "output": "window", "prompt": DEFAULT_PROMPT}
            self._changed(f"cmd:{command_id}")
            row = self._command_row(command_id, group)
            group.add(row)
            row.set_expanded(True)

        add.connect("clicked", new)
        page.add(group)
        return page

    def _translate_page(self) -> Adw.PreferencesPage:
        page = Adw.PreferencesPage()
        tr = self.data.setdefault("translate", {})
        pair = list(tr.get("pair", ["English", "Portuguese (Brazil)"]))

        def set_pair(index: int, value: str) -> None:
            pair[index] = value
            self._set(tr, "pair", list(pair))

        langs = Adw.PreferencesGroup(
            title=t("Languages"),
            description=t("Auto target: text in one language of the pair goes to the other."))
        langs.add(_entry(t("Language A"), pair[0], lambda v: set_pair(0, v)))
        langs.add(_entry(t("Language B"), pair[1], lambda v: set_pair(1, v)))
        langs.add(_entry(t("More languages (comma separated)"), ", ".join(tr.get("languages", [])),
                         lambda v: self._set(tr, "languages",
                                             [x.strip() for x in v.split(",") if x.strip()])))
        page.add(langs)

        for key, title in (("literal", t("Literal translation")),
                           ("contextual", t("Translation with context"))):
            spec = tr.setdefault(key, {})
            group = Adw.PreferencesGroup(title=title)
            for widget in self._model_rows(spec, lambda k, v, s=spec: self._set(s, k, v)):
                group.add(widget)
            page.add(group)
        return page

    def _context_page(self) -> Adw.PreferencesPage:
        page = Adw.PreferencesPage()
        group = Adw.PreferencesGroup(
            title=t("About you"),
            description=t("Used by translation with context and by commands with {context}: "
                          "who you are, who you write to, the tone you want."))

        def update(text: str) -> None:
            self.drafts.context = text
            self._changed("context")

        group.add(_text_area(self.drafts.context, update, height=360))
        page.add(group)
        return page


def open_window(app: Adw.Application) -> Adw.ApplicationWindow:
    return Settings(app).win


def show() -> int:
    return run_window(open_window)
