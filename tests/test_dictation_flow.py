"""A dictation from the shortcut to the paste, with everything around it faked:
the pill, the microphone, the speech engine, the provider, the window and the clipboard.
Threads and main-loop callbacks run when the test says so."""

import threading
from pathlib import Path

import pytest

from ai_toolbox import config, desktop, flow, history, providers
from ai_toolbox.dictation import DictationError
from ai_toolbox.flow import Outcome, compose
from ai_toolbox.snippets import Snippet
from ai_toolbox.transcript import Transcript

EDITOR, TERMINAL = desktop.Target("0x1", "editor"), desktop.Target("0x2", "foot")
SPOKEN = "olá mundo"
COMMANDS = {"fix-spelling": "Fix spelling", "tone-casual": "Casual", "shorten": "Shorten"}
WITH_SNIPPET = '[[dictation.snippets]]\ntrigger = "assinatura"\ntext = "  Abraço,\\nEu {clipboard}\\n"\n'


class Pill:
    def __init__(self, stage, on_stop, on_cancel, on_switch, has_keyboard, then):
        self.stage, self.enter, self.escape, self.tab = stage, on_stop, on_cancel, on_switch
        self.has_keyboard, self.then = has_keyboard, then
        self.states, self.is_open = [], False

    def present(self):
        self.is_open = True
        self.stage.desk.window = desktop.Target("0xpill", "ai-toolbox")

    def set_state(self, state, **values):
        assert self.is_open, "touched after it closed"
        self.states.append((state, *values.values()))

    def set_command(self, then):
        assert self.is_open and not self.states, "only while it records"
        self.then = then

    def close(self):
        assert self.is_open, "closed twice"
        self.is_open = False
        self.stage.log.append("pill closed")


class Recorder:
    def __init__(self, path: Path):
        self.path, self.state, self.error = path, "recording", None
        path.write_bytes(b"wav")

    def stop(self):
        if self.error:
            raise self.error
        self.state = "stopped"
        return self.path

    def cancel(self):
        self.state = "cancelled"
        self.path.unlink(missing_ok=True)


class Engine:
    def __init__(self, stage, settings):
        self.stage, self.settings, self.hotwords = stage, settings, ()
        self.warmed = self.unloads = self.closes = 0
        self.used = None

    def warm_up(self):
        self.warmed += 1

    def transcribe(self, wav, closes):
        self.used = (self.settings, self.hotwords)
        self.started_at = closes
        self.on_status("transcribing")
        if isinstance(self.stage.speech, Exception):
            raise self.stage.speech
        return self.stage.speech

    def unload_if_idle(self):
        self.unloads += 1

    def close(self):
        self.closes += 1


class Desk(desktop.Desktop):
    def __init__(self):
        self.window, self.pastes, self.works = EDITOR, [], True

    def focused(self):
        return self.window

    def send_shortcut(self, target, key, terminal):
        self.pastes.append((target, key, terminal))
        return self.works


class Run:
    """A provider's answer. `cancel` is seen by the test."""

    def __init__(self, answer):
        self.answer, self.cancelled = answer, False

    def chunks(self):
        if isinstance(self.answer, Exception):
            raise self.answer
        yield self.answer

    def cancel(self):
        self.cancelled = True


