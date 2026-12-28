"""ai-toolbox: AI text commands and a translator for Wayland desktops.

  ai-toolbox                     command palette (search all commands)
  ai-toolbox run <command>       run on the selected text (output from the command file)
  ai-toolbox window <command>    same, but always show the result window
  ai-toolbox translate           translator window, prefilled with the selection
  ai-toolbox reply               write a reply to the selected message
  ai-toolbox settings            settings window
  ai-toolbox dictate             start/stop dictation (--then <command>, --cancel);
                                 --paste-last pastes the last one again
  ai-toolbox history             recent results (--source <command>, --json, --clear)
  ai-toolbox stats               dictation statistics (--json, --reset)
  ai-toolbox engine              speech engines (list, install <engine>, remove <engine>)
  ai-toolbox list                list commands
  ai-toolbox daemon              stay running so windows open instantly
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable
from dataclasses import asdict, dataclass

from . import config, desktop, history
from .i18n import t

APP_ID = "dev.aitoolbox.AiToolbox"
OBJECT_PATH = "/" + APP_ID.replace(".", "/")
TRANSLATE = "translate"
SETTINGS = "settings"
REPLY = "reply"
HISTORY = "history"
PASTE_LAST = "paste-last"
ENGINE = "engine"
STATS = "stats"


@dataclass(frozen=True)
class Invocation:
    """What was on screen when the shortcut fired."""

    text: str
    target: desktop.Target | None
    desk: desktop.Desktop


def notify(cfg: config.Config, level: str, body: str, **kw) -> int | None:
    """level: info (progress, done), warn (needs the user), error."""
    if cfg.notifications == "off" or (cfg.notifications == "errors" and level == "info"):
        return None
    if level == "error":
        kw.setdefault("urgency", "critical")
    elif level == "warn":
        kw.setdefault("urgency", "normal")
    return desktop.notify(body, **kw)


def capture(cfg: config.Config) -> Invocation:
    desk = desktop.detect()
    target = desk.focused()
    text = desktop.selection()
    # Opt-in: Ctrl+C with nothing selected clears a terminal prompt or copies
    # a whole line in some editors, so it is never sent to terminals. A launcher
    # may close on it, so not to layers either.
    if (cfg.copy_fallback and not text.strip() and target is not None
            and not target.is_layer and target.app_id not in cfg.terminal_classes):
        text = desk.copy_selection(target, cfg.terminal_classes)
    return Invocation(text=text, target=target, desk=desk)


def log(message: str) -> None:
    """One line on stderr: the journal when running as the daemon."""
    print(f"ai-toolbox: {message}", file=sys.stderr, flush=True)


def describe(args: argparse.Namespace) -> str:
    """The action for the log: names and ids only, never the user's text."""
    action = args.action or "palette"
    detail = getattr(args, "command", None) or getattr(args, "then", None)
    if action == "dictate" and (args.paste_last or args.cancel):
        detail = "--paste-last" if args.paste_last else "--cancel"
    return f"{action} {detail}" if detail else action


def remember(cfg: config.Config, source: str, name: str, text: str, output: str, kind: str = "") -> bool:
    """Keep a result in the history. False when it is not there."""
    if not cfg.history.enabled:
        return False
    try:
        history.add(history.entry(source, name, text, output, kind=kind), cfg.history.max_entries)
    except (OSError, ValueError) as err:  # never lose the result over the history file
        log(f"history not saved: {err}")
        return False
    return True


def paste(text: str, inv: Invocation, cfg: config.Config) -> bool:
    """Paste into the window of `inv`. When that fails the text is on the clipboard,
    and the user is told."""
    desktop.copy(text)
    pasted = inv.target is not None and inv.desk.paste(inv.target, cfg.terminal_classes)
    if not pasted:
        notify(cfg, "warn", t("Copied: press Ctrl+V to paste."), timeout_ms=4000)
    return pasted


