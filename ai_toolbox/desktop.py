"""Desktop glue for Wayland: read the selection, remember the focused window,
paste the result back into it, notify.

Window tracking uses the compositor's IPC (Hyprland, Sway, niri). Pasting uses
the compositor when it can send keys itself (Hyprland), else wtype (wlroots)
or ydotool (any desktop, needs ydotoold). Without any of them the result stays
on the clipboard and the user is told to paste it."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from collections.abc import Iterable
from dataclasses import dataclass

APP_NAME = "AI Toolbox"


@dataclass(frozen=True)
class Target:
    """The window the text came from. `id` is None when the desktop has no IPC.
    `is_layer`: not a window but a layer surface (a launcher, a chat in a bar)."""

    id: str | None
    app_id: str
    is_layer: bool = False


def _run(argv: list[str], **kw) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(argv, text=True, capture_output=True, **kw)
    except FileNotFoundError:
        return subprocess.CompletedProcess(argv, 127, "", f"{argv[0]}: not found")
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(argv, 124, "", f"{argv[0]}: timed out")


def _json(argv: list[str]):
    result = _run(argv)
    try:
        return json.loads(result.stdout) if result.returncode == 0 else None
    except json.JSONDecodeError:
        return None


# ── Key injection ──────────────────────────────────────────────────────────

# Linux input keycodes for ydotool.
_KEYCODES = {"c": 46, "v": 47}


def _inject_shortcut(key: str, terminal: bool) -> bool:
    """Ctrl+<key> (Ctrl+Shift+<key> in terminals): wtype (wlroots), then the
    RemoteDesktop portal (GNOME, KDE), then ydotool (anywhere, needs ydotoold)."""
    if shutil.which("wtype"):
        mods = ["-M", "ctrl"] + (["-M", "shift"] if terminal else [])
        if _run(["wtype", *mods, "-k", key]).returncode == 0:
            return True
    from . import portal

    if portal.send_shortcut(key, terminal):
        return True
    if shutil.which("ydotool"):
        code = _KEYCODES[key]
        keys = ["29:1"] + (["42:1"] if terminal else []) + [f"{code}:1", f"{code}:0"]
        keys += (["42:0"] if terminal else []) + ["29:0"]
        if _run(["ydotool", "key", *keys]).returncode == 0:
            return True
    return False


# ── Compositors ────────────────────────────────────────────────────────────

def _names(found: Iterable) -> list[str]:
    """Without blanks and repeats, in alphabetical order."""
    return sorted({name for name in found if isinstance(name, str) and name}, key=str.casefold)


def _tables(answer) -> list[dict]:
    """The objects of a JSON list; none when the answer is something else."""
    return [item for item in answer if isinstance(item, dict)] if isinstance(answer, list) else []


class Desktop:
    name = "generic"

    def app_ids(self) -> list[str]:
        """The app_id or class of the windows open now. Empty when the desktop does not say."""
        return []

    def focused(self) -> Target | None:
        return Target(id=None, app_id="")

    def focus(self, target: Target) -> None:
        pass

    def send_shortcut(self, target: Target, key: str, terminal: bool) -> bool:
        return self._has_focus(target) and _inject_shortcut(key, terminal)

    def _has_focus(self, target: Target) -> bool:
        """Injected keys go to whatever has the focus: check that it is still `target`
        (it may have closed). Without IPC there is nothing to compare."""
        if target.id is None:
            return True
        now = self.focused()
        return now is not None and now.id == target.id

    def paste(self, target: Target, terminal_classes: tuple[str, ...]) -> bool:
        self.focus(target)
        time.sleep(0.12)  # let focus land before the keys
        return self.send_shortcut(target, "v", target.app_id in terminal_classes)

    def copy_selection(self, target: Target, terminal_classes: tuple[str, ...]) -> str:
        """Fallback for apps without a primary selection: press Ctrl+C in the
        window and read what landed on the clipboard."""
        before = clipboard()
        if not self.send_shortcut(target, "c", target.app_id in terminal_classes):
            return ""
        for _ in range(10):
            time.sleep(0.04)
            now = clipboard()
            if now != before:
                return now
        return ""


# A layer surface that takes the keyboard outright (1 = exclusive) keeps it from
# every window, while `activewindow` still names the last window.
_KEYBOARD_LAYER = (
    "for _, layer in ipairs(hl.get_layers()) do "
    "if layer.mapped and layer.keyboard_interactivity == 1 then return layer.address end end return ''")


class Hyprland(Desktop):
    name = "hyprland"

    def app_ids(self) -> list[str]:
        return _names(window.get("class") for window in _tables(_json(["hyprctl", "clients", "-j"])))

    def _keyboard_layer(self) -> str | None:
        """Address of the layer that holds the keyboard. A Hyprland without `repl`
        answers with an error message: no layer."""
        address = _run(["hyprctl", "repl", _KEYBOARD_LAYER]).stdout.strip()
        return address if address.startswith("0x") else None

    def focused(self) -> Target | None:
        if layer := self._keyboard_layer():
            return Target(layer, app_id="", is_layer=True)
        data = _json(["hyprctl", "activewindow", "-j"]) or {}
        return Target(data["address"], data.get("class", "")) if data.get("address") else None

    def _dispatch(self, lua: str) -> bool:
        return _run(["hyprctl", "dispatch", lua]).stdout.strip() == "ok"

    def focus(self, target: Target) -> None:
        if not target.is_layer:
            self._dispatch(f'hl.dsp.focus({{ window = "address:{target.id}" }})')

    def send_shortcut(self, target: Target, key: str, terminal: bool) -> bool:
        if target.is_layer:  # keys cannot be sent to a layer, only to whatever has the keyboard
            return self._keyboard_layer() == target.id and self._dispatch(
                f'hl.dsp.send_shortcut({{ mods = "CTRL", key = "{key.upper()}" }})')
        mods = "CTRL SHIFT" if terminal else "CTRL"
        lua = (f'hl.dsp.send_shortcut({{ mods = "{mods}", key = "{key.upper()}", '
               f'window = "address:{target.id}" }})')
        return self._dispatch(lua) or super().send_shortcut(target, key, terminal)


class Sway(Desktop):
    name = "sway"

    @staticmethod
    def _app_id(node: dict) -> str:
        return node.get("app_id") or (node.get("window_properties") or {}).get("class", "")

    def app_ids(self) -> list[str]:
        def walk(node):
            yield self._app_id(node)
            for child in node.get("nodes", []) + node.get("floating_nodes", []):
                yield from walk(child)

        tree = _json(["swaymsg", "-t", "get_tree"])
        return _names(walk(tree)) if isinstance(tree, dict) else []

    def focused(self) -> Target | None:
        def walk(node):
            if node.get("focused"):
                return node
            for child in node.get("nodes", []) + node.get("floating_nodes", []):
                found = walk(child)
                if found:
                    return found
            return None

        node = walk(_json(["swaymsg", "-t", "get_tree"]) or {})
        if not node or node.get("type") not in ("con", "floating_con"):
            return None
        return Target(str(node["id"]), self._app_id(node))

    def focus(self, target: Target) -> None:
        _run(["swaymsg", f"[con_id={target.id}]", "focus"])


class Niri(Desktop):
    name = "niri"

    def app_ids(self) -> list[str]:
        return _names(window.get("app_id") for window in _tables(_json(["niri", "msg", "-j", "windows"])))

    def focused(self) -> Target | None:
        data = _json(["niri", "msg", "-j", "focused-window"])
        return Target(str(data["id"]), data.get("app_id") or "") if data else None

    def focus(self, target: Target) -> None:
        _run(["niri", "msg", "action", "focus-window", "--id", target.id])


def detect() -> Desktop:
    if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return Hyprland()
    if os.environ.get("SWAYSOCK"):
        return Sway()
    if os.environ.get("NIRI_SOCKET"):
        return Niri()
    return Desktop()


def can_inject() -> bool:
    return isinstance(detect(), Hyprland) or bool(shutil.which("wtype") or shutil.which("ydotool"))


# ── Clipboard and notifications ────────────────────────────────────────────

# The app that owns a selection sends its data on request; one that never does
# would block wl-paste, and with it the whole app, forever.
SELECTION_TIMEOUT_S = 2.0

def selection() -> str:
    """Highlighted text (Wayland primary selection): no Ctrl+C needed."""
    result = _run(["wl-paste", "--primary", "--no-newline", "--type", "text/plain"],
                  timeout=SELECTION_TIMEOUT_S)
    return result.stdout if result.returncode == 0 else ""


def clipboard() -> str:
    result = _run(["wl-paste", "--no-newline", "--type", "text/plain"],
                  timeout=SELECTION_TIMEOUT_S)
    return result.stdout if result.returncode == 0 else ""


def copy(text: str) -> None:
    subprocess.run(["wl-copy", "--type", "text/plain"], input=text, text=True, check=True)


def notify(body: str, *, replaces: int | None = None, urgency: str = "low",
           timeout_ms: int | None = None) -> int | None:
    argv = ["notify-send", "-a", APP_NAME, "-u", urgency, "-p"]
    if replaces:
        argv += ["-r", str(replaces)]
    if timeout_ms is not None:
        argv += ["-t", str(timeout_ms)]
    result = _run([*argv, APP_NAME, body])
    try:
        return int(result.stdout.strip())
    except ValueError:
        return None
