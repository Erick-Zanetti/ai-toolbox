"""The warm speech worker: which engine and model it loads, when, what it reports,
and how a recording survives a worker that fails."""

import json
import os
import subprocess
import sys
import threading
import time
import wave
from pathlib import Path

import pytest

from ai_toolbox import config, dictation, models, parakeet
from ai_toolbox.hotwords import effective


@pytest.fixture
def workers(monkeypatch):
    """Fake stt_worker processes: the arguments of each one, in order.
    `broken` lists the devices or engines that fail to load; `gate`, when set to
    an Event, holds the loading until it fires. `script` says how the next
    requests end: an answer (dict), "dies", "pipe" (dies before reading it) or
    "garbage"; without one they are transcribed as "olá"."""

    class Workers(list):
        broken: tuple[str, ...] = ()
        gate: threading.Event | None = None

    started = Workers()
    started.processes, started.requests, started.script = [], [], []

    class Process:
        """Also its own stdin and stdout."""

        def __init__(self, argv, **options):
            args = tuple(argv[argv.index(str(dictation.WORKER)) + 1:])
            assert all(p.poll() is not None for p in started.processes), "two workers at the same time"
            started.append(args)
            started.processes.append(self)
            self.env, self.python, self.pid = options["env"], argv[0], 4000 + len(started)
            self.stdin = self.stdout = self
            self.code = None
            loaded = not {args[1], *args[3:]} & set(started.broken)
            self.answers = [{"ready": True} if loaded else {"error": "out of memory"}]
            if started.gate:
                started.gate.wait(5)

        def write(self, text):
            started.requests.append(json.loads(text))
            result = started.script.pop(0) if started.script else {"text": "olá"}
            if result in ("dies", "pipe"):
                self.code = -11
            if result == "pipe":
                raise BrokenPipeError(32, "Broken pipe")
            self.answers.append(result)

        def readline(self):
            if self.code is not None or not self.answers:
                return ""
            answer = self.answers.pop(0)
            return "not json\n" if answer == "garbage" else json.dumps(answer) + "\n"

        def flush(self):
            pass

        close = flush

        def poll(self):
            return self.code

        def kill(self):
            self.code = -9

        def wait(self, timeout=None):
            return self.code

    monkeypatch.setattr(dictation.subprocess, "Popen", Process)
    monkeypatch.setattr(dictation, "installed", lambda: True)
    monkeypatch.setattr(dictation, "has_nvidia", lambda: True)
    monkeypatch.setattr(dictation, "free_gpu_mib", lambda: 8000)
    monkeypatch.setattr(parakeet, "problem", lambda _settings: "model not installed")
    return started


@pytest.fixture
def ready(monkeypatch):
    """Parakeet is installed."""
    monkeypatch.setattr(parakeet, "problem", lambda _settings: "")


def engine(**settings):
    made = dictation.Engine(config.Dictation(**settings))
    made.states, made.fallbacks, made.engine_fallbacks = [], [], []
    made.on_status, made.on_fallback = made.states.append, made.fallbacks.append
    made.on_engine_fallback = made.engine_fallbacks.append
    return made


TURBO = ("large-v3-turbo", "cuda", "int8_float16")
SMALL = ("small", "cpu", "int8")
PARAKEET = (str(parakeet.MODEL_DIR), "cpu", "int8", "parakeet")
PARAKEET_HOTWORDS = (str(parakeet.MODEL_DIR), "cpu", "int8+hotwords", "parakeet")


def test_gpu_loads_the_large_model_in_its_compact_form(workers, tmp_path):
    assert engine().transcribe(tmp_path / "a.wav").text == "olá"
    assert workers == [("large-v3-turbo", "cuda", "int8_float16")]


def test_warm_up_loads_the_model_before_the_transcription(workers, tmp_path):
    warm = engine()
    warm.warm_up()
    assert len(workers) == 1
    assert warm.transcribe(tmp_path / "a.wav").text == "olá"
    assert len(workers) == 1
    assert warm.states == ["loading", "transcribing"]


