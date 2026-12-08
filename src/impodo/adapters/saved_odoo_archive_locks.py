"""OS-owned local saved-data read lock evidence; missing or changed files fail closed."""

from __future__ import annotations

import hashlib
import os
import secrets
import stat
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from threading import Lock
from typing import BinaryIO
from uuid import uuid4

from impodo.domain.odoo_saved_data_retention import SavedOdooReadHolder
from impodo.domain.project.foundation import MigrationConflictError

_HOLDER_DIRECTORY = ".saved-odoo-archive-holders"
_PROOF_BYTES = 32
_active_local_locks: set[Path] = set()
_local_guard = Lock()


@contextmanager
def _local_exclusive(path: Path) -> Iterator[None]:
    """Supplement OS byte-lock behavior with exact same-process ownership."""
    with _local_guard:
        if path in _active_local_locks:
            raise MigrationConflictError("The local saved-data holder is active")
        _active_local_locks.add(path)
    try:
        yield
    finally:
        with _local_guard:
            _active_local_locks.remove(path)


def _lock(stream: BinaryIO) -> None:
    """Attempt once; an existing holder, permission issue or unsupported FS blocks recovery."""
    try:
        if os.name == "nt":
            import msvcrt

            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as error:
        raise MigrationConflictError(
            "The local saved-data holder is active or its lock could not be verified"
        ) from error


def _file_identity(stream: BinaryIO, path: Path) -> tuple[int, int]:
    handle = os.fstat(stream.fileno())
    named = path.lstat()
    if (
        not stat.S_ISREG(handle.st_mode)
        or not stat.S_ISREG(named.st_mode)
        or handle.st_nlink != 1
        or named.st_nlink != 1
        or (handle.st_dev, handle.st_ino) != (named.st_dev, named.st_ino)
        or handle.st_ino <= 0
    ):
        raise MigrationConflictError("The original saved-data holder file cannot be verified")
    return handle.st_dev, handle.st_ino


def _file_hash(stream: BinaryIO) -> str:
    stream.seek(0)
    token = stream.read(_PROOF_BYTES + 1)
    if len(token) != _PROOF_BYTES:
        raise MigrationConflictError("The original saved-data holder proof changed")
    return "sha256:" + hashlib.sha256(token).hexdigest()


class LocalSavedOdooReadLocks:
    """Keep one original lock descriptor for the real, in-process protected read.

    Recovery is available only for a claim made under this local storage
    contract. No clock, PID, worker heartbeat or file existence proves that a
    reader stopped. The lock stays held through the explicit recovery commit.
    """

    def __init__(self, storage_root: Path) -> None:
        self.directory = storage_root.resolve() / _HOLDER_DIRECTORY

    def _directory(self) -> None:
        self.directory.mkdir(mode=0o700, exist_ok=True)
        if not stat.S_ISDIR(self.directory.lstat().st_mode):
            raise MigrationConflictError("The local saved-data holder directory changed")

    @contextmanager
    def create(self) -> Iterator[SavedOdooReadHolder]:
        """Create an exclusive random lock before registering its durable read claim."""
        holder_id = str(uuid4())
        path = self.directory / f"{holder_id}.lock"
        with ExitStack() as stack:
            try:
                self._directory()
                stack.enter_context(_local_exclusive(path))
                stream = stack.enter_context(path.open("x+b"))
                stream.write(secrets.token_bytes(_PROOF_BYTES))
                stream.flush()
                os.fsync(stream.fileno())
                _lock(stream)
                device, inode = _file_identity(stream, path)
                holder = SavedOdooReadHolder(holder_id, device, inode, _file_hash(stream))
            except OSError as error:
                raise MigrationConflictError("The local saved-data holder could not be created") from error
            yield holder
        # The original lock file is retained as immutable recovery evidence.
        # Closing the exact descriptor releases the OS lock.

    @contextmanager
    def recover(self, holder: SavedOdooReadHolder) -> Iterator[None]:
        """Hold the original inactive lock through the caller's recovery commit."""
        path = self.directory / f"{holder.holder_id}.lock"
        with ExitStack() as stack:
            try:
                if not stat.S_ISDIR(self.directory.lstat().st_mode):
                    raise MigrationConflictError("The local saved-data holder directory changed")
                if not stat.S_ISREG(path.lstat().st_mode):
                    raise MigrationConflictError("The original saved-data holder file cannot be verified")
                stack.enter_context(_local_exclusive(path))
                stream = stack.enter_context(path.open("r+b"))
                _lock(stream)
                if (
                    _file_identity(stream, path) != (holder.device, holder.inode)
                    or _file_hash(stream) != holder.file_hash
                ):
                    raise MigrationConflictError("The original saved-data holder identity changed")
            except OSError as error:
                raise MigrationConflictError(
                    "The original saved-data holder is unavailable; its read remains protected"
                ) from error
            yield
