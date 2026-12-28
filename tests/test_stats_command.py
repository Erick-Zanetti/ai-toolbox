"""`ai-toolbox stats`: in the caller's process, from the file."""

import json
from datetime import datetime

import pytest

from ai_toolbox import cli, config, history, stats, stats_command
from ai_toolbox.flow import Finished
from ai_toolbox.transcript import Transcript

NOW = datetime(2026, 12, 28, 10, 0)


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    settings = {"stats": config.Stats()}
    base = config.Config(default=None, translate=None, context="", terminal_classes=())
    monkeypatch.setattr(stats, "STATS_FILE", tmp_path / "stats.json")
    monkeypatch.setattr(history, "HISTORY_FILE", tmp_path / "history.json")
    monkeypatch.setattr(stats_command, "_today", lambda: NOW.date())
    monkeypatch.setattr(config, "load", lambda: config.Config(**{**base.__dict__, **settings}))
    monkeypatch.setattr(cli, "forward", lambda _argv: pytest.fail("went to the daemon"))

    def call(*argv, enabled=True):
        settings["stats"] = config.Stats(enabled=enabled)
        code = cli.main(["stats", *argv])
        out, err = capsys.readouterr()
        return code, out, err

    return call


def dictate(when=NOW, text="um dois três quatro", **values):
    heard = Transcript(text, "pt", "whisper", "small", "cpu", 2.0, 1.0, 0.5)
    stats.record(Finished(**{"transcript": heard, "kind": "corrected", "command": "fix-spelling",
                             "post_s": 1.0, "outcome": "ok", **values}), when)


def test_nothing_yet(run):
    code, out, _ = run()
    assert code == 0 and "No dictations counted yet." in out


def test_the_three_periods_side_by_side(run):
    dictate(NOW.replace(day=1))
    dictate(NOW.replace(day=25))
    dictate()
    dictate(outcome="cancelled", kind="", command="")
    code, out, _ = run()
    lines = {line[:24].strip(): line[24:].split() for line in out.splitlines()}
    assert code == 0 and "2026-12-01" in out
    assert lines["Dictations"] == ["1", "2", "3"] and lines["Words"] == ["4", "8", "12"]
    assert lines["Words per minute"] == ["120", "120", "120"]
    assert lines["Cancelled"] == ["1", "1", "1"]
    assert "pt" in out and "whisper · small · cpu" in out and "fix-spelling" in out
    assert "40 words per minute" in out  # the formula names the typing speed


def test_json_has_the_same_numbers(run):
    dictate()
    code, out, _ = run("--json")
    data = json.loads(out)
    assert code == 0 and (data["enabled"], data["since"], data["typing_wpm"]) == (True, "2026-12-28", 40)
    assert set(data) == {"enabled", "since", "typing_wpm", "today", "last_7_days", "total"}
    today = data["today"]
    assert today == data["total"] and today["words"] == 4 and today["by_command"] == {"fix-spelling": 1}
    assert today["words_per_minute"] == 120 and today["transcription_latency_s"] == 0.5
    assert today["time_saved_s"] == pytest.approx(2.5)  # 6 s of typing, 2 s of speech, 1.5 s of waiting


def test_json_without_a_dictation(run):
    data = json.loads(run("--json")[1])
    assert data["since"] == "" and data["today"]["words_per_minute"] is None


def test_when_counting_is_off_it_shows_what_is_there_and_says_so(run):
    dictate()
    _, out, _ = run(enabled=False)
    assert "Counting is off" in out and "fix-spelling" in out
    assert json.loads(run("--json", enabled=False)[1])["enabled"] is False
    assert "Counting is off" not in run()[1]


def test_reset_deletes_the_totals_and_leaves_the_history(run, monkeypatch):
    dictate()
    history.add(history.entry("dictate", "Dictation", "", "words"), 50)
    monkeypatch.setattr(config, "load", lambda: pytest.fail("a broken config must not stop a reset"))
    code, _, _ = run("--reset")
    assert code == 0 and stats.load() == stats.Stats() and len(history.load()) == 1


def test_a_broken_config_or_file_is_reported(run, monkeypatch, tmp_path):
    def broken():
        raise config.ConfigError("no [providers]")

    with monkeypatch.context() as patch:
        patch.setattr(config, "load", broken)
        code, _, err = run()
    assert code == 2 and "no [providers]" in err
    (tmp_path / "stats.json").mkdir()
    code, _, err = run()
    assert code == 1 and "stats.json" in err


@pytest.mark.parametrize(("seconds", "text"), [
    (0, "0 s"), (0.44, "0.4 s"), (9.96, "10 s"), (59.4, "59 s"), (59.6, "1 min"), (61, "1 min 1 s"),
    (3599.7, "1 h"), (3700, "1 h 2 min"), (360000, "100 h")])
def test_times_read_like_times(seconds, text):
    assert stats.duration(seconds) == text