def deliver(action: str | None, text: str, inv: Invocation, cfg: config.Config, *,
            source: str, name: str, original: str | None = None, kind: str = "") -> bool:
    """Copy or paste a result, and keep it in the history. `source` is the
    command id, "translate", "reply" or "dictate"; `original` defaults to the
    captured selection. True when it was pasted."""
    if not action or not text:
        return False
    remember(cfg, source, name, inv.text if original is None else original, text, kind)
    if action != "copy":
        return paste(text, inv, cfg)
    desktop.copy(text)
    notify(cfg, "info", t("Copied."), timeout_ms=1500)
    return False


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ai-toolbox", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="action")
    for action in ("run", "window"):
        p = sub.add_parser(action)
        p.add_argument("command")
    p = sub.add_parser("translate")
    p.add_argument("--empty", action="store_true", help="ignore the current selection")
    p.add_argument("--context", action="store_true", help="start with translation with context on")
    p = sub.add_parser("dictate")
    p.add_argument("--then", metavar="COMMAND", help="run a command on the transcript before pasting")
    p.add_argument("--cancel", action="store_true", help="stop without pasting")
    p.add_argument("--paste-last", action="store_true",
                   help="paste the last dictation into the focused window, without recording")
    p = sub.add_parser("history")
    p.add_argument("--source", metavar="COMMAND",
                   help="only what came from this command id, or from dictate, reply or translate")
    p.add_argument("--json", action="store_true", help="print the entries as JSON")
    p.add_argument("--clear", action="store_true", help="delete every entry")
    p = sub.add_parser(STATS)
    p.add_argument("--json", action="store_true", help="print the numbers as JSON")
    p.add_argument("--reset", action="store_true", help="start again from zero; the history stays")
    p = sub.add_parser(ENGINE)
    p.add_argument("--json", action="store_true", help="print the engines as JSON")
    verbs = p.add_subparsers(dest="verb")
    verbs.add_parser("list").add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    verbs.add_parser("install").add_argument("name", choices=config.ENGINES)
    verbs.add_parser("remove").add_argument("name", choices=("parakeet",))
    for action in ("list", "palette", "reply", "settings", "daemon"):
        sub.add_parser(action)
    return parser


