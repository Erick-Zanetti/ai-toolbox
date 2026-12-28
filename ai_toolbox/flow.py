"""A dictation from the shortcut to the paste.

No GTK here: the app brings the pill, the main loop and the threads. Each dictation is
one `_Session`, compared by identity: whatever comes back from another thread, or from an
old pill, names its session and is dropped when that is no longer the one going on."""

from __future__ import annotations

import threading
import traceback
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from time import monotonic
from typing import Any

from . import cli, desktop, dictation, history, hotwords, prompts, providers, snippets, styles
from .cli import Invocation, log
from .config import Command, Config
from .config import Dictation as Settings
from .i18n import t
from .transcript import Transcript


# ── The text ───────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Outcome:
    """What a transcript became."""

    text: str  # what goes out; the transcript itself when the command failed
    spoken: str
    kind: str  # spoken | corrected | snippet | recovered (the command failed)
    name: str  # for the history: the command, the snippet's trigger or "Dictation"
    error: str = ""  # why the command failed


def compose(spoken: str, saved: Iterable[snippets.Snippet], command: Command | None,
            run: Callable[[Command, str], str]) -> Outcome:
    """The snippet when the transcript is its trigger, else what `command` makes of it,
    else the transcript as it is."""
    spoken = spoken.strip()
    if snippet := snippets.find(spoken, saved):
        return Outcome(snippet.text, spoken, "snippet", snippet.trigger)
    if command is None or not spoken:
        return Outcome(spoken, spoken, "spoken", t("Dictation"))
    try:
        text = run(command, spoken).strip()
    except providers.ProviderError as err:
        return Outcome(spoken, spoken, "recovered", command.name, str(err))
    if not text:
        return Outcome(spoken, spoken, "recovered", command.name, t("empty reply"))
    return Outcome(text, spoken, "corrected", command.name)


# ── The report ─────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Finished:
    """How a dictation ended, for the log and the statistics."""

    transcript: Transcript | None  # None when it ended before there was one
    kind: str  # the Outcome's; "" when nothing came out
    command: str  # the id of the command that ran; "" when none did
    post_s: float  # the time that command took
    outcome: str  # ok | empty | cancelled | failed | command_failed
    counted: bool = True  # whether the statistics are on


def summary(event: Finished) -> str:
    """One line for the log: names and numbers, never the text."""
    parts = [f"dictation {event.outcome}"]
    if event.transcript:
        heard = event.transcript
        parts += [f"{heard.engine} {heard.model} on {heard.device}", f"audio {heard.audio_s:.1f} s",
                  f"load {heard.load_s:.1f} s", f"transcription {heard.transcribe_s:.1f} s"]
        if heard.hotwords:
            parts.append(f"hotwords {heard.hotwords}")
    if event.command:
        parts.append(f"{event.command} {event.post_s:.1f} s")
    if event.kind:
        parts.append(event.kind)
    return ", ".join(parts)


# ── The flow ───────────────────────────────────────────────────────────────

@dataclass(eq=False)
class _Session:
    cfg: Config
    inv: Invocation  # the window that had the focus before the pill
    command: Command | None
    offered: tuple[str, ...]  # the ids to go through on the pill, "" for as spoken
    recorder: dictation.Recorder
    wav: Path | None = None  # the recording, from its end to its transcription
    pill: Any = None
    recording: bool = True
    cancelled: bool = False
    transcript: Transcript | None = None
    run: providers.CliRun | providers.HttpRun | None = None  # the command, while it works
    post_s: float = 0.0


def _start_thread(work: Callable[[], None]) -> None:
    threading.Thread(target=work, daemon=True).start()


def _log_crash(err: Exception) -> None:
    """A traceback for what nobody expected; a DictationError explains itself."""
    if not isinstance(err, dictation.DictationError):
        traceback.print_exception(err)


