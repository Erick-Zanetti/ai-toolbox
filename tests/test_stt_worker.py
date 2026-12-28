"""The real worker script, with stub speech libraries in place of the models."""

import json
import os
import signal
import subprocess
import sys
import time
import wave
from pathlib import Path

import pytest

from ai_toolbox import stt_worker

np = pytest.importorskip("numpy")

WORKER = Path(stt_worker.__file__).resolve()
RATE = 16000

# Writes what it was called with to $CALLS. One token per character, like a tokenizer.
WHISPER = """
import json, os
def note(**what):
    with open(os.environ["CALLS"], "a") as fh:
        fh.write(json.dumps(what) + "\\n")
class _Info: language = "pt"
class _Segment: text = " olá mundo "
class _Tokenizer:
    def encode(self, text, add_special_tokens=True):
        class Encoding: ids = [0] * (len(text) + 2 * add_special_tokens)
        return Encoding
class WhisperModel:
    hf_tokenizer = _Tokenizer()
    def __init__(self, name, device, compute_type, local_files_only=False):
        note(load=[name, device, compute_type], offline=local_files_only)
        problem = os.environ.get("OFFLINE_PROBLEM") if local_files_only else os.environ.get("PROBLEM")
        if problem:
            raise (FileNotFoundError if problem == "not cached" else RuntimeError)(problem)
    def transcribe(self, audio, beam_size, vad_filter, language{hotwords}):
        note(language=language, hotwords={value})
        if language == "xx":
            raise RuntimeError("CUDA failed with error out of memory")
        return iter([_Segment()]), _Info()
"""
SHERPA = """
import json, os
def note(**what):
    with open(os.environ["CALLS"], "a") as fh:
        fh.write(json.dumps(what) + "\\n")
class _Result: text = ""
class _Stream:
    def __init__(self): self.result = _Result()
    def accept_waveform(self, rate, samples): self.rate, self.samples = rate, samples
class OfflineRecognizer:
    pieces = 0
    @classmethod
    def from_transducer(cls, **options):
        note(options=options)
        if not os.path.exists(options["encoder"]):
            raise RuntimeError("no encoder")
        return cls()
    def create_stream(self, hotwords=None):
        note(hotwords=hotwords)
        return _Stream()
    def decode_stream(self, stream):
        OfflineRecognizer.pieces += 1
        note(rate=stream.rate, seconds=len(stream.samples) / stream.rate)
        stream.result.text = f" piece {OfflineRecognizer.pieces} " if stream.samples.any() else ""
"""


def write_wav(path, samples):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes((np.asarray(samples) * 32767).astype(np.int16).tobytes())
    return str(path)


def noise(seconds):
    return np.full(int(seconds * RATE), 0.5)


@pytest.fixture
def worker(tmp_path):
    """Run the script to the end with these requests: its answers and what the stub saw."""
    calls = tmp_path / "calls"
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    (stubs / "faster_whisper.py").write_text(
        WHISPER.replace("{hotwords}", ", hotwords=None").replace("{value}", "hotwords"))
    (stubs / "sherpa_onnx.py").write_text(SHERPA)

    def run(args, *requests, **env):
        calls.write_text("")
        done = subprocess.run(
            [sys.executable, str(WORKER), *args], capture_output=True, text=True, timeout=30,
            input="".join((r if isinstance(r, str) else json.dumps(r)) + "\n" for r in requests),
            env={**os.environ, "PYTHONPATH": str(stubs), "CALLS": str(calls), **env})
        return ([json.loads(line) for line in done.stdout.splitlines()],
                [json.loads(line) for line in calls.read_text().splitlines()])

    run.stubs = stubs
    run.env = {**os.environ, "PYTHONPATH": str(stubs), "CALLS": str(calls)}
    return run


@pytest.fixture
def folder(tmp_path):
    model = tmp_path / "parakeet"
    model.mkdir()
    for name in ("encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt", "bpe.vocab"):
        (model / name).write_text("")
    return model


@pytest.fixture
def clip(tmp_path):
    return write_wav(tmp_path / "a.wav", noise(0.5))


WHISPER_ARGS = ("small", "cpu", "int8")


def parakeet_args(folder, compute="int8"):
    return (str(folder), "cpu", compute, "parakeet")


# ── The protocol ───────────────────────────────────────────────────────────

def test_the_script_needs_no_other_file_of_the_app():
    """It runs isolated, where the modules beside it cannot be imported."""
    probe = [sys.executable, "-I", "-c", "import faster_whisper"]
    if subprocess.run(probe, capture_output=True).returncode == 0:
        pytest.skip("faster-whisper is installed here")
    done = subprocess.run([sys.executable, "-I", str(WORKER), *WHISPER_ARGS], capture_output=True, text=True,
                          input="", timeout=30)
    assert json.loads(done.stdout) == {"error": "ModuleNotFoundError: No module named 'faster_whisper'"}


