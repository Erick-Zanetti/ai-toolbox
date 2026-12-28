"""The warm Whisper worker: which model it loads, when, and what it reports."""

import io
import json
import sys
import threading
from pathlib import Path

import pytest

from ai_toolbox import config, dictation, models


@pytest.fixture
def workers(monkeypatch):
    """Fake stt_worker processes. `broken` lists the devices that fail to load;
    `gate`, when set to an Event, holds the loading until it fires."""

    class Workers(list):
        broken: tuple[str, ...] = ()
        gate: threading.Event | None = None

    started = Workers()
    started.processes = []

    class Process:
        def __init__(self, argv, **_):
            started.append(tuple(argv[-3:]))
            started.processes.append(self)
            if started.gate:
                started.gate.wait(5)
            loaded = argv[-2] not in started.broken
            answers = ([{"ready": True}] + [{"text": "olá"}] * 5) if loaded else [{"error": "out of memory"}]
            self.stdin = io.StringIO()
            self.stdout = io.StringIO("".join(json.dumps(a) + "\n" for a in answers))
            self.code = None

        def poll(self):
            return self.code

        def kill(self):
            self.code = -9

        def wait(self, timeout):
            return self.code

    monkeypatch.setattr(dictation.subprocess, "Popen", Process)
    monkeypatch.setattr(dictation, "installed", lambda: True)
    monkeypatch.setattr(dictation, "has_nvidia", lambda: True)
    monkeypatch.setattr(dictation, "free_gpu_mib", lambda: 8000)
    return started


def engine(**settings):
    made = dictation.Engine(config.Dictation(**settings))
    made.states, made.fallbacks = [], []
    made.on_status, made.on_fallback = made.states.append, made.fallbacks.append
    return made


def test_gpu_loads_the_large_model_in_its_compact_form(workers, tmp_path):
    assert engine().transcribe(tmp_path / "a.wav") == "olá"
    assert workers == [("large-v3-turbo", "cuda", "int8_float16")]


def test_warm_up_loads_the_model_before_the_transcription(workers, tmp_path):
    warm = engine()
    warm.warm_up()
    assert len(workers) == 1
    assert warm.transcribe(tmp_path / "a.wav") == "olá"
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
    assert warm.transcribe(tmp_path / "a.wav") == "olá"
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

    monkeypatch.setattr(dictation, "free_gpu_mib", lambda: need)
    engine().transcribe(tmp_path / "a.wav")
    assert workers[-1] == ("large-v3-turbo", "cuda", "int8_float16")


def test_asking_for_the_gpu_skips_the_memory_check(workers, monkeypatch, tmp_path):
    monkeypatch.setattr(dictation, "free_gpu_mib", lambda: 0)
    engine(device="cuda").transcribe(tmp_path / "a.wav")
    assert workers == [("large-v3-turbo", "cuda", "int8_float16")]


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
