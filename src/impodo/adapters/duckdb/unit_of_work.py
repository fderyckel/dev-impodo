"""Hardened DuckDB connections and explicit project transaction scopes.

The factory disables extension loading and external access and bounds memory
and threads. ``DuckDbUnitOfWork`` prepares the schema before beginning,
commits only on a clean context exit, rolls back on every exception, and
always closes the short-lived connection.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, ExitStack, contextmanager
from functools import lru_cache
from pathlib import Path
from threading import local
from typing import Self

import duckdb

from impodo.domain.workspace.errors import WorkspaceDatabaseBusyError

from .request_timing import record_duckdb_connection_timing

DUCKDB_CONFIG = {
    "allow_community_extensions": "false",
    "autoinstall_known_extensions": "false",
    "autoload_known_extensions": "false",
    "enable_external_access": "false",
    "lock_configuration": "true",
    "memory_limit": "256MB",
    "threads": "2",
}

_LOCK_CONTENTION_MARKERS = (
    "being used by another process",
    "could not set lock on file",
    "conflicting lock is held",
)
_WINDOWS_LOCK_ERROR_CODES = (
    32,  # ERROR_SHARING_VIOLATION
    33,  # ERROR_LOCK_VIOLATION
)
_DATABASE_BUSY_MESSAGE = (
    "Another Impodo task is still using this workspace's saved data. "
    "No Odoo records were changed and your previous prepared evidence remains "
    "available. Wait a moment, close any other Impodo tabs editing this workspace, "
    "then try again."
)


_read_databases = local()


@contextmanager
def retain_databases_for_operation() -> Iterator[None]:
    """Keep database instances open for one bounded synchronous operation.

    Each repository still gets a fresh connection and independent transaction.
    Only the expensive database opening is shared, on the calling thread, until
    this scope exits. The operation may contain local repository writes because
    their cursor transactions remain independent. Do not span awaits,
    background work, or remote calls with this scope: closing it promptly
    releases the files for other processes.
    """

    if getattr(_read_databases, "connections", None) is not None:
        yield
        return
    with ExitStack() as stack:
        _read_databases.connections = {}
        _read_databases.cursor_database_keys = {}
        _read_databases.validated_schemas = set()
        _read_databases.stack = stack
        try:
            yield
        finally:
            del _read_databases.connections
            del _read_databases.cursor_database_keys
            del _read_databases.validated_schemas
            del _read_databases.stack


@contextmanager
def retain_databases_for_read() -> Iterator[None]:
    """Keep database instances open for one synchronous page read."""

    with retain_databases_for_operation():
        yield


@contextmanager
def validate_schema_once_for_operation(
    connection: duckdb.DuckDBPyConnection,
    contract: str,
) -> Iterator[bool]:
    """Request one exact-schema check per database and contract in a scope.

    Connections opened outside a retained operation always validate. A failed
    validation is never cached. The marker contains only the internal retained
    database key and the caller-supplied schema contract; it is discarded when
    the synchronous operation ends.
    """

    cursor_database_keys = getattr(
        _read_databases,
        "cursor_database_keys",
        None,
    )
    validated_schemas = getattr(_read_databases, "validated_schemas", None)
    if cursor_database_keys is None or validated_schemas is None:
        yield True
        return
    database_key = cursor_database_keys.get(id(connection))
    if database_key is None:
        yield True
        return
    validation_key = (database_key, contract)
    if validation_key in validated_schemas:
        yield False
        return
    yield True
    validated_schemas.add(validation_key)


class DuckDbConnectionFactory:
    """Open hardened connections with explicitly bounded lifetimes."""

    def __init__(
        self,
        *,
        lock_wait_timeout_seconds: float = 0.0,
        lock_retry_interval_seconds: float = 0.05,
    ) -> None:
        if lock_wait_timeout_seconds < 0:
            raise ValueError("lock_wait_timeout_seconds cannot be negative")
        if lock_retry_interval_seconds <= 0:
            raise ValueError("lock_retry_interval_seconds must be positive")
        self.lock_wait_timeout_seconds = lock_wait_timeout_seconds
        self.lock_retry_interval_seconds = lock_retry_interval_seconds

    @contextmanager
    def connect(
        self,
        path: Path,
        *,
        memory_limit: str | None = None,
        threads: str | None = None,
        preserve_insertion_order: bool | None = None,
        enable_external_access: bool | None = None,
        disable_temporary_storage: bool = False,
    ) -> Iterator[duckdb.DuckDBPyConnection]:
        """Close each connection on exit, retaining only scoped database owners."""

        config = dict(DUCKDB_CONFIG)
        if memory_limit is not None:
            config["memory_limit"] = memory_limit
        if threads is not None:
            config["threads"] = threads
        if preserve_insertion_order is not None:
            config["preserve_insertion_order"] = str(
                preserve_insertion_order
            ).casefold()
        if enable_external_access is not None:
            config["enable_external_access"] = str(enable_external_access).casefold()
        if disable_temporary_storage:
            config["temp_directory"] = ""
        retained = getattr(_read_databases, "connections", None)
        if retained is None:
            connection = self._connect_with_lock_wait(path, config)
        else:
            key = (path.resolve(), tuple(sorted(config.items())))
            if key not in retained:
                active_keys = set(_read_databases.cursor_database_keys.values())
                validated_schemas = _read_databases.validated_schemas
                for existing_key, existing_connection in tuple(retained.items()):
                    if (
                        existing_key[0] != key[0]
                        or existing_key == key
                        or existing_key in active_keys
                    ):
                        continue
                    existing_connection.close()
                    del retained[existing_key]
                    validated_schemas.difference_update(
                        marker
                        for marker in tuple(validated_schemas)
                        if marker[0] == existing_key
                    )
                retained[key] = self._connect_with_lock_wait(path, config)
                _read_databases.stack.callback(retained[key].close)
            connection = retained[key].cursor()
            _read_databases.cursor_database_keys[id(connection)] = key
        try:
            yield connection
        finally:
            cursor_database_keys = getattr(
                _read_databases,
                "cursor_database_keys",
                None,
            )
            if cursor_database_keys is not None:
                cursor_database_keys.pop(id(connection), None)
            connection.close()

    def _connect_with_lock_wait(
        self,
        path: Path,
        config: dict[str, str],
    ) -> duckdb.DuckDBPyConnection:
        """Wait only for a transient cross-process DuckDB file lock."""

        started = time.perf_counter()
        lock_wait_seconds = 0.0
        lock_retry_count = 0
        deadline = time.monotonic() + self.lock_wait_timeout_seconds
        while True:
            try:
                connection_config: dict[str, str | bool | int | float | list[str]] = (
                    dict(config)
                )
                connection = duckdb.connect(
                    str(path),
                    config=connection_config,
                )
                record_duckdb_connection_timing(
                    duration_ms=(time.perf_counter() - started) * 1000,
                    lock_wait_ms=lock_wait_seconds * 1000,
                    lock_retry_count=lock_retry_count,
                )
                return connection
            except duckdb.IOException as error:
                if not _is_lock_contention(error):
                    raise
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise WorkspaceDatabaseBusyError(_DATABASE_BUSY_MESSAGE) from error
                wait_seconds = min(self.lock_retry_interval_seconds, remaining)
                time.sleep(wait_seconds)
                lock_wait_seconds += wait_seconds
                lock_retry_count += 1


def _is_lock_contention(error: duckdb.IOException) -> bool:
    message = _normalized_error_text(str(error))
    markers = (*_LOCK_CONTENTION_MARKERS, *_windows_lock_contention_markers())
    return any(_normalized_error_text(marker) in message for marker in markers)


def _normalized_error_text(message: str) -> str:
    """Make OS-formatted messages comparable without changing their language."""

    return " ".join(message.casefold().strip().rstrip(".").split())


@lru_cache(maxsize=1)
def _windows_lock_contention_markers() -> tuple[str, ...]:
    """Return this Windows installation's localized file-lock messages."""

    if os.name != "nt":
        return ()
    try:
        import ctypes

        return tuple(
            message
            for code in _WINDOWS_LOCK_ERROR_CODES
            if (message := ctypes.FormatError(code).strip())
        )
    except (AttributeError, OSError):
        return ()


class DuckDbUnitOfWork(AbstractContextManager["DuckDbUnitOfWork"]):
    """Own one explicit transaction shared by a workspace-scoped command.

    Services can pass this boundary to cooperating repository operations when
    several evidence writes and pointer changes must succeed atomically.
    """

    def __init__(
        self,
        factory: DuckDbConnectionFactory,
        path: Path,
        *,
        prepare: Callable[[duckdb.DuckDBPyConnection], None] | None = None,
    ) -> None:
        self._factory = factory
        self._path = path
        self._prepare = prepare
        self._connection_context = None
        self.connection: duckdb.DuckDBPyConnection | None = None

    def __enter__(self) -> Self:
        self._connection_context = self._factory.connect(self._path)
        self.connection = self._connection_context.__enter__()
        if self._prepare is not None:
            self._prepare(self.connection)
        self.connection.begin()
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> bool:
        if self.connection is None or self._connection_context is None:
            return False
        try:
            if exc_type is None:
                self.connection.commit()
            else:
                self.connection.rollback()
        finally:
            self._connection_context.__exit__(exc_type, exc_value, traceback)
            self.connection = None
            self._connection_context = None
        return False
