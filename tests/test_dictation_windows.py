"""What the pill, the palette and the history window show and answer."""

import pytest

gi = pytest.importorskip("gi")

from ai_toolbox import config, history  # noqa: E402


@pytest.fixture
def ui(tmp_path, monkeypatch):
    """GTK starts here, not at import: see test_choice_row.py."""
    try:
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
    except ValueError:
        pytest.skip("GTK 4 / libadwaita not installed")
    from gi.repository import Adw, Gtk

    if not Gtk.init_check():
        pytest.skip("no display")
    Adw.init()
    monkeypatch.setattr(history, "HISTORY_FILE", tmp_path / "history.json")
    import ai_toolbox.ui as package
    from ai_toolbox.ui import dictation, palette  # noqa: F401
    from ai_toolbox.ui import history as _history  # noqa: F401

    return package


def _all(widget, kind):
    """Every `kind` inside `widget`, in order."""
    found, child = [widget] if isinstance(widget, kind) else [], widget.get_first_child()
    while child:
        found += _all(child, kind)
        child = child.get_next_sibling()
    return found


def _press(win, accel):
    from gi.repository import Gtk

    wanted = Gtk.ShortcutTrigger.parse_string(accel).to_string()
    for controller in win.observe_controllers():
        if isinstance(controller, Gtk.ShortcutController):
            for shortcut in controller:
                if shortcut.get_trigger().to_string() == wanted:
                    shortcut.get_action().activate(Gtk.ShortcutActionFlags(0), win, None)
                    return
    pytest.fail(f"no shortcut {accel}")


def _labels(widget):
    from gi.repository import Gtk

    return [label.get_label() for label in _all(widget, Gtk.Label)]


def test_the_pill_says_which_command_will_run(ui):
    plain = ui.dictation.Pill(None, print, print)
    assert plain.status.get_label() == "Listening…"
    pill = ui.dictation.Pill(None, print, print, then="Fix spelling · claude")
    assert pill.status.get_label() == "Listening… → Fix spelling · claude"
    pill.set_state("transcribing")
    assert pill.status.get_label() == "Transcribing…"


def test_tab_and_shift_tab_ask_for_another_command(ui):
    steps = []
    pill = ui.dictation.Pill(None, print, print, steps.append)
    assert "Tab" in _labels(pill.win)
    from gi.repository import Gdk, Gtk

    [keys] = [c for c in pill.win.observe_controllers()
              if isinstance(c, Gtk.EventControllerKey) and c.get_name() == "tab"]
    shift, control, none = (Gdk.ModifierType.SHIFT_MASK, Gdk.ModifierType.CONTROL_MASK,
                            Gdk.ModifierType.NO_MODIFIER_MASK)
    for key, state, taken in ((Gdk.KEY_Tab, none, True), (Gdk.KEY_ISO_Left_Tab, shift, True),
                              (Gdk.KEY_Tab, shift, True), (Gdk.KEY_Tab, control, False),
                              (Gdk.KEY_a, none, False)):
        assert keys.emit("key-pressed", key, 0, state) is taken
    assert steps == [1, -1, -1]
    pill.set_command("Fix spelling · claude")
    assert pill.status.get_label() == "Listening… → Fix spelling · claude"
    pill.set_command("")
    assert pill.status.get_label() == "Listening…"


@pytest.mark.parametrize("options", [{"on_switch": None}, {"on_switch": print, "has_keyboard": False}])
def test_the_pill_offers_tab_only_where_it_works(ui, options):
    assert "Tab" not in _labels(ui.dictation.Pill(None, print, print, **options).win)


def test_the_pill_forgets_the_keys_of_the_recording_when_it_ends(ui):
    from gi.repository import Gtk

    pill = ui.dictation.Pill(None, print, print, print)
    pill.win.set_visible(True)
    pill.set_state("transcribing")
    shown = [label.get_label() for label in _all(pill.win, Gtk.Label) if label.get_mapped()]
    assert "Tab" not in shown and "Esc" in shown
    pill.close()