class Stage:
    def __init__(self, tmp_path, monkeypatch):
        self.dir, self.log = tmp_path, []
        self.desk, self.engine = Desk(), None
        self.threads, self.posted = [], []
        self.pills, self.recorders, self.runs, self.requests = [], [], [], []
        self.copied, self.notes, self.finished = [], [], []
        self.held = 0
        self.speech = Transcript(SPOKEN, "pt", "whisper", "small", "cpu", 2.0, 0.5, 0.25)
        self.answer = AssertionError("a provider was called")
        monkeypatch.setattr(desktop, "detect", lambda: self.desk)
        monkeypatch.setattr(desktop, "copy", self.copied.append)
        monkeypatch.setattr(desktop, "notify",
                            lambda body, urgency="low", **_: self.notes.append((urgency, body)))
        monkeypatch.setattr(desktop.time, "sleep", lambda _: None)
        monkeypatch.setattr(history, "HISTORY_FILE", tmp_path / "state" / "history.json")
        monkeypatch.setattr(providers, "start", self._start_provider)
        self.flow = flow.DictationFlow(
            pill=self._pill, idle=lambda fn: lambda *args: self.posted.append(lambda: fn(*args)),
            hold=lambda: self._hold(1), release=lambda: self._hold(-1), engine=self._engine,
            recorder=self._recorder, start_thread=self.threads.append, on_finished=self.finished.append)
        self.cfg = self.config()

    def config(self, text="", top=""):
        (self.dir / "commands").mkdir(exist_ok=True)
        for command_id, name in COMMANDS.items():
            (self.dir / "commands" / f"{command_id}.toml").write_text(
                f'name = "{name}"\nprompt = "{command_id}: {{selection}}"\n')
        (self.dir / "config.toml").write_text(
            f'terminal_classes = ["foot"]\n{top}\n[providers.claude]\nmodel = "haiku"\n{text}')
        self.cfg = config.load(self.dir)
        return self.cfg

    def _pill(self, *callbacks, **options):
        self.pills.append(Pill(self, *callbacks, **options))
        return self.pills[-1]

    def _recorder(self):
        self.recorders.append(Recorder(self.dir / f"{len(self.recorders)}.wav"))
        return self.recorders[-1]

    def _engine(self, settings):
        assert self.engine is None, "a second engine"
        self.engine = Engine(self, settings)
        return self.engine

    def _hold(self, step):
        self.held += step

    def _start_provider(self, model, system, user):
        self.requests.append(user)
        if isinstance(self.answer, AssertionError):
            pytest.fail(str(self.answer))
        self.runs.append(Run(self.answer))
        return self.runs[-1]

    # What the user does, and time passing

    def toggle(self, then=None):
        self.flow.toggle(self.cfg, then)

    def cancel(self):
        self.flow.toggle(self.cfg, None, cancel=True)

    def run_threads(self):
        while self.threads:
            self.threads.pop(0)()

    def run_posted(self):
        while self.posted:
            self.posted.pop(0)()

    def settle(self):
        self.run_threads()
        self.run_posted()

    def dictate(self, then=None):
        """Start, speak, stop, and wait for the end."""
        self.toggle(then)
        self.settle()
        self.toggle()
        self.settle()

    def entries(self):
        return history.load()

    @property
    def bodies(self):
        return [body for _urgency, body in self.notes]


@pytest.fixture
def stage(tmp_path, monkeypatch):
    return Stage(tmp_path, monkeypatch)


# ── As spoken ──────────────────────────────────────────────────────────────

def test_one_toggle_records_and_the_next_pastes_where_the_focus_was(stage):
    stage.toggle()
    assert stage.held == 1 and stage.pills[0].is_open and stage.flow.active
    stage.toggle()
    stage.settle()
    assert stage.desk.pastes == [(EDITOR, "v", False)]  # not the pill, which has the focus by then
    assert stage.copied == [SPOKEN] and stage.notes == []
    assert stage.held == 0 and not stage.pills[0].is_open and not stage.flow.active
    [entry] = stage.entries()
    assert (entry.source, entry.kind, entry.input, entry.output) == ("dictate", "spoken", "", SPOKEN)


def test_the_default_settings_never_reach_a_provider(stage):
    stage.dictate()  # Stage fails the test when providers.start is called
    assert stage.requests == [] and stage.copied == [SPOKEN]


def test_the_model_loads_while_the_user_talks(stage):
    stage.toggle()
    stage.run_threads()
    assert stage.engine.warmed == 1 and stage.recorders[0].state == "recording"


def test_the_pill_goes_away_before_the_paste(stage, monkeypatch):
    monkeypatch.setattr(desktop, "copy", lambda _text: stage.log.append("copied"))
    stage.dictate()
    assert stage.log == ["pill closed", "copied"]


def test_a_terminal_gets_the_paste_with_shift(stage):
    stage.desk.window = TERMINAL
    stage.dictate()
    assert stage.desk.pastes == [(TERMINAL, "v", True)]


def test_a_window_that_does_not_take_the_paste_leaves_the_text_on_the_clipboard(stage):
    stage.desk.works = False
    stage.dictate()
    assert stage.copied == [SPOKEN]
    assert stage.notes == [("normal", "Copied: press Ctrl+V to paste.")]


