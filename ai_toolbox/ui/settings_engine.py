"""The speech engine in Settings: which one, what is installed, and Whisper's own settings."""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING

from .. import dictation, models, parakeet
from .. import dictation_form as form
from ..config import ENGINES, Dictation
from ..download import Cancelled, InstallError
from ..i18n import t
from .choice import choice_row
from .common import Adw, Gtk, idle
from .rows import CommandRow, EntryApplyRow, combo, confirm, icon_button, in_background, number, sentence

if TYPE_CHECKING:
    from .settings_dictation import DictationPage

DEVICES = ("auto", "cuda", "cpu")
HOST = "huggingface.co"
MAX_IDLE_MINUTES = 1440


def _mb(size: int) -> str:
    return f"{size / 1e6:.0f} MB"


class ParakeetRow:
    """What Parakeet is and where it comes from, and the only place where it is downloaded:
    nothing starts before Install is pressed."""

    def __init__(self, page: DictationPage):
        self.page = page
        self.row = Adw.ActionRow(title=parakeet.NAME, use_markup=False)
        self.install_button = Gtk.Button(label=t("Install"), valign=Gtk.Align.CENTER)
        self.install_button.connect("clicked", lambda *_: self.install())
        self.remove_button = icon_button("user-trash-symbolic", t("Remove Parakeet"), self._ask_to_remove)
        self.row.add_suffix(self.install_button)
        self.row.add_suffix(self.remove_button)

        self.doing = Gtk.Label(xalign=0, hexpand=True, css_classes=["caption"])
        self.bar = Gtk.ProgressBar(hexpand=True)
        cancel = Gtk.Button(label=t("Cancel"), valign=Gtk.Align.CENTER)
        cancel.connect("clicked", lambda *_: self.cancel())
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, valign=Gtk.Align.CENTER)
        text.append(self.doing)
        text.append(self.bar)
        box = Gtk.Box(spacing=16, margin_start=12, margin_end=12, margin_top=10, margin_bottom=10)
        box.append(text)
        box.append(cancel)
        self.progress_row = Adw.PreferencesRow(child=box, activatable=False, focusable=False, visible=False)

        self._cancelled: threading.Event | None = None  # of the installation under way
        self._thread: threading.Thread | None = None
        self._outcome = ""  # how the last try ended, when it was not well

    @property
    def _own_folder(self) -> bool:
        return bool(self.page.settings()[0].parakeet_dir)

    def _missing_bytes(self) -> int:
        runtime = 0 if parakeet.runtime_installed() else parakeet.RUNTIME_BYTES
        if self._own_folder or not parakeet.problem(self.page.settings()[0]):
            return runtime
        return runtime + parakeet.MODEL_BYTES

    def refresh(self) -> None:
        settings = self.page.settings()[0]
        problem, size, busy = parakeet.problem(settings), self._missing_bytes(), self._cancelled is not None
        if not problem:
            state = t("Installed")
        elif size:
            state = t("Not installed: about {size} to download from {host} and PyPI", size=_mb(size),
                      host=HOST)
        else:
            state = sentence(problem)  # a folder of somebody else's, which is not ours to complete
        about = t("Model {licence}, from NVIDIA · runtime Apache-2.0 (sherpa-onnx)", licence=parakeet.LICENSE)
        self.row.set_subtitle("\n".join(filter(None, (state, about, parakeet.SOURCE if size else "",
                                                       self._outcome))))
        self.install_button.set_visible(bool(size) and not busy)
        self.remove_button.set_visible(parakeet.anything_to_remove() and not busy)
        self.progress_row.set_visible(busy)

    # ── Installing ─────────────────────────────────────────────────────────

    def install(self) -> None:
        cancelled, with_model = threading.Event(), not self._own_folder
        self._cancelled, self._outcome = cancelled, ""
        self._show("runtime", 0, 1)

        def work() -> None:
            outcome = ""
            try:
                parakeet.install(idle(lambda *step: self._show(*step, of=cancelled)), cancelled, with_model)
            except Cancelled:
                outcome = t("Cancelled. What was downloaded is kept: Install goes on from there.")
            except InstallError as err:
                outcome = t("Not installed: {err}", err=err)
            idle(self._ended)(cancelled, outcome)

        self._thread = threading.Thread(target=work, daemon=True)
        self._thread.start()
        self.refresh()

    def _show(self, stage: str, done: int, total: int, of: threading.Event | None = None) -> None:
        if of is not None and of is not self._cancelled:  # of a try that is over
            return
        if stage == "runtime":  # its installer does not say how far it is
            self.doing.set_label(t("Installing the runtime, about {size}…", size=_mb(parakeet.RUNTIME_BYTES)))
            self.bar.set_fraction(0)
            return
        self.doing.set_label(t("Downloading the model: {done} of {total}", done=f"{done / 1e6:.0f}",
                               total=_mb(total)))
        self.bar.set_fraction(done / total)

    def _ended(self, cancelled: threading.Event, outcome: str) -> None:
        if cancelled is not self._cancelled:
            return
        self._cancelled, self._outcome = None, outcome
        self.page.refresh()

    def cancel(self) -> None:
        if self._cancelled:
            self._cancelled.set()
            self.doing.set_label(t("Cancelling…"))

    def close(self) -> None:
        """The window is going away, and maybe the app with it: leave no installer running."""
        if self._cancelled:
            self._cancelled.set()
            self._cancelled = None
            self._thread.join(timeout=2)

    # ── Removing ───────────────────────────────────────────────────────────

    def _ask_to_remove(self) -> None:
        body = t("Deletes its runtime and the model that AI Toolbox downloaded. Whisper does the dictation "
                 "until you install Parakeet again.")
        if self._own_folder:
            body = t("Deletes its runtime. The model folder you chose stays as it is.")
        confirm(self.page.widget, t("Remove Parakeet?"), body, t("Remove"),
                lambda yes: yes and in_background(self._remove, self._removed), destructive=True)

    @staticmethod
    def _remove() -> str:
        try:
            parakeet.remove()
        except InstallError as err:
            return t("Not removed: {err}", err=err)
        return ""

    def _removed(self, outcome: str) -> None:
        self._outcome = outcome
        self.page.refresh()