def test_warm_up_leaves_the_one_time_setup_to_the_transcription(workers, monkeypatch):
    monkeypatch.setattr(dictation, "installed", lambda: False)
    monkeypatch.setattr(dictation, "install", lambda _gpu: pytest.fail("installed"))
    engine().warm_up()
    assert workers == []


def test_a_warm_model_is_not_unloaded_before_its_first_use(workers):
    warm = engine()
    warm.warm_up()
    warm.unload_if_idle()
    warm.warm_up()
    assert len(workers) == 1


def test_transcription_reports_a_load_already_under_way(workers, tmp_path):
    workers.gate = threading.Event()
    warm = engine()
    under_way = threading.Event()
    warm.on_status = lambda _state: under_way.set()
    loading = threading.Thread(target=warm.warm_up)
    loading.start()
    assert under_way.wait(5)
    warm.on_status = lambda state: (warm.states.append(state), workers.gate.set())
    assert warm.transcribe(tmp_path / "a.wav").text == "olá"
    loading.join()
    assert warm.states == ["loading", "transcribing"]


def test_fallback_to_the_cpu_is_reported_once(workers, tmp_path):
    workers.broken = ("cuda",)
    slow = engine()
    slow.warm_up()
    slow.transcribe(tmp_path / "a.wav")
    assert workers[-1] == ("small", "cpu", "int8")
    assert slow.fallbacks == ["out of memory"]


def test_choosing_the_cpu_is_not_a_fallback(workers, tmp_path):
    chosen = engine(device="cpu")
    chosen.transcribe(tmp_path / "a.wav")
    assert workers == [("small", "cpu", "int8")]
    assert chosen.fallbacks == []


def test_a_failed_warm_up_is_reported_by_the_transcription(workers, tmp_path):
    workers.broken = ("cuda", "cpu")
    broken = engine()
    broken.warm_up()
    with pytest.raises(dictation.DictationError, match="out of memory"):
        broken.transcribe(tmp_path / "a.wav")


def test_another_model_replaces_the_loaded_one(workers, tmp_path):
    changed = engine()
    changed.transcribe(tmp_path / "a.wav")
    changed.settings = config.Dictation(model="medium")
    changed.transcribe(tmp_path / "a.wav")
    assert [w[0] for w in workers] == ["large-v3-turbo", "medium"]
    assert [p.poll() for p in workers.processes] == [-9, None]


def test_another_language_keeps_the_loaded_model(workers, tmp_path):
    changed = engine()
    changed.transcribe(tmp_path / "a.wav")
    changed.settings = config.Dictation(language="pt")
    changed.transcribe(tmp_path / "a.wav")
    assert len(workers) == 1


def test_a_fallback_of_settings_already_changed_is_not_reported(workers):
    workers.broken = ("cuda",)
    workers.gate = threading.Event()
    changed = engine()
    under_way = threading.Event()
    changed.on_status = lambda _state: under_way.set()
    loading = threading.Thread(target=changed.warm_up)
    loading.start()
    assert under_way.wait(5)
    changed.settings = config.Dictation(model="medium")
    workers.gate.set()
    loading.join(5)
    assert changed.fallbacks == []


def test_asking_for_a_gpu_that_is_not_there_is_reported(workers, monkeypatch, tmp_path):
    monkeypatch.setattr(dictation, "has_nvidia", lambda: False)
    asked = engine(device="cuda")
    asked.transcribe(tmp_path / "a.wav")
    assert workers == [("small", "cpu", "int8")]
    assert asked.fallbacks == ["no NVIDIA GPU found"]


def test_a_driver_that_does_not_answer_is_reported(workers, monkeypatch, tmp_path):
    monkeypatch.setattr(dictation, "has_nvidia", lambda: False)
    monkeypatch.setattr(dictation.shutil, "which", lambda name: f"/usr/bin/{name}")
    broken = engine()
    broken.transcribe(tmp_path / "a.wav")
    assert broken.fallbacks == ["no NVIDIA GPU found"]


