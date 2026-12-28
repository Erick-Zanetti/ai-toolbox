"""Parakeet: the other speech engine, NVIDIA's model on the CPU through sherpa-onnx.

Optional and installed only when asked for: its own venv and one model folder
under ~/.local/share/ai-toolbox. A model folder of the user's own (parakeet_dir)
is only read. Whisper's venv is another one (dictation.py)."""

from __future__ import annotations

import contextlib
import functools
import os
import shutil
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

from . import download, files
from .config import Dictation
from .download import Cancelled, InstallError

DATA_DIR = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "ai-toolbox"
VENV = DATA_DIR / "parakeet-venv"
MODEL_DIR = DATA_DIR / "models" / "parakeet-tdt-0.6b-v3-int8"

NAME = "NVIDIA Parakeet TDT 0.6B v3 (8-bit)"
LICENSE = "CC-BY-4.0"  # the model; the runtime, sherpa-onnx, is Apache-2.0
SOURCE = "https://huggingface.co/csukuangfj/sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8"
REVISION = "1b9656b62082e659d631466eedad15e7fa75b2e0"
MODEL_URL = f"{SOURCE}/resolve/{REVISION}"
PACKAGES = ("sherpa-onnx==2.0.4", "numpy")
VENV_PYTHON_VERSION = "3.12"


@dataclass(frozen=True)
class ModelFile:
    name: str
    size: int
    sha256: str


MODEL_FILES = (
    ModelFile("tokens.txt", 93_939,
              "d58544679ea4bc6ac563d1f545eb7d474bd6cfa467f0a6e2c1dc1c7d37e3c35d"),
    ModelFile("bpe.vocab", 117_408,
              "41d5e71b3591642eff088151efd7acd4e750124cc0054c8ba9fa3245187a4804"),
    ModelFile("joiner.int8.onnx", 6_355_277,
              "cbd02f3696e9944970111fb439d9c3fd365a80374565f13f2b9c7007d253fc98"),
    ModelFile("decoder.int8.onnx", 11_845_274,
              "0222a86147299d4dee90edf95b6d13827edb42ad8b7c9cf0b2582f030937c0b5"),
    ModelFile("encoder.int8.onnx", 653_312_901,
              "75746d7d8c3c386eb12e4a853f97bc821c577f2635aba078777ed3466c5dfd2f"),
)
HOTWORDS_FILE = "bpe.vocab"  # folders made for other apps may lack it: only the hotwords need it
MODEL_BYTES = sum(f.size for f in MODEL_FILES)
RUNTIME_BYTES = 100_000_000  # the venv, measured
DOWNLOAD_BYTES = MODEL_BYTES + RUNTIME_BYTES
SPARE_BYTES = 200_000_000  # left free on the disk
PROGRESS_INTERVAL = 0.1  # seconds between two reports

# (stage, bytes done, bytes in total); the stages are "runtime", then "model".
Progress = Callable[[str, int, int], None]


# ── Finding it ─────────────────────────────────────────────────────────────

def venv_python() -> Path:
    return VENV / "bin" / "python"


def model_dir(settings: Dictation) -> Path:
    return Path(settings.parakeet_dir).expanduser() if settings.parakeet_dir else MODEL_DIR


def runtime_installed() -> bool:
    return venv_python().exists() and any(VENV.glob("lib/python*/site-packages/sherpa_onnx"))


def lacks(folder: Path) -> str:
    """The first file the model needs and `folder` does not have, "" when it can be used."""
    needed = (f.name for f in MODEL_FILES if f.name != HOTWORDS_FILE)
    return next((name for name in needed if not (folder / name).exists()), "")


def problem(settings: Dictation) -> str:
    """Why Parakeet cannot run, "" when it can. Only looks at the files: it is
    asked at every dictation."""
    if not runtime_installed():
        return "runtime not installed"
    folder = model_dir(settings)
    if not settings.parakeet_dir:
        return "" if all((folder / f.name).exists() for f in MODEL_FILES) else "model not installed"
    missing = lacks(folder)
    return f"{folder} lacks {missing}" if missing else ""


def takes_hotwords(settings: Dictation) -> bool:
    """The model we install does; a folder of the user's only with its vocabulary."""
    return not settings.parakeet_dir or (model_dir(settings) / HOTWORDS_FILE).exists()


