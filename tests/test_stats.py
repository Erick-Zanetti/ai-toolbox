"""The statistics: daily totals of the dictations, never what was said."""

import json
import stat
from datetime import datetime, timedelta

import pytest

from ai_toolbox import history, stats
from ai_toolbox.flow import Finished
from ai_toolbox.transcript import Transcript

NOW = datetime(2026, 12, 28, 23, 59)
HEARD = Transcript("Olá, mundo — são 3 coisas!", "pt", "whisper", "large-v3-turbo", "cuda", 6.0, 0.0, 0.5)


@pytest.fixture
def path(tmp_path, monkeypatch):
    monkeypatch.setattr(stats, "STATS_FILE", tmp_path / "state" / "stats.json")
    monkeypatch.setattr(history, "HISTORY_FILE", tmp_path / "state" / "history.json")
    return stats.STATS_FILE


def ended(outcome="ok", kind="spoken", command="", post_s=0.0, heard=HEARD, counted=True):
    return Finished(heard, kind, command, post_s, outcome, counted)


def heard(text="um dois", **values):
    return Transcript(**{**HEARD.__dict__, "text": text, **values})


# ── What is counted ────────────────────────────────────────────────────────

@pytest.mark.parametrize(("text", "count"), [
    ("Olá, mundo — são 3 coisas!", 5), ("", 0), ("... — !", 0), ("d'água e-mail\nfoo_bar", 3), ("日本", 1)])
def test_words_are_the_pieces_with_a_letter_or_a_digit(text, count):
    assert stats.words(text) == count


def test_a_dictation_adds_its_words_and_times(path):
    stats.record(ended(), NOW)
    stats.record(ended(heard=heard(load_s=2.0, transcribe_s=1.5)), NOW)
    today = stats.load().today(NOW.date())
    assert (today.dictations, today.words, today.timed_words, today.audio_s) == (2, 7, 7, 12.0)
    assert (today.transcribe_s, today.loads, today.load_s) == (2.0, 1, 2.0)
    assert today.languages == {"pt": 2}
    assert today.engines == {"whisper · large-v3-turbo · cuda": 2}
    assert (today.commands, today.by_command, today.snippets) == (0, {}, 0)


def test_the_time_of_a_command_is_counted_apart(path):
    stats.record(ended(kind="corrected", command="fix-spelling", post_s=1.25), NOW)
    stats.record(ended("command_failed", "recovered", "fix-spelling", 3.0), NOW)
    today = stats.load().today(NOW.date())
    assert (today.dictations, today.words, today.command_failed) == (2, 10, 1)
    assert (today.commands, today.command_s, today.by_command) == (2, 4.25, {"fix-spelling": 2})


def test_a_snippet_counts_the_words_that_were_said(path):
    stats.record(ended(kind="snippet", heard=heard("assinatura")), NOW)
    today = stats.load().today(NOW.date())
    assert (today.snippets, today.words, today.dictations) == (1, 1, 1)


@pytest.mark.parametrize("outcome", ["empty", "cancelled", "failed"])
@pytest.mark.parametrize("transcript", [HEARD, None])
def test_what_gave_nothing_only_counts_itself(path, outcome, transcript):
    stats.record(ended(outcome, "", heard=transcript), NOW)
    today = stats.load().today(NOW.date())
    assert today == stats.Totals(**{outcome: 1})


def test_what_the_engine_does_not_say_is_unknown_and_stays_out_of_the_speed(path):
    stats.record(ended(), NOW)
    stats.record(ended(heard=heard("one two three", language="", audio_s=0.0)), NOW)
    today = stats.load().today(NOW.date())
    assert today.languages == {"pt": 1, "unknown": 1}
    assert (today.words, today.timed_words) == (8, 5)
    assert stats.words_per_minute(today) == 50.0  # 5 words in 6 seconds


def test_nothing_is_written_when_the_statistics_are_off(path):
    stats.record(ended(counted=False), NOW)
    assert not path.exists() and not path.parent.exists()


def test_the_file_holds_no_text(path):
    stats.record(ended(kind="snippet", heard=heard("segredo absoluto")), NOW)
    stats.record(ended(kind="corrected", command="fix", post_s=1), NOW)
    written = path.read_text().lower()
    assert "segredo" not in written and "mundo" not in written
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


# ── Days ───────────────────────────────────────────────────────────────────

def test_midnight_starts_another_day(path):
    stats.record(ended(), NOW)
    after = NOW + timedelta(minutes=2)
    stats.record(ended(), after)
    found = stats.load()
    assert found.today(NOW.date()).dictations == found.today(after.date()).dictations == 1
    assert found.week(after.date()).dictations == found.total().dictations == 2


