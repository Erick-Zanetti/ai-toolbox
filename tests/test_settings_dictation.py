"""The Dictation page of Settings, from the click to config.toml."""

import threading
import time

import pytest

gi = pytest.importorskip("gi")

from ai_toolbox import config, desktop, dictation, parakeet, providers, stats  # noqa: E402
from ai_toolbox.download import Cancelled, InstallError  # noqa: E402
from ai_toolbox.store import Store  # noqa: E402

BASE = '''[providers.claude]
model = "haiku"

[providers.local]
type = "openai"
base_url = "http://localhost:11434/v1"
model = "llama3.2"
'''
FULL = BASE + '''
[dictation]
engine = "parakeet"
then = "fix"
hotwords = ["Hyprland", "Solr"]

[[dictation.snippets]]
trigger = "assinatura"
text = "  Abraço,\\r\\nEu\\u0000\\n"

[[dictation.apps]]
app = "Slack"
command = "fix"
enabled = false

[[dictation.apps]]
app = "foot"
command = ""
'''
DAMAGED = BASE + '''
[[dictation.snippets]]
trigger = "x"

[[dictation.apps]]
app = "Slack"

[[dictation.apps]]
app = "foot"
command = "gone"
'''


@pytest.fixture
def gtk():
    """GTK starts here, not at import: see test_choice_row.py."""
    try:
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
    except ValueError:
        pytest.skip("GTK 4 / libadwaita not installed")
    from gi.repository import Adw, Gtk

    if not Gtk.init_check():
        pytest.skip("no display")
    Adw.init()
    return Gtk


@pytest.fixture
def open_settings(gtk, tmp_path, monkeypatch):
    """Settings over a config of its own, at the Dictation page. Nothing around it is real."""
    from ai_toolbox.ui import settings

    monkeypatch.setattr(settings, "Store", lambda: Store(tmp_path))
    monkeypatch.setattr(dictation, "whisper_hotwords", lambda: True)
    monkeypatch.setattr(desktop, "detect", lambda: desktop.Desktop())
    monkeypatch.setattr(desktop, "notify", lambda body, **_: notes.append(body))
    monkeypatch.setattr(providers, "start", lambda *_: pytest.fail("a provider was called"))
    monkeypatch.setattr(stats, "STATS_FILE", tmp_path / "stats.json")
    for name in ("DATA_DIR", "VENV", "MODEL_DIR"):
        monkeypatch.setattr(parakeet, name, tmp_path / "data" / name)
    monkeypatch.setattr(parakeet, "install", lambda *_: pytest.fail("installed something"))
    notes, opened = [], []

    def make(text=BASE):
        (tmp_path / "commands").mkdir(exist_ok=True)
        for command_id, provider in (("fix", "claude"), ("offline", "local")):
            (tmp_path / "commands" / f"{command_id}.toml").write_text(
                f'name = "{command_id.title()}"\nprovider = "{provider}"\n'
                f'prompt = "{command_id}: {{selection}}"\n')
        (tmp_path / "config.toml").write_text(text)
        window = settings.Settings(None)
        window.notes = notes
        window.stack.set_visible_child_name("dictation")
        window.win.present()
        opened.append(window)
        return window

    yield make
    for window in opened:
        window.win.close()


def spin(until=lambda: False, seconds=0.05):
    """Let the main loop run until something happens (at most 5 s), or for a moment."""
    from gi.repository import GLib

    context, end = GLib.MainContext.default(), time.monotonic() + (seconds if not until() else 0)
    limit = time.monotonic() + 5
    while time.monotonic() < end or (seconds == 0 and not until()):
        assert time.monotonic() < limit, "it did not happen"
        if not context.iteration(False):
            time.sleep(0.002)


def wait(until):
    spin(until, 0)
    assert until()


def every(widget, kind):
    found, child = [widget] if isinstance(widget, kind) else [], widget.get_first_child()
    while child:
        found += every(child, kind)
        child = child.get_next_sibling()
    return found


def titled(widget, title):
    from gi.repository import Adw

    found = [row for row in every(widget, Adw.PreferencesRow) if row.get_title() == title]
    assert found, title
    return found[0]  # an expander holds another row with its title


