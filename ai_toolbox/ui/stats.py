"""Statistics window: how much you dictated, how fast, and with what. Only shows; the
switch, the typing speed and the reset are in Settings."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date

from .. import config, stats
from ..i18n import t
from ..stats import Totals, duration
from .common import Adw, Gtk, hint_bar, shortcut

NONE = "–"


def _tile(value: str, label: str) -> Gtk.Widget:
    tile = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, css_classes=["atb-chip"])
    tile.append(Gtk.Label(label=value, css_classes=["title-2"]))
    tile.append(Gtk.Label(label=label, css_classes=["atb-hint"], wrap=True, justify=Gtk.Justification.CENTER))
    return tile


def _fact(title: str, value: str) -> Gtk.Widget:
    row = Adw.ActionRow(use_markup=False, title=title)
    row.add_suffix(Gtk.Label(label=value, css_classes=["numeric", "dim-label"]))
    return row


def _timed(count: int, seconds: float) -> str:
    return f"{count}  ·  {duration(seconds)}" if count else str(count)


def _tiles(totals: Totals, typing_wpm: int) -> Gtk.Widget:
    speed = stats.words_per_minute(totals)
    box = Gtk.Box(spacing=10, homogeneous=True)
    for value, label in ((str(totals.words), t("words")),
                         (NONE if speed is None else f"{speed:.0f}", t("words per minute")),
                         (duration(stats.saved_s(totals, typing_wpm)), t("time saved")),
                         (str(totals.dictations), t("dictations"))):
        box.append(_tile(value, label))
    return box


def _facts(totals: Totals, names: Mapping[str, str]) -> list[Adw.PreferencesGroup]:
    latency = stats.latency(totals)
    times = [
        (t("Time speaking"), duration(totals.audio_s)),
        (t("Transcription, on average"), NONE if latency is None else duration(latency)),
        (t("Model loads"), _timed(totals.loads, totals.load_s)),
        (t("Commands run"), _timed(totals.commands, totals.command_s)),
    ]
    rest = [
        (t("Snippets"), str(totals.snippets)),
        (t("Nothing heard"), str(totals.empty)),
        (t("Cancelled"), str(totals.cancelled)),
        (t("Failed"), str(totals.failed)),
        (t("Command failed"), str(totals.command_failed)),
    ]
    known = {stats.UNKNOWN: t("unknown")}
    tables = [("", times)]
    tables += [(title, [(labels.get(name, name), str(count)) for name, count in stats.ranked(counts)])
               for title, counts, labels in ((t("Languages"), totals.languages, known),
                                             (t("Engines"), totals.engines, {}),
                                             (t("Commands"), totals.by_command, names))]
    tables.append((t("Other"), rest))
    groups = []
    for title, facts in tables:
        if facts:
            group = Adw.PreferencesGroup(title=title)
            for fact in facts:
                group.add(_fact(*fact))
            groups.append(group)
    return groups


def _note(text: str) -> Gtk.Label:
    return Gtk.Label(label=text, xalign=0, wrap=True, css_classes=["atb-hint"])


def _report(found: stats.Stats, settings: config.Stats, names: Mapping[str, str]) -> Gtk.Widget:
    today = date.today()
    periods = ((t("Today"), found.today(today)), (t("7 days"), found.week(today)),
               (t("Total"), found.total()))
    pages = Gtk.Stack(vexpand=True)
    switcher = Gtk.Box(halign=Gtk.Align.CENTER, css_classes=["linked"])
    first = None
    for title, totals in periods:
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16, margin_start=2,
                       margin_end=14, margin_bottom=6)
        body.append(_tiles(totals, settings.typing_wpm))
        for group in _facts(totals, names):
            body.append(group)
        pages.add_named(Gtk.ScrolledWindow(child=body, hscrollbar_policy=Gtk.PolicyType.NEVER), title)
        button = Gtk.ToggleButton(label=title, group=first, active=first is None)
        button.connect("toggled", lambda b, name=title: b.get_active() and pages.set_visible_child_name(name))
        first = first or button
        switcher.append(button)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
    box.append(switcher)
    if not settings.enabled:
        box.append(_note(t("Counting is off: these numbers do not grow. Settings → Dictation turns it on.")))
    box.append(pages)
    box.append(_note(t(
        "Time saved = words ÷ your typing speed ({wpm} per minute) − speaking − transcription − commands.",
        wpm=settings.typing_wpm)))
    return box


def _empty(settings: config.Stats, error: str) -> Gtk.Widget:
    page = Adw.StatusPage(icon_name="audio-input-microphone-symbolic", vexpand=True,
                          title=t("No dictations counted yet"))
    label = (error or (t("They show up here after your next dictation.") if settings.enabled else
                       t("Counting is off. Settings → Dictation turns it on.")))
    page.set_child(Gtk.Label(label=label, wrap=True, justify=Gtk.Justification.CENTER))
    return page


def open_window(app: Adw.Application, settings: config.Stats, commands: Mapping[str, config.Command]
                ) -> Adw.ApplicationWindow:
    win = Adw.ApplicationWindow(application=app, title=f"AI Toolbox · {t('Dictation statistics')}",
                                default_width=640, default_height=680)
    found, error = stats.Stats(), ""
    try:
        found = stats.load()
    except OSError as err:
        error = str(err)
    title = t("Dictations since {day}", day=found.since) if found.since else t("Dictation statistics")
    footer = Gtk.Box(spacing=12)
    footer.append(Gtk.Label(label=title, xalign=0, hexpand=True, css_classes=["atb-pane-title"]))
    footer.append(hint_bar([("Esc", "close")]))
    body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                   margin_start=16, margin_end=16, margin_top=16, margin_bottom=12)
    names = {command_id: command.name for command_id, command in commands.items()}
    body.append(_report(found, settings, names) if found.since else _empty(settings, error))
    body.append(footer)
    win.set_content(body)
    shortcut(win, "Escape", win.close)
    return win
