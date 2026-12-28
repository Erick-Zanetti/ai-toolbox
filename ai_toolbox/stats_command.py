"""`ai-toolbox stats`: print the statistics of the dictations, or start them again."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from dataclasses import asdict
from datetime import date

from . import config, stats
from .stats import Totals, duration

COLUMN = 14


def _today() -> date:
    return date.today()


def _figures(totals: Totals, typing_wpm: int) -> dict:
    speed, latency = stats.words_per_minute(totals), stats.latency(totals)
    return {**asdict(totals),
            "words_per_minute": None if speed is None else round(speed, 1),
            "transcription_latency_s": None if latency is None else round(latency, 3),
            "time_saved_s": round(stats.saved_s(totals, typing_wpm), 1)}


def _or_dash(value: float | None, show: Callable[[float], str]) -> str:
    return "-" if value is None else show(value)


def _lines(typing_wpm: int) -> list[tuple[str, Callable[[Totals], str]]]:
    return [
        ("Dictations", lambda x: str(x.dictations)),
        ("Words", lambda x: str(x.words)),
        ("Words per minute", lambda x: _or_dash(stats.words_per_minute(x), "{:.0f}".format)),
        ("Time saved", lambda x: duration(stats.saved_s(x, typing_wpm))),
        ("Time speaking", lambda x: duration(x.audio_s)),
        ("Transcription, average", lambda x: _or_dash(stats.latency(x), duration)),
        ("Model loads", lambda x: str(x.loads)),
        ("Time loading", lambda x: duration(x.load_s)),
        ("Commands run", lambda x: str(x.commands)),
        ("Time in commands", lambda x: duration(x.command_s)),
        ("Snippets", lambda x: str(x.snippets)),
        ("Nothing heard", lambda x: str(x.empty)),
        ("Cancelled", lambda x: str(x.cancelled)),
        ("Failed", lambda x: str(x.failed)),
        ("Command failed", lambda x: str(x.command_failed)),
    ]


def _print(found: stats.Stats, settings: config.Stats) -> None:
    if not settings.enabled:
        print("Counting is off ([stats] enabled = false).")
    if not found.since:
        print("No dictations counted yet.")
        return
    total, today = found.total(), _today()
    periods = (found.today(today), found.week(today), total)
    print(f"Dictations since {found.since}\n")
    print(f"{'':<24}" + "".join(f"{name:<{COLUMN}}" for name in ("today", "last 7 days", "total")).rstrip())
    for label, show in _lines(settings.typing_wpm):
        print(f"{label:<24}" + "".join(f"{show(period):<{COLUMN}}" for period in periods).rstrip())
    for label, counts in (("Languages", total.languages), ("Engines", total.engines),
                          ("Commands", total.by_command)):
        if counts:
            print(f"\n{label}, in total")
            for name, count in stats.ranked(counts):
                print(f"  {count:>6}  {name}")
    print(f"\nTime saved = words ÷ {settings.typing_wpm} words per minute (typing_wpm) "
          "- speaking - transcription - commands")


def run(args: argparse.Namespace) -> int:
    """Here and not in the daemon, like the history."""
    try:
        if args.reset:
            stats.reset()
            return 0
        settings = config.load().stats
        found = stats.load()
    except config.ConfigError as err:
        print(f"ai-toolbox: {err}", file=sys.stderr)
        return 2
    except OSError as err:
        print(f"ai-toolbox: {err}", file=sys.stderr)
        return 1
    if args.json:
        today = _today()
        figures = {name: _figures(totals, settings.typing_wpm) for name, totals in (
            ("today", found.today(today)), ("last_7_days", found.week(today)), ("total", found.total()))}
        print(json.dumps({"enabled": settings.enabled, "since": found.since,
                          "typing_wpm": settings.typing_wpm, **figures}, ensure_ascii=False, indent=1))
        return 0
    _print(found, settings)
    return 0