def test_without_a_focused_window_the_text_goes_to_the_clipboard(stage):
    stage.desk.window = None
    stage.dictate()
    assert stage.desk.pastes == [] and stage.copied == [SPOKEN] and len(stage.notes) == 1


@pytest.mark.parametrize(("is_layer", "has_keyboard"), [(True, False), (False, True)])
def test_the_pill_has_no_keyboard_over_a_layer(stage, is_layer, has_keyboard):
    stage.desk.window = desktop.Target("0x9", "", is_layer=is_layer)
    stage.toggle()
    assert stage.pills[0].has_keyboard is has_keyboard


def test_silence_pastes_nothing(stage):
    stage.speech = Transcript("  ")
    stage.dictate()
    assert stage.notes == [("normal", "Nothing heard.")]
    assert (stage.copied, stage.desk.pastes, stage.entries(), stage.held) == ([], [], [], 0)
    assert stage.finished[0].outcome == "empty"


def test_the_recording_is_deleted_after_the_transcription(stage):
    stage.dictate()
    assert not stage.recorders[0].path.exists()


# ── The engine ─────────────────────────────────────────────────────────────

def test_the_engine_gets_the_settings_and_the_hotwords_of_this_dictation(stage):
    stage.dictate()
    stage.config('[dictation]\nlanguage = "pt"\nhotwords = ["Hyprland"]\n')
    stage.dictate()
    settings, words = stage.engine.used
    assert settings.language == "pt" and words == ("Hyprland",)


def test_the_glossary_joins_the_hotwords_when_asked(stage):
    stage.config('[dictation]\nhotwords = ["Solr"]\nhotwords_from_glossary = true\n', 'glossary = ["Titan"]')
    stage.dictate()
    assert stage.engine.used[1] == ("Solr", "Titan")


def test_another_engine_than_the_chosen_one_is_announced(stage, capsys):
    stage.toggle()
    stage.engine.on_engine_fallback("no model")
    stage.engine.on_fallback("no GPU")
    stage.run_posted()
    assert stage.notes == [
        ("normal", "Parakeet is not available, using Whisper: no model"),
        ("normal", "Dictation is on the CPU, slower and less accurate: no GPU")]
    assert "no model" in capsys.readouterr().err


def test_the_model_stays_while_a_dictation_is_on(stage):
    stage.flow.unload_if_idle()  # nothing loaded yet
    stage.toggle()
    stage.flow.unload_if_idle()
    assert stage.engine.unloads == 0
    stage.cancel()
    stage.flow.unload_if_idle()
    assert stage.engine.unloads == 1


# ── Which command runs ─────────────────────────────────────────────────────

RULE = '[[dictation.apps]]\napp = "editor"\ncommand = "{0}"\n'


@pytest.mark.parametrize(("then", "settings", "command"), [
    ("shorten", RULE.format("tone-casual"), "shorten"),
    ("", RULE.format("tone-casual"), None),
    (None, '[dictation]\nthen = "shorten"\n' + RULE.format("tone-casual"), "tone-casual"),
    (None, '[dictation]\nthen = "shorten"\n' + RULE.format(""), None),
    (None, '[dictation]\nthen = "shorten"\n', "shorten"),
    (None, "", None)])
def test_one_place_decides_the_command(stage, then, settings, command):
    stage.config(settings)
    stage.answer = "Olá, mundo."
    stage.dictate(then)
    if command is None:
        assert stage.requests == [] and stage.copied == [SPOKEN] and stage.pills[0].then == ""
        return
    assert len(stage.requests) == 1 and stage.requests[0].startswith(f"{command}: {SPOKEN}")
    assert stage.pills[0].then == f"{COMMANDS[command]} · claude"
    assert stage.pills[0].states[-1] == ("thinking", COMMANDS[command])
    assert stage.copied == ["Olá, mundo."] and stage.desk.pastes == [(EDITOR, "v", False)]
    [entry] = stage.entries()
    assert (entry.name, entry.kind) == (COMMANDS[command], "corrected")
    assert (entry.input, entry.output) == (SPOKEN, "Olá, mundo.")


@pytest.mark.parametrize(("then", "settings"), [
    ("fix-speling", ""), (None, RULE.format("fix-speling")), (None, '[dictation]\nthen = "fix-speling"\n')])
