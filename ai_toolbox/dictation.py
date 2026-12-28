"""Dictation: record the microphone, transcribe locally with Whisper
(faster-whisper), hand the text back. No GTK here.

faster-whisper lives in its own venv (~/.local/share/ai-toolbox/stt-venv),
created on first use; on NVIDIA machines the CUDA libraries go in too and the
large-v3-turbo model runs on the GPU, otherwise a smaller model on the CPU."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path

from .config import Dictation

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


class DictationError(Exception):
    pass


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
            raise DictationError((result.stderr or result.stdout).strip().splitlines()[-1])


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
        self._proc = subprocess.Popen(record_argv(self.path), stdout=subprocess.DEVNULL,
                                      stderr=subprocess.PIPE)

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

def _model_of(settings: Dictation) -> tuple[str, str, str]:
    """The settings that need another worker when they change."""
    return settings.device, settings.model, settings.cpu_model


class Engine:
    """A warm faster-whisper worker. Thread-safe; unloads after idle time.
    `settings` can change at any time: the next use loads what they ask for."""

    def __init__(self, settings: Dictation):
        self.settings = settings
        self.on_status: Callable[[str], None] = lambda _state: None
        self.on_fallback: Callable[[str], None] = lambda _reason: None  # on the CPU instead of the GPU
        self._loading = ""  # the state while the model loads: "setup" or "loading"
        self._loaded: tuple[str, str, str] | None = None
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()
        self._last_use = 0.0
        self.device = ""

    def _spawn(self, model: str, device: str) -> None:
        env = {**os.environ, "PYTHONNOUSERSITE": "1"}
        if device == "cuda":
            env["LD_LIBRARY_PATH"] = os.pathsep.join(
                p for p in (_cuda_lib_path(), env.get("LD_LIBRARY_PATH", "")) if p)
        self._proc = subprocess.Popen(
            [str(venv_python()), "-I", str(WORKER), model, device, COMPUTE_TYPE[device]],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, env=env)
        first = json.loads(self._proc.stdout.readline() or '{"error": "worker exited"}')
        if "error" in first:
            self._kill()
            raise DictationError(first["error"])
        self.device = device

    def _announce(self, state: str) -> None:
        self._loading = state
        self.on_status(state)

    def _load(self) -> None:
        settings = self.settings
        self._loaded = _model_of(settings)
        self._announce("loading")
        gpu_error = ""
        if settings.device in ("auto", "cuda") and has_nvidia():
            try:
                if settings.device == "auto":
                    check_gpu_memory(settings.model)
                self._spawn(settings.model, "cuda")
                return
            except DictationError as err:
                if settings.device == "cuda":
                    raise
                gpu_error = str(err)
        elif settings.device == "cuda" or (settings.device == "auto" and shutil.which("nvidia-smi")):
            gpu_error = "no NVIDIA GPU found"
        self._spawn(settings.cpu_model, "cpu")
        if gpu_error and self._loaded == _model_of(self.settings):
            self.on_fallback(gpu_error)

    def _ensure(self, may_install: bool = True) -> None:
        if self._proc and self._proc.poll() is None and self._loaded == _model_of(self.settings):
            return
        self._kill()
        try:
            if not installed():
                if not may_install:
                    return
                gpu = self.settings.device != "cpu" and has_nvidia()
                self._announce("setup")
                install(gpu)
            self._load()
        finally:
            self._loading = ""

    def warm_up(self) -> None:
        """Load the model while the user still talks. A failure is left to
        `transcribe`, which tries again and reports it."""
        with self._lock, contextlib.suppress(DictationError):
            self._ensure(may_install=False)
            self._last_use = time.monotonic()

    def transcribe(self, wav: Path) -> str:
        if self._loading:  # warm_up is still at it and holds the lock
            self.on_status(self._loading)
        with self._lock:
            self._ensure()
            self.on_status("transcribing")
            request = {"wav": str(wav), "language": self.settings.language or None}
            self._proc.stdin.write(json.dumps(request) + "\n")
            self._proc.stdin.flush()
            answer = json.loads(self._proc.stdout.readline() or '{"error": "worker exited"}')
            self._last_use = time.monotonic()
        if "error" in answer:
            raise DictationError(answer["error"])
        return answer["text"]

    def unload_if_idle(self) -> None:
        if not self._lock.acquire(False):  # in use
            return
        try:
            if time.monotonic() - self._last_use > self.settings.idle_unload_minutes * 60:
                self._kill()
        finally:
            self._lock.release()

    def _kill(self) -> None:
        if self._proc and self._proc.poll() is None:
            self._proc.kill()
            with contextlib.suppress(subprocess.TimeoutExpired):
                self._proc.wait(timeout=3)  # its GPU memory is free only once it is gone
        self._proc = None