def click(row, tooltip):
    from gi.repository import Gtk

    [button] = [b for b in every(row, Gtk.Button) if b.get_tooltip_text() == tooltip]
    assert button.get_sensitive()
    button.emit("clicked")


def turn(row, on):
    from gi.repository import Gtk

    [switch] = every(row, Gtk.Switch)
    switch.set_active(on)


def answer(window, response):
    """Press a button of the question that is open, and return what it said."""
    from gi.repository import Adw, Gtk

    dialog = window.win.get_visible_dialog()
    assert isinstance(dialog, Adw.AlertDialog)
    body, label = dialog.get_body(), dialog.get_response_label(response)
    next(b for b in every(dialog, Gtk.Button) if b.get_label() == label).emit("clicked")
    return body


def saved(window):
    """[dictation] as the file has it, after the pending edits."""
    window._flush()
    return window.store.config().get("dictation", {})


def write(window, **texts):
    """Fill in the open dialog: `line` is its entry, `text` its text area."""
    from gi.repository import Adw, Gtk

    dialog = window.win.get_visible_dialog()
    if "line" in texts:
        every(dialog, Adw.EntryRow)[0].set_text(texts["line"])
    if "text" in texts:
        [view] = every(dialog, Gtk.TextView)
        view.get_buffer().set_text(texts["text"])
    return dialog


def save(dialog):
    """Whether Save was on, after pressing it."""
    from gi.repository import Gtk

    [button] = [b for b in every(dialog, Gtk.Button) if b.get_label() == "Save"]
    if button.get_sensitive():
        button.emit("clicked")
        return True
    return False


def reason(dialog):
    from gi.repository import Gtk

    [label] = [x for x in every(dialog, Gtk.Label) if x.has_css_class("error")]
    return label.get_label().lower() if label.get_visible() else ""


# ── Opening ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("text", [BASE, FULL, DAMAGED], ids=["old", "new", "damaged"])
def test_opening_and_closing_changes_nothing(open_settings, text, tmp_path):
    window = open_settings("# mine\n" + text)
    spin()
    window.win.close()
    assert (tmp_path / "config.toml").read_text() == "# mine\n" + text
    assert window.notes == []


def test_a_damaged_config_says_what_is_wrong_and_can_be_repaired(open_settings):
    window = open_settings(DAMAGED)
    page = window.dictation
    assert "no text" in titled(page.widget, "x").get_subtitle()
    assert "needs a command" in titled(page.widget, "A rule that cannot be read").get_subtitle()
    assert "'gone' does not exist" in titled(page.widget, "foot").get_subtitle()
    assert titled(page.widget, "Dictation does not start until this is fixed")

    click(titled(page.widget, "A rule that cannot be read"), "Remove")
    click(titled(page.widget, "x"), "Edit")
    assert save(write(window, text="now with a text"))
    assert saved(window) == {"snippets": [{"trigger": "x", "text": "now with a text"}],
                             "apps": [{"app": "foot", "command": "gone"}]}
    config.load(window.store.dir)


def test_lists_that_are_no_lists_can_be_looked_at_but_not_edited(open_settings, tmp_path):
    text = BASE + '[dictation]\nsnippets = "x"\nhotwords = "y"\napps = 3\n'
    window = open_settings(text)
    assert not titled(window.dictation.widget, "Add a snippet").get_sensitive()
    assert not titled(window.dictation.widget, "Add a rule").get_sensitive()
    assert not titled(window.dictation.widget, "Add hotwords").get_sensitive()
    window.win.close()
    assert (tmp_path / "config.toml").read_text() == text


# ── Snippets ───────────────────────────────────────────────────────────────

def test_a_snippet_is_added_edited_switched_off_and_removed(open_settings):
    window = open_settings()
    page = window.dictation.widget
    titled(page, "Add a snippet").emit("activated")
    dialog = write(window)
    assert not save(dialog) and "trigger" in reason(dialog)
    write(window, line="assinatura")
    assert not save(dialog) and "no text" in reason(dialog)
    write(window, text=" Abraço,\n\n\tEu 'x' \"y\"\n\n")
    assert reason(dialog) == "" and save(dialog)
    first = {"trigger": "assinatura", "text": " Abraço,\n\n\tEu 'x' \"y\"\n\n"}
    assert saved(window) == {"snippets": [first]}

    titled(page, "Add a snippet").emit("activated")
    dialog = write(window, line="Assinatura!", text="other")
    assert not save(dialog) and "two snippets" in reason(dialog)
    dialog.force_close()

    turn(titled(page, "assinatura"), False)
    assert saved(window) == {"snippets": [{**first, "enabled": False}]}
    turn(titled(page, "assinatura"), True)
    assert saved(window) == {"snippets": [first]}
    click(titled(page, "assinatura"), "Remove")
    assert saved(window) == {"snippets": []}