def test_a_command_that_does_not_exist_is_reported_and_the_speech_is_kept(stage, then, settings):
    stage.config(settings)
    stage.toggle(then)
    assert stage.notes == [("normal", "unknown command 'fix-speling': pasting as spoken")]
    assert stage.pills[0].then == ""
    stage.toggle()
    stage.settle()
    assert stage.copied == [SPOKEN] and len(stage.desk.pastes) == 1 and len(stage.notes) == 1


def test_the_rule_of_the_window_with_the_focus_applies_not_the_one_focused_later(stage):
    stage.config(RULE.format("shorten"))
    stage.answer = "Oi."
    stage.toggle()
    stage.desk.window = TERMINAL
    stage.toggle()
    stage.settle()
    assert stage.copied == ["Oi."] and stage.desk.pastes == [(EDITOR, "v", False)]


# ── Another command, picked on the pill ────────────────────────────────────

def test_tab_goes_through_the_commands_and_comes_back(stage):
    stage.config('[dictation]\nthen = "shorten"\n' + RULE.format("tone-casual"))
    stage.toggle()
    [pill] = stage.pills
    seen = [pill.then]
    for _ in range(4):
        pill.tab(1)
        seen.append(pill.then)
    assert seen == ["Casual · claude", "", "Shorten · claude", "Fix spelling · claude", "Casual · claude"]
    pill.tab(-1)
    assert pill.then == "Fix spelling · claude"


def test_the_command_picked_on_the_pill_is_the_one_that_runs(stage):
    stage.answer = "Oi."
    stage.toggle()
    stage.pills[0].tab(1)
    stage.pills[0].tab(1)
    stage.toggle()
    stage.settle()
    assert [r.split(":")[0] for r in stage.requests] == ["shorten"] and stage.copied == ["Oi."]
    assert stage.finished[0].command == "shorten"
    stage.dictate()  # only that dictation
    assert len(stage.requests) == 1 and stage.pills[1].then == ""


def test_as_spoken_can_be_picked_against_a_rule_and_then(stage):
    stage.config('[dictation]\nthen = "shorten"\n' + RULE.format("tone-casual"))
    stage.toggle("fix-spelling")
    stage.pills[0].tab(1)
    stage.toggle()
    stage.settle()
    assert stage.requests == [] and stage.copied == [SPOKEN]


def test_a_snippet_comes_before_the_command_picked_on_the_pill(stage):
    stage.config(WITH_SNIPPET)
    stage.speech = Transcript("assinatura")
    stage.toggle()
    stage.pills[0].tab(1)
    stage.toggle()
    stage.settle()
    assert stage.requests == [] and stage.copied == ["  Abraço,\nEu {clipboard}\n"]


@pytest.mark.parametrize("ended_by", ["stop", "cancel"])
def test_tab_does_nothing_once_the_recording_ended(stage, ended_by):
    stage.toggle()
    stage.toggle() if ended_by == "stop" else stage.cancel()
    stage.pills[0].tab(1)  # was still on its way
    stage.settle()
    assert stage.pills[0].then == "" and stage.requests == []


def test_tab_on_an_old_pill_does_not_change_the_dictation_going_on(stage):
    stage.toggle()
    stage.cancel()
    stage.toggle()
    stage.pills[0].tab(1)
    assert [pill.then for pill in stage.pills] == ["", ""]


def test_without_commands_there_is_nothing_to_pick(stage, monkeypatch):
    monkeypatch.setitem(globals(), "COMMANDS", {})
    for file in (stage.dir / "commands").iterdir():
        file.unlink()
    stage.config()
    stage.toggle()
    assert stage.pills[0].tab is None


# ── Snippets ───────────────────────────────────────────────────────────────

def test_a_snippet_goes_out_as_saved_and_no_command_runs(stage):
    stage.config('[dictation]\nthen = "shorten"\n' + WITH_SNIPPET)
    stage.speech = Transcript("Assinatura.")
    stage.dictate("fix-spelling")
    assert stage.requests == []
    assert stage.copied == ["  Abraço,\nEu {clipboard}\n"] and len(stage.desk.pastes) == 1
    assert stage.notes == [("low", "Snippet inserted: assinatura")]
    [entry] = stage.entries()
    assert (entry.name, entry.kind, entry.input) == ("assinatura", "snippet", "Assinatura.")


