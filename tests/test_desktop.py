"""Pasting only into the window the text is for."""

import subprocess

import pytest

from ai_toolbox import desktop


def test_a_window_that_is_gone_gets_no_keys_and_neither_does_another(monkeypatch):
    """The keys of wtype and ydotool go to whatever has the focus, so they are only
    sent while that is still the window the text is for."""
    sent = []
    monkeypatch.setattr(desktop, "_inject_shortcut", lambda key, terminal: sent.append(key) or True)
    monkeypatch.setattr(desktop.time, "sleep", lambda _: None)

    class Ipc(desktop.Desktop):
        window = desktop.Target("1", "editor")

        def focused(self):
            return self.window

    desk = Ipc()
    assert desk.paste(desktop.Target("1", "editor"), ()) is True and sent == ["v"]
    for other in (desktop.Target("2", "chat"), None):
        desk.window = other
        assert desk.paste(desktop.Target("1", "editor"), ()) is False
    assert sent == ["v"]
    assert desktop.Desktop().paste(desktop.Target(None, ""), ()) is True  # no IPC: nothing to compare


def test_hyprland_does_not_fall_back_to_the_window_that_took_the_focus(monkeypatch):
    sent = []

    def run(argv, **_):
        out = "window not found" if argv[1] == "dispatch" else '{"address": "0xother", "class": "chat"}'
        return subprocess.CompletedProcess(argv, 0, "" if argv[1] == "repl" else out, "")

    monkeypatch.setattr(desktop, "_run", run)
    monkeypatch.setattr(desktop, "_inject_shortcut", lambda key, terminal: sent.append(key) or True)
    monkeypatch.setattr(desktop.time, "sleep", lambda _: None)
    assert desktop.Hyprland().paste(desktop.Target("0xgone", "editor"), ()) is False and sent == []
    assert desktop.Hyprland().paste(desktop.Target("0xother", "chat"), ()) is True and sent == ["v"]


# ── The windows open now ───────────────────────────────────────────────────

CLIENTS = '[{"class": "foot"}, {"class": "Slack"}, {"class": ""}, {"class": "foot"}, {}]'
TREE = ('{"type": "root", "nodes": [{"type": "con", "nodes": ['
        '{"type": "con", "app_id": "foot", "nodes": []}], "floating_nodes": ['
        '{"type": "floating_con", "app_id": null, "window_properties": {"class": "Slack"}}]}]}')
WINDOWS = '[{"id": 1, "app_id": "foot"}, {"id": 2, "app_id": null}, {"id": 3, "app_id": "Slack"}]'


@pytest.mark.parametrize(("desk", "argv", "answer"), [
    (desktop.Hyprland, ["hyprctl", "clients", "-j"], CLIENTS),
    (desktop.Sway, ["swaymsg", "-t", "get_tree"], TREE),
    (desktop.Niri, ["niri", "msg", "-j", "windows"], WINDOWS)])
def test_the_open_windows_are_listed_once_each_by_name(monkeypatch, desk, argv, answer):
    asked = []

    def run(command, **_):
        asked.append(command)
        return subprocess.CompletedProcess(command, 0, answer, "")

    monkeypatch.setattr(desktop, "_run", run)
    assert desk().app_ids() == ["foot", "Slack"] and asked == [argv]


@pytest.mark.parametrize("desk", [desktop.Desktop, desktop.Hyprland, desktop.Sway, desktop.Niri])
@pytest.mark.parametrize("answer", ["", "null", "{}", "[1]", "Invalid command"])
def test_a_desktop_that_does_not_say_lists_no_windows(monkeypatch, desk, answer):
    monkeypatch.setattr(desktop, "_run",
                        lambda argv, **_: subprocess.CompletedProcess(argv, 0, answer, ""))
    assert desk().app_ids() == []
