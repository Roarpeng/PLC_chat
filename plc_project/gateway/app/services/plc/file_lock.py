"""Thread-reentrant and OS-level cross-process file locking (`msvcrt.locking` / `fcntl.flock`)."""
from __future__ import annotations

import errno
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Self

if os.name == "nt":
    import msvcrt
else:
    import fcntl


class _LockEntry:
    """In-process coordination state for a single resolved lock file path."""

    def __init__(self) -> None:
        self.thread_lock = threading.RLock()
        self.owner_tid: int | None = None
        self.depth: int = 0
        self.fd: int | None = None


_REGISTRY_LOCK = threading.Lock()
_ENTRIES: dict[Path, _LockEntry] = {}


def _get_entry(lock_path: Path) -> _LockEntry:
    resolved = lock_path.resolve()
    with _REGISTRY_LOCK:
        entry = _ENTRIES.get(resolved)
        if entry is None:
            entry = _LockEntry()
            _ENTRIES[resolved] = entry
        return entry


def _normalize_lock_path(path: Path | str) -> Path:
    p = Path(path)
    if str(p).endswith(".lock"):
        return p
    return Path(f"{p}.lock")


def _try_os_lock(fd: int) -> None:
    if os.name == "nt":
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _os_unlock(fd: int) -> None:
    if os.name == "nt":
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        fcntl.flock(fd, fcntl.LOCK_UN)


def _is_lock_contention(exc: OSError) -> bool:
    return exc.errno in {errno.EACCES, errno.EAGAIN, getattr(errno, "EDEADLOCK", -1), getattr(errno, "EDEADLK", -1)}


class CrossProcessLock:
    """Thread-reentrant + OS-level exclusive lock backed by `<path>.lock`."""

    def __init__(
        self,
        path: Path | str | Callable[[], Path | str],
        *,
        timeout: float = 30.0,
        poll_interval: float = 0.01,
    ) -> None:
        self._path_or_factory = path
        self._timeout = float(timeout)
        self._poll_interval = max(0.001, float(poll_interval))
        self._local = threading.local()

    @property
    def lock_path(self) -> Path:
        raw = self._path_or_factory() if callable(self._path_or_factory) else self._path_or_factory
        return _normalize_lock_path(raw)

    def _stack(self) -> list[tuple[Path, _LockEntry]]:
        stack = getattr(self._local, "stack", None)
        if stack is None:
            stack = []
            self._local.stack = stack
        return stack

    def acquire(self, blocking: bool = True, timeout: float | None = None) -> bool:
        eff_timeout = 0.0 if not blocking else (self._timeout if timeout is None else float(timeout))
        deadline = None if eff_timeout < 0 else (time.monotonic() + eff_timeout)

        target_lock_path = self.lock_path
        entry = _get_entry(target_lock_path)

        if deadline is None:
            acquired_thread = entry.thread_lock.acquire(blocking=True)
        else:
            remaining = max(0.0, deadline - time.monotonic())
            acquired_thread = entry.thread_lock.acquire(blocking=True, timeout=remaining)
        if not acquired_thread:
            return False

        tid = threading.get_ident()
        try:
            if entry.depth > 0:
                entry.depth += 1
                self._stack().append((target_lock_path, entry))
                return True

            target_lock_path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(str(target_lock_path), os.O_CREAT | os.O_RDWR, 0o600)
            try:
                while True:
                    try:
                        _try_os_lock(fd)
                        break
                    except OSError as exc:
                        if not _is_lock_contention(exc):
                            raise
                        if deadline is not None and time.monotonic() >= deadline:
                            os.close(fd)
                            entry.thread_lock.release()
                            return False
                        sleep_for = self._poll_interval
                        if deadline is not None:
                            sleep_for = min(sleep_for, max(0.001, deadline - time.monotonic()))
                        time.sleep(sleep_for)
            except BaseException:
                try:
                    os.close(fd)
                except OSError:
                    pass
                raise

            entry.fd = fd
            entry.depth = 1
            entry.owner_tid = tid
            self._stack().append((target_lock_path, entry))
            return True
        except BaseException:
            entry.thread_lock.release()
            raise

    def release(self) -> None:
        stack = self._stack()
        if not stack:
            raise RuntimeError("CrossProcessLock.release() called without matching acquire()")
        _path, entry = stack.pop()
        tid = threading.get_ident()
        if entry.depth <= 0 or entry.owner_tid != tid:
            raise RuntimeError("CrossProcessLock.release() called by non-owner thread")
        try:
            entry.depth -= 1
            if entry.depth == 0:
                fd = entry.fd
                entry.fd = None
                entry.owner_tid = None
                if fd is not None:
                    try:
                        _os_unlock(fd)
                    finally:
                        os.close(fd)
        finally:
            entry.thread_lock.release()

    def __enter__(self) -> Self:
        if not self.acquire():
            raise TimeoutError(f"Timed out waiting for file lock: {self.lock_path}")
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.release()