def test_editing_only_the_phrase_keeps_every_character_of_the_text(open_settings):
    window = open_settings(FULL)
    before = saved(window)["snippets"][0]["text"]
    assert before == "  Abraço,\r\nEu\0\n"
    click(titled(window.dictation.widget, "assinatura"), "Edit")
    assert save(write(window, line="sig"))
    assert saved(window)["snippets"] == [{"trigger": "sig", "text": before}]


def test_switching_on_a_second_snippet_for_the_same_phrase_is_refused(open_settings):
    window = open_settings(BASE + '[[dictation.snippets]]\ntrigger = "a"\ntext = "1"\n'
                                  '[[dictation.snippets]]\ntrigger = "A."\ntext = "2"\nenabled = false\n')
    before = saved(window)
    turn(titled(window.dictation.widget, "A."), True)
    spin()
    assert saved(window) == before
    from gi.repository import Gtk

    assert not every(titled(window.dictation.widget, "A."), Gtk.Switch)[0].get_active()


def test_what_was_removed_can_be_put_back(open_settings):
    window = open_settings(FULL)
    before, toasts = saved(window), []
    window.dictation.toast = toasts.append
    click(titled(window.dictation.widget, "assinatura"), "Remove")
    assert saved(window)["snippets"] == []
    toasts[0].emit("button-clicked")
    assert saved(window) == before


# ── Hotwords ───────────────────────────────────────────────────────────────

def test_hotwords_are_added_edited_and_removed(open_settings):
    window = open_settings()
    page = window.dictation.widget
    titled(page, "Add hotwords").emit("activated")
    assert save(write(window, line="Hyprland, Solr"))
    assert saved(window) == {"hotwords": ["Hyprland", "Solr"]}
    click(titled(page, "Solr"), "Edit")
    dialog = write(window, line="hyprland")
    assert not save(dialog) and "already" in reason(dialog)
    write(window, line="Codex")
    assert save(dialog)
    click(titled(page, "Hyprland"), "Remove")
    assert saved(window) == {"hotwords": ["Codex"]}


def test_the_page_says_how_many_hotwords_are_used_and_when_the_engine_ignores_them(
        open_settings, monkeypatch):
    monkeypatch.setattr(dictation, "whisper_hotwords", lambda: False)
    window = open_settings('glossary = ["Titan"]\n' + BASE + '[dictation]\nhotwords = ["Solr"]\n')
    group = window.dictation.hotwords
    assert group.expander.get_subtitle() == "1 term goes to the engine"
    titled(group.group, "Also use the personal dictionary").set_active(True)
    assert group.expander.get_subtitle() == "2 terms go to the engine"
    wait(group.note_row.get_visible)
    assert "ignores the hotwords" in group.note.get_label()
    titled(group.group, "Use the hotwords").set_active(False)
    assert group.expander.get_subtitle() == "0 terms go to the engine" and not group.note_row.get_visible()
    assert saved(window) == {"hotwords": ["Solr"], "hotwords_enabled": False, "hotwords_from_glossary": True}


# ── A command per app ──────────────────────────────────────────────────────

def pick(window, label):
    """Choose a command in the open dialog."""
    from gi.repository import Adw

    row = every(window.win.get_visible_dialog(), Adw.ComboRow)[-1]
    model = row.get_model()
    row.set_selected([model.get_string(i) for i in range(model.get_n_items())].index(label))
    return row


def add_rule(window, app, command):
    titled(window.dictation.widget, "Add a rule").emit("activated")
    dialog = write(window, line=app)
    row = pick(window, command)
    return dialog, row


