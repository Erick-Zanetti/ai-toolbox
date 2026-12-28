"""Small recording pill: pulsing dot, timer, then the transcription state.
Enter (or the dictation shortcut again) stops, Tab and Shift+Tab pick another command while
it records, Esc cancels at any time. Dictating into a layer surface, which keeps the
keyboard, only the shortcut stops."""

from __future__ import annotations

from collections.abc import Callable

from ..i18n import t
from .common import Adw, GLib, Gtk, hint_bar, on_closed, on_tab, shortcut

TITLE = "AI Toolbox · Dictation"
STATES = {
    "recording": "Listening…",
    "setup": "Setting up dictation (one time, ~1 GB)…",
    "loading": "Loading the speech model…",
    "transcribing": "Transcribing…",
    "thinking": "Applying {name}…",
}


class Pill:
    def __init__(self, app: Adw.Application, on_stop: Callable[[], None],
                 on_cancel: Callable[[], None], on_switch: Callable[[int], None] | None = None,
                 has_keyboard: bool = True, then: str = ""):
        """`then` names the command that will run on the transcript, if any. `on_switch`
        asks for the next one (1) or the one before (-1): None when there is no other.
        `on_cancel` runs whenever the window closes, whoever closes it."""
        switches = has_keyboard and on_switch is not None
        width = 740 if switches else 600 if then else 420
        self.win = Adw.ApplicationWindow(application=app, title=TITLE, default_width=width,
                                         default_height=64, resizable=False)
        self.win.set_size_request(width, 64)  # libadwaita windows default to a 360x200 minimum
        self.win.add_css_class("atb-pill")
        self.dot = Gtk.Label(label="●", css_classes=["atb-rec-dot"])
        self.status = Gtk.Label(xalign=0, hexpand=True, ellipsize=2)  # in the middle: the provider stays
        self.clock = Gtk.Label(label="0:00", css_classes=["atb-pane-title"])
        self.spinner = Adw.Spinner(visible=False)
        row = Gtk.Box(spacing=12, margin_start=18, margin_end=14, margin_top=12, margin_bottom=12)
        self.recording_hints = Gtk.Box(valign=Gtk.Align.CENTER)
        if switches:
            self.recording_hints.append(hint_bar([("Tab", "command")]))
        self.recording_hints.append(
            hint_bar([("Enter", "stop")]) if has_keyboard else
            Gtk.Label(label=t("shortcut again to stop"), css_classes=["atb-keylabel"]))
        hints = Gtk.Box(valign=Gtk.Align.CENTER)
        hints.append(self.recording_hints)
        if has_keyboard:
            hints.append(hint_bar([("Esc", "cancel")]))
        for widget in (self.dot, self.spinner, self.status, self.clock, hints):
            row.append(widget)
        self.win.set_content(row)
        self.started = GLib.get_monotonic_time()
        self.timer = GLib.timeout_add(250, self._tick)
        shortcut(self.win, "Return", on_stop)
        shortcut(self.win, "KP_Enter", on_stop)
        shortcut(self.win, "Escape", on_cancel)
        if on_switch:
            on_tab(self.win, on_switch)
        on_closed(self.win, lambda: (self._stop_timer(), on_cancel()))
        self.set_state("recording")
        self.set_command(then)

    def set_command(self, then: str) -> None:
        """What will run when the recording ends; "" for nothing."""
        self.status.set_label(t("Listening… → {command}", command=then) if then else t("Listening…"))

    def _tick(self) -> bool:
        seconds = (GLib.get_monotonic_time() - self.started) // 1_000_000
        self.clock.set_label(f"{seconds // 60}:{seconds % 60:02d}")
        return True

    def _stop_timer(self) -> None:
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = 0

    def set_state(self, state: str, **values) -> None:
        recording = state == "recording"
        self.dot.set_visible(recording)
        self.spinner.set_visible(not recording)
        self.clock.set_visible(recording)
        self.recording_hints.set_visible(recording)
        if not recording:
            self._stop_timer()
        self.status.set_label(t(STATES[state], **values))

    def present(self) -> None:
        self.win.present()

    def close(self) -> None:
        self.win.close()
