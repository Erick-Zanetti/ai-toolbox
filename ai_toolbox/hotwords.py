"""Hotwords: names and jargon the speech engine should expect to hear.

They are hints for the recognition, not replacements: the engine may still
write something else. (`glossary` is another list, for the AI commands.)"""

from __future__ import annotations

from collections.abc import Iterable

from .i18n import t

MAX_TERMS = 100
MAX_TERM_CHARS = 60


def clean(terms: Iterable) -> tuple[str, ...]:
    """Without blanks and repeats (upper/lower case aside, the first one stays)."""
    found: dict[str, str] = {}
    for term in terms:
        if not isinstance(term, str):
            raise ValueError(t("hotwords must be text, not {term}", term=repr(term)))
        flat = " ".join(term.split())
        if len(flat) > MAX_TERM_CHARS:
            raise ValueError(t("hotword longer than {limit} characters: '{term}…'", limit=MAX_TERM_CHARS,
                               term=flat[:20]))
        if flat:
            found.setdefault(flat.casefold(), flat)
    if len(found) > MAX_TERMS:
        raise ValueError(t("{count} hotwords, the limit is {limit}", count=len(found), limit=MAX_TERMS))
    return tuple(found.values())


def effective(terms: tuple[str, ...], glossary: Iterable[str], enabled: bool,
              from_glossary: bool) -> tuple[str, ...]:
    """What goes to the engine: the hotwords first, then the glossary when asked
    for. The glossary has no limits of its own, so what does not fit stays out."""
    if not enabled:
        return ()
    extra = [g for g in glossary if len(g) <= MAX_TERM_CHARS] if from_glossary else []
    merged: dict[str, str] = {}
    for term in (*terms, *extra):
        flat = " ".join(term.split())
        if flat:
            merged.setdefault(flat.casefold(), flat)
    return tuple(merged.values())[:MAX_TERMS]