@pytest.mark.parametrize(("response", "enabled"), [("yes", {}), ("cancel", {"enabled": False})])
def test_a_rule_that_sends_the_words_away_needs_a_yes(open_settings, response, enabled):
    window = open_settings()
    dialog, row = add_rule(window, "Slack", "Fix · claude")
    assert row.get_subtitle() == "Sends the transcript to claude · haiku"
    assert save(dialog)
    assert "apps" not in saved(window)  # not before the answer
    assert "Sends the transcript to claude · haiku" in answer(window, response)
    assert saved(window) == {"apps": [{"app": "Slack", "command": "fix", **enabled}]}


@pytest.mark.parametrize(("response", "enabled"), [("yes", {}), ("cancel", {"enabled": False})])
def test_so_does_its_switch(open_settings, response, enabled):
    window = open_settings(FULL)
    turn(titled(window.dictation.widget, "Slack"), True)
    assert saved(window)["apps"][0]["enabled"] is False
    assert "Sends the transcript to claude · haiku" in answer(window, response)
    assert saved(window)["apps"][0] == {"app": "Slack", "command": "fix", **enabled}
    from gi.repository import Gtk

    [switch] = every(titled(window.dictation.widget, "Slack"), Gtk.Switch)
    assert switch.get_active() is (response == "yes")
    if response == "yes":
        turn(titled(window.dictation.widget, "Slack"), False)  # off needs no answer
        assert saved(window)["apps"][0]["enabled"] is False


@pytest.mark.parametrize(("label", "command"), [("As spoken", ""), ("Offline · local", "offline")])
def test_what_stays_on_this_computer_asks_nothing(open_settings, label, command):
    window = open_settings()
    dialog, _row = add_rule(window, "foot", label)
    assert save(dialog) and window.win.get_visible_dialog() is None
    assert saved(window) == {"apps": [{"app": "foot", "command": command}]}


def test_a_rule_that_changes_to_a_command_that_sends_asks_again(open_settings):
    window = open_settings(BASE + '[[dictation.apps]]\napp = "foot"\ncommand = "offline"\n')
    click(titled(window.dictation.widget, "foot"), "Edit")
    pick(window, "Fix · claude")
    assert save(window.win.get_visible_dialog())
    answer(window, "cancel")
    assert saved(window)["apps"] == [{"app": "foot", "command": "fix", "enabled": False}]


def test_the_rules_keep_the_order_they_are_given(open_settings):
    window = open_settings(FULL)
    page = window.dictation.widget
    from gi.repository import Gtk

    up = [b for b in every(titled(page, "Slack"), Gtk.Button) if b.get_tooltip_text() == "Move up"]
    assert not up[0].get_sensitive()  # the first one
    click(titled(page, "Slack"), "Move down")
    assert [rule["app"] for rule in saved(window)["apps"]] == ["foot", "Slack"]
    click(titled(page, "Slack"), "Move up")
    assert [rule["app"] for rule in saved(window)["apps"]] == ["Slack", "foot"]


def focused(window):
    return window.win.get_focus()


def test_the_keyboard_stays_where_it_was_after_each_change(open_settings):
    """The rows are made again: without this, every step would start from the top of the page."""
    window = open_settings(FULL)
    rules, page = window.dictation.rules, window.dictation.widget
    click(titled(page, "Slack"), "Move down")
    assert focused(window) is rules.rows[1]["up"]  # it is the last one: no further down
    click(titled(page, "Slack"), "Edit")
    assert save(window.win.get_visible_dialog())
    spin()
    assert focused(window) is rules.rows[1]["edit"]
    turn(titled(page, "foot"), False)
    assert focused(window) is rules.rows[0]["switch"]
    click(titled(page, "Slack"), "Remove")
    assert focused(window) is rules.rows[0]["remove"]
    click(titled(page, "foot"), "Remove")
    assert focused(window) is titled(page, "Add a rule")


def test_an_open_window_can_be_picked_instead_of_typed(open_settings, monkeypatch):
    class Desk(desktop.Desktop):
        def app_ids(self):
            return ["dev.aitoolbox.AiToolbox", "foot", "Slack"]

    monkeypatch.setattr(desktop, "detect", Desk)
    window = open_settings()
    titled(window.dictation.widget, "Add a rule").emit("activated")
    dialog = window.win.get_visible_dialog()
    row = titled(dialog, "Or pick a window that is open now")
    wait(row.get_visible)
    model = row.get_model()
    assert [model.get_string(i) for i in range(model.get_n_items())] == ["Choose…", "foot", "Slack"]
    row.set_selected(2)
    assert save(dialog) and saved(window) == {"apps": [{"app": "Slack", "command": ""}]}


