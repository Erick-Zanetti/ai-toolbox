"""Fetch a file whose size and SHA-256 are known, continuing an interrupted try."""

from __future__ import annotations

import hashlib
import http.client
import os
import threading
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

CHUNK = 1 << 18
TIMEOUT = 20.0  # seconds without an answer, also the longest wait for a cancel


class InstallError(Exception):
    pass


class Cancelled(InstallError):
    def __init__(self) -> None:
        super().__init__("cancelled")


def partial(target: Path) -> Path:
    return target.with_name(target.name + ".part")


def size_of(path: Path) -> int:
    return path.stat().st_size if path.exists() else 0


def fetch(url: str, target: Path, size: int, sha256: str, on_bytes: Callable[[int], None],
          cancelled: threading.Event) -> None:
    """Download into `<target>.part` and rename it once it is whole and right.
    `on_bytes` gets the bytes on the disk so far. A cancel or a lost connection
    keeps the partial file for the next try."""
    part = partial(target)
    if size_of(part) > size:
        part.unlink()
    if size_of(part) < size:
        _stream(url, part, size, on_bytes, cancelled)
    with part.open("rb") as fh:
        digest = hashlib.file_digest(fh, "sha256").hexdigest()
    if digest != sha256:
        part.unlink()
        raise InstallError(f"{target.name} arrived damaged (wrong SHA-256) and was deleted: try again")
    os.replace(part, target)


def _open(url: str, start: int):
    """The response, and whether it continues at `start` instead of at the beginning."""
    headers = {"User-Agent": "ai-toolbox", **({"Range": f"bytes={start}-"} if start else {})}
    try:
        response = urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=TIMEOUT)
    except urllib.error.HTTPError as err:
        if err.code == 416 and start:  # it cannot continue this file
            return _open(url, 0)
        raise
    sent = response.headers.get("Content-Range", "")
    return response, response.status == 206 and sent.startswith(f"bytes {start}-")


def _stream(url: str, part: Path, size: int, on_bytes: Callable[[int], None],
            cancelled: threading.Event) -> None:
    if cancelled.is_set():
        raise Cancelled
    have = size_of(part)
    try:
        response, continues = _open(url, have)
        have = have if continues else 0
        with response, part.open("ab" if continues else "wb") as out:
            while have <= size and (chunk := response.read1(CHUNK)):
                if cancelled.is_set():
                    raise Cancelled
                out.write(chunk)
                have += len(chunk)
                on_bytes(have)
    except (OSError, http.client.HTTPException) as err:
        raise InstallError(f"{part.stem}: {err}. Try again to resume.") from err
    if have > size:
        part.unlink()
        raise InstallError(f"{part.stem} is bigger than expected and was deleted")
    if have < size:
        raise InstallError(f"{part.stem}: the connection ended early. Try again to resume.")
