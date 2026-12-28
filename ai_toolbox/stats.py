"""Totals of your dictations: how many, how fast, with which engine and command.

Kept in $XDG_STATE_HOME/ai-toolbox/stats.json, readable only by you: one total for each of
the last 7 days and one for everything before them. Numbers and names of languages, engines
and commands; never what was said, nor where. Nothing is kept in memory between two
dictations, because `ai-toolbox stats --reset` runs in another process."""

from __future__ import annotations

import contextlib
import json
import math
import os
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field, fields
from datetime import date, datetime, timedelta
from functools import reduce
from pathlib import Path
from typing import TYPE_CHECKING

from . import files
from .cli import log
from .history import STATE_DIR

if TYPE_CHECKING:
    from .flow import Finished

STATS_FILE = STATE_DIR / "stats.json"
DAYS = 7
UNKNOWN = "unknown"  # the language, when the engine does not say it


# ── Totals ─────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Totals:
    dictations: int = 0  # the ones that gave a text, also when the command on it failed
    words: int = 0
    audio_s: float = 0.0
    timed_words: int = 0  # the words of the recordings with a known length: only they have a speed
    transcribe_s: float = 0.0
    loads: int = 0  # times the model had to be loaded
    load_s: float = 0.0
    commands: int = 0
    command_s: float = 0.0
    snippets: int = 0
    empty: int = 0
    cancelled: int = 0
    failed: int = 0
    command_failed: int = 0
    languages: dict[str, int] = field(default_factory=dict)
    engines: dict[str, int] = field(default_factory=dict)
    by_command: dict[str, int] = field(default_factory=dict)

    def __add__(self, other: Totals) -> Totals:
        return Totals(**{f.name: _add(getattr(self, f.name), getattr(other, f.name)) for f in fields(self)})


def _add(one, other):
    if isinstance(one, dict):
        return {key: one.get(key, 0) + other.get(key, 0) for key in {**one, **other}}
    return round(one + other, 3) if isinstance(one, float) else one + other


def add_up(totals: Iterable[Totals]) -> Totals:
    return reduce(Totals.__add__, totals, Totals())


@dataclass(frozen=True)
class Stats:
    since: str = ""  # the day of the first dictation; "" when there is none
    days: dict[str, Totals] = field(default_factory=dict)  # by ISO date
    older: Totals = Totals()

    def today(self, today: date) -> Totals:
        return self.days.get(today.isoformat(), Totals())

    def week(self, today: date) -> Totals:
        """Today and the 6 days before it."""
        first, last = _first_day(today), today.isoformat()
        return add_up(totals for day, totals in self.days.items() if first <= day <= last)

    def total(self) -> Totals:
        return add_up([self.older, *self.days.values()])


def _first_day(today: date) -> str:
    return (today - timedelta(days=DAYS - 1)).isoformat()


# ── What a dictation adds ──────────────────────────────────────────────────

def words(text: str) -> int:
    return sum(any(c.isalnum() for c in piece) for piece in text.split())


def _of(event: Finished) -> Totals:
    heard = event.transcript
    if event.outcome not in ("ok", "command_failed") or heard is None:
        return Totals(**{event.outcome: 1})
    count, ran = words(heard.text), bool(event.command)
    return Totals(
        dictations=1, words=count, audio_s=heard.audio_s, timed_words=count if heard.audio_s > 0 else 0,
        transcribe_s=heard.transcribe_s, loads=int(heard.load_s > 0), load_s=heard.load_s,
        commands=int(ran), command_s=event.post_s, snippets=int(event.kind == "snippet"),
        command_failed=int(event.outcome == "command_failed"), languages={heard.language or UNKNOWN: 1},
        engines={" · ".join(filter(None, (heard.engine, heard.model, heard.device))): 1},
        by_command={event.command: 1} if ran else {})


def _with(found: Stats, added: Totals, today: date) -> Stats:
    """`found` with `added` today, and the days that left the week in the one total."""
    first, day = _first_day(today), today.isoformat()
    days = {**found.days, day: found.today(today) + added}
    return Stats(min(found.since or day, day),
                 {d: days[d] for d in sorted(days) if d >= first},
                 add_up([found.older, *(totals for d, totals in days.items() if d < first)]))