def test_a_snippet_that_was_not_pasted_is_not_announced(stage):
    stage.config(WITH_SNIPPET)
    stage.speech = Transcript("assinatura")
    stage.desk.works = False
    stage.dictate()
    assert stage.bodies == ["Copied: press Ctrl+V to paste."]


# ── A command that fails ───────────────────────────────────────────────────

FAILURES = [(providers.ProviderError("limit reached"), "limit reached"), ("  \n", "empty reply"),
            (BrokenPipeError("claude left"), "claude left")]


@pytest.mark.parametrize(("answer", "reason"), FAILURES, ids=["provider error", "empty reply", "crash"])
def test_a_failed_command_keeps_the_words_and_pastes_nothing(stage, answer, reason):
    stage.answer = answer
    stage.dictate("fix-spelling")
    assert stage.desk.pastes == [] and stage.copied == [SPOKEN]
    [(urgency, body)] = stage.notes
    assert urgency == "critical" and "Fix spelling" in body and reason in body
    assert "Ctrl+V" in body and "dictate --paste-last" in body
    [entry] = stage.entries()
    assert (entry.kind, entry.input, entry.output) == ("recovered", SPOKEN, SPOKEN)
    assert len(stage.requests) == 1 and stage.held == 0  # no second provider, no retry


def test_a_failed_command_with_the_history_off_leaves_only_the_clipboard(stage):
    stage.config("[history]\nenabled = false\n")
    stage.answer = providers.ProviderError("limit reached")
    stage.dictate("fix-spelling")
    assert stage.copied == [SPOKEN] and stage.desk.pastes == [] and stage.entries() == []
    assert "Ctrl+V" in stage.bodies[0] and "--paste-last" not in stage.bodies[0]


# ── Cancelling ─────────────────────────────────────────────────────────────

def assert_nothing_came_out(stage):
    assert (stage.copied, stage.desk.pastes, stage.entries(), stage.notes) == ([], [], [], [])


@pytest.mark.parametrize("by", ["shortcut", "pill"])
def test_cancel_while_recording_throws_the_recording_away(stage, by):
    stage.toggle()
    stage.cancel() if by == "shortcut" else stage.pills[0].escape()
    stage.settle()
    assert stage.recorders[0].state == "cancelled" and stage.held == 0
    assert not stage.pills[0].is_open and not stage.flow.active
    assert stage.engine.closes == 0  # the model stays for the next one
    assert_nothing_came_out(stage)
    assert [event.outcome for event in stage.finished] == ["cancelled"]


@pytest.mark.parametrize("speech", [Transcript(SPOKEN), DictationError("no memory"), RuntimeError("boom")],
                         ids=["words", "error", "crash"])
def test_cancel_while_transcribing_closes_at_once_and_drops_what_comes(stage, speech):
    stage.speech = speech
    stage.toggle("fix-spelling")
    stage.toggle()
    stage.pills[0].escape()
    assert not stage.pills[0].is_open and stage.held == 0  # before the engine is done
    assert not stage.recorders[0].path.exists()  # the app may be gone before it is
    assert stage.engine.closes == 1  # one that hangs would hold the next dictation too
    stage.settle()
    assert_nothing_came_out(stage)
    assert stage.requests == []  # what was cancelled does not reach a provider
    assert not stage.recorders[0].path.exists()


def test_cancel_between_the_end_of_the_work_and_the_paste(stage):
    stage.toggle()
    stage.toggle()
    stage.run_threads()
    stage.cancel()
    stage.run_posted()
    assert_nothing_came_out(stage)


@pytest.mark.parametrize("answer", ["Olá.", providers.ProviderError("killed"), ValueError("closed file")],
                         ids=["late reply", "error", "crash"])
