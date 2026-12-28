"""The last results you delivered (replaced, pasted or copied), newest first.

Kept as JSON in $XDG_STATE_HOME/ai-toolbox/history.json, readable only by
you (it holds whatever text you worked on), and rewritten atomically so a
crash never leaves half a file."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, fields
from datetime import datetime
from pathlib import Path

from . import files
from .i18n import t

STATE_DIR = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state")) / "ai-toolbox"
HISTORY_FILE = STATE_DIR / "history.json"
PREVIEW_CHARS = 80
DICTATE = "dictate"  # the source of the dictations


@dataclass(frozen=True)
class Entry:
    time: str  # ISO 8601, local time, to the second
    source: str  # command id, "translate", "reply" or "dictate"
    name: str  # what the user saw, e.g. "Fix spelling"
    input: str
    output: str
    kind: str = ""  # dictations: spoken | corrected | snippet | recovered (the command failed)


def entry(source: str, name: str, text: str, output: str, now: datetime | None = None,
          kind: str = "") -> Entry:
    stamp = (now or datetime.now()).replace(microsecond=0).isoformat()
    return Entry(stamp, source, name, text, output, kind)


def _parse(item) -> Entry | None:
    names = [f.name for f in fields(Entry) if f.name != "kind"]
    if not isinstance(item, dict) or not all(isinstance(item.get(n), str) for n in names):
        return None
    kind = item.get("kind", "")  # not in every file, and never a reason to lose the entry
    return Entry(**{n: item[n] for n in names}, kind=kind if isinstance(kind, str) else "")


def kind_of(item: Entry) -> str:
    """The kind of a dictation, derived when the file does not say; "" for the rest."""
    if item.source != DICTATE:
        return ""
    if item.kind in ("spoken", "corrected", "snippet", "recovered"):
        return item.kind
    return "corrected" if item.input else "spoken"


def kind_label(item: Entry) -> str:
    return {"spoken": t("As spoken"), "corrected": t("Corrected"), "snippet": t("Snippet"),
            "recovered": t("Not corrected")}.get(kind_of(item), "")


def load(path: Path | None = None) -> list[Entry]:
    """Newest first. A missing or unreadable file is an empty history."""
    try:
        raw = json.loads((path or HISTORY_FILE).read_text())
    except (OSError, ValueError):
        return []
    if not isinstance(raw, list):
        return []
    return [e for e in map(_parse, raw) if e is not None]


def save(entries: list[Entry], path: Path | None = None) -> None:
    files.write_private(path or HISTORY_FILE,
                        json.dumps([asdict(e) for e in entries], ensure_ascii=False, indent=1))


def trim(entries: list[Entry], max_entries: int) -> list[Entry]:
    """The newest `max_entries`. The newest dictation always stays, in the last place
    if it must, so other commands do not push it out before it is pasted again."""
    kept = entries[:max(0, max_entries)]
    last = last_dictation(entries)
    if max_entries < 2 or last is None or last in kept:
        return kept
    return [*kept[:-1], last]


def last_dictation(entries: list[Entry]) -> Entry | None:
    return next((e for e in entries if e.source == DICTATE), None)


def add(item: Entry, max_entries: int, path: Path | None = None) -> list[Entry]:
    """Locked, like `clear`: they may run in the daemon and in a terminal at once."""
    path = path or HISTORY_FILE
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with files.locked(path.parent):
        entries = trim([item, *load(path)], max_entries)
        save(entries, path)
    return entries


def clear(path: Path | None = None) -> None:
    path = path or HISTORY_FILE
    if path.parent.exists():
        with files.locked(path.parent):
            path.unlink(missing_ok=True)


def matches(item: Entry, query: str, source: str = "") -> bool:
    """Search box: every word appears somewhere (output, input, name, source).
    `source` leaves out what came from anywhere else."""
    if source and item.source != source:
        return False
    haystack = f"{item.output} {item.input} {item.name} {item.source}".lower()
    return all(word in haystack for word in query.lower().split())


def preview(text: str, width: int = PREVIEW_CHARS) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= width else flat[:width - 1] + "…"


def short_time(item: Entry) -> str:
    """'2026-10-21T14:05:09' → '2026-10-21 14:05'."""
    return item.time.replace("T", " ")[:16]


def summary(item: Entry) -> str:
    """One line for `ai-toolbox history`."""
    return f"{short_time(item)}  {item.source:<16} {preview(item.output)}"