def test_a_machine_without_a_gpu_reports_nothing(workers, monkeypatch, tmp_path):
    monkeypatch.setattr(dictation, "has_nvidia", lambda: False)
    monkeypatch.setattr(dictation.shutil, "which", lambda _name: None)
    plain = engine()
    plain.transcribe(tmp_path / "a.wav")
    assert plain.fallbacks == []


def test_the_installation_check_does_not_import_from_the_current_folder(monkeypatch, tmp_path):
    (tmp_path / "faster_whisper.py").write_text("")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(dictation, "venv_python", lambda: Path(sys.executable))
    assert dictation.installed() is False


def test_the_gpu_is_used_only_when_enough_memory_stays_free(workers, monkeypatch, tmp_path):
    need = dictation.GPU_MODEL_MIB["large-v3-turbo"] + dictation.GPU_RESERVE_MIB
    monkeypatch.setattr(dictation, "free_gpu_mib", lambda: need - 1)
    tight = engine()
    tight.transcribe(tmp_path / "a.wav")
    assert workers == [("small", "cpu", "int8")]
    assert tight.fallbacks == [f"{need - 1} MiB free on the GPU, {need} needed"]
    tight.close()

    monkeypatch.setattr(dictation, "free_gpu_mib", lambda: need)
    engine().transcribe(tmp_path / "a.wav")
    assert workers[-1] == ("large-v3-turbo", "cuda", "int8_float16")


def test_asking_for_the_gpu_skips_the_memory_check(workers, monkeypatch, tmp_path):
    monkeypatch.setattr(dictation, "free_gpu_mib", lambda: 0)
    engine(device="cuda").transcribe(tmp_path / "a.wav")
    assert workers == [("large-v3-turbo", "cuda", "int8_float16")]


def test_a_chosen_gpu_that_fails_to_load_is_an_error(workers, tmp_path):
    workers.broken = ("cuda",)
    asked = engine(device="cuda")
    with pytest.raises(dictation.DictationError, match="out of memory"):
        asked.transcribe(tmp_path / "a.wav")
    assert workers == [TURBO] and asked.fallbacks == []


def test_unknown_free_memory_leaves_the_decision_to_cuda(workers, monkeypatch, tmp_path):
    monkeypatch.setattr(dictation, "free_gpu_mib", lambda: None)
    engine().transcribe(tmp_path / "a.wav")
    assert workers == [("large-v3-turbo", "cuda", "int8_float16")]


@pytest.mark.parametrize(("output", "expected"), [
    ("1135\n", 1135), ("900\n7000\n", 900), ("[N/A]\n", None), ("", None)])
def test_free_gpu_memory_is_read_from_nvidia_smi(monkeypatch, output, expected):
    answer = dictation.subprocess.CompletedProcess([], 0, output, "")
    monkeypatch.setattr(dictation.subprocess, "run", lambda *_a, **_k: answer)
    assert dictation.free_gpu_mib() == expected


@pytest.mark.parametrize("failure", [
    FileNotFoundError(), dictation.subprocess.TimeoutExpired("nvidia-smi", 5)], ids=["missing", "hung"])
def test_nvidia_smi_missing_or_hung_means_no_gpu(monkeypatch, failure):
    def run(*_, timeout, **__):
        raise failure

    monkeypatch.setattr(dictation.subprocess, "run", run)
    assert dictation.has_nvidia() is False
    assert dictation.free_gpu_mib() is None


def test_every_offered_model_has_a_known_size():
    assert set(models.WHISPER_MODELS) <= set(dictation.GPU_MODEL_MIB)


# ── What comes back ────────────────────────────────────────────────────────

def write_wav(path, seconds):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\0\0" * int(16000 * seconds))
    return path


def test_the_transcript_says_what_ran_and_how_long_it_took(workers, tmp_path):
    workers.script = [{"text": "oi", "language": "pt", "transcribe_s": 0.6, "hotwords": "shortened"}]
    heard = engine().transcribe(write_wav(tmp_path / "a.wav", 2.5))
    assert (heard.text, heard.language, heard.hotwords) == ("oi", "pt", "shortened")
    assert (heard.engine, heard.model, heard.device) == ("whisper", "large-v3-turbo", "cuda")
    assert (heard.audio_s, heard.transcribe_s) == (2.5, 0.6)