def test_cancel_while_the_command_runs_stops_the_provider(stage, monkeypatch, answer):
    """The worker is a real thread here, held inside the provider's answer."""
    reached, go_on = threading.Event(), threading.Event()

    class Slow(Run):
        def chunks(self):
            reached.set()
            assert go_on.wait(5)
            yield from super().chunks()

    slow = Slow(answer)
    monkeypatch.setattr(providers, "start", lambda *_: slow)
    stage.toggle("fix-spelling")
    stage.toggle()
    worker = threading.Thread(target=stage.threads.pop())
    worker.start()
    assert reached.wait(5)
    stage.cancel()
    assert slow.cancelled and not stage.pills[0].is_open and stage.held == 0
    go_on.set()
    worker.join(5)
    stage.settle()
    assert_nothing_came_out(stage)
    assert [event.outcome for event in stage.finished] == ["cancelled"]


def test_a_provider_that_starts_after_the_cancel_is_stopped(stage, monkeypatch):
    late = Run("Olá.")

    def start(*_):
        stage.cancel()
        return late

    monkeypatch.setattr(providers, "start", start)
    stage.dictate("fix-spelling")
    assert late.cancelled
    assert_nothing_came_out(stage)


def test_cancel_with_nothing_going_on_does_nothing(stage):
    stage.cancel()
    assert stage.pills == [] and stage.recorders == [] and stage.finished == []


def test_a_new_dictation_is_not_touched_by_the_cancelled_one(stage):
    stage.toggle("fix-spelling")
    stage.toggle()
    old_work = stage.threads.pop()
    stage.threads.clear()
    stage.cancel()

    stage.desk.window = TERMINAL
    stage.toggle()
    old_work()  # the old transcription ends now
    stage.run_posted()
    old, new = stage.pills
    assert new.is_open and new.states == [] and stage.held == 1
    assert stage.copied == [] and stage.recorders[1].state == "recording"
    old.enter()  # keys that were still on their way to the old pill
    old.escape()
    assert new.is_open and stage.recorders[1].state == "recording"

    stage.toggle()
    stage.settle()
    assert stage.copied == [SPOKEN] and stage.desk.pastes == [(TERMINAL, "v", True)]
    assert [event.outcome for event in stage.finished] == ["cancelled", "ok"]


def test_a_second_stop_while_transcribing_changes_nothing(stage):
    stage.toggle()
    stage.toggle()
    stage.toggle()
    stage.pills[0].enter()
    stage.settle()
    assert len(stage.recorders) == 1 and len(stage.desk.pastes) == 1


# ── Crashes ────────────────────────────────────────────────────────────────

def test_a_crash_while_transcribing_ends_the_dictation(stage, capsys):
    stage.speech = RuntimeError("boom")
    stage.dictate()
    assert not stage.pills[0].is_open and stage.held == 0 and not stage.flow.active
    assert stage.notes == [("critical", "Dictation failed: boom")]
    assert "Traceback" in capsys.readouterr().err
    assert not stage.recorders[0].path.exists()
    assert stage.finished[0].outcome == "failed"


def test_a_known_failure_is_shown_without_a_traceback(stage, capsys):
    stage.speech = DictationError("out of memory")
    stage.dictate()
    assert stage.notes == [("critical", "Dictation failed: out of memory")]
    assert "Traceback" not in capsys.readouterr().err


@pytest.mark.parametrize("error", [DictationError("nothing was recorded"), OSError("disk full")])
def test_a_recording_that_cannot_be_finished_ends_the_dictation(stage, error):
    stage.toggle()
    stage.recorders[0].error = error
    stage.toggle()
    assert stage.notes == [("critical", f"Dictation failed: {error}")]
    assert stage.recorders[0].state == "cancelled"  # the microphone is off and the file is gone
    assert not stage.pills[0].is_open and stage.held == 0 and not stage.flow.active


def test_an_engine_that_cannot_be_set_up_ends_the_dictation(stage, monkeypatch):
    stage.toggle()

    def broken(*_):
        raise RuntimeError("boom")

    monkeypatch.setattr(stage.flow, "_ready_engine", broken)
    stage.toggle()
    assert stage.bodies == ["Dictation failed: boom"] and stage.held == 0 and not stage.flow.active
    assert not stage.recorders[0].path.exists()


def test_without_a_microphone_no_pill_opens(stage, monkeypatch):
    def broken():
        raise DictationError("no recorder found")

    monkeypatch.setattr(stage.flow, "_recorder", broken)
    stage.toggle()
    assert stage.bodies == ["Dictation failed: no recorder found"]
    assert stage.pills == [] and stage.held == 0 and not stage.flow.active


