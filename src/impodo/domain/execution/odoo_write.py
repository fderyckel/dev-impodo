"""Application-facing contract for reviewed Odoo writes."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Protocol, runtime_checkable

from .operator_errors import OperatorErrorDetail
from .write_diagnostics import OdooWriteDiagnostic

MAX_IDENTITY_LOOKUP_KEYS = 100
MAX_PROJECTED_RECEIPT_IDS = 500


class OdooWriteError(RuntimeError):
    """Base class for safe Odoo load failures."""

    def __init__(
        self, message: str, *, diagnostic: OdooWriteDiagnostic | None = None,
        operator_detail: OperatorErrorDetail | None = None,
    ) -> None:
        super().__init__(message)
        self.diagnostic = diagnostic
        self.operator_detail = operator_detail


class OdooWriteRejected(OdooWriteError):
    """Odoo definitively rejected a request, so it did not commit."""


class OdooIdentityLookupUnavailable(OdooWriteRejected):
    """A read-only identity lookup exhausted its bounded transport retries."""

    load_failure_code = "LOAD_ODOO_IDENTITY_LOOKUP_UNAVAILABLE"


class OdooWriteOutcomeUnknown(OdooWriteError):
    """The connection failed after send and commit cannot be inferred."""


class OdooRequestDeferred(OdooWriteError):
    """Admission stopped before transport; no write was sent by this call."""

    load_failure_code = "LOAD_ODOO_REQUEST_DEFERRED"


@runtime_checkable
class OdooWriteAdmission(Protocol):
    """Reserve a native write start before its durable in-flight receipt."""

    def admit_write(self) -> None: ...


class OdooIdentityLookup(Protocol):
    """Read-only exact business-key lookup used before native journal admission."""

    @property
    def target_hash(self) -> str: ...

    @property
    def scope_hash(self) -> str: ...

    def find_ids(
        self,
        model: str,
        domain: Sequence[tuple[str, str, Any]],
    ) -> tuple[int, ...]: ...

    def find_ids_many(
        self,
        model: str,
        domains: Sequence[Sequence[tuple[str, str, Any]]],
    ) -> tuple[tuple[int, ...], ...]: ...



class OdooWriteExecutor(OdooIdentityLookup, Protocol):
    """Small application-facing surface implemented by the native adapter."""

    def create_rows(
        self,
        model: str,
        values: Sequence[Mapping[str, Any]],
    ) -> tuple[int, ...]: ...

    def load_create_rows(
        self,
        model: str,
        values: Sequence[Mapping[str, Any]],
        external_ids: Sequence[str],
    ) -> tuple[int, ...]: ...

    def update_row(
        self,
        model: str,
        record_id: int,
        values: Mapping[str, Any],
    ) -> None: ...

    def update_rows(
        self,
        model: str,
        record_ids: Sequence[int],
        values: Mapping[str, Any],
    ) -> None: ...

    def read_projected_ids(
        self,
        model: str,
        identifiers: Sequence[int],
        projection_field: str,
        target_model: str,
    ) -> tuple[int, ...]: ...