class DictationFlow:
    """One toggle starts, the next one stops. Everything but `_work` and `_run` happens on
    the main loop. `pill(on_stop, on_cancel, on_switch, has_keyboard=, then=)` makes the pill,
    `idle` wraps a function so that calling it runs it on the main loop, `hold` and `release` keep
    the app alive, `engine(settings)` makes the speech engine, once."""

    def __init__(self, *, pill: Callable, idle: Callable[[Callable], Callable],
                 hold: Callable[[], None], release: Callable[[], None],
                 engine: Callable[[Settings], dictation.Engine] = dictation.Engine,
                 recorder: Callable[[], dictation.Recorder] = dictation.Recorder,
                 start_thread: Callable[[Callable[[], None]], None] = _start_thread,
                 notify: Callable = cli.notify,
                 on_finished: Callable[[Finished], None] = lambda _event: None):
        self._pill, self._idle, self._hold, self._release = pill, idle, hold, release
        self._new_engine, self._recorder, self._start_thread = engine, recorder, start_thread
        self._notify, self._on_finished = notify, on_finished
        self._engine: dictation.Engine | None = None
        self._session: _Session | None = None

    @property
    def active(self) -> bool:
        return self._session is not None

    def toggle(self, cfg: Config, then: str | None, cancel: bool = False) -> None:
        """`then` is None when `--then` was not given. It counts when the recording starts."""
        if self._session is None:
            if not cancel:
                self._start(cfg, then)
        elif cancel:
            self._cancel(self._session)
        else:
            self._stop(self._session)

    def unload_if_idle(self) -> None:
        if self._engine and not self.active:  # a long recording still needs the model
            self._engine.unload_if_idle()

    def paste_last(self, cfg: Config, inv: Invocation | None = None) -> None:
        """Paste the last dictation again, into the window of `inv` or the focused one."""
        last = history.last_dictation(history.load()) if cfg.history.enabled else None
        if self.active:
            self._notify(cfg, "warn", t("Dictation in progress: finish or cancel it first."))
        elif not cfg.history.enabled:
            self._notify(cfg, "warn", t("The history is off: there is no last dictation to paste."))
        elif last is None or not last.output:
            self._notify(cfg, "warn", t("No dictation to paste yet."))
        else:
            cli.paste(last.output, inv or self._focused(), cfg)

    @staticmethod
    def _focused() -> Invocation:
        desk = desktop.detect()
        return Invocation("", desk.focused(), desk)

    # ── Recording ──────────────────────────────────────────────────────────

    def _start(self, cfg: Config, then: str | None) -> None:
        inv = self._focused()  # before the pill takes the focus
        app_id = inv.target.app_id if inv.target else ""
        choice = styles.choose(then, app_id, cfg.dictation.apps, cfg.dictation.then)
        command = cfg.commands.get(choice.command)
        offered = styles.offered(choice.command, cfg.dictation.apps, cfg.dictation.then, cfg.commands)
        try:
            recorder = self._recorder()
        except dictation.DictationError as err:
            self._notify(cfg, "error", t("Dictation failed: {err}", err=err))
            return
        session = _Session(cfg, inv, command, offered, recorder)
        try:
            session.pill = self._pill(
                lambda: self._stop(session), lambda: self._cancel(session),
                partial(self._switch, session) if len(offered) > 1 else None,
                has_keyboard=not (inv.target and inv.target.is_layer), then=command.label if command else "")
            session.pill.present()
        except Exception:
            recorder.cancel()  # never record without showing it
            raise
        self._session = session
        self._hold()
        if choice.command and command is None:
            self._notify(cfg, "warn", t("unknown command '{name}': pasting as spoken", name=choice.command))
        self._start_thread(self._ready_engine(session, lambda _state: None).warm_up)

    def _switch(self, session: _Session, step: int) -> None:
        """Another command for this dictation only, picked on the pill."""
        if session is not self._session or not session.recording:
            return
        place = session.offered.index(session.command.id if session.command else "")
        session.command = session.cfg.commands.get(session.offered[(place + step) % len(session.offered)])
        session.pill.set_command(session.command.label if session.command else "")

    def _ready_engine(self, session: _Session, on_status: Callable[[str], None]) -> dictation.Engine:
        cfg, settings = session.cfg, session.cfg.dictation
        engine = self._engine = self._engine or self._new_engine(settings)
        engine.settings = settings
        engine.hotwords = hotwords.effective(settings.hotwords, cfg.glossary, settings.hotwords_enabled,
                                             settings.hotwords_from_glossary)
        engine.on_status = on_status
        engine.on_fallback = self._idle(lambda reason: self._warn(cfg, t(
            "Dictation is on the CPU, slower and less accurate: {reason}", reason=reason)))
        engine.on_engine_fallback = self._idle(lambda reason: self._warn(cfg, t(
            "Parakeet is not available, using Whisper: {reason}", reason=reason)))
        return engine

    def _warn(self, cfg: Config, message: str) -> None:
        log(message)
        self._notify(cfg, "warn", message)

    def _stop(self, session: _Session) -> None:
        if session is not self._session or not session.recording:
            return
        session.recording = False
        try:
            session.wav = session.recorder.stop()
            session.pill.set_state("transcribing")
            engine = self._ready_engine(session, self._idle(partial(self._show, session)))
            self._start_thread(partial(self._work, session, engine, engine.closes))
        except Exception as err:  # logged and shown: the pill must not stay open
            _log_crash(err)
            session.recorder.cancel()  # leave no recording behind
            self._fail(session, err)

    def _cancel(self, session: _Session) -> None:
        """At any time. The work under way is stopped or, when it cannot be, ignored."""
        if session is not self._session:
            return
        session.cancelled = True
        self._end(session)
        if session.recording:
            session.recorder.cancel()
        elif session.transcript is None:  # a worker that hangs would hold the next dictation too
            self._engine.close()
        if session.wav:  # the app may leave before the worker thread deletes it
            session.wav.unlink(missing_ok=True)
        if session.run:
            session.run.cancel()
        self._report(session, "cancelled")

    # ── On the worker thread ───────────────────────────────────────────────

    def _work(self, session: _Session, engine: dictation.Engine, closes: int) -> None:
        """`closes` is the engine's count when the recording ended: a cancel since then stops
        it, even when another dictation has the engine by now."""
        try:
            try:
                session.transcript = engine.transcribe(session.wav, closes)
            finally:
                session.wav.unlink(missing_ok=True)
            if session.cancelled:
                return
            outcome = compose(session.transcript.text, session.cfg.dictation.snippets, session.command,
                              partial(self._run, session))
        except Exception as err:  # logged and shown: the pill must not stay open
            _log_crash(err)
            self._idle(self._fail)(session, err)
        else:
            self._idle(self._finish)(session, outcome)

    def _run(self, session: _Session, command: Command, text: str) -> str:
        """The command's reply. Whatever goes wrong is a ProviderError, so that the
        transcript is never lost with it."""
        self._idle(partial(self._show, session, "thinking", name=command.name))()
        started = monotonic()
        try:
            system = prompts.command_system(session.cfg.glossary)
            user = prompts.render(command.prompt, text, session.cfg.context)
            if session.cancelled:  # nothing leaves after a cancel
                raise providers.ProviderError("cancelled")
            session.run = providers.start(command.model, system, user)
            if session.cancelled:  # while it was starting
                session.run.cancel()
            return "".join(session.run.chunks())
        except providers.ProviderError:
            raise
        except Exception as err:
            if not session.cancelled:
                traceback.print_exception(err)
            raise providers.ProviderError(str(err) or type(err).__name__) from err
        finally:
            session.post_s = monotonic() - started

    # ── Back on the main loop ──────────────────────────────────────────────

    def _show(self, session: _Session, state: str, **values) -> None:
        if session is self._session:
            session.pill.set_state(state, **values)

    def _end(self, session: _Session) -> None:
        self._session = None
        session.pill.close()
        self._release()

    def _fail(self, session: _Session, err: Exception) -> None:
        if session is not self._session:
            return
        self._end(session)
        self._notify(session.cfg, "error", t("Dictation failed: {err}", err=err))
        self._report(session, "failed")

    def _finish(self, session: _Session, outcome: Outcome) -> None:
        if session is not self._session:
            return
        self._end(session)  # the pill first, it has the focus
        try:
            result = self._hand_over(session, outcome)
        except Exception as err:  # wl-copy may be missing: logged and shown
            traceback.print_exception(err)
            self._notify(session.cfg, "error", t("Dictation failed: {err}", err=err))
            result = "failed"
        self._report(session, result, "" if result == "empty" else outcome.kind)

    def _hand_over(self, session: _Session, outcome: Outcome) -> str:
        cfg = session.cfg
        if outcome.kind == "recovered":
            self._recover(cfg, outcome)
            return "command_failed"
        if not outcome.text:
            self._notify(cfg, "warn", t("Nothing heard."))
            return "empty"
        pasted = cli.deliver("replace", outcome.text, session.inv, cfg, source=history.DICTATE,
                             name=outcome.name, kind=outcome.kind,
                             original="" if outcome.kind == "spoken" else outcome.spoken)
        if pasted and outcome.kind == "snippet":
            self._notify(cfg, "info", t("Snippet inserted: {trigger}", trigger=outcome.name), timeout_ms=1500)
        return "ok"

    def _recover(self, cfg: Config, outcome: Outcome) -> None:
        """The command failed: keep what was said and paste nothing, so that text nobody
        corrected does not go out as if it had been."""
        kept = cli.remember(cfg, history.DICTATE, outcome.name, outcome.spoken, outcome.text, outcome.kind)
        desktop.copy(outcome.text)
        self._notify(cfg, "error", t(
            "{name} failed: {err}\nWhat you said was copied: press Ctrl+V, or run "
            "'ai-toolbox dictate --paste-last'." if kept else
            "{name} failed: {err}\nWhat you said was copied: press Ctrl+V.",
            name=outcome.name, err=outcome.error))

    def _report(self, session: _Session, outcome: str, kind: str = "") -> None:
        command = session.command.id if kind in ("corrected", "recovered") else ""
        event = Finished(session.transcript, kind, command, session.post_s if command else 0.0, outcome,
                         session.cfg.stats.enabled)
        log(summary(event))
        try:
            self._on_finished(event)
        except Exception as err:  # logged: the dictation itself is done
            traceback.print_exception(err)