def test_a_pill_that_cannot_open_stops_the_microphone(stage, monkeypatch):
    def broken(*_, **__):
        raise RuntimeError("no display")

    monkeypatch.setattr(stage.flow, "_pill", broken)
    with pytest.raises(RuntimeError):
        stage.toggle()
    assert stage.recorders[0].state == "cancelled" and stage.held == 0 and not stage.flow.active


def test_a_clipboard_that_fails_is_shown_and_the_words_stay_in_the_history(stage, monkeypatch):
    def broken(_text):
        raise FileNotFoundError("wl-copy")

    monkeypatch.setattr(desktop, "copy", broken)
    stage.dictate()
    assert stage.bodies == ["Dictation failed: wl-copy"] and stage.held == 0
    assert stage.entries()[0].output == SPOKEN
    assert stage.finished[0].outcome == "failed"


# ── What is reported at the end ────────────────────────────────────────────

def test_the_end_of_a_dictation_is_reported_once_without_its_text_in_the_log(stage, capsys):
    stage.answer = "Olá, mundo."
    stage.dictate("fix-spelling")
    [event] = stage.finished
    assert (event.outcome, event.kind, event.command) == ("ok", "corrected", "fix-spelling")
    assert event.transcript.text == SPOKEN and event.post_s >= 0
    logged = capsys.readouterr().err
    assert logged.count("\n") == 1
    for part in ("whisper", "small", "cpu", "2.0 s", "0.5 s", "0.2 s", "corrected", "fix-spelling"):
        assert part in logged
    assert "olá" not in logged.lower() and "mundo" not in logged


def test_as_spoken_reports_no_command(stage):
    stage.dictate()
    [event] = stage.finished
    assert (event.outcome, event.kind, event.command, event.post_s) == ("ok", "spoken", "", 0.0)


def test_the_report_says_whether_the_statistics_are_on(stage):
    stage.dictate()
    stage.config("[stats]\nenabled = false\n")
    stage.dictate()
    assert [event.counted for event in stage.finished] == [True, False]


def test_a_failed_command_is_reported_and_its_reason_stays_out_of_the_log(stage, capsys):
    stage.answer = providers.ProviderError(f"HTTP 400 {SPOKEN}")  # a server may echo the request
    stage.dictate("fix-spelling")
    [event] = stage.finished
    assert (event.outcome, event.kind, event.command) == ("command_failed", "recovered", "fix-spelling")
    assert SPOKEN not in capsys.readouterr().err


def test_a_report_that_fails_does_not_undo_the_dictation(stage, monkeypatch, capsys):
    def broken(_event):
        raise OSError("disk full")

    monkeypatch.setattr(stage.flow, "_on_finished", broken)
    stage.dictate()
    assert len(stage.desk.pastes) == 1 and stage.notes == [] and stage.held == 0
    assert "disk full" in capsys.readouterr().err


# ── The outcome alone ──────────────────────────────────────────────────────

def test_compose_as_spoken_a_snippet_and_a_command(stage):
    command = stage.cfg.commands["shorten"]
    saved = (Snippet("sig", " text \n"),)
    never = lambda *_: pytest.fail("ran")  # noqa: E731
    assert compose(" hi there ", saved, None, never) == Outcome("hi there", "hi there", "spoken", "Dictation")
    assert compose("Sig.", saved, command, never) == Outcome(" text \n", "Sig.", "snippet", "sig")
    assert compose("  ", saved, command, never).text == ""
    assert compose("hi", saved, command, lambda _c, text: f" {text}! ") == Outcome(
        "hi!", "hi", "corrected", "Shorten")
    failed = compose("hi", saved, command, lambda *_: " ")
    assert (failed.text, failed.kind, failed.error) == ("hi", "recovered", "empty reply")


# ── Pasting the last one again ─────────────────────────────────────────────

def test_the_last_dictation_is_pasted_into_the_window_focused_now(stage):
    stage.dictate()
    stage.copied.clear()
    stage.desk.pastes.clear()
    history.add(history.entry("translate", "Translate", "oi", "hi"), 50)
    before = stage.entries()
    stage.desk.window = TERMINAL
    stage.flow.paste_last(stage.cfg)
    assert stage.desk.pastes == [(TERMINAL, "v", True)] and stage.copied == [SPOKEN]
    assert stage.entries() == before and len(stage.finished) == 1
    assert len(stage.recorders) == 1 and stage.notes == []


