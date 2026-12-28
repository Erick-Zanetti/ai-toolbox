"""Files written in one piece: whoever reads them, or a crash, never meets half of one.
And a lock on a folder, for what takes more than one step."""

from __future__ import annotations

import contextlib
import fcntl
import os
import secrets
from collections.abc import Iterator
from pathlib import Path


def _replace(path: Path, data: bytes, mode: int, exact: bool) -> None:
    """`exact` gives the file that very mode; otherwise the umask has its say."""
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(fd, "wb") as fh:
            if exact:
                os.fchmod(fh.fileno(), mode)
            fh.write(data)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def write(path: Path, text: str) -> None:
    """The file behind a symlink is the one replaced, so the link stays, and it keeps
    its permissions. In a folder that takes no new files it is written in place."""
    real, data = path.resolve(), text.encode()
    real.parent.mkdir(parents=True, exist_ok=True)
    exists = real.exists()
    try:
        _replace(real, data, real.stat().st_mode & 0o7777 if exists else 0o666, exact=exists)
    except PermissionError:
        if not exists:
            raise
        real.write_bytes(data)


def write_private(path: Path, text: str) -> None:
    """Only its owner can read it."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    _replace(path, text.encode(), 0o600, exact=True)


@contextlib.contextmanager
def locked(folder: Path, wait: bool = True) -> Iterator[None]:
    """One process at a time in `folder`, which must exist. BlockingIOError when
    another one has it and `wait` is False."""
    fd = os.open(folder, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)
