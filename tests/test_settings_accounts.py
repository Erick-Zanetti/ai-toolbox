"""The AI accounts of Settings: one row per provider of config.toml."""

import time

import fake_agy
import pytest

gi = pytest.importorskip("gi")

from ai_toolbox import providers  # noqa: E402
from ai_toolbox.store import Store  # noqa: E402

CONFIG = '''[providers.claude]
model = "haiku"

[providers.codex]
model = "luna"

[providers.google]
type = "gemini"
model = "gemini-old"
'''


@pytest.fixture
def settings(tmp_path, monkeypatch):
    """Settings over a config and an agy of its own. It is never shown."""
    try:
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
    except ValueError:
        pytest.skip("GTK 4 / libadwaita not installed")
    from gi.repository import Adw, Gtk

    if not Gtk.init_check():
        pytest.skip("no display")
    Adw.init()
    from ai_toolbox.ui import settings

    fake_agy.install(tmp_path)
    fake_agy.plan(tmp_path, models="gemini-new\tGemini New\n")
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.setattr(providers, "WORKDIR", tmp_path / "work")
    monkeypatch.setattr(settings, "Store", lambda: Store(tmp_path / "config"))
    (tmp_path / "config" / "commands").mkdir(parents=True)
    (tmp_path / "config" / "config.toml").write_text(CONFIG)
    window = settings.Settings(None)
    yield window
    window.win.destroy()


def every(widget, kind):
    found, child = [widget] if isinstance(widget, kind) else [], widget.get_first_child()
    while child:
        found += every(child, kind)
        child = child.get_next_sibling()
    return found


def account(window, name):
    """The row of a provider and the ones inside it, by title."""
    from gi.repository import Adw

    [row] = [r for r in every(window.win, Adw.ExpanderRow) if r.get_title() == name]
    return row, {r.get_title(): r for r in every(row, Adw.PreferencesRow) if r is not row}


def labels(row):
    return [row.get_model().get_string(i) for i in range(row.get_model().get_n_items())]


def test_a_gemini_account_has_a_model_and_no_reasoning_effort(settings):
    row, inside = account(settings, "google")
    assert row.get_subtitle() == "Antigravity CLI · Google account  ·  gemini-old"
    assert "Default model" in inside and "Reasoning effort" not in inside
    assert "Reasoning effort" in account(settings, "codex")[1]


def test_the_models_of_a_gemini_account_come_later_and_keep_the_configured_one(settings):
    from gi.repository import GLib

    row = account(settings, "google")[1]["Default model"]
    assert labels(row) == ["gemini-old"]  # Settings opens before the CLI answers
    limit = time.monotonic() + 5
    while labels(row) == ["gemini-old"]:
        assert time.monotonic() < limit, "the models never came"
        GLib.MainContext.default().iteration(False)
        time.sleep(0.002)
    assert labels(row) == ["gemini-new", "gemini-old"]
    assert row.get_selected_item().get_string() == "gemini-old"