def test_a_command_deleted_in_its_page_leaves_a_rule_that_says_so(open_settings):
    window = open_settings(FULL)
    window.stack.set_visible_child_name("commands")
    row = titled(window.stack.get_visible_child(), "Fix")
    titled(row, "Delete command").emit("activated")
    window.stack.set_visible_child_name("dictation")
    page = window.dictation
    assert "'fix' does not exist" in titled(page.widget, "Slack").get_subtitle()
    assert "'fix' does not exist" in page.engine.then.row.get_subtitle()
    click(titled(page.widget, "Slack"), "Edit")
    dialog = window.win.get_visible_dialog()
    assert not save(dialog) and "does not exist" in reason(dialog)
    pick(window, "As spoken")
    assert save(dialog)
    assert saved(window)["apps"][0] == {"app": "Slack", "command": "", "enabled": False}
    assert saved(window)["then"] == "fix"  # nobody chose another one


# ── The engine ─────────────────────────────────────────────────────────────

def test_the_engine_and_what_runs_after_it_are_saved(open_settings):
    window = open_settings()
    engine = window.dictation.engine
    engine.engine.set_selected(1)
    assert "Whisper does the dictation" in engine.engine.get_subtitle()
    engine.then.row.set_selected(1)
    assert engine.then.row.get_subtitle() == "Sends the transcript to claude · haiku"
    assert saved(window) == {"engine": "parakeet", "then": "fix"}
    engine.then.row.set_selected(0)
    engine.idle.set_value(3)
    assert saved(window) == {"engine": "parakeet", "idle_unload_minutes": 3}


def test_a_wrong_language_or_folder_is_not_saved_and_says_why(open_settings):
    window = open_settings()
    page = window.dictation
    for field, wrong in ((page.whisper.language, "português"), (page.engine.folder, "/nowhere")):
        field.row.set_text(wrong)
        field.row.emit("apply")
        assert field.reason_row.get_visible() and field.reason.get_label()
        assert saved(window) == {}
    page.whisper.language.row.set_text(" PT ")
    page.whisper.language.row.emit("apply")
    assert saved(window) == {"language": "pt"} and not page.whisper.language.reason_row.get_visible()


def test_parakeet_says_what_it_is_before_anything_is_downloaded(open_settings):
    row = open_settings().dictation.engine.parakeet
    told = f"{row.row.get_title()}\n{row.row.get_subtitle()}"
    for part in ("Parakeet", "CC-BY-4.0", "772 MB", parakeet.SOURCE):
        assert part in told
    assert row.install_button.get_visible() and not row.remove_button.get_visible()


def installing(monkeypatch, ends):
    """An installation that reports 100 of 600 MB, waits for `go` or the cancel, and `ends`."""
    go, seen = threading.Event(), []

    def install(on_progress, cancelled, with_model=True):
        seen.append(with_model)
        on_progress("runtime", 0, 100)
        on_progress("model", 100_000_000, 600_000_000)
        while not go.wait(0.01):
            if cancelled.is_set():
                seen.append("cancelled")
                raise Cancelled
        ends()

    monkeypatch.setattr(parakeet, "install", install)
    return go, seen


def test_the_installation_shows_its_progress_and_can_be_cancelled(open_settings, monkeypatch):
    _go, seen = installing(monkeypatch, lambda: None)
    row = open_settings().dictation.engine.parakeet
    row.install_button.emit("clicked")
    assert row.progress_row.get_visible() and not row.install_button.get_visible()
    wait(lambda: "100 of 600 MB" in row.doing.get_label())
    assert row.bar.get_fraction() == pytest.approx(1 / 6)
    [cancel] = [b for b in every(row.progress_row, type(row.install_button)) if b.get_label() == "Cancel"]
    cancel.emit("clicked")
    wait(lambda: not row.progress_row.get_visible())
    assert seen == [True, "cancelled"] and row.install_button.get_visible()
    assert "is kept" in row.row.get_subtitle()