def test_the_transcript_names_the_model_of_the_fallback(workers, tmp_path):
    workers.broken = ("cuda",)
    heard = engine(cpu_model="base").transcribe(tmp_path / "a.wav")
    assert (heard.model, heard.device) == ("base", "cpu")


@pytest.mark.parametrize("content", [None, b"", b"RIFF", b"not a wav at all" * 10])
def test_a_recording_with_an_unreadable_header_has_no_length(workers, tmp_path, content):
    if content is not None:
        (tmp_path / "a.wav").write_bytes(content)
    assert engine().transcribe(tmp_path / "a.wav").audio_s == 0.0


def slow_loads(monkeypatch, seconds):
    """Every process takes this long to load, on a clock of its own."""
    clock = [100.0]
    monkeypatch.setattr(dictation.time, "monotonic", lambda: clock[0])
    real = dictation.subprocess.Popen

    def popen(*args, **kw):
        clock[0] += seconds
        return real(*args, **kw)

    monkeypatch.setattr(dictation.subprocess, "Popen", popen)


def test_the_loading_time_counts_the_warm_up_and_only_once(workers, monkeypatch, tmp_path):
    slow_loads(monkeypatch, 3)
    warm = engine()
    warm.warm_up()
    assert warm.transcribe(tmp_path / "a.wav").load_s == 3
    warm.warm_up()
    assert warm.transcribe(tmp_path / "a.wav").load_s == 0
    warm.close()
    assert warm.transcribe(tmp_path / "a.wav").load_s == 3


def test_the_loading_of_a_cancelled_dictation_is_not_charged_to_the_next(workers, monkeypatch, tmp_path):
    slow_loads(monkeypatch, 3)
    warm = engine()
    warm.warm_up()
    warm.warm_up()
    assert warm.transcribe(tmp_path / "a.wav").load_s == 0


# ── Hotwords ───────────────────────────────────────────────────────────────

def test_the_hotwords_go_with_the_request(workers, tmp_path):
    asked = engine(language="pt")
    asked.hotwords = effective(("Hyprland", "Solr"), (), True, False)
    asked.transcribe(tmp_path / "a.wav")
    assert workers.requests == [
        {"wav": str(tmp_path / "a.wav"), "language": "pt", "hotwords": ["Hyprland", "Solr"]}]


def test_without_hotwords_the_request_does_not_mention_them(workers, tmp_path):
    engine().transcribe(tmp_path / "a.wav")
    assert workers.requests == [{"wav": str(tmp_path / "a.wav"), "language": None}]


def test_new_hotwords_keep_the_whisper_that_is_loaded(workers, tmp_path):
    asked = engine()
    asked.transcribe(tmp_path / "a.wav")
    asked.hotwords = ("Solr",)
    asked.transcribe(tmp_path / "a.wav")
    assert workers == [TURBO]


def test_parakeet_loads_again_only_when_hotwords_appear_or_go_away(workers, ready, tmp_path):
    asked = engine(engine="parakeet")
    for words in ((), ("Solr",), ("Solr", "Hyprland"), ()):
        asked.hotwords = words
        asked.transcribe(tmp_path / "a.wav")
    assert workers == [PARAKEET, PARAKEET_HOTWORDS, PARAKEET]


# ── Parakeet ───────────────────────────────────────────────────────────────

def test_the_default_dictation_does_not_look_at_parakeet(workers, monkeypatch, tmp_path):
    for name in ("problem", "model_dir", "venv_python", "install", "takes_hotwords"):
        monkeypatch.setattr(parakeet, name, lambda *_a, **_k: pytest.fail("looked at Parakeet"))
    default = dictation.Engine(config.Dictation())
    default.warm_up()
    assert default.transcribe(tmp_path / "a.wav").engine == "whisper"
    default.unload_if_idle()
    default.close()
    assert workers == [TURBO]