# ── The file ───────────────────────────────────────────────────────────────

def _checked(value, like):
    """`value` when it is what a field that holds `like` can be. ValueError otherwise."""
    if isinstance(like, dict):
        if not isinstance(value, dict):
            raise ValueError("not a table")
        return {key: _checked(count, 0) for key, count in value.items()}
    kinds = (int, float) if isinstance(like, float) else (int,)
    if isinstance(value, bool) or not isinstance(value, kinds) or not math.isfinite(value) or value < 0:
        raise ValueError("not a number")
    return type(like)(value)


def _totals(raw) -> Totals:
    if not isinstance(raw, dict):
        raise ValueError("not a table")
    empty = Totals()
    return Totals(**{f.name: _checked(raw[f.name], getattr(empty, f.name))
                     for f in fields(Totals) if f.name in raw})


def _day(text) -> str:
    if not isinstance(text, str) or date.fromisoformat(text).isoformat() != text:
        raise ValueError("not a day")
    return text


def _parse(content: bytes) -> Stats:
    raw = json.loads(content)
    if not isinstance(raw, dict) or not isinstance(raw.get("days", {}), dict):
        raise ValueError("not a table")
    since = raw.get("since", "")
    return Stats(since if since == "" else _day(since),
                 {_day(day): _totals(totals) for day, totals in raw.get("days", {}).items()},
                 _totals(raw.get("older", {})))


def _alone() -> contextlib.AbstractContextManager[None]:
    """One process at a time: the command line may reset what the daemon is adding to."""
    return files.locked(STATS_FILE.parent)


def _read(path: Path) -> Stats:
    """A damaged file is set aside, not written over: somebody may want to repair it."""
    try:
        return _parse(path.read_bytes())
    except FileNotFoundError:
        return Stats()
    except (ValueError, OverflowError) as err:  # Overflow: a number no float can hold
        aside = path.with_name(f"{path.name}.bad")
        os.replace(path, aside)
        log(f"the statistics could not be read ({err}): they start again, the old file is {aside}")
        return Stats()


def load() -> Stats:
    """Empty without a file. OSError when there is one that cannot be read."""
    if not STATS_FILE.exists():
        return Stats()
    with _alone():
        return _read(STATS_FILE)


def record(event: Finished, now: datetime | None = None) -> None:
    if not event.counted:
        return
    STATS_FILE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with _alone():
        found = _with(_read(STATS_FILE), _of(event), (now or datetime.now()).date())
        files.write_private(STATS_FILE, json.dumps(asdict(found), ensure_ascii=False, indent=1))


def reset() -> None:
    if STATS_FILE.parent.exists():
        with _alone():
            STATS_FILE.unlink(missing_ok=True)


# ── The numbers people read ────────────────────────────────────────────────

def words_per_minute(totals: Totals) -> float | None:
    """All the words over all their time, so that a long dictation weighs more than a short one."""
    return totals.timed_words * 60 / totals.audio_s if totals.audio_s else None


def latency(totals: Totals) -> float | None:
    """Seconds of transcription in an average dictation."""
    return totals.transcribe_s / totals.dictations if totals.dictations else None


def saved_s(totals: Totals, typing_wpm: int) -> float:
    """Typing the same words, less speaking them and waiting for them."""
    spent = totals.audio_s + totals.transcribe_s + totals.command_s
    return max(0.0, totals.words * 60 / typing_wpm - spent)


def ranked(counts: dict[str, int]) -> list[tuple[str, int]]:
    """The most used first."""
    return sorted(counts.items(), key=lambda item: (-item[1], item[0]))


def duration(seconds: float) -> str:
    """'0.4 s', '12 s', '3 min 5 s', '1 h 2 min'."""
    if round(seconds, 1) < 10:
        return f"{round(seconds, 1):g} s"
    whole = round(seconds)
    if whole < 60:
        return f"{whole} s"
    if whole < 3600:
        (big, small), (unit, smaller) = divmod(whole, 60), ("min", "s")
    else:
        (big, small), (unit, smaller) = divmod(round(seconds / 60), 60), ("h", "min")
    return f"{big} {unit} {small} {smaller}" if small else f"{big} {unit}"