def test_a_finished_installation_shows_as_installed(open_settings, monkeypatch):
    ready = []
    go, _seen = installing(monkeypatch, lambda: ready.append(1))
    monkeypatch.setattr(parakeet, "problem", lambda _s: "" if ready else "runtime not installed")
    monkeypatch.setattr(parakeet, "runtime_installed", lambda: bool(ready))
    row = open_settings().dictation.engine.parakeet
    row.install_button.emit("clicked")
    go.set()
    wait(lambda: row.row.get_subtitle().startswith("Installed"))
    assert not row.install_button.get_visible() and not row.progress_row.get_visible()


def test_a_failed_installation_says_why(open_settings, monkeypatch):
    def fail():
        raise InstallError("no space")

    go, _seen = installing(monkeypatch, fail)
    row = open_settings().dictation.engine.parakeet
    row.install_button.emit("clicked")
    go.set()
    wait(lambda: "no space" in row.row.get_subtitle())
    assert row.install_button.get_visible()


def test_closing_the_window_cancels_the_installation(open_settings, monkeypatch):
    _go, seen = installing(monkeypatch, lambda: None)
    window = open_settings()
    window.dictation.engine.parakeet.install_button.emit("clicked")
    window.win.close()
    assert seen[-1] == "cancelled"
    spin()  # what the thread still had to say finds nobody


@pytest.mark.parametrize(("response", "removed"), [("yes", 1), ("cancel", 0)])
def test_removing_parakeet_asks_first(open_settings, monkeypatch, response, removed):
    calls = []
    monkeypatch.setattr(parakeet, "anything_to_remove", lambda: not calls)
    monkeypatch.setattr(parakeet, "remove", lambda: calls.append(1))
    window = open_settings()
    row = window.dictation.engine.parakeet
    row.remove_button.emit("clicked")
    answer(window, response)
    spin()
    assert len(calls) == removed and row.remove_button.get_visible() is (not removed)


# ── Try it ─────────────────────────────────────────────────────────────────

def shown(trial):
    text = trial.text.get_label() if trial.text_row.get_visible() else ""
    return trial.result.get_title(), trial.result.get_subtitle(), text


def test_the_box_answers_while_you_type_and_sends_nothing(open_settings):
    trial = open_settings(FULL.replace("\\u0000", "")).dictation.trial
    trial.spoken.set_text("Assinatura.")
    assert shown(trial) == ("Pastes this snippet, exactly as saved: assinatura", "", "  Abraço,\r\nEu\n")
    assert not trial.run.get_visible()
    trial.spoken.set_text("bom dia")
    assert shown(trial)[0] == "Runs Fix · claude · haiku" and trial.run.get_visible()
    assert trial.run.get_title() == "Run it on this text: sends it to claude · haiku"
    trial.app.set_text("foot")
    assert shown(trial) == ("Pastes it as spoken", "The rule for foot decides", "")
    assert not trial.run.get_visible()  # and providers.start fails the test when it is called


class Provider:
    def __init__(self, reply):
        self.reply, self.go, self.cancelled = reply, threading.Event(), False

    def chunks(self):
        assert self.go.wait(5)
        if isinstance(self.reply, Exception):
            raise self.reply
        yield self.reply

    def cancel(self):
        self.cancelled = True
        self.go.set()


@pytest.mark.parametrize(("reply", "expected"), [
    ("Bom dia!", ("Would paste this", "Fix · claude", "Bom dia!")),
    (providers.ProviderError("limit reached"), ("Fix failed: limit reached", "", "")),
    ("  ", ("Fix failed: empty reply", "", ""))])
def test_the_sentence_is_sent_only_on_a_click(open_settings, monkeypatch, reply, expected):
    provider, sent = Provider(reply), []
    trial = open_settings(FULL).dictation.trial
    trial.spoken.set_text("bom dia")
    monkeypatch.setattr(providers, "start", lambda *request: sent.append(request) or provider)
    spin()
    assert sent == []
    trial.run.emit("activated")
    assert shown(trial)[0] == "Waiting for claude…" and not trial.run.get_visible()
    provider.go.set()
    wait(lambda: shown(trial) == expected)
    assert len(sent) == 1 and "fix: bom dia" in sent[0][2] and trial.run.get_visible()
    trial.spoken.set_text("bom dia a todos")
    assert shown(trial)[0] == "Runs Fix · claude · haiku"  # the answer was to another sentence