class EngineGroup:
    def __init__(self, page: DictationPage):
        self.page = page
        spec = page.spec
        self.group = Adw.PreferencesGroup(title=t("Speech engine"), description=t(
            "Turns your voice into text on this computer, without the network once it is installed."))
        engine = spec.get("engine", ENGINES[0])
        self.engine = combo(t("Engine"), ["Whisper", "Parakeet"],
                            ENGINES.index(engine) if engine in ENGINES else 0,
                            lambda i: page.set("engine", ENGINES[i]))
        self.group.add(self.engine)
        self.whisper = Adw.ActionRow(title=dictation.NAME, subtitle=t("Checking…"))
        self.group.add(self.whisper)
        self.parakeet = ParakeetRow(page)
        self.group.add(self.parakeet.row)
        self.group.add(self.parakeet.progress_row)
        folder = spec.get("parakeet_dir", "")
        self.folder = EntryApplyRow(t("Parakeet model folder of another app (only read; empty = ours)"),
                                    folder if isinstance(folder, str) else "", self._apply_folder)
        self.group.add(self.folder.row)
        self.group.add(self.folder.reason_row)
        self.idle = number(t("Free the memory after"), t("Minutes without a dictation"),
                           spec.get("idle_unload_minutes"), Dictation().idle_unload_minutes, 1,
                           MAX_IDLE_MINUTES, lambda minutes: page.set("idle_unload_minutes", minutes))
        self.group.add(self.idle)
        then = spec.get("then", "")
        self.then = CommandRow(t("After transcribing"), then if isinstance(then, str) else "",
                               page.commands(), lambda: page.set("then", self.then.value))
        self.group.add(self.then.row)

    def _apply_folder(self, typed: str) -> str:
        kept = form.parakeet_dir(typed)
        self.page.set("parakeet_dir", kept)
        return kept

    def shown(self) -> None:
        self.then.fill(self.page.commands())

    def refresh(self) -> None:
        settings = self.page.settings()[0]
        waiting = settings.engine == "parakeet" and parakeet.problem(settings)
        self.engine.set_subtitle(t("Parakeet is not ready: Whisper does the dictation until it is")
                                 if waiting else "")
        if self.page.whisper_checked:
            missing = self.page.whisper_takes_hotwords is None
            self.whisper.set_subtitle(
                t("Not installed: your first dictation downloads about {size}, and the model",
                  size=_mb(dictation.DOWNLOAD_BYTES)) if missing else t("Installed"))
        self.parakeet.refresh()
        command = self.page.commands().get(self.then.value)
        if command:
            effect = form.where(command)
        elif self.then.value:
            effect = t("The command '{name}' does not exist", name=self.then.value)
        else:
            effect = t("For the apps without a rule")
        self.then.row.set_subtitle(effect)

    def close(self) -> None:
        self.parakeet.close()


class WhisperGroup:
    def __init__(self, page: DictationPage):
        spec = page.spec
        self.group = Adw.PreferencesGroup(title="Whisper", description=t(
            "Only for Whisper. Parakeet has one model, runs on the CPU and detects the language."))
        device = spec.get("device", "auto")
        self.group.add(combo(t("Device"), [t("Automatic (GPU when available)"), "NVIDIA GPU", "CPU"],
                             DEVICES.index(device) if device in DEVICES else 0,
                             lambda i: page.set("device", DEVICES[i])))
        sizes = models.known("dictation")
        for title, key, default in ((t("GPU model"), "model", "large-v3-turbo"),
                                    (t("CPU model"), "cpu_model", "small")):
            self.group.add(choice_row(title, spec.get(key, default), sizes,
                                      lambda value, key=key: page.set(key, value)).row)

        def apply_language(typed: str) -> str:
            code = form.language(typed)
            page.set("language", code)
            return code

        self.language = EntryApplyRow(t("Language (empty = detect)"), str(spec.get("language", "")),
                                      apply_language)
        self.group.add(self.language.row)
        self.group.add(self.language.reason_row)