def test_a_request_with_only_the_first_keys_is_answered(worker, clip):
    answers, _calls = worker(WHISPER_ARGS, {"wav": clip, "language": None})
    assert answers[0] == {"ready": True, "device": "cpu"}
    assert (answers[1]["text"], answers[1]["language"]) == ("olá mundo", "pt")
    assert answers[1]["hotwords"] == ""
    assert answers[1]["transcribe_s"] >= 0


@pytest.mark.parametrize("args", ["whisper", "parakeet"])
def test_a_failed_request_is_answered_and_the_next_one_works(worker, clip, folder, args):
    args = WHISPER_ARGS if args == "whisper" else parakeet_args(folder)
    answers, _calls = worker(args, {"wav": "/nowhere.wav"}, "not json", {}, {"wav": clip})
    assert ["error" in a for a in answers] == [False, True, True, True, False]
    assert answers[-1]["text"]


def test_an_unknown_engine_is_reported(worker):
    answers, _calls = worker(("m", "cpu", "int8", "cloud"))
    assert len(answers) == 1 and "cloud" in answers[0]["error"]


def is_running(pid):
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


@pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="needs /proc")
def test_the_worker_ends_when_the_app_is_killed(worker):
    app = subprocess.Popen(
        [sys.executable, "-c",
         "import subprocess, sys, time\n"
         "worker = subprocess.Popen(sys.argv[1:], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)\n"
         "worker.stdout.readline()\n"
         "print(worker.pid, flush=True)\n"
         "time.sleep(60)\n", sys.executable, str(WORKER), *WHISPER_ARGS],
        stdout=subprocess.PIPE, text=True, env=worker.env)
    pid = int(app.stdout.readline())
    assert is_running(pid)
    app.send_signal(signal.SIGKILL)
    app.wait()
    app.stdout.close()
    deadline = time.monotonic() + 10
    while is_running(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not is_running(pid)


# ── Whisper ────────────────────────────────────────────────────────────────

def test_whisper_loads_from_the_disk_without_asking_the_network(worker):
    _answers, calls = worker(WHISPER_ARGS)
    assert calls == [{"load": ["small", "cpu", "int8"], "offline": True}]


@pytest.mark.parametrize("problem", ["not cached", "Unable to open file 'model.bin' in model 'x'"])
def test_whisper_downloads_a_model_that_is_not_complete_on_the_disk(worker, problem):
    answers, calls = worker(WHISPER_ARGS, OFFLINE_PROBLEM=problem)
    assert answers == [{"ready": True, "device": "cpu"}]
    assert [c["offline"] for c in calls] == [True, False]


def test_whisper_does_not_load_twice_for_a_problem_a_download_cannot_solve(worker):
    answers, calls = worker(WHISPER_ARGS, OFFLINE_PROBLEM="CUDA failed with error out of memory")
    assert "out of memory" in answers[0]["error"]
    assert len(calls) == 1


def test_whisper_gets_the_hotwords_as_one_text(worker, clip):
    answers, calls = worker(WHISPER_ARGS, {"wav": clip, "language": "pt", "hotwords": ["Hyprland", "Solr"]})
    assert calls[-1] == {"language": "pt", "hotwords": "Hyprland, Solr"}
    assert answers[1]["hotwords"] == ""


def test_whisper_leaves_out_the_last_hotwords_that_do_not_fit(worker, clip):
    words = [f"{n:03}" + "x" * 47 for n in range(10)]  # 50 tokens each, plus the commas
    answers, calls = worker(WHISPER_ARGS, {"wav": clip, "hotwords": words})
    assert calls[-1]["hotwords"] == ", ".join(words[:4])
    assert answers[1]["hotwords"] == "shortened"


def test_the_hotwords_may_fill_the_whole_room_and_not_more(worker, clip):
    fits = "x" * (stt_worker.WHISPER_HOTWORD_TOKENS - 1)  # the library puts a space before them
    answers, calls = worker(WHISPER_ARGS, {"wav": clip, "hotwords": [fits]},
                            {"wav": clip, "hotwords": [fits + "x"]})
    assert [a["hotwords"] for a in answers[1:]] == ["", "shortened"]
    assert [c["hotwords"] for c in calls[1:]] == [fits, None]


def test_an_old_faster_whisper_ignores_the_hotwords_and_says_so(worker, clip):
    (worker.stubs / "faster_whisper.py").write_text(
        WHISPER.replace("{hotwords}", "").replace("{value}", "None"))
    answers, _calls = worker(WHISPER_ARGS, {"wav": clip, "hotwords": ["Solr"]}, {"wav": clip})
    assert [a["text"] for a in answers[1:]] == ["olá mundo"] * 2
    assert [a["hotwords"] for a in answers[1:]] == ["unsupported", ""]


# ── Parakeet ───────────────────────────────────────────────────────────────

def test_parakeet_uses_the_greedy_search_without_hotwords(worker, folder, clip):
    answers, calls = worker(parakeet_args(folder), {"wav": clip, "language": "pt"})
    assert answers[0] == {"ready": True, "device": "cpu"}
    assert (answers[1]["text"], answers[1]["language"], answers[1]["hotwords"]) == ("piece 1", "", "")
    options = calls[0]["options"]
    assert options["model_type"] == "nemo_transducer"
    assert options["encoder"] == str(folder / "encoder.int8.onnx")
    assert "decoding_method" not in options
    assert calls[1:] == [{"hotwords": None}, {"rate": RATE, "seconds": 0.5}]


def test_parakeet_searches_wider_with_hotwords(worker, folder, clip):
    answers, calls = worker(parakeet_args(folder, "int8+hotwords"),
                            {"wav": clip, "hotwords": ["Claude Code", "Solr"]})
    options = calls[0]["options"]
    assert options["decoding_method"] == "modified_beam_search"
    assert (options["modeling_unit"], options["bpe_vocab"]) == ("bpe", str(folder / "bpe.vocab"))
    assert calls[1] == {"hotwords": "Claude Code/Solr"}
    assert answers[1]["hotwords"] == ""


@pytest.mark.parametrize(("terms", "expected"), [
    (["TCP/IP", "C#"], "TCP IP/C#"),
    (["#general", "@types/node", ":wq", "a :b"], "general/types node/wq/a b"),
    (["/", "#", " : @ "], None),
])
def test_parakeet_never_sees_the_signs_it_reads_as_scores(worker, folder, clip, terms, expected):
    _answers, calls = worker(parakeet_args(folder, "int8+hotwords"), {"wav": clip, "hotwords": terms})
    assert calls[1] == {"hotwords": expected}


def test_parakeet_without_its_vocabulary_ignores_the_hotwords_and_says_so(worker, folder, clip):
    (folder / "bpe.vocab").unlink()
    answers, calls = worker(parakeet_args(folder, "int8+hotwords"),
                            {"wav": clip, "hotwords": ["Solr"]}, {"wav": clip})
    assert "decoding_method" not in calls[0]["options"]
    assert [a["hotwords"] for a in answers[1:]] == ["unsupported", ""]
    assert {"hotwords": None} in calls and {"hotwords": "Solr"} not in calls


def test_a_parakeet_folder_that_does_not_load_is_reported(worker, tmp_path):
    answers, _calls = worker(parakeet_args(tmp_path))
    assert answers == [{"error": "RuntimeError: no encoder"}]


# ── Long recordings ────────────────────────────────────────────────────────

def test_a_minute_stays_in_one_piece():
    samples = noise(60)
    assert [len(p) for p in stt_worker.split(samples)] == [len(samples)]


def test_long_audio_is_cut_in_the_pause():
    samples = noise(70)
    samples[50 * RATE:50 * RATE + RATE // 2] = 0.0
    first, second = stt_worker.split(samples)
    assert 50 * RATE < len(first) < 50.5 * RATE
    assert np.array_equal(np.concatenate([first, second]), samples)


def test_every_piece_of_a_very_long_recording_fits():
    rng = np.random.default_rng(1)
    samples = rng.uniform(-0.5, 0.5, 200 * RATE)
    pieces = stt_worker.split(samples)
    assert all(len(p) <= 60 * RATE for p in pieces)
    assert all(len(p) >= 40 * RATE for p in pieces[:-1])
    assert np.array_equal(np.concatenate(pieces), samples)


def test_the_pause_is_looked_for_only_between_40_and_60_seconds():
    samples = noise(90)
    samples[10 * RATE:11 * RATE] = 0.0
    samples[70 * RATE:71 * RATE] = 0.0
    samples[45 * RATE:46 * RATE] = 0.1
    assert 45 * RATE < len(stt_worker.split(samples)[0]) < 46 * RATE


def test_the_pieces_are_joined_in_order_and_a_silent_one_leaves_no_gap(worker, folder, tmp_path):
    samples = np.concatenate([noise(50), np.zeros(40 * RATE), noise(45)])
    answers, calls = worker(parakeet_args(folder), {"wav": write_wav(tmp_path / "long.wav", samples)})
    pieces = [c["seconds"] for c in calls if "seconds" in c]
    assert len(pieces) == 3 and max(pieces) <= 60 and sum(pieces) == pytest.approx(135)
    assert "  " not in answers[1]["text"]
    assert answers[1]["text"].startswith("piece 1")


def test_an_empty_recording_has_no_text(worker, folder, tmp_path):
    answers, _calls = worker(parakeet_args(folder), {"wav": write_wav(tmp_path / "empty.wav", [])})
    assert answers[1]["text"] == ""