def test_parakeet_runs_on_the_cpu_whatever_the_device(workers, ready, tmp_path):
    chosen = engine(engine="parakeet", device="cuda")
    heard = chosen.transcribe(tmp_path / "a.wav")
    assert workers == [PARAKEET]
    assert workers.processes[0].python == str(parakeet.venv_python())
    assert (heard.engine, heard.model, heard.device) == ("parakeet", "parakeet-tdt-0.6b-v3-int8", "cpu")
    assert (chosen.fallbacks, chosen.engine_fallbacks) == ([], [])


def test_parakeet_reads_the_folder_of_the_user(workers, ready, tmp_path):
    heard = engine(engine="parakeet", parakeet_dir=str(tmp_path / "mine")).transcribe(tmp_path / "a.wav")
    assert workers == [(str(tmp_path / "mine"), "cpu", "int8", "parakeet")]
    assert heard.model == "mine"


def test_whisper_takes_over_while_parakeet_is_not_installed(workers, tmp_path):
    asked = engine(engine="parakeet")
    asked.warm_up()
    heard = asked.transcribe(tmp_path / "a.wav")
    asked.transcribe(tmp_path / "a.wav")
    assert workers == [TURBO]
    assert (heard.engine, heard.model) == ("whisper", "large-v3-turbo")
    assert asked.engine_fallbacks == ["model not installed"]


def test_whisper_takes_over_when_parakeet_does_not_load(workers, ready, tmp_path):
    workers.broken = ("parakeet",)
    asked = engine(engine="parakeet")
    assert asked.transcribe(tmp_path / "a.wav").engine == "whisper"
    asked.transcribe(tmp_path / "a.wav")
    assert workers == [PARAKEET, TURBO]
    assert asked.engine_fallbacks == ["out of memory"]


def test_the_whisper_that_takes_over_may_not_use_the_network(workers, tmp_path):
    changed = engine(engine="parakeet")
    changed.transcribe(tmp_path / "a.wav")
    changed.settings = config.Dictation()
    changed.transcribe(tmp_path / "a.wav")
    assert [p.env.get("HF_HUB_OFFLINE") for p in workers.processes] == ["1", os.environ.get("HF_HUB_OFFLINE")]


def test_both_fallbacks_are_reported(workers, tmp_path):
    workers.broken = ("cuda",)
    asked = engine(engine="parakeet")
    heard = asked.transcribe(tmp_path / "a.wav")
    assert (heard.engine, heard.device) == ("whisper", "cpu")
    assert (asked.engine_fallbacks, asked.fallbacks) == (["model not installed"], ["out of memory"])


def test_without_any_engine_the_error_says_how_to_install(workers, monkeypatch, tmp_path):
    monkeypatch.setattr(dictation, "installed", lambda: False)
    monkeypatch.setattr(dictation, "install", lambda _gpu: pytest.fail("installed"))
    monkeypatch.setattr(parakeet, "install", lambda *_: pytest.fail("installed"))
    asked = engine(engine="parakeet")
    asked.warm_up()
    with pytest.raises(dictation.DictationError, match="model not installed.*engine install parakeet"):
        asked.transcribe(tmp_path / "a.wav")
    assert workers == [] and asked.engine_fallbacks == []


def test_parakeet_is_used_as_soon_as_it_is_installed(workers, monkeypatch, tmp_path):
    asked = engine(engine="parakeet")
    asked.transcribe(tmp_path / "a.wav")
    monkeypatch.setattr(parakeet, "problem", lambda _settings: "")
    assert asked.transcribe(tmp_path / "a.wav").engine == "parakeet"
    assert workers == [TURBO, PARAKEET]


def test_another_reason_does_not_load_whisper_again(workers, monkeypatch, tmp_path):
    asked = engine(engine="parakeet")
    asked.transcribe(tmp_path / "a.wav")
    monkeypatch.setattr(parakeet, "problem", lambda _settings: "runtime not installed")
    asked.hotwords = ("Solr",)
    asked.transcribe(tmp_path / "a.wav")
    assert workers == [TURBO]