def test_the_pill_cancels_in_every_state(ui):
    calls = []
    pill = ui.dictation.Pill(None, lambda: calls.append("stop"), lambda: calls.append("cancel"))
    for state in ("recording", "loading", "transcribing"):
        pill.set_state(state)
        _press(pill.win, "Escape")
    assert calls == ["cancel"] * 3


def test_the_palette_offers_the_last_dictation(ui):
    from pathlib import Path

    from gi.repository import Gtk

    cfg = config.load(Path(__file__).resolve().parent.parent / "examples")
    win = ui.palette.open_window(None, cfg, "", print)
    [listbox] = _all(win, Gtk.ListBox)
    rows = {row.item_id: row.get_title() for row in _all(listbox, Gtk.ListBoxRow)}
    assert rows["paste-last"] == "Paste the last dictation"


@pytest.fixture
def opened(ui):
    """The history window over three results, and what it answers when it closes."""
    for source, name, text, output, kind in (
            ("dictate", "Dictation", "", "spoken words", "spoken"),
            ("translate", "Translate", "oi", "hi", ""),
            ("dictate", "Fix spelling", "teh", "the", "recovered")):
        history.add(history.entry(source, name, text, output, kind=kind), 50)
    answers = []
    win = ui.history.open_window(None, answers.append)
    win.realize()
    return win, answers


def _rows(win):
    from gi.repository import Adw

    return [row for row in _all(win, Adw.ActionRow) if row.get_child_visible()]


def test_the_history_shows_the_kind_of_the_dictations(opened):
    win, _ = opened
    ends = [row.get_subtitle().split("  ·  ")[1:] for row in _rows(win)]
    assert ends == [["Fix spelling", "Not corrected"], ["Translate"], ["Dictation", "As spoken"]]


def test_the_history_can_show_only_the_dictations(opened):
    from gi.repository import Gtk

    win, _ = opened
    every, dictations = _all(win, Gtk.ToggleButton)
    dictations.set_active(True)
    assert not every.get_active()
    [listbox] = _all(win, Gtk.ListBox)
    _press(win, "Down")
    assert listbox.get_selected_row().entry.output == "spoken words"  # past the translation


@pytest.mark.parametrize(("accel", "action"), [("Enter", "copy"), ("<Control>Return", "paste")])
def test_enter_copies_and_ctrl_enter_pastes_the_selected_result(opened, accel, action):
    from gi.repository import Gtk

    win, answers = opened
    _press(win, "Down")
    if accel == "Enter":
        _all(win, Gtk.SearchEntry)[0].emit("activate")
    else:
        _press(win, accel)
    [picked] = answers
    assert (picked.entry.output, picked.action) == ("hi", action)


def test_closing_the_history_answers_nothing(opened):
    win, answers = opened
    _press(win, "Escape")
    assert answers == [None]


def test_the_hints_show_both_keys(opened):
    labels = _labels(opened[0])
    assert "copy" in labels and "paste" in labels


@pytest.mark.parametrize(("answer", "left"), [("yes", 0), ("cancel", 3)])
def test_the_history_is_cleared_only_after_a_yes(opened, monkeypatch, answer, left):
    from gi.repository import Adw, Gtk

    asked = []
    monkeypatch.setattr(Adw.AlertDialog, "present", lambda dialog, _parent: asked.append(dialog))
    win, _picked = opened
    [clear] = [b for b in _all(win, Gtk.Button) if b.get_icon_name() == "user-trash-symbolic"]
    clear.emit("clicked")
    asked[0].emit("response", answer)
    assert len(history.load()) == len(_rows(win)) == left


def test_closing_the_pill_from_outside_cancels(ui):
    cancelled = []
    pill = ui.dictation.Pill(None, print, lambda: cancelled.append(True))
    pill.win.realize()
    pill.win.close()
    assert cancelled == [True] and not pill.timer