# ── Installing and removing ────────────────────────────────────────────────

@contextlib.contextmanager
def _alone() -> Iterator[None]:
    """One installation at a time, whether from the window or the command line.
    Any disk error in it comes out as an InstallError."""
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with files.locked(DATA_DIR, wait=False):
            yield
    except BlockingIOError as err:
        raise InstallError("another installation is already running") from err
    except OSError as err:
        raise InstallError(str(err)) from err


def _is_complete(file: ModelFile) -> bool:
    return download.size_of(MODEL_DIR / file.name) == file.size


def _check_space(with_model: bool) -> None:
    needed = SPARE_BYTES + (0 if runtime_installed() else RUNTIME_BYTES)
    if with_model:
        needed += sum(f.size - min(f.size, download.size_of(download.partial(MODEL_DIR / f.name)))
                      for f in MODEL_FILES if not _is_complete(f))
    free = shutil.disk_usage(DATA_DIR).free
    if free < needed:
        raise InstallError(f"{free // 10**6} MB free in {DATA_DIR}, {needed // 10**6} MB needed")


def _run(argv: list[str], cancelled: threading.Event) -> None:
    """Run a step to its end, or stop it when the user gives up."""
    process = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        while True:
            if cancelled.is_set():
                raise Cancelled
            try:
                output, _ = process.communicate(timeout=0.2)
                break
            except subprocess.TimeoutExpired:
                continue
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
    if process.returncode != 0:
        raise InstallError((output.strip().splitlines() or [f"{Path(argv[0]).name} failed"])[-1])


def _install_runtime(cancelled: threading.Event) -> None:
    """The venv is built aside and renamed at the end: one that exists is complete."""
    uv = shutil.which("uv")
    if not uv:
        raise InstallError("Parakeet needs uv to install (https://docs.astral.sh/uv)")
    building = download.partial(VENV)
    _delete(building)
    python = str(building / "bin" / "python")
    _run([uv, "venv", "-q", "--python", VENV_PYTHON_VERSION, str(building)], cancelled)
    _run([uv, "pip", "install", "-q", "--python", python, *PACKAGES], cancelled)
    try:
        _run([python, "-I", "-c", "import numpy, sherpa_onnx"], cancelled)
    except Cancelled:
        raise
    except InstallError as err:
        raise InstallError(f"sherpa-onnx does not run on this computer: {err}") from err
    _delete(VENV)
    building.rename(VENV)


def _install_model(on_progress: Progress, cancelled: threading.Event) -> None:
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    total = sum(f.size for f in MODEL_FILES)
    last = 0.0

    def report(before: int, done: int) -> None:
        nonlocal last
        if time.monotonic() - last >= PROGRESS_INTERVAL:
            last = time.monotonic()
            on_progress("model", before + done, total)

    before = 0
    for file in MODEL_FILES:
        if not _is_complete(file):
            download.fetch(f"{MODEL_URL}/{file.name}", MODEL_DIR / file.name, file.size, file.sha256,
                           functools.partial(report, before), cancelled)
        before += file.size
    on_progress("model", total, total)


def install(on_progress: Progress, cancelled: threading.Event, with_model: bool = True) -> None:
    """Download what is missing; an interrupted try continues where it stopped.
    Slow. `with_model=False` leaves the model out, for who has a folder already.
    Raises InstallError, or its Cancelled once `cancelled` is set."""
    with _alone():
        _check_space(with_model)
        if not runtime_installed():
            on_progress("runtime", 0, RUNTIME_BYTES)
            _install_runtime(cancelled)
            on_progress("runtime", RUNTIME_BYTES, RUNTIME_BYTES)
        if with_model:
            _install_model(on_progress, cancelled)


def _delete(path: Path) -> bool:
    if path.is_symlink():  # someone's own folder may be behind it
        path.unlink()
    elif path.exists():
        shutil.rmtree(path)
    else:
        return False
    return True


def _ours() -> tuple[Path, ...]:
    return VENV, download.partial(VENV), MODEL_DIR


def anything_to_remove() -> bool:
    return any(path.exists() for path in _ours())


def remove() -> bool:
    """Delete our venv and our model, finished or not. False when there was nothing.
    A folder set in parakeet_dir is never touched."""
    if not DATA_DIR.exists():
        return False
    with _alone():
        return any([_delete(path) for path in _ours()])