def test_changing_the_engine_ends_the_first_worker(workers, ready, tmp_path):
    changed = engine()
    changed.transcribe(tmp_path / "a.wav")
    changed.settings = config.Dictation(engine="parakeet")
    changed.transcribe(tmp_path / "a.wav")
    changed.settings = config.Dictation()
    changed.transcribe(tmp_path / "a.wav")
    assert workers == [TURBO, PARAKEET, TURBO]
    assert [p.poll() for p in workers.processes] == [-9, -9, None]


# ── A worker that fails ────────────────────────────────────────────────────

@pytest.mark.parametrize("death", ["dies", "pipe", "garbage", {}, []], ids=str)
def test_a_worker_that_died_starts_again_with_the_same_recording(workers, tmp_path, death):
    workers.script = [death]
    asked = engine()
    assert asked.transcribe(tmp_path / "a.wav").text == "olá"
    assert workers == [TURBO, TURBO]
    assert [r["wav"] for r in workers.requests] == [str(tmp_path / "a.wav")] * 2
    assert asked.fallbacks == []


def test_a_worker_that_died_between_two_dictations_is_replaced(workers, tmp_path):
    asked = engine()
    asked.transcribe(tmp_path / "a.wav")
    workers.processes[0].code = -9
    assert asked.transcribe(tmp_path / "a.wav").text == "olá"
    assert len(workers) == 2


@pytest.mark.parametrize("settings", [{"device": "cpu"}, {"device": "cuda"}], ids=str)
def test_a_worker_that_dies_twice_is_an_error(workers, tmp_path, settings):
    workers.script = ["dies", "dies"]
    asked = engine(**settings)
    with pytest.raises(dictation.DictationError, match="worker exited"):
        asked.transcribe(tmp_path / "a.wav")
    assert len(workers) == 2
    assert asked.transcribe(tmp_path / "a.wav").text == "olá"


def test_a_gpu_out_of_memory_moves_the_recording_to_the_cpu(workers, tmp_path):
    workers.script = [{"error": "CUDA out of memory"}]
    asked = engine()
    heard = asked.transcribe(tmp_path / "a.wav")
    assert (heard.text, heard.model, heard.device) == ("olá", "small", "cpu")
    assert asked.fallbacks == ["CUDA out of memory"]
    asked.transcribe(tmp_path / "a.wav")
    assert workers == [TURBO, SMALL]
    assert asked.states == ["loading", "transcribing", "loading", "transcribing", "transcribing"]


def test_a_gpu_that_kills_the_worker_twice_leaves_the_recording_to_the_cpu(workers, tmp_path):
    workers.script = ["dies", "dies"]
    asked = engine()
    assert asked.transcribe(tmp_path / "a.wav").device == "cpu"
    assert workers == [TURBO, TURBO, SMALL]
    assert asked.fallbacks == ["worker exited"]


def test_a_recording_is_not_tried_for_ever(workers, tmp_path):
    workers.script = ["dies", {"error": "CUDA out of memory"}, "dies", {"error": "no"}]
    with pytest.raises(dictation.DictationError, match="worker exited"):
        engine().transcribe(tmp_path / "a.wav")
    assert workers == [TURBO, TURBO, SMALL]


@pytest.mark.parametrize("settings", [{"device": "cuda"}, {"device": "cpu"}], ids=str)
def test_an_error_of_the_engine_is_reported_and_the_worker_stays(workers, tmp_path, settings):
    workers.script = [{"error": "out of memory"}]
    asked = engine(**settings)
    with pytest.raises(dictation.DictationError, match="out of memory"):
        asked.transcribe(tmp_path / "a.wav")
    assert asked.transcribe(tmp_path / "a.wav").text == "olá"
    assert len(workers) == 1 and asked.fallbacks == []


@pytest.mark.parametrize(("script", "tries", "reason"), [
    (["dies", "dies"], 2, "worker exited"), ([{"error": "bad_alloc"}], 1, "bad_alloc")],
    ids=["dies twice", "error"])
