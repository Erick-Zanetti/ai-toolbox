"""Snippets by voice: say a phrase, get a saved text.

A snippet applies only when the whole dictation is its trigger. Upper/lower
case, spacing and the punctuation at the end do not matter; everything else
does. The text goes out exactly as saved: nothing in it is expanded or run."""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, fields

from .i18n import t

MAX_SNIPPETS = 200
MAX_TRIGGER_CHARS = 100
MAX_TEXT_CHARS = 20_000
_FINAL_PUNCTUATION = ".,;:!?…"


@dataclass(frozen=True)
class Snippet:
    trigger: str
    text: str
    enabled: bool = True


def normalize(phrase: str) -> str:
    flat = " ".join(unicodedata.normalize("NFC", phrase).casefold().split())
    return flat.rstrip(_FINAL_PUNCTUATION + " ")


def check(snippet: Snippet, others: Iterable[Snippet] = ()) -> None:
    """ValueError when `snippet` cannot be used beside `others`."""
    trigger = normalize(snippet.trigger)
    if not trigger:
        raise ValueError(t("a snippet needs a trigger phrase"))
    if len(snippet.trigger) > MAX_TRIGGER_CHARS:
        raise ValueError(t("snippet trigger longer than {limit} characters", limit=MAX_TRIGGER_CHARS))
    if not snippet.text:
        raise ValueError(t("snippet '{trigger}' has no text", trigger=snippet.trigger))
    if len(snippet.text) > MAX_TEXT_CHARS:
        raise ValueError(t("snippet '{trigger}' is longer than {limit} characters", trigger=snippet.trigger,
                           limit=MAX_TEXT_CHARS))
    if snippet.enabled and any(o.enabled and normalize(o.trigger) == trigger for o in others):
        raise ValueError(t("two snippets answer to '{trigger}'", trigger=trigger))


def read(item) -> Snippet:
    """One [[dictation.snippets]] table, alone: `check` compares it with the others."""
    if not isinstance(item, dict):
        raise ValueError(t("snippets must be [[dictation.snippets]] tables"))
    if unknown := set(item) - {f.name for f in fields(Snippet)}:
        raise ValueError(t("snippets: unknown keys {keys}", keys=sorted(unknown)))
    trigger, text, enabled = item.get("trigger", ""), item.get("text", ""), item.get("enabled", True)
    if not isinstance(trigger, str) or not isinstance(text, str) or not isinstance(enabled, bool):
        raise ValueError(t("snippets: trigger and text are text, enabled is true or false"))
    return Snippet(trigger, text, enabled)


def parse(raw) -> tuple[Snippet, ...]:
    """The [[dictation.snippets]] tables of config.toml."""
    if not isinstance(raw, list):
        raise ValueError(t("snippets must be [[dictation.snippets]] tables"))
    if len(raw) > MAX_SNIPPETS:
        raise ValueError(t("{count} snippets, the limit is {limit}", count=len(raw), limit=MAX_SNIPPETS))
    found = []
    for item in raw:
        snippet = read(item)
        check(snippet, found)
        found.append(snippet)
    return tuple(found)


def find(spoken: str, snippets: Iterable[Snippet]) -> Snippet | None:
    """The enabled snippet whose trigger is all of `spoken`."""
    phrase = normalize(spoken)
    if not phrase:
        return None
    return next((s for s in snippets if s.enabled and normalize(s.trigger) == phrase), None)