def test_the_week_is_today_and_the_six_days_before_and_the_rest_is_one_total(path):
    for days in range(9, -1, -1):
        stats.record(ended(heard=heard(language=f"l{days}")), NOW - timedelta(days=days))
    found, raw = stats.load(), json.loads(path.read_text())
    assert list(raw["days"]) == [f"2026-12-{day}" for day in range(22, 29)]
    assert found.older.languages == {"l9": 1, "l8": 1, "l7": 1}
    assert found.week(NOW.date()).dictations == 7 and found.total().dictations == 10
    assert found.since == "2026-12-19" == raw["since"]


def test_old_days_are_not_in_the_week_even_before_they_are_folded(path):
    stats.record(ended(), NOW)
    later = (NOW + timedelta(days=30)).date()
    found = stats.load()
    assert (found.today(later), found.week(later)) == (stats.Totals(), stats.Totals())
    assert found.total().dictations == 1


def test_a_clock_that_went_back_loses_nothing(path):
    stats.record(ended(), NOW + timedelta(days=3))
    stats.record(ended(), NOW)
    found = stats.load()
    assert found.today(NOW.date()).dictations == found.week(NOW.date()).dictations == 1
    assert found.total().dictations == 2 and found.since == "2026-12-28"


# ── The file ───────────────────────────────────────────────────────────────

def test_a_missing_file_is_empty(path):
    assert stats.load() == stats.Stats() and stats.load().since == ""
    assert not path.parent.exists()


@pytest.mark.parametrize("content", [
    "", "{", "[]", "\xff", '{"days": []}', '{"days": {"yesterday": {}}}', '{"older": {"words": "many"}}',
    '{"older": {"words": -1}}', '{"older": {"words": true}}', '{"older": {"words": 1.5}}',
    '{"older": {"audio_s": NaN}}', '{"older": {"words": 1' + "0" * 400 + "}}",
    '{"older": {"languages": {"pt": "x"}}}', '{"since": 3}'])
def test_a_damaged_file_is_set_aside(path, content, capsys):
    path.parent.mkdir()
    path.write_bytes(content.encode("latin-1"))
    stats.record(ended(), NOW)
    aside = path.with_name("stats.json.bad")
    assert aside.read_bytes() == content.encode("latin-1")
    assert stats.load().total().dictations == 1
    assert "stats.json.bad" in capsys.readouterr().err


def test_a_file_that_cannot_be_read_is_an_error_and_stays(path):
    path.mkdir(parents=True)
    with pytest.raises(OSError):
        stats.load()
    assert path.is_dir()


def test_a_crash_while_saving_keeps_the_last_totals(path, monkeypatch):
    stats.record(ended(), NOW)

    def crash(*_):
        raise OSError("disk full")

    with monkeypatch.context() as broken:
        broken.setattr(stats.files.os, "replace", crash)
        with pytest.raises(OSError):
            stats.record(ended(), NOW)
    assert stats.load().total().dictations == 1
    assert [p.name for p in path.parent.iterdir()] == ["stats.json"]


def test_a_reset_between_two_dictations_starts_again(path):
    """The command line resets while the daemon keeps running."""
    stats.record(ended(), NOW)
    stats.reset()
    stats.reset()  # nothing left: fine
    stats.record(ended(), NOW + timedelta(days=1))
    assert stats.load().total().dictations == 1 and stats.load().since == "2026-12-29"


def test_the_statistics_and_the_history_do_not_touch_each_other(path):
    history.add(history.entry("dictate", "Dictation", "", "words"), 50)
    stats.record(ended(), NOW)
    history.clear()
    assert stats.load().total().dictations == 1
    history.add(history.entry("dictate", "Dictation", "", "words"), 50)
    stats.reset()
    assert len(history.load()) == 1 and stats.load() == stats.Stats()


def test_two_processes_at_once_lose_nothing(path):
    import threading

    def many():
        for _ in range(20):
            stats.record(ended(), NOW)

    threads = [threading.Thread(target=many) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert stats.load().total().dictations == 80


# ── The numbers ────────────────────────────────────────────────────────────

def test_speed_is_all_the_words_over_all_the_time():
    """Not the average of the speeds: a short dictation must not weigh like a long one."""
    assert stats.words_per_minute(stats.Totals(timed_words=135, audio_s=60 + 30)) == 90
    assert stats.words_per_minute(stats.Totals(words=9)) is None


def test_latency_is_the_average_transcription():
    assert stats.latency(stats.Totals(dictations=4, transcribe_s=2.0)) == 0.5
    assert stats.latency(stats.Totals(cancelled=2)) is None


def test_the_time_saved_discounts_everything_that_was_waited_for():
    totals = stats.Totals(words=400, audio_s=120, transcribe_s=10, command_s=20, load_s=99)
    assert stats.saved_s(totals, 40) == 600 - 150
    assert stats.saved_s(totals, 300) == 0  # who types that fast saves nothing, but loses nothing


def test_the_most_used_come_first_and_ties_are_alphabetical():
    assert stats.ranked({"b": 1, "pt": 5, "a": 1, "en": 9}) == [("en", 9), ("pt", 5), ("a", 1), ("b", 1)]