@pytest.mark.parametrize("by", ["typing", "closing"])
def test_an_answer_nobody_waits_for_is_stopped(open_settings, monkeypatch, by):
    provider = Provider("late")
    window = open_settings(FULL)
    trial = window.dictation.trial
    trial.spoken.set_text("bom dia")
    monkeypatch.setattr(providers, "start", lambda *_: provider)
    trial.run.emit("activated")
    spin()
    trial.spoken.set_text("outra") if by == "typing" else window.win.close()
    wait(lambda: provider.cancelled)
    spin()
    assert "late" not in shown(trial)


# ── Statistics ─────────────────────────────────────────────────────────────

def test_the_statistics_settings_are_saved(open_settings):
    window = open_settings()
    group = window.dictation.totals
    titled(group.group, "Count my dictations").set_active(False)
    group.speed.set_value(75)
    window._flush()
    assert window.store.config()["stats"] == {"enabled": False, "typing_wpm": 75}


@pytest.mark.parametrize(("response", "left"), [("yes", False), ("cancel", True)])
def test_a_reset_asks_first(open_settings, response, left):
    window = open_settings()
    stats.STATS_FILE.write_text('{"since": "2026-12-28"}')
    window.dictation.totals.reset.emit("activated")
    answer(window, response)
    assert stats.STATS_FILE.exists() is left


# ── The file changes behind the window ─────────────────────────────────────

def test_a_hand_edit_made_meanwhile_survives(open_settings, tmp_path):
    window, path = open_settings(FULL), tmp_path / "config.toml"
    path.write_text(FULL.replace('then = "fix"', 'then = "offline"\nidle_unload_minutes = 3')
                    + '\n[[dictation.snippets]]\ntrigger = "by hand"\ntext = "x"\n[mine]\nkey = 1\n')
    click(titled(window.dictation.widget, "foot"), "Remove")
    titled(window.dictation.widget, "Add a snippet").emit("activated")
    assert save(write(window, line="here", text="y"))
    data = saved(window)
    assert (data["then"], data["idle_unload_minutes"]) == ("offline", 3)
    assert [s["trigger"] for s in data["snippets"]] == ["assinatura", "here", "by hand"]
    assert [r["app"] for r in data["apps"]] == ["Slack"]
    assert window.store.config()["mine"] == {"key": 1}


def test_what_cannot_be_saved_is_told_and_tried_again(open_settings, tmp_path):
    window, path = open_settings(), tmp_path / "config.toml"
    path.write_text("half = ")
    window.dictation.set("engine", "parakeet")
    window._flush()
    assert path.read_text() == "half = "
    path.write_text(BASE)
    assert saved(window) == {"engine": "parakeet"}

    path.write_text("half = ")
    window.dictation.set("engine", "whisper")
    window.win.close()
    assert path.read_text() == "half = " and "Settings not saved" in window.notes[0]


# ── The statistics window ──────────────────────────────────────────────────

def test_the_statistics_window_shows_the_three_periods(gtk, tmp_path, monkeypatch):
    from ai_toolbox.flow import Finished
    from ai_toolbox.transcript import Transcript
    from ai_toolbox.ui import stats as window

    monkeypatch.setattr(stats, "STATS_FILE", tmp_path / "stats.json")

    def texts(settings=None):
        win = window.open_window(None, settings or config.Stats(), {})
        return [label.get_label() for label in every(win, gtk.Label)]

    assert "They show up here after your next dictation." in texts()
    assert "Counting is off. Settings → Dictation turns it on." in texts(config.Stats(enabled=False))
    stats.record(Finished(Transcript("um dois três", "pt", "whisper", "small", "cpu", 2.0, 0.0, 0.5),
                          "corrected", "fix", 1.0, "ok"))
    found = texts(config.Stats(enabled=False, typing_wpm=50))
    for text in ("Today", "7 days", "Total", "90", "fix", "whisper · small · cpu", "pt"):
        assert text in found
    assert any("50 per minute" in text for text in found) and any("Counting is off" in text for text in found)
    stats.STATS_FILE.unlink()
    stats.STATS_FILE.mkdir()
    assert any("stats.json" in text for text in texts())
