"""Dictation: record the microphone, transcribe locally with Whisper
(faster-whisper) or Parakeet, hand the text back. No GTK here.

faster-whisper lives in its own venv (~/.local/share/ai-toolbox/stt-venv),
created on first use; on NVIDIA machines the CUDA libraries go in too and the
large-v3-turbo model runs on the GPU, otherwise a smaller model on the CPU.
Parakeet is optional and installed by hand (parakeet.py); Whisper stands in for
it while it cannot run."""

from __future__ import annotations

import contextlib
import functools
import json
import os
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import wave
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from . import parakeet
from .config import Dictation
from .transcript import Transcript

DATA_DIR = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "ai-toolbox"
VENV = DATA_DIR / "stt-venv"
WORKER = Path(__file__).resolve().parent / "stt_worker.py"
VENV_PYTHON_VERSION = "3.12"  # ctranslate2 wheels lag behind new Pythons
CUDA_WHEELS = ("nvidia-cublas-cu12", "nvidia-cudnn-cu12==9.*")
# 8-bit weights: large-v3-turbo takes about 1.2 GB on the GPU, and fits beside a desktop.
COMPUTE_TYPE = {"cuda": "int8_float16", "cpu": "int8"}
# GPU memory each model takes while it transcribes: small and large-v3-turbo measured,
# the others estimated from the size of their weights.
GPU_MODEL_MIB = {"tiny": 550, "base": 600, "small": 500, "medium": 1250, "large-v3": 2000,
                 "large-v3-turbo": 1250}
GPU_RESERVE_MIB = 750  # left free beside the model, for the desktop and its apps

NAME = "Whisper (faster-whisper)"
LICENSE = "MIT"
SOURCE = "https://github.com/SYSTRAN/faster-whisper"
DOWNLOAD_BYTES = 1_000_000_000  # about, with the CUDA libraries; the models come on top


class DictationError(Exception):
    pass


class _WorkerDied(DictationError):
    """The worker is gone or no longer makes sense: another one may do better."""


# ── Environment ────────────────────────────────────────────────────────────