def test_whisper_takes_the_recording_parakeet_could_not_do(workers, ready, tmp_path, script, tries, reason):
    workers.script = script
    asked = engine(engine="parakeet")
    assert asked.transcribe(tmp_path / "a.wav").engine == "whisper"
    assert workers == [PARAKEET] * tries + [TURBO]
    assert (asked.engine_fallbacks, asked.fallbacks) == ([reason], [])
    assert workers.processes[-1].env["HF_HUB_OFFLINE"] == "1"


def test_without_whisper_a_parakeet_error_is_reported(workers, ready, monkeypatch, tmp_path):
    monkeypatch.setattr(dictation, "installed", lambda: False)
    workers.script = [{"error": "bad_alloc"}]
    asked = engine(engine="parakeet")
    with pytest.raises(dictation.DictationError, match="bad_alloc"):
        asked.transcribe(tmp_path / "a.wav")
    assert asked.transcribe(tmp_path / "a.wav").engine == "parakeet"


def test_the_worker_process_and_its_weights_can_be_told(workers, ready, tmp_path):
    asked = engine()
    assert asked.pid is None
    heard = asked.transcribe(tmp_path / "a.wav")
    assert asked.pid == workers.processes[0].pid
    assert dictation.quantization(heard) == "int8_float16"
    asked.close()
    assert dictation.quantization(engine(engine="parakeet").transcribe(tmp_path / "a.wav")) == "int8"


def test_a_gpu_error_while_whisper_stands_in_does_not_report_parakeet_again(workers, tmp_path):
    workers.script = [{"error": "CUDA out of memory"}]
    asked = engine(engine="parakeet")
    assert asked.transcribe(tmp_path / "a.wav").device == "cpu"
    assert workers == [TURBO, SMALL]
    assert (asked.engine_fallbacks, asked.fallbacks) == (["model not installed"], ["CUDA out of memory"])
    assert workers.processes[1].env["HF_HUB_OFFLINE"] == "1"


def test_a_worker_that_cannot_start_is_a_dictation_error(workers, monkeypatch, tmp_path):
    def popen(*_a, **_k):
        raise FileNotFoundError("no python")

    monkeypatch.setattr(dictation.subprocess, "Popen", popen)
    with pytest.raises(dictation.DictationError, match="no python"):
        engine().transcribe(tmp_path / "a.wav")


@pytest.mark.parametrize("failure", [OSError("disk full"), dictation.DictationError("no uv")], ids=str)
def test_a_failed_setup_is_a_dictation_error(workers, monkeypatch, tmp_path, failure):
    def install(_gpu):
        raise failure

    monkeypatch.setattr(dictation, "installed", lambda: False)
    monkeypatch.setattr(dictation, "install", install)
    asked = engine()
    with pytest.raises(dictation.DictationError, match=str(failure)):
        asked.transcribe(tmp_path / "a.wav")
    asked.warm_up()
    assert asked.states == ["setup"]


def test_the_one_time_setup_still_happens_for_whisper(workers, monkeypatch, tmp_path):
    installs = []
    monkeypatch.setattr(dictation, "installed", lambda: bool(installs))
    monkeypatch.setattr(dictation, "install", installs.append)
    asked = engine()
    assert asked.transcribe(tmp_path / "a.wav").text == "olá"
    assert installs == [True]
    assert asked.states == ["setup", "loading", "transcribing"]


def test_a_silent_setup_failure_has_a_message(monkeypatch, tmp_path):
    monkeypatch.setattr(dictation, "VENV", tmp_path / "data" / "stt-venv")
    monkeypatch.setattr(dictation.shutil, "which", lambda name: f"/usr/bin/{name}")
    silent = subprocess.CompletedProcess([], 2, "", "")
    monkeypatch.setattr(dictation.subprocess, "run", lambda *_a, **_k: silent)
    with pytest.raises(dictation.DictationError, match="uv"):
        dictation.install(False)


# ── Unloading and closing ──────────────────────────────────────────────────