def parse(argv: list[str]) -> argparse.Namespace:
    """The arguments, or SystemExit after printing what is wrong with them."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.action == "dictate" and args.paste_last and (args.cancel or args.then is not None):
        parser.error("dictate --paste-last goes alone, without --then or --cancel")
    if args.action == HISTORY and args.clear and args.source is not None:
        parser.error("history --clear deletes every entry: it cannot be limited with --source")
    return args


def list_commands() -> int:
    try:
        cfg = config.load()
    except config.ConfigError as err:
        print(f"ai-toolbox: {err}", file=sys.stderr)
        return 2
    for cmd in cfg.commands.values():
        print(f"{cmd.id:<20} {cmd.output:<8} {cmd.model.provider}/{cmd.model.model:<14} {cmd.name}")
    return 0


def show_history(args: argparse.Namespace) -> int:
    if args.clear:
        history.clear()
        return 0
    entries = [e for e in history.load() if args.source in (None, e.source)]
    if args.json:
        items = [{**asdict(e), "kind": history.kind_of(e)} for e in entries]
        print(json.dumps(items, ensure_ascii=False, indent=1))
        return 0
    for item in entries:
        print(history.summary(item))
    return 0


# ── Speech engines ─────────────────────────────────────────────────────────

def _mb(size: int) -> str:
    return f"{size / 1e6:.0f} MB"


def engines(cfg: config.Config) -> list[dict]:
    from . import dictation, parakeet

    whisper_hotwords = dictation.whisper_hotwords()
    problem = parakeet.problem(cfg.dictation)
    found = [
        {"name": "whisper", "title": dictation.NAME, "installed": whisper_hotwords is not None,
         "problem": "not installed" if whisper_hotwords is None else "",
         "size_bytes": dictation.DOWNLOAD_BYTES, "license": dictation.LICENSE, "source": dictation.SOURCE,
         "hotwords": whisper_hotwords is not False},
        {"name": "parakeet", "title": parakeet.NAME, "installed": not problem, "problem": problem,
         "size_bytes": parakeet.DOWNLOAD_BYTES, "license": parakeet.LICENSE, "source": parakeet.SOURCE,
         "hotwords": parakeet.takes_hotwords(cfg.dictation)},
    ]
    return [{**engine, "selected": engine["name"] == cfg.dictation.engine} for engine in found]


def list_engines(cfg: config.Config, as_json: bool) -> int:
    found = engines(cfg)
    if as_json:
        print(json.dumps(found, ensure_ascii=False, indent=1))
        return 0
    for engine in found:
        state = "installed" if engine["installed"] else f"not ready: {engine['problem']}"
        models = ", plus the model on its first use" if engine["name"] == "whisper" else ""
        print(f"{engine['name']:<10} {state}{', selected' if engine['selected'] else ''}")
        print(f"{'':<10} {engine['title']}, {engine['license']}, about {_mb(engine['size_bytes'])}{models}")
        print(f"{'':<10} {engine['source']}")
        print(f"{'':<10} hotwords: {'yes' if engine['hotwords'] else 'no'}")
    return 0


def _progress() -> Callable[[str, int, int], None]:
    """One line that rewrites itself on a terminal, one line per stage elsewhere."""
    stages = set()

    def show(stage: str, done: int, total: int) -> None:
        doing = "Installing the runtime…" if stage == "runtime" else "Downloading the model"
        if sys.stdout.isatty():
            amount = f": {done / 1e6:.0f} of {_mb(total)} ({done * 100 // total}%)"
            print(f"\r\033[K{doing}{amount if stage == 'model' else ''}", end="", flush=True)
        elif stage not in stages:
            print(doing, flush=True)
        stages.add(stage)

    return show


def _install_parakeet(cfg: config.Config) -> None:
    from . import parakeet

    if not parakeet.problem(cfg.dictation):
        print("Parakeet is already installed.")
        return
    own = cfg.dictation.parakeet_dir
    print(f"{parakeet.NAME}, {parakeet.LICENSE}")
    if own:
        print(f"The model stays in {parakeet.model_dir(cfg.dictation)}, which is only read. "
              f"To download: its runtime, about {_mb(parakeet.RUNTIME_BYTES)}, into {parakeet.DATA_DIR}")
    else:
        print(f"To download: about {_mb(parakeet.DOWNLOAD_BYTES)} into {parakeet.DATA_DIR}\n"
              f"From: {parakeet.SOURCE} and PyPI ({parakeet.PACKAGES[0]})")
    try:
        parakeet.install(_progress(), threading.Event(), with_model=not own)
    finally:
        if sys.stdout.isatty():
            print()
    problem = parakeet.problem(cfg.dictation)
    if problem:  # with a folder of the user's, which is not ours to complete
        raise parakeet.InstallError(problem)
    print('Parakeet is installed. To dictate with it, set engine = "parakeet" under [dictation].')


def _install_whisper(cfg: config.Config) -> None:
    from . import dictation

    if dictation.whisper_hotwords() is not None:
        print("Whisper is already installed.")
        return
    print(f"{dictation.NAME}, {dictation.LICENSE}\n"
          f"To download: about {_mb(dictation.DOWNLOAD_BYTES)} into {dictation.DATA_DIR}\n"
          "From: PyPI (faster-whisper)", flush=True)
    dictation.install(cfg.dictation.device != "cpu" and dictation.has_nvidia())
    print("Whisper is installed. The first dictation downloads its model.")


def _remove_parakeet(cfg: config.Config) -> None:
    from . import parakeet

    print("Parakeet was removed." if parakeet.remove() else "There is nothing to remove.")
    if cfg.dictation.engine == "parakeet":
        print('Whisper dictates while engine = "parakeet" is set and Parakeet is not installed.')


def manage_engines(args: argparse.Namespace) -> int:
    """Here and not in the daemon: an installation takes minutes and Ctrl+C stops it."""
    from . import dictation, download

    try:
        cfg = config.load()
    except config.ConfigError as err:
        print(f"ai-toolbox: {err}", file=sys.stderr)
        return 2
    if args.verb in (None, "list"):
        return list_engines(cfg, args.json)
    act = _remove_parakeet if args.verb == "remove" else {
        "whisper": _install_whisper, "parakeet": _install_parakeet}[args.name]
    try:
        act(cfg)
    except (KeyboardInterrupt, download.Cancelled):
        print(f"ai-toolbox: cancelled. `ai-toolbox engine {args.verb} {args.name}` starts again, "
              "and continues a model download where it stopped.", file=sys.stderr)
        return 130
    except (download.InstallError, dictation.DictationError, OSError) as err:
        print(f"ai-toolbox: {err}", file=sys.stderr)
        return 1
    return 0


def forward(argv: list[str]) -> bool:
    """Hand the call to a running instance through its 'cmdline' action using
    the gdbus binary: a few ms, versus ~100 ms to load GObject here."""
    gdbus = shutil.which("gdbus")
    if not gdbus:
        return False
    items = ", ".join("'" + a.replace("\\", "\\\\").replace("'", "\\'") + "'" for a in argv)
    result = subprocess.run(
        [gdbus, "call", "--session", "--dest", APP_ID, "--object-path", OBJECT_PATH,
         "--method", "org.freedesktop.Application.ActivateAction",
         "cmdline", f"[<@as [{items}]>]", "{}"],
        capture_output=True, timeout=5)
    return result.returncode == 0


def _primary_running() -> bool:
    """Is another ai-toolbox (daemon or open window) already on the session bus?"""
    from gi.repository import Gio, GLib

    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION)
        reply = bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus",
                              "org.freedesktop.DBus", "NameHasOwner",
                              GLib.Variant("(s)", (APP_ID,)), GLib.VariantType("(b)"),
                              Gio.DBusCallFlags.NONE, 500, None)
        return reply.unpack()[0]
    except GLib.Error:
        return False


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    args = parse(argv)  # validate (and --help) locally
    if args.action == "list":
        return list_commands()
    if args.action == HISTORY:
        return show_history(args)
    if args.action == ENGINE:
        return manage_engines(args)
    if args.action == STATS:
        from . import stats_command

        return stats_command.run(args)
    if args.action != "daemon" and forward(argv):
        return 0

    if _primary_running():
        # Hand the call to the running instance: Gio only, no GTK startup.
        from gi.repository import Gio

        remote = Gio.Application(application_id=APP_ID,
                                 flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        return remote.run(["ai-toolbox", *argv])

    from .app import run

    return run(["ai-toolbox", *argv])