def _nvidia_smi(*args: str) -> str | None:
    """What nvidia-smi prints. None when it is missing, fails or hangs."""
    try:
        result = subprocess.run(["nvidia-smi", *args], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout if result.returncode == 0 else None


def has_nvidia() -> bool:
    return _nvidia_smi("-L") is not None


def free_gpu_mib() -> int | None:
    """Free memory of the first GPU, the one CUDA uses. None when unknown."""
    out = (_nvidia_smi("--query-gpu=memory.free", "--format=csv,noheader,nounits") or "").split()
    return int(out[0]) if out and out[0].isdigit() else None


def check_gpu_memory(model: str) -> None:
    """Raise when loading `model` would leave the desktop short of GPU memory."""
    free = free_gpu_mib()
    needed = GPU_MODEL_MIB.get(model, max(GPU_MODEL_MIB.values())) + GPU_RESERVE_MIB
    if free is not None and free < needed:
        raise DictationError(f"{free} MiB free on the GPU, {needed} needed")


def venv_python() -> Path:
    return VENV / "bin" / "python"


def installed() -> bool:
    if not venv_python().exists():
        return False
    check = subprocess.run([str(venv_python()), "-I", "-c", "import faster_whisper"], capture_output=True)
    return check.returncode == 0


def whisper_hotwords() -> bool | None:
    """Whether the installed faster-whisper takes hotwords. None when it is not installed."""
    if not venv_python().exists():
        return None
    look = ("import inspect, faster_whisper as f; "
            "print('hotwords' in inspect.signature(f.WhisperModel.transcribe).parameters)")
    result = subprocess.run([str(venv_python()), "-I", "-c", look], capture_output=True, text=True)
    return result.stdout.strip() == "True" if result.returncode == 0 else None


def install(gpu: bool) -> None:
    """Create the venv and install faster-whisper (+ CUDA libs). Slow: ~1 GB."""
    uv = shutil.which("uv")
    if not uv:
        raise DictationError("dictation setup needs uv (https://docs.astral.sh/uv)")
    VENV.parent.mkdir(parents=True, exist_ok=True)
    steps = [[uv, "venv", "-q", "--python", VENV_PYTHON_VERSION, str(VENV)]]
    packages = ["faster-whisper", *(CUDA_WHEELS if gpu else ())]
    steps.append([uv, "pip", "install", "-q", "--python", str(venv_python()), *packages])
    for argv in steps:
        result = subprocess.run(argv, capture_output=True, text=True)
        if result.returncode != 0:
            lines = (result.stderr or result.stdout).strip().splitlines()
            raise DictationError(lines[-1] if lines else "uv failed to install faster-whisper")


def quantization(transcript: Transcript) -> str:
    """How the weights of the engine that ran are stored."""
    return "int8" if transcript.engine == "parakeet" else COMPUTE_TYPE.get(transcript.device, "")


def _cuda_lib_path() -> str:
    found = sorted(str(p) for p in VENV.glob("lib/python*/site-packages/nvidia/*/lib"))
    return os.pathsep.join(found)


# ── Recording ──────────────────────────────────────────────────────────────

def record_argv(path: Path) -> list[str]:
    """16 kHz mono 16-bit WAV, what Whisper wants, from the default microphone."""
    if shutil.which("pw-record"):
        return ["pw-record", "--rate", "16000", "--channels", "1", "--format", "s16", str(path)]
    if shutil.which("parecord"):
        return ["parecord", "--rate=16000", "--channels=1", "--format=s16le",
                "--file-format=wav", str(path)]
    raise DictationError("no recorder found: install pipewire (pw-record) or pulseaudio-utils")


class Recorder:
    def __init__(self) -> None:
        handle, name = tempfile.mkstemp(prefix="ai-toolbox-", suffix=".wav")
        os.close(handle)
        self.path = Path(name)
        self.started = time.monotonic()
        try:
            self._proc = subprocess.Popen(record_argv(self.path), stdout=subprocess.DEVNULL,
                                          stderr=subprocess.PIPE)
        except (DictationError, OSError) as err:
            self.path.unlink(missing_ok=True)
            raise DictationError(str(err)) from err

    @property
    def seconds(self) -> float:
        return time.monotonic() - self.started

    def stop(self) -> Path:
        """Stop and return the finished WAV (SIGINT lets the recorder close it)."""
        if self._proc.poll() is None:
            self._proc.send_signal(signal.SIGINT)
            try:
                self._proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self._proc.kill()
        if not self.path.exists() or self.path.stat().st_size <= 44:
            err = self._proc.stderr.read().decode(errors="replace").strip() if self._proc.stderr else ""
            raise DictationError(err or "nothing was recorded")
        return self.path

    def cancel(self) -> None:
        if self._proc.poll() is None:
            self._proc.kill()
        self.path.unlink(missing_ok=True)


# ── Transcription ──────────────────────────────────────────────────────────

def _seconds_of(wav: Path) -> float:
    """The length its header gives. 0.0 when there is none to read."""
    try:
        with wave.open(str(wav)) as recording:
            return recording.getnframes() / recording.getframerate()
    except (OSError, EOFError, wave.Error, ZeroDivisionError):
        return 0.0


class Engine:
    """A warm speech worker, one at a time. Thread-safe; unloads after idle time.
    `settings` and `hotwords` can change at any time: the next use loads what
    they ask for."""

    def __init__(self, settings: Dictation):
        self.settings = settings
        self.hotwords: tuple[str, ...] = ()
        self.on_status: Callable[[str], None] = lambda _state: None
        self.on_fallback: Callable[[str], None] = lambda _reason: None  # on the CPU instead of the GPU
        self.on_engine_fallback: Callable[[str], None] = lambda _reason: None  # Whisper instead of Parakeet
        self._loading = ""  # the state while the model loads: "setup" or "loading"
        self._loaded: tuple | None = None  # what the settings asked for when the worker started
        self._worker = Transcript("")  # the engine, model and device of the worker
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()
        self._last_use = 0.0
        self._load_s = 0.0  # loading time of this dictation so far
        self._closes = 0  # how many times `close` was called...
        self._opened_at = 0  # ...before the current use began: they differ once it is closed

    # ── The worker process ──

    def _wanted(self) -> tuple:
        """Everything that needs another worker when it changes. Whether Parakeet
        is ready counts: the dictation after its installation uses it."""
        settings = self.settings
        whisper = (settings.engine, settings.device, settings.model, settings.cpu_model)
        if settings.engine != "parakeet":
            return whisper
        ready = not parakeet.problem(settings)
        return (*whisper, settings.parakeet_dir, ready, ready and bool(self.hotwords))

    def _ready(self) -> bool:
        return self._proc is not None and self._proc.poll() is None and self._loaded == self._wanted()

    def _check_open(self) -> None:
        if self._closes != self._opened_at:
            self._kill()
            raise DictationError("dictation was closed")

    def _spawn(self, python: Path, args: tuple[str, ...], env: dict[str, str]) -> None:
        self._check_open()
        try:
            self._proc = subprocess.Popen(
                [str(python), "-I", str(WORKER), *args],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, env={**os.environ, "PYTHONNOUSERSITE": "1", **env})
        except OSError as err:
            raise DictationError(str(err)) from err
        self._check_open()  # `close` may have come before there was a process to kill
        try:
            self._read()
        except DictationError:
            self._kill()
            raise

    def _read(self) -> dict:
        try:
            line = self._proc.stdout.readline()
            if not line:
                raise _WorkerDied("worker exited")
            answer = json.loads(line)
        except (OSError, ValueError) as err:
            raise _WorkerDied("the worker sent an unreadable answer") from err
        if not isinstance(answer, dict):
            raise _WorkerDied("the worker sent an unreadable answer")
        if "error" in answer:
            raise DictationError(str(answer["error"]))
        return answer

    def _ask(self, wav: Path) -> dict:
        request = {"wav": str(wav), "language": self.settings.language or None}
        if self.hotwords:
            request["hotwords"] = list(self.hotwords)
        try:
            self._proc.stdin.write(json.dumps(request) + "\n")
            self._proc.stdin.flush()
        except (OSError, ValueError) as err:
            raise _WorkerDied("worker exited") from err
        answer = self._read()
        if not isinstance(answer.get("text"), str):
            raise _WorkerDied("the worker sent an unreadable answer")
        return answer

    def _kill(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        if proc.poll() is None:
            proc.kill()
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=3)  # its memory is free only once it is gone
        for pipe in (proc.stdin, proc.stdout):
            with contextlib.suppress(OSError):  # what a dead worker did not read
                pipe.close()

    # ── Loading ──

    def _announce(self, state: str) -> None:
        self._loading = state
        self.on_status(state)

    def _start(self, load: Callable[[], None]) -> None:
        """Replace the worker by what `load` starts."""
        self._kill()
        self._loaded = self._wanted()
        started = time.monotonic()
        try:
            self._announce("loading")
            load()
        finally:
            self._loading = ""
            self._load_s += time.monotonic() - started

    def _load(self) -> None:
        if self.settings.engine == "parakeet":
            self._load_parakeet()
        else:
            self._load_whisper()

    def _load_parakeet(self) -> None:
        """Whisper stands in when Parakeet cannot run. Nothing is installed or
        downloaded for that: the user asked for another engine."""
        settings = self.settings
        reason = parakeet.problem(settings)
        if not reason:
            folder = parakeet.model_dir(settings)
            compute = "int8+hotwords" if self.hotwords else "int8"
            try:
                self._spawn(parakeet.venv_python(), (str(folder), "cpu", compute, "parakeet"), {})
                self._worker = Transcript("", engine="parakeet", model=folder.name, device="cpu")
                return
            except DictationError as err:
                self._check_open()
                reason = str(err)
        self._stand_in(reason)

    def _stand_in(self, reason: str) -> None:
        if not installed():
            raise DictationError(f"Parakeet cannot run ({reason}) and Whisper is not installed. "
                                 "Install one with: ai-toolbox engine install parakeet")
        self._load_whisper()
        if self._loaded == self._wanted():
            self.on_engine_fallback(reason)

    def _load_whisper(self) -> None:
        settings = self.settings
        gpu_error = ""
        if settings.device in ("auto", "cuda") and has_nvidia():
            try:
                if settings.device == "auto":
                    check_gpu_memory(settings.model)
                self._spawn_whisper(settings.model, "cuda")
                return
            except DictationError as err:
                if settings.device == "cuda":
                    raise
                gpu_error = str(err)
        elif settings.device == "cuda" or (settings.device == "auto" and shutil.which("nvidia-smi")):
            gpu_error = "no NVIDIA GPU found"
        self._load_on_cpu(gpu_error)

    def _load_on_cpu(self, gpu_error: str) -> None:
        """`gpu_error` is why it is not on the GPU; "" when nobody asked for one."""
        self._spawn_whisper(self.settings.cpu_model, "cpu")
        if gpu_error and self._loaded == self._wanted():
            self.on_fallback(gpu_error)

    def _spawn_whisper(self, model: str, device: str) -> None:
        env = {}
        if device == "cuda":
            env["LD_LIBRARY_PATH"] = os.pathsep.join(
                p for p in (_cuda_lib_path(), os.environ.get("LD_LIBRARY_PATH", "")) if p)
        if self.settings.engine != "whisper":  # standing in: only with a model already on the disk
            env["HF_HUB_OFFLINE"] = "1"
        self._spawn(venv_python(), (model, device, COMPUTE_TYPE[device]), env)
        self._worker = Transcript("", engine="whisper", model=model, device=device)

    def _set_up(self) -> None:
        """The one-time installation of Whisper, for who dictates with Whisper."""
        if self.settings.engine != "whisper" or installed():
            return
        try:
            gpu = self.settings.device != "cpu" and has_nvidia()
            self._announce("setup")
            install(gpu)
        finally:
            self._loading = ""

    # ── What the app calls ──

    @property
    def pid(self) -> int | None:
        """The worker's process, for who measures it."""
        return self._proc.pid if self._proc else None

    @property
    def closes(self) -> int:
        """Changes with every `close`. See `transcribe`."""
        return self._closes

    def warm_up(self) -> None:
        """Load the model while the user still talks. A failure is left to
        `transcribe`, which tries again and reports it."""
        opened_at = self._closes
        with self._lock, contextlib.suppress(DictationError, OSError):
            self._opened_at, self._load_s = opened_at, 0.0
            if not self._ready() and (self.settings.engine != "whisper" or installed()):
                self._start(self._load)
            self._last_use = time.monotonic()

    def transcribe(self, wav: Path, closes: int | None = None) -> Transcript:
        """Raises only DictationError. `closes` is the property of that name when the
        recording ended, for who calls from another thread: closed since then, it does nothing."""
        if self._loading:  # warm_up is still at it and holds the lock
            self.on_status(self._loading)
        opened_at = self._closes if closes is None else closes
        with self._lock:
            if self._closes != opened_at:
                raise DictationError("dictation was closed")
            self._opened_at = opened_at
            try:
                answer = self._answer(wav)
                return replace(self._worker, text=answer["text"], language=answer.get("language") or "",
                               audio_s=_seconds_of(wav), load_s=self._load_s,
                               transcribe_s=answer.get("transcribe_s") or 0.0,
                               hotwords=answer.get("hotwords") or "")
            except OSError as err:
                raise DictationError(str(err)) from err
            finally:
                self._load_s = 0.0
                self._last_use = time.monotonic()

    def _answer(self, wav: Path) -> dict:
        """The recording exists only here, so a failure gets another try: a worker
        that died is started again, Parakeet leaves it to Whisper, and a GPU that
        failed leaves it to the CPU. Each of them once."""
        load, restarted = self._load, False
        while True:
            if not self._ready():
                self._set_up()
                self._start(load)
            self.on_status("transcribing")
            try:
                return self._ask(wav)
            except _WorkerDied as err:
                self._kill()
                reason = err
                if not restarted:
                    restarted = True
                    continue
            except DictationError as err:
                reason = err
            if self._worker.engine == "parakeet" and installed():
                load, restarted = functools.partial(self._stand_in, str(reason)), False
            elif self.settings.device == "auto" and self._worker.device == "cuda":
                load = functools.partial(self._load_on_cpu, str(reason))
            else:
                raise reason
            self._kill()

    def unload_if_idle(self) -> None:
        if not self._lock.acquire(False):  # in use
            return
        try:
            if time.monotonic() - self._last_use > self.settings.idle_unload_minutes * 60:
                self._kill()
        finally:
            self._lock.release()

    def close(self) -> None:
        """End the worker at once, even in the middle of a load or a transcription,
        which then fails without another try. A later use starts a new one."""
        self._closes += 1
        proc = self._proc
        if proc is not None and proc.poll() is None:
            proc.kill()