def test_from_the_palette_it_goes_to_the_window_behind_it(stage):
    stage.dictate()
    stage.desk.pastes.clear()
    inv = flow.Invocation("", TERMINAL, stage.desk)
    stage.desk.window = desktop.Target("0xpalette", "ai-toolbox")
    stage.flow.paste_last(stage.cfg, inv)
    assert stage.desk.pastes == [(TERMINAL, "v", True)]


def test_a_transcript_whose_command_failed_can_be_pasted(stage):
    stage.answer = providers.ProviderError("limit reached")
    stage.dictate("fix-spelling")
    stage.flow.paste_last(stage.cfg)
    assert len(stage.desk.pastes) == 1 and stage.copied == [SPOKEN, SPOKEN]


def test_a_snippet_is_pasted_again_as_saved(stage):
    stage.config(WITH_SNIPPET)
    stage.speech = Transcript("assinatura")
    stage.dictate()
    stage.flow.paste_last(stage.cfg)
    assert stage.copied == ["  Abraço,\nEu {clipboard}\n"] * 2


def test_a_failed_repaste_leaves_the_text_on_the_clipboard(stage):
    stage.dictate()
    stage.desk.works = False
    stage.flow.paste_last(stage.cfg)
    assert stage.copied == [SPOKEN, SPOKEN] and stage.bodies == ["Copied: press Ctrl+V to paste."]


@pytest.mark.parametrize("case", ["empty", "cleared", "other sources only", "history off"])
def test_without_a_last_dictation_nothing_is_pasted_or_copied(stage, case):
    if case in ("cleared", "history off"):
        history.add(history.entry("dictate", "Dictation", "", "old"), 50)
    if case == "cleared":
        history.clear()
    if case == "other sources only":
        history.add(history.entry("reply", "Reply", "", "sure"), 50)
    if case == "history off":
        stage.config("[history]\nenabled = false\n")
    stage.flow.paste_last(stage.cfg)
    assert stage.copied == [] and stage.desk.pastes == []
    assert [urgency for urgency, _ in stage.notes] == ["normal"]
    assert stage.engine is None and stage.recorders == []


def test_the_last_dictation_waits_for_the_one_going_on(stage):
    history.add(history.entry("dictate", "Dictation", "", "old"), 50)
    stage.toggle()
    stage.flow.paste_last(stage.cfg)
    assert stage.copied == [] and stage.desk.pastes == [] and stage.notes[0][0] == "normal"
    assert stage.pills[0].is_open and stage.recorders[0].state == "recording"
    stage.toggle()
    stage.settle()
    assert stage.copied == [SPOKEN]


def test_the_engine_is_told_when_the_recording_ended(stage):
    """So that a cancel between the end and the start of the work counts, whoever has the
    engine by then."""
    stage.toggle()
    stage.toggle()
    stage.cancel()
    stage.settle()
    assert (stage.engine.started_at, stage.engine.closes) == (0, 1)


def test_nothing_is_sent_when_the_cancel_comes_while_the_prompt_is_written(stage, monkeypatch):
    def render(*_):
        stage.cancel()
        return "prompt"

    monkeypatch.setattr(flow.prompts, "render", render)
    stage.dictate("fix-spelling")
    assert stage.requests == [] and [event.outcome for event in stage.finished] == ["cancelled"]
    assert_nothing_came_out(stage)


def test_the_recording_is_gone_before_the_command_runs(stage):
    there = []
    stage.answer = "Olá."
    start = providers.start
    stage.toggle("fix-spelling")
    providers.start = lambda *args: (there.append(stage.recorders[0].path.exists()), start(*args))[1]
    try:
        stage.toggle()
        stage.settle()
    finally:
        providers.start = start
    assert there == [False] and stage.copied == ["Olá."]


def test_a_thread_that_does_not_start_ends_the_dictation(stage):
    stage.toggle()
    stage.flow._start_thread = lambda _work: (_ for _ in ()).throw(RuntimeError("no threads left"))
    stage.toggle()
    assert not stage.flow.active and stage.held == 0 and not stage.recorders[0].path.exists()