@pytest.mark.parametrize("name", ["whisper", "parakeet"])
def test_an_idle_model_is_unloaded_and_loads_again(workers, ready, monkeypatch, tmp_path, name):
    clock = [1000.0]
    monkeypatch.setattr(dictation.time, "monotonic", lambda: clock[0])
    idle = engine(engine=name, idle_unload_minutes=10)
    idle.transcribe(tmp_path / "a.wav")
    clock[0] += 600
    idle.unload_if_idle()
    assert workers.processes[0].poll() is None
    clock[0] += 1
    idle.unload_if_idle()
    assert workers.processes[0].poll() == -9
    assert idle.transcribe(tmp_path / "a.wav").text == "olá"
    assert len(workers) == 2


def test_closing_ends_the_worker(workers, tmp_path):
    closed = engine()
    closed.close()
    closed.transcribe(tmp_path / "a.wav")
    closed.close()
    closed.close()
    assert workers.processes[0].poll() == -9


def test_closing_during_a_transcription_ends_it_without_another_try(workers, monkeypatch, tmp_path):
    closing = engine()
    workers.script = ["dies"]
    closing.on_status = lambda state: state == "transcribing" and closing.close()
    with pytest.raises(dictation.DictationError):
        closing.transcribe(tmp_path / "a.wav")
    assert len(workers) == 1


def test_closing_while_the_model_loads_leaves_no_worker(workers):
    workers.gate = threading.Event()
    closing = engine()
    under_way = threading.Event()
    closing.on_status = lambda _state: under_way.set()
    loading = threading.Thread(target=closing.warm_up)
    loading.start()
    assert under_way.wait(5)
    while not workers.processes:
        time.sleep(0.01)
    closing.close()
    workers.gate.set()
    loading.join(5)
    assert [p.poll() for p in workers.processes] == [-9]
    assert closing.fallbacks == []


def test_a_real_worker_killed_during_a_request_is_started_again(monkeypatch, tmp_path):
    """The whole path with real processes and pipes, and a script instead of a model."""
    script = tmp_path / "worker.py"
    script.write_text(
        "import json, os, sys\n"
        "print(json.dumps({'ready': True}), flush=True)\n"
        "first = not os.path.exists('been_here')\n"
        "open('been_here', 'w').close()\n"
        "for line in sys.stdin:\n"
        "    if first: os.kill(os.getpid(), 9)\n"
        "    print(json.dumps({'text': json.loads(line)['wav']}), flush=True)\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(dictation, "WORKER", script)
    monkeypatch.setattr(dictation, "installed", lambda: True)
    monkeypatch.setattr(dictation, "venv_python", lambda: Path(sys.executable))
    real = engine(device="cpu")
    assert real.transcribe(tmp_path / "a.wav").text == str(tmp_path / "a.wav")
    real.close()


def test_whisper_says_whether_it_takes_hotwords(monkeypatch, tmp_path):
    monkeypatch.setattr(dictation, "venv_python", lambda: tmp_path / "python")
    assert dictation.whisper_hotwords() is None
    (tmp_path / "python").write_text("")
    for output, code, expected in (("True\n", 0, True), ("False\n", 0, False), ("", 1, None)):
        result = subprocess.CompletedProcess([], code, output, "")
        monkeypatch.setattr(dictation.subprocess, "run", lambda *_a, result=result, **_k: result)
        assert dictation.whisper_hotwords() is expected


def test_a_dictation_closed_before_its_turn_leaves_the_worker_to_the_next(workers, tmp_path):
    shared = engine()
    closes = shared.closes
    shared.close()
    assert shared.transcribe(tmp_path / "b.wav").text == "olá"  # the next dictation
    with pytest.raises(dictation.DictationError, match="closed"):
        shared.transcribe(tmp_path / "a.wav", closes)
    assert len(workers.requests) == 1 and workers.processes[-1].poll() is None


def test_without_a_recorder_no_file_is_left(monkeypatch, tmp_path):
    monkeypatch.setattr(dictation.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(dictation.shutil, "which", lambda _name: None)
    with pytest.raises(dictation.DictationError, match="no recorder found"):
        dictation.Recorder()
    assert list(tmp_path.iterdir()) == []
