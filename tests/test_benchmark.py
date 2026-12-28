"""The engine benchmark: scoring, the report and what it admits it did not measure."""

import importlib.util
import json
import wave
from pathlib import Path

import pytest

from ai_toolbox import dictation
from ai_toolbox.transcript import Transcript

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def bench():
    spec = importlib.util.spec_from_file_location("benchmark_stt", ROOT / "scripts" / "benchmark_stt.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(("reference", "heard", "errors"), [
    ("Olá, mundo!", "olá mundo", 0),
    ("um dois três", "um três", 1),
    ("um dois", "um dois três quatro", 2),
    ("um dois três", "um deis três", 1),
    ("", "nada", 1),
    ("co\u0301digo", "código", 0),
])
def test_errors_are_counted_by_word_without_case_or_punctuation(bench, reference, heard, errors):
    assert bench.edits(bench.words(reference), bench.words(heard)) == errors


def test_the_error_rate_weighs_every_word_the_same(bench):
    rows = [{"text": "a", "heard": "x"}, {"text": "b c d e f g h i j", "heard": "b c d e f g h i j"}]
    assert bench.accuracy(rows)["word_error_rate"] == pytest.approx(0.1)
    assert bench.accuracy([])["word_error_rate"] is None


def test_terms_are_whole_words_and_told_apart_by_case(bench):
    row = {"text": "x", "heard": "o hyprland e o Solrs, no pull request", "terms":
           ["Hyprland", "Solr", "pull request"]}
    found = bench.accuracy([row])
    assert (found["terms"], found["terms_as_written"], found["terms_any_case"]) == (3, 1, 2)
    assert bench.has_term("C++", "em C++ puro")


def test_the_95th_percentile_needs_enough_runs(bench):
    assert bench.percentile_95([1.0] * 19) is None
    assert bench.percentile_95([float(n) for n in range(1, 101)]) == 95.0


def _wav(path, seconds=1):
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(16000)
        out.writeframes(b"\0\0" * 16000 * seconds)


@pytest.fixture
def recordings(tmp_path):
    samples = [
        {"audio": "a.wav", "text": "fiz o deploy no Solr", "language": "mixed", "voice": "synthetic",
         "terms": ["Solr"]},
        {"audio": "b.wav", "text": "bom dia", "language": "pt", "voice": "human", "terms": []},
        {"audio": "lost.wav", "text": "good morning", "language": "en", "voice": "human", "terms": []}]
    (tmp_path / "manifest.json").write_text(json.dumps({"samples": samples}))
    _wav(tmp_path / "a.wav")
    _wav(tmp_path / "b.wav")
    return tmp_path / "manifest.json"


@pytest.fixture
def engines(monkeypatch, bench):
    """Fake engines. `answering` maps the engine asked for to the one that answers."""
    seen = {"hotwords": [], "closed": 0, "answering": {}}
    heard = {"a.wav": "fiz o deploy no solar", "b.wav": "Bom dia."}

    class Engine:
        pid = 1

        def __init__(self, settings):
            self.settings, self.hotwords = settings, ()

        def transcribe(self, wav):
            seen["hotwords"].append(self.hotwords)
            name = seen["answering"].get(self.settings.engine, self.settings.engine)
            return Transcript(heard[wav.name], "pt", name, "some-model", "cpu", 1.0, 0.5, 0.1)

        def close(self):
            seen["closed"] += 1

    monkeypatch.setattr(dictation, "Engine", Engine)
    monkeypatch.setattr(dictation, "installed", lambda: True)
    monkeypatch.setattr(dictation, "has_nvidia", lambda: False)
    monkeypatch.setattr(bench, "versions", lambda name: {name: "1.0"})
    return seen


def test_both_engines_run_on_the_same_clips(bench, engines, recordings, tmp_path, capsys):
    assert bench.main([str(recordings), "--out", str(tmp_path / "out")]) == 0
    report = json.loads((tmp_path / "out" / "report.json").read_text())
    assert [r["engine"] for r in report["engines"]] == ["whisper", "parakeet"]
    for run in report["engines"]:
        assert [c["audio"] for c in run["clips"]] == ["a.wav", "b.wav"]
        assert run["accuracy"]["mixed, synthetic voice"]["word_error_rate"] == pytest.approx(0.2)
        assert run["accuracy"]["pt, human voice"]["word_error_rate"] == 0
    assert engines["hotwords"] == [()] * len(engines["hotwords"])
    text = (tmp_path / "out" / "report.md").read_text()
    assert "0 of 1" in text and "20.0%" in text
    assert text.strip() in capsys.readouterr().out


def test_the_report_says_what_was_not_measured(bench, engines, recordings, tmp_path):
    bench.main([str(recordings), "--out", str(tmp_path / "out")])
    missing = json.loads((tmp_path / "out" / "report.json").read_text())["not_measured"]
    assert "lost.wav: no such recording" in missing
    assert any(line.startswith("English") for line in missing)
    assert any(line.startswith("mixed") for line in missing)  # a synthetic voice does not count
    assert any(line.startswith("95th percentile of whisper") for line in missing)


def test_an_engine_that_another_one_stood_in_for_has_no_numbers(bench, engines, recordings, tmp_path):
    engines["answering"] = {"parakeet": "whisper"}
    bench.main([str(recordings), "--out", str(tmp_path / "out")])
    report = json.loads((tmp_path / "out" / "report.json").read_text())
    assert [r["engine"] for r in report["engines"]] == ["whisper"]
    assert "parakeet: whisper answered" in report["not_measured"]


def test_a_missing_whisper_is_not_installed(bench, engines, monkeypatch, recordings, tmp_path):
    monkeypatch.setattr(dictation, "installed", lambda: False)
    bench.main([str(recordings), "--engines", "whisper", "--out", str(tmp_path / "out")])
    report = json.loads((tmp_path / "out" / "report.json").read_text())
    assert report["engines"] == [] and "whisper: not installed" in report["not_measured"]


def test_the_terms_become_hotwords_only_when_asked(bench, engines, recordings, tmp_path):
    bench.main([str(recordings), "--hotwords", "--out", str(tmp_path / "out")])
    assert set(engines["hotwords"]) == {("Solr",)}


def test_the_shipped_phrases_cover_the_three_kinds_of_speech():
    samples = json.loads((ROOT / "docs" / "benchmark" / "manifest.json").read_text())["samples"]
    assert {s["language"] for s in samples} == {"pt", "en", "mixed"}
    assert len({s["audio"] for s in samples}) == len(samples)
    assert all(term in s["text"] for s in samples for term in s["terms"])
