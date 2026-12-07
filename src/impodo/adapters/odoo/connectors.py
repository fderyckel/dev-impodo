"""Define the profiler's read-only boundary to Odoo and snapshot files.

The planner supplies batched :class:`MetadataRequest` and
:class:`RecordRequest` objects.  A connector fulfils those requests either
from a qualified Odoo JSON-2 API or from deterministic JSON snapshots. Both
implementations return the same typed snapshot contracts, so the metadata
validator, catalog, and engine do not depend on transport details.

The live connector exposes bounded metadata/record reads plus one fixed
identity probe built from ``context_get``, an exact self-record read, and
model-level ``has_access('read')`` calls. This closed surface is a deliberate
safety control: the profiler cannot create, update, delete, enumerate users,
or execute a caller-selected method. The practical load writer lives in
:mod:`impodo.odoo_writer` behind a separate port and durable journal; it is not
added to ``OdooReadConnector``. Post-write checks use the separate closed
:mod:`impodo.odoo_readback` adapter.
"""

from __future__ import annotations

import json
import logging
import os
import re
import socket
import time
from collections import deque
from collections.abc import Callable, Generator, Iterator, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from http.client import HTTPException
from pathlib import Path
from threading import Event, Lock
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

from impodo.application.shared.performance import (
    OperationPerformance,
    PerformanceSnapshot,
    bind_performance,
    current_performance,
    performance_count,
    performance_merge,
    performance_observe_workers,
    performance_phase,
)
from impodo.domain.execution.write_diagnostics import OdooWriteErrorType
from impodo.domain.mapping.create_field_policy import supports_create_default_capture
from impodo.domain.mapping.source_record_identity import (
    SOURCE_EXTERNAL_IDS_FIELD,
    source_record_external_ids,
)
from impodo.domain.odoo.company import (
    MAX_ODOO_COMPANY_CONTEXTS,
    CompanyReferenceCheck,
    OdooCompanyAccess,
    OdooCompanySelection,
    odoo_company_context_hash,
)
from impodo.domain.odoo.company_domains import (
    hierarchy_parent_domain,
    linked_value_domain,
)
from impodo.domain.odoo.company_transfer import (
    OdooCompanyHierarchyEntry,
    OdooCompanyTransferAccess,
    OdooCompanyTransferScopeError,
    OdooVerifiedCompanyChoice,
    qualified_company_transfer_major,
)
from impodo.domain.odoo.compatibility import OdooVersionProblem, recognize_odoo_version
from impodo.domain.odoo_database_binding import database_scope_hash
from impodo.domain.shared.models import (
    FieldMetadata,
    ModelMetadata,
    OdooReadIdentity,
    OdooWriteIdentity,
    ProtectedOdooReadContext,
    TargetFingerprint,
    TargetRecord,
    UniqueConstraintMetadata,
    canonical_json_bytes,
    portable_value,
    target_identity_hash,
)

from .company_checks import capture_company_checks
from .external_identity import external_id_bindings, external_id_domain
from .read_request_batches import bounded_record_requests
from .request_pacing import (
    REQUEST_WAIT_BUDGET_SECONDS,
    SHARED_JSON2_REQUEST_PACER,
    Json2RequestPacer,
    retry_after_seconds,
)

_TECHNICAL_MODEL = re.compile(r"^[a-z_][a-z0-9_.]{0,127}$")
_MAX_IDENTITY_MODELS = 100
STABLE_ODOO_LANGUAGE = "en_US"
STABLE_ODOO_TIMEZONE = "UTC"
_JSON2_READ_METHODS = frozenset(
    {
        "context_get",
        "default_get",
        "fields_get",
        "has_access",
        "search_read",
    }
)
_JSON2_FAILURE_CATEGORIES = frozenset({"timeout", "unreachable", "http"})


from impodo.domain.odoo.contracts import (
    ConnectorAuthenticationError,
    ConnectorAuthorizationError,
    ConnectorConfigurationError,
    ConnectorError,
    ConnectorIncompleteResultError,
    ConnectorRequestSizeError,
    ConnectorTransportError,
    MetadataRequest,
    MetadataSnapshot,
    RecordRequest,
    RecordSnapshot,
)


@dataclass(frozen=True, slots=True)
class Json2ReadFailureDiagnostic:
    """Bounded, non-secret evidence for one failed JSON-2 read."""

    model: str
    method: str
    category: str
    attempt_count: int
    http_status: int | None = None

    def __post_init__(self) -> None:
        if _TECHNICAL_MODEL.fullmatch(self.model) is None:
            raise ValueError("JSON-2 failure model is invalid")
        if self.method not in _JSON2_READ_METHODS:
            raise ValueError("JSON-2 failure method is invalid")
        if self.category not in _JSON2_FAILURE_CATEGORIES:
            raise ValueError("JSON-2 failure category is invalid")
        if not 0 <= self.attempt_count <= 100 or (
            self.attempt_count == 0
            and (self.category != "http" or self.http_status != 429)
        ):
            raise ValueError("JSON-2 failure attempt count is invalid")
        if self.category == "http":
            if (
                type(self.http_status) is not int
                or not 100 <= self.http_status <= 599
                or self.http_status == 200
            ):
                raise ValueError("JSON-2 HTTP failure status is invalid")
        elif self.http_status is not None:
            raise ValueError("JSON-2 transport failure cannot have an HTTP status")

    @property
    def user_message(self) -> str:
        """Return a safe, actionable message without transport details."""

        if self.http_status == 429:
            attempts = (
                "without sending a request"
                if self.attempt_count == 0
                else f"after {self.attempt_count} "
                f"{'attempt' if self.attempt_count == 1 else 'attempts'}"
            )
            return (
                f"Odoo is limiting read requests (HTTP 429). The {self.method} "
                f"check for {self.model} could not finish {attempts}. "
                "Wait before repeating this read; "
                "Impodo will respect the remaining cooldown."
            )
        if self.category == "http":
            outcome = (
                "was unavailable with HTTP 404"
                if self.http_status == 404
                else f"failed with HTTP {self.http_status}"
            )
        else:
            outcome = "timed out" if self.category == "timeout" else "was unreachable"
        attempt_label = "attempt" if self.attempt_count == 1 else "attempts"
        return (
            f"Odoo JSON-2 {self.method} read for {self.model} {outcome} "
            f"after {self.attempt_count} {attempt_label}"
        )


Json2ReadFailureObserver = Callable[[Json2ReadFailureDiagnostic], None]
_JSON2_READ_FAILURE_OBSERVER: ContextVar[
    Json2ReadFailureObserver | None
] = ContextVar("impodo_json2_read_failure_observer", default=None)


@contextmanager
def observe_json2_read_failures(
    observer: Json2ReadFailureObserver,
) -> Iterator[None]:
    """Observe bounded JSON-2 failures within the current execution context."""

    token = _JSON2_READ_FAILURE_OBSERVER.set(observer)
    try:
        yield
    finally:
        _JSON2_READ_FAILURE_OBSERVER.reset(token)


def _observe_json2_read_failure(failure: Json2ReadFailureDiagnostic) -> None:
    """Publish safe failure evidence without changing the failed operation."""

    observer = _JSON2_READ_FAILURE_OBSERVER.get()
    if observer is not None:
        try:
            observer(failure)
        except Exception:
            # Diagnostics must never replace the connector failure.
            logging.getLogger(__name__).exception(
                "JSON-2 read failure observer raised an exception"
            )


class _Json2TransportFailure(ConnectorTransportError):
    """Internal transport failure retaining only a safe category and count."""

    def __init__(self, *, category: str, attempt_count: int) -> None:
        super().__init__("Odoo JSON-2 read timed out or was unreachable")
        self.category = category
        self.attempt_count = attempt_count


@dataclass(frozen=True, slots=True)
class _RecordReadOutcome:
    """One isolated request result and its value-free worker measurements."""

    records: tuple[TargetRecord, ...] = ()
    error: Exception | None = None
    failures: tuple[Json2ReadFailureDiagnostic, ...] = ()
    performance: PerformanceSnapshot | None = None


@dataclass(slots=True)
class _RecordReadControl:
    """Synchronize only cancellation signals and actual in-flight counts."""

    failed: Event = field(default_factory=Event)
    lock: Lock = field(default_factory=Lock)
    active: int = 0
    peak: int = 0


class SnapshotConnector:
    """Deterministic connector backed by normalized JSON fixture files."""

    def __init__(
        self,
        *,
        metadata_path: str | Path | None = None,
        records_path: str | Path | None = None,
        combined_path: str | Path | None = None,
        expected_profile_id: str | None = None,
        expected_source_hashes: Mapping[str, str] | None = None,
    ) -> None:
        """Load separate or combined snapshots and validate their binding.

        Metadata and record fingerprints must match.  When expected profile
        and source hashes are supplied, the connector also prevents replaying
        a snapshot against a different profile or source package.
        """

        if combined_path is not None:
            combined = _load_json(combined_path)
            self._metadata_data = combined["metadata"]
            self._records_data = combined["records"]
        else:
            if metadata_path is None or records_path is None:
                raise ConnectorConfigurationError(
                    "SnapshotConnector requires combined_path or both snapshot paths"
                )
            self._metadata_data = json.loads(Path(metadata_path).read_bytes())
            self._records_data = json.loads(Path(records_path).read_bytes())
        _validate_snapshot_binding(
            self._metadata_data,
            expected_profile_id,
            None,
        )
        _validate_snapshot_binding(
            self._records_data,
            expected_profile_id,
            expected_source_hashes,
        )
        self._fingerprint = _parse_fingerprint(self._metadata_data["fingerprint"])
        record_fingerprint = _parse_fingerprint(self._records_data["fingerprint"])
        if record_fingerprint != self._fingerprint:
            raise ConnectorConfigurationError(
                "metadata and record snapshots have different fingerprints"
            )

    def get_target_fingerprint(self) -> TargetFingerprint:
        """Return the common fingerprint validated during construction."""

        return self._fingerprint

    def get_model_metadata(
        self, requests: Sequence[MetadataRequest]
    ) -> MetadataSnapshot:
        """Project stored metadata down to exactly the planned fields."""

        models: dict[str, ModelMetadata] = {}
        available = self._metadata_data.get("models", {})
        for request in requests:
            model_data = available.get(request.model)
            if model_data is None:
                continue
            all_fields = model_data.get("fields", {})
            selected_names = (
                tuple(sorted(all_fields)) if request.all_fields else request.fields
            )
            fields = {
                name: _parse_field_metadata(name, all_fields[name])
                for name in selected_names
                if name in all_fields
            }
            models[request.model] = ModelMetadata(
                model=request.model,
                description=model_data.get("description"),
                fields=fields,
                unique_constraints=(
                    tuple(
                        UniqueConstraintMetadata(
                            name=str(item["name"]),
                            definition=str(item["definition"]),
                        )
                        for item in model_data.get("unique_constraints", ())
                    )
                    if request.include_unique_constraints
                    else ()
                ),
            )
        complete = bool(self._metadata_data.get("complete", True))
        stored_defaults = self._metadata_data.get("create_defaults", {})
        projected_defaults = {}
        for request in requests:
            model = models.get(request.model)
            if model is None or request.model not in stored_defaults:
                continue
            projected_defaults[request.model] = {
                str(name): portable_value(value)
                for name, value in dict(stored_defaults.get(request.model, {})).items()
                if name in model.fields
            }
        return MetadataSnapshot(
            fingerprint=self._fingerprint,
            models=models,
            create_defaults=projected_defaults,
            complete=complete,
            limitations=tuple(self._metadata_data.get("limitations", ())),
            company_checks=tuple(CompanyReferenceCheck.from_dict(item) for item in self._metadata_data.get("company_checks", ())
                if item.get("parent_model") in models and item.get("field") in models[item["parent_model"]].fields),
            content_hash=None,
        )

    def get_records(self, requests: Sequence[RecordRequest]) -> RecordSnapshot:
        """Project stored records down to the planned models and fields.

        Snapshot creation has already applied the planned Odoo domains, so
        replay reads the bound record set rather than re-evaluating domains
        locally.
        """

        if not self._records_data.get("complete", True):
            raise ConnectorIncompleteResultError("record snapshot is incomplete")
        available = self._records_data.get("models", {})
        records: dict[str, tuple[TargetRecord, ...]] = {}
        requested_fields: dict[str, tuple[str, ...]] = {}
        for request in requests:
            if request.limit is not None and request.limit <= 0:
                raise ConnectorConfigurationError(
                    "record request limit must be positive"
                )
            requested_fields[request.model] = tuple(request.fields)
            model_records = []
            for item in available.get(request.model, {}).get("records", ()):
                aliases = source_record_external_ids(item.get("values", {})) if request.external_ids else ()
                if request.external_ids and not set(aliases).intersection(request.external_ids):
                    continue
                values = {
                    field: item.get("values", {}).get(field)
                    for field in request.fields
                    if field in item.get("values", {})
                }
                if request.external_ids:
                    values[SOURCE_EXTERNAL_IDS_FIELD] = tuple(value for value in aliases if value in request.external_ids)
                model_records.append(
                    TargetRecord(
                        model=request.model,
                        odoo_id=int(item["id"]),
                        values=values,
                    )
                )
                if request.limit is not None and len(model_records) >= request.limit:
                    break
            records[request.model] = tuple(
                sorted(model_records, key=lambda record: record.odoo_id)
            )
        return RecordSnapshot(
            fingerprint=self._fingerprint,
            records=records,
            requested_fields=requested_fields,
            complete=True,
            content_hash=None,
        )


@dataclass(frozen=True, slots=True)
class Json2Config:
    """Connection and batching settings for the live Odoo JSON-2 adapter.

    The API key is excluded from representations to reduce accidental secret
    disclosure in logs and errors.
    """

    base_url: str
    database: str
    api_key: str = field(repr=False)
    connection_mode: str = "REMOTE"
    timeout_seconds: float = 30.0
    page_size: int = 500
    retries: int = 2
    max_request_bytes: int = 64 * 1024
    max_response_bytes: int = 8 * 1024 * 1024
    context: Mapping[str, Any] = field(default_factory=dict)
    relevant_modules: tuple[str, ...] = ()
    minimum_request_interval_seconds: float = 0.0

    def __post_init__(self) -> None:
        """Enforce connection-mode URL rules and valid pagination."""

        try:
            parsed_url = urlparse(self.base_url)
            _ = parsed_url.port
        except ValueError as error:
            raise ConnectorConfigurationError(
                "Odoo base URL contains an invalid port"
            ) from error
        if (
            not parsed_url.hostname
            or parsed_url.username
            or parsed_url.password
            or parsed_url.query
            or parsed_url.fragment
        ):
            raise ConnectorConfigurationError(
                "Odoo base URL cannot contain credentials, query parameters, "
                "or fragments"
            )
        hostname = parsed_url.hostname.casefold()
        is_literal_loopback = hostname in {"127.0.0.1", "::1"}
        connection_mode = self.connection_mode.strip().upper()
        if connection_mode not in {"LOCAL", "REMOTE"}:
            raise ConnectorConfigurationError("connection mode must be LOCAL or REMOTE")
        object.__setattr__(self, "connection_mode", connection_mode)
        if connection_mode == "LOCAL":
            if (
                parsed_url.scheme not in {"http", "https"}
                or not is_literal_loopback
                or parsed_url.path not in {"", "/"}
            ):
                raise ConnectorConfigurationError(
                    "insecure local mode permits only a literal loopback Odoo URL"
                )
        elif (
            parsed_url.scheme != "https"
            or is_literal_loopback
            or hostname == "localhost"
        ):
            raise ConnectorConfigurationError(
                "remote Odoo must use a non-loopback HTTPS URL"
            )
        if self.page_size < 1:
            raise ConnectorConfigurationError("page_size must be positive")
        if not 0.0 <= self.minimum_request_interval_seconds <= 60.0:
            raise ConnectorConfigurationError("Odoo request interval must be between 0 and 60 seconds")
        if self.max_request_bytes < 1 or self.max_response_bytes < 1:
            raise ConnectorConfigurationError(
                "JSON-2 request and response limits must be positive"
            )

    @classmethod
    def from_environment(cls) -> Json2Config:
        """Build configuration from the governed ``IMPODO_ODOO_*`` variables.

        Required variables identify the base URL, database, and API key.
        Connection mode is derived from whether the URL uses a literal
        loopback host. Timeout and page size are optional and receive safe
        defaults.
        """

        missing = [
            name
            for name in (
                "IMPODO_ODOO_BASE_URL",
                "IMPODO_ODOO_DATABASE",
                "IMPODO_ODOO_API_KEY",
            )
            if not os.environ.get(name)
        ]
        if missing:
            raise ConnectorConfigurationError(
                "missing environment variables: " + ", ".join(missing)
            )
        base_url = os.environ["IMPODO_ODOO_BASE_URL"].rstrip("/")
        hostname = (urlparse(base_url).hostname or "").casefold()
        connection_mode = "LOCAL" if hostname in {"127.0.0.1", "::1"} else "REMOTE"
        return cls(
            base_url=base_url,
            database=os.environ["IMPODO_ODOO_DATABASE"],
            api_key=os.environ["IMPODO_ODOO_API_KEY"],
            connection_mode=connection_mode,
            timeout_seconds=float(os.environ.get("IMPODO_ODOO_TIMEOUT_SECONDS", "30")),
            page_size=int(os.environ.get("IMPODO_ODOO_PAGE_SIZE", "500")),
        )


def target_record_read_context(
    context: Mapping[str, Any],
) -> dict[str, Any]:
    """Return the stable governed context for archived-inclusive target reads."""

    effective = dict(context)
    effective["active_test"] = False
    effective["lang"] = STABLE_ODOO_LANGUAGE
    effective["tz"] = STABLE_ODOO_TIMEZONE
    return effective


def target_record_read_config(config: Json2Config) -> Json2Config:
    """Bind a JSON-2 configuration to archived-inclusive target reads."""

    return replace(
        config,
        context=target_record_read_context(config.context),
    )


Transport = Callable[
    [str, Mapping[str, str], bytes | None, float, str],
    tuple[int, Any],
]


class Json2ReadConnector:
    """JSON-2 adapter with a deliberately closed read surface."""

    _READ_METHODS = _JSON2_READ_METHODS

    def __init__(
        self,
        config: Json2Config,
        *,
        transport: Transport | None = None,
        now: Callable[[], datetime] | None = None,
        request_pacer: Json2RequestPacer | None = None,
    ) -> None:
        """Create an adapter with injectable HTTP and clock dependencies.

        Dependency injection keeps unit tests deterministic while production
        defaults use :func:`_urllib_transport` and the current UTC time.
        """

        self._config = config
        self._transport_override = transport
        self._request_pacer = request_pacer or SHARED_JSON2_REQUEST_PACER
        self._request_target_hash = target_identity_hash(
            connection_mode=config.connection_mode,
            base_url=config.base_url,
            database=config.database,
        )
        self._retry_after: float | None = None
        self._transport_bounds_response_bytes = transport is None
        self._transport = transport or (
            lambda url, headers, body, timeout, method: _urllib_transport(
                url,
                headers,
                body,
                timeout,
                method,
                maximum_bytes=config.max_response_bytes,
                observe_retry_after=self._observe_retry_after,
            )
        )
        self._now = now or (lambda: datetime.now(UTC))
        self._fingerprint: TargetFingerprint | None = None
        self._fingerprint_limitations: tuple[str, ...] = ()
        self._company_domains: dict[tuple[str, str], object] = {}

    def _observe_retry_after(self, value: str | None) -> None:
        """Retain only a parsed cooldown from the read transport's 429 header."""

        self._retry_after = retry_after_seconds(value, now=self._now())

    def get_target_fingerprint(self) -> TargetFingerprint:
        """Read and cache the Odoo version, database, time, and module versions.

        Version endpoints and module visibility can be restricted in Odoo.
        Such gaps are captured as explicit limitations rather than silently
            changing the target identity.
        """

        if self._fingerprint is not None:
            return self._fingerprint
        version = "unknown"
        limitations: list[str] = []
        try:
            status, payload, _attempt_count = self._request_url(
                f"{self._config.base_url}/web/version",
                method="GET",
                body=None,
            )
            if status == 200 and isinstance(payload, dict):
                observed = recognize_odoo_version(
                    payload.get("version", "unknown"),
                    **({"version_info": payload["version_info"]} if "version_info" in payload else {}),
                )
                problem = observed.problem
                if problem is not None and problem is not OdooVersionProblem.UNKNOWN:
                    raise ConnectorError(
                        f"Odoo version evidence is invalid ({problem.value}); "
                        f"reported version: {observed.raw!r}; "
                        f"version_info: {payload.get('version_info')!r}"
                    )
                version = observed.raw or "unknown"
        except ConnectorTransportError:
            limitations.append("Odoo version endpoint unavailable")

        module_versions: dict[str, str] = {}
        if self._config.relevant_modules:
            try:
                module_rows = self._post_read_method(
                    "ir.module.module",
                    "search_read",
                    {
                        "domain": [["name", "in", list(self._config.relevant_modules)]],
                        "fields": ["name", "installed_version"],
                        "limit": len(self._config.relevant_modules),
                        "order": "name asc",
                        "context": dict(self._config.context),
                    },
                )
                module_versions = {
                    str(row["name"]): str(row.get("installed_version") or "")
                    for row in module_rows
                }
            except ConnectorError:
                # Module visibility is explicitly non-blocking.
                limitations.append("module version access unavailable")

        self._fingerprint = TargetFingerprint(
            target_hash=target_identity_hash(
                connection_mode=self._config.connection_mode,
                base_url=self._config.base_url,
                database=self._config.database,
            ),
            connection_mode=self._config.connection_mode,
            database=self._config.database,
            odoo_version=version,
            snapshot_timestamp=self._now()
            .astimezone(UTC)
            .isoformat()
            .replace("+00:00", "Z"),
            module_versions=module_versions,
        )
        self._fingerprint_limitations = tuple(limitations)
        return self._fingerprint

    def get_company_access(self) -> OdooCompanyAccess:
        """Read the authenticated user and its bounded available company choices."""
        raw = self._post_read_method("res.users", "context_get", {"context": {}})
        if not isinstance(raw, Mapping) or type(raw.get("uid")) is not int or raw["uid"] <= 0:
            raise ConnectorIncompleteResultError("Odoo did not identify the API user")
        users = self._post_read_method("res.users", "search_read", {
            "domain": [["id", "=", raw["uid"]]], "fields": ["id", "login", "company_id"],
            "limit": 2, "order": "id asc", "context": {},
        })
        rows = self._post_read_method("res.company", "search_read", {
            "domain": [["user_ids", "in", [raw["uid"]]], ["active", "=", True]],
            "fields": ["id", "name"], "limit": MAX_ODOO_COMPANY_CONTEXTS + 1,
            "order": "name asc, id asc", "context": {},
        })
        if not isinstance(users, list) or len(users) != 1 or not isinstance(users[0], Mapping) or users[0].get("id") != raw["uid"]:
            raise ConnectorIncompleteResultError("Odoo did not return the exact API user")
        if not isinstance(rows, list) or not rows or len(rows) > MAX_ODOO_COMPANY_CONTEXTS:
            raise ConnectorIncompleteResultError("Odoo company choices are incomplete")
        target = self.get_target_fingerprint().target_hash
        try:
            choices = tuple(OdooCompanySelection(target, row["id"], row["name"]) for row in rows)
            default_company = users[0]["company_id"]
            if not isinstance(default_company, (tuple, list)) or len(default_company) != 2:
                raise ValueError("Invalid default company")
            login = users[0]["login"]
            if not isinstance(login, str) or not login or len(login) > 320:
                raise ValueError("Invalid API user")
        except (KeyError, TypeError, ValueError) as error:
            raise ConnectorIncompleteResultError("Odoo company choices are invalid") from error
        if len({item.company_id for item in choices}) != len(choices):
            raise ConnectorIncompleteResultError("Odoo company choices are ambiguous")
        return OdooCompanyAccess(login, str(default_company[1]), choices)

    def get_company_transfer_access(self) -> OdooCompanyTransferAccess:
        """Discover the bounded active-company hierarchy without widening a scope.

        The caller uses an unselected source connection. Both identity checks
        surround one exact company read; the result remains transient and
        cannot authorize a later selected-company capture or any write.
        """
        if self._config.context.get("allowed_company_ids") is not None:
            raise ConnectorConfigurationError(
                "Discover source companies before specifying an operation company context."
            )
        return self._read_company_transfer_access()

    def verify_company_transfer_choice(
        self, discovery: OdooCompanyTransferAccess, selected_ids: Sequence[int],
    ) -> OdooVerifiedCompanyChoice:
        """Recheck the presented choices, then independently read the selection."""
        fresh = self.get_company_transfer_access()
        if replace(fresh, identity=replace(
            fresh.identity, observed_at=discovery.identity.observed_at,
        )) != discovery:
            raise ConnectorIncompleteResultError(
                "Odoo company access changed. Check the source companies again."
            )
        ordered = fresh.choose_company_context(selected_ids)
        selected_connector = Json2ReadConnector(
            replace(self._config, context={
                **self._config.context, "allowed_company_ids": list(ordered),
            }),
            transport=self._transport_override,
            now=self._now,
            request_pacer=self._request_pacer,
        )
        selected = selected_connector._read_company_transfer_access()
        try:
            return OdooVerifiedCompanyChoice(
                database_scope_hash(self._config.base_url, self._config.database),
                fresh,
                selected,
            )
        except OdooCompanyTransferScopeError as error:
            raise ConnectorIncompleteResultError(str(error)) from error

    def _read_company_transfer_access(self) -> OdooCompanyTransferAccess:
        fingerprint = self.get_target_fingerprint()
        try:
            major = qualified_company_transfer_major(fingerprint.odoo_version)
        except OdooCompanyTransferScopeError as error:
            raise ConnectorConfigurationError(str(error)) from error
        identity, context = self._probe_capture_identity(("res.company",))
        ids = context.allowed_company_ids
        rows = self._post_read_method(
            "res.company",
            "search_read",
            {
                "domain": [["id", "in", list(ids)], ["active", "=", True]],
                "fields": ["id", "name", "active", "parent_id", "root_id"],
                "limit": len(ids) + 1,
                "order": "id asc",
                "context": {
                    **self._config.context,
                    "allowed_company_ids": list(ids),
                    "active_test": True,
                },
            },
        )
        if not isinstance(rows, list) or len(rows) != len(ids):
            raise ConnectorIncompleteResultError("Odoo active-company hierarchy is incomplete.")
        try:
            access = OdooCompanyTransferAccess(
                major, identity, context,
                tuple(
                    sorted(
                        (_company_hierarchy_entry(row, identity.target_hash) for row in rows),
                        key=lambda entry: entry.company.company_id,
                    )
                ),
            )
        except (KeyError, TypeError, ValueError) as error:
            raise ConnectorIncompleteResultError("Odoo active-company hierarchy is invalid.") from error
        checked_identity, checked_context = self._probe_capture_identity(("res.company",))
        if (
            replace(checked_identity, observed_at=identity.observed_at) != identity
            or checked_context != context
        ):
            raise ConnectorIncompleteResultError(
                "Odoo company access changed during discovery. Check the source again."
            )
        return access

    def probe_read_identity(
        self,
        models: Sequence[str],
    ) -> OdooReadIdentity:
        """Probe only the API key's own user and explicit model-read access.

        Odoo documents ``res.users/context_get`` as the JSON-2 mechanism
        for retrieving the current user ID from an API key. The returned ID is
        then used in one exact self-record ``search_read``. No broad user,
        group, company, ACL, or rule catalogue is exposed.
        """

        identity, _context = self._probe_capture_identity(models)
        return identity

    def _probe_capture_identity(
        self,
        models: Sequence[str],
    ) -> tuple[OdooReadIdentity, ProtectedOdooReadContext]:
        """Return identity plus the protected context required by live capture."""

        requested_models = tuple(sorted(dict.fromkeys(models)))
        if not requested_models:
            raise ConnectorConfigurationError(
                "read identity probe requires at least one model"
            )
        if len(requested_models) > _MAX_IDENTITY_MODELS:
            raise ConnectorConfigurationError(
                "read identity probe contains too many models"
            )
        if any(_TECHNICAL_MODEL.fullmatch(model) is None for model in requested_models):
            raise ConnectorConfigurationError(
                "read identity probe contains an invalid model"
            )

        raw_context = self._post_read_method(
            "res.users",
            "context_get",
            {"context": dict(self._config.context)},
        )
        if not isinstance(raw_context, Mapping):
            raise ConnectorIncompleteResultError(
                "Odoo read identity context is invalid"
            )
        try:
            user_id = int(raw_context["uid"])
        except (KeyError, TypeError, ValueError) as error:
            raise ConnectorIncompleteResultError(
                "Odoo read identity omitted the current user"
            ) from error
        if user_id <= 0:
            raise ConnectorIncompleteResultError(
                "Odoo read identity contains an invalid current user"
            )

        user_rows = self._post_read_method(
            "res.users",
            "search_read",
            {
                "domain": [["id", "=", user_id]],
                "fields": [
                    "id",
                    "login",
                    "company_id",
                    "group_ids",
                    "share",
                ],
                "limit": 2,
                "order": "id asc",
                "context": dict(self._config.context),
            },
        )
        if not isinstance(user_rows, list) or len(user_rows) != 1:
            raise ConnectorIncompleteResultError(
                "Odoo read identity did not return the exact current user"
            )
        user = user_rows[0]
        if not isinstance(user, Mapping):
            raise ConnectorIncompleteResultError("Odoo read identity user is invalid")
        try:
            returned_user_id = int(user["id"])
            login = str(user["login"]).strip()
            primary_company_id = _many2one_id(user["company_id"])
            group_ids = _positive_ids(user["group_ids"])
            share = bool(user["share"])
        except (KeyError, TypeError, ValueError) as error:
            raise ConnectorIncompleteResultError(
                "Odoo read identity user fields are invalid"
            ) from error
        if returned_user_id != user_id or not login:
            raise ConnectorIncompleteResultError(
                "Odoo read identity does not match the authenticated user"
            )
        if len(login) > 320:
            raise ConnectorIncompleteResultError(
                "Odoo read identity user fields exceed safe limits"
            )

        company_rows = self._post_read_method(
            "res.company",
            "search_read",
            {
                "domain": [
                    ["user_ids", "in", [user_id]],
                    ["active", "=", True],
                ],
                "fields": ["id"],
                "limit": MAX_ODOO_COMPANY_CONTEXTS + 1,
                "order": "id asc",
                "context": dict(self._config.context),
            },
        )
        if not isinstance(company_rows, list):
            raise ConnectorIncompleteResultError(
                "Odoo read identity company scope is invalid"
            )
        if len(company_rows) > MAX_ODOO_COMPANY_CONTEXTS:
            raise ConnectorIncompleteResultError(
                "Odoo read identity company scope exceeds the safe limit"
            )
        try:
            company_ids = _positive_ids(tuple(item["id"] for item in company_rows))
        except (KeyError, TypeError, ValueError) as error:
            raise ConnectorIncompleteResultError(
                "Odoo read identity company scope is invalid"
            ) from error
        configured_companies = self._config.context.get("allowed_company_ids")
        if configured_companies is not None:
            if (
                not isinstance(configured_companies, (list, tuple))
                or not configured_companies
                or len(configured_companies) > MAX_ODOO_COMPANY_CONTEXTS
                or any(type(item) is not int or item <= 0 for item in configured_companies)
                or len(set(configured_companies)) != len(configured_companies)
            ):
                raise ConnectorConfigurationError(
                    "The selected Odoo company context is invalid"
                )
            selected_ids = tuple(configured_companies)
            if not set(selected_ids).issubset(company_ids):
                raise ConnectorAuthorizationError(
                    "The selected Odoo company is not available to this API user"
                )
            # Odoo takes the first enabled company as env.company. Sorting
            # changes company-dependent values even when membership is equal.
            primary_company_id = selected_ids[0]
            company_ids = selected_ids
        if primary_company_id not in company_ids:
            raise ConnectorIncompleteResultError(
                "Odoo read identity omitted the primary company"
            )
        effective_company_ids = (
            primary_company_id,
            *(item for item in company_ids if item != primary_company_id),
        )

        for model in requested_models:
            allowed = self._post_read_method(
                model,
                "has_access",
                {
                    "ids": [],
                    "operation": "read",
                    "context": dict(self._config.context),
                },
            )
            if allowed is not True:
                raise ConnectorAuthorizationError(
                    f"Odoo read principal cannot access model {model}"
                )

        fingerprint = self.get_target_fingerprint()
        principal_hash = _content_hash(
            {
                "contract_version": 1,
                "kind": "ODOO_USER",
                "target_hash": fingerprint.target_hash,
                "user_id": user_id,
                "login": login,
            }
        )
        permission_hash = _content_hash(
            {
                "contract_version": 1,
                "principal_hash": principal_hash,
                "direct_group_ids": group_ids,
                "readable_models": requested_models,
                "share": share,
            }
        )
        context_hash = odoo_company_context_hash(
            primary_company_id, effective_company_ids,
        )
        return (
            OdooReadIdentity(
                target_hash=fingerprint.target_hash,
                principal_hash=principal_hash,
                permission_hash=permission_hash,
                context_hash=context_hash,
                readable_models=requested_models,
                observed_at=fingerprint.snapshot_timestamp,
            ),
            ProtectedOdooReadContext(
                primary_company_id=primary_company_id,
                allowed_company_ids=effective_company_ids,
            ),
        )

    def get_model_metadata(
        self, requests: Sequence[MetadataRequest], *, include_create_defaults: bool = True,
    ) -> MetadataSnapshot:
        """Fetch requested field definitions through batched ``fields_get`` calls.

        There is one call per requested model, not one call per field.  This
        prevents an N+1 pattern as profiles grow.
        """

        fingerprint = self.get_target_fingerprint()
        ordered_requests = tuple(sorted(requests, key=lambda item: item.model))
        constraints: dict[str, tuple[UniqueConstraintMetadata, ...]] = {}
        limitations = list(self._fingerprint_limitations)
        if any(item.include_unique_constraints for item in ordered_requests):
            constraint_models = tuple(
                dict.fromkeys(
                    item.model
                    for item in ordered_requests
                    if item.include_unique_constraints
                )
            )
            try:
                constraints = self._get_unique_constraints(constraint_models)
            except ConnectorError:
                limitations.append("Odoo unique-constraint access unavailable")

        models: dict[str, ModelMetadata] = {}
        create_defaults: dict[str, Mapping[str, object]] = {}
        for request in ordered_requests:
            response = self._post_read_method(
                request.model,
                "fields_get",
                {
                    "allfields": ([] if request.all_fields else list(request.fields)),
                    "attributes": [
                        "string",
                        "type",
                        "required",
                        "readonly",
                        "relation",
                        "relation_field",
                        "selection",
                        "store",
                        "compute",
                        "inverse",
                        "related",
                        "translate",
                        "company_dependent",
                        "domain",
                        "searchable",
                        "sortable",
                        "exportable",
                        "digits",
                        "currency_field",
                    ],
                    "context": dict(self._config.context),
                },
            )
            if not isinstance(response, dict):
                raise ConnectorIncompleteResultError(
                    f"fields_get returned invalid data for {request.model}"
                )
            fields = {
                name: _parse_field_metadata(name, details)
                for name, details in response.items()
                if request.all_fields or name in request.fields
            }
            for name, details in response.items():
                if name in fields and isinstance(details, Mapping):
                    self._company_domains[(request.model, name)] = details.get("domain")
            models[request.model] = ModelMetadata(
                model=request.model,
                description=None,
                fields=fields,
                unique_constraints=constraints.get(request.model, ()),
            )
            required_default_fields = tuple(
                sorted(
                    name
                    for name, field_metadata in fields.items()
                    if _captures_create_default(field_metadata)
                )
            )
            if not required_default_fields or not include_create_defaults:
                create_defaults[request.model] = {}
                continue
            try:
                defaults = self._post_read_method(
                    request.model,
                    "default_get",
                    {
                        "fields": list(required_default_fields),
                        "context": dict(self._config.context),
                    },
                )
                if not isinstance(defaults, dict) or not set(defaults).issubset(
                    required_default_fields
                ):
                    raise ConnectorIncompleteResultError(
                        f"default_get returned invalid data for {request.model}"
                    )
                create_defaults[request.model] = {
                    str(name): portable_value(value) for name, value in defaults.items()
                }
            except ConnectorError:
                limitations.append(
                    f"Odoo create-default access unavailable for {request.model}"
                )
        return MetadataSnapshot(
            fingerprint=fingerprint,
            models=models,
            create_defaults=create_defaults,
            limitations=tuple(limitations),
        )

    def check_company_references(self, metadata: MetadataSnapshot, records: RecordSnapshot) -> MetadataSnapshot:
        """Capture company-dependent relationship checks using the selected API context."""
        companies = self._config.context.get("allowed_company_ids")
        if not isinstance(companies, (list, tuple)) or len(companies) != 1 or type(companies[0]) is not int:
            return metadata
        return capture_company_checks(metadata, records, self._company_domains, companies[0], self._post_read_method)

    def _get_unique_constraints(
        self,
        models: tuple[str, ...],
    ) -> dict[str, tuple[UniqueConstraintMetadata, ...]]:
        """Read constraint evidence in two batched queries, never per model."""

        if not models:
            return {}
        model_rows = self._post_read_method(
            "ir.model",
            "search_read",
            {
                "domain": [["model", "in", list(models)]],
                "fields": ["id", "model"],
                "limit": len(models),
                "order": "id asc",
                "context": dict(self._config.context),
            },
        )
        if not isinstance(model_rows, list):
            raise ConnectorIncompleteResultError(
                "search_read returned invalid data for ir.model"
            )
        model_by_id = {
            int(item["id"]): str(item["model"])
            for item in model_rows
            if "id" in item and str(item.get("model") or "") in models
        }
        if set(model_by_id.values()) != set(models):
            raise ConnectorIncompleteResultError(
                "Odoo constraint metadata omitted a permitted model"
            )

        collected: list[Mapping[str, Any]] = []
        offset = 0
        while True:
            page = self._post_read_method(
                "ir.model.constraint",
                "search_read",
                {
                    "domain": [
                        ["model", "in", sorted(model_by_id)],
                        ["type", "=", "u"],
                    ],
                    "fields": ["id", "name", "definition", "model"],
                    "offset": offset,
                    "limit": self._config.page_size,
                    "order": "id asc",
                    "context": dict(self._config.context),
                },
            )
            if not isinstance(page, list):
                raise ConnectorIncompleteResultError(
                    "search_read returned invalid data for ir.model.constraint"
                )
            collected.extend(page)
            if len(page) < self._config.page_size:
                break
            offset += len(page)

        by_model: dict[str, list[UniqueConstraintMetadata]] = {
            model: [] for model in models
        }
        seen_ids: set[int] = set()
        for item in collected:
            try:
                constraint_id = int(item["id"])
                raw_model = item["model"]
                model_id = int(
                    raw_model[0] if isinstance(raw_model, (list, tuple)) else raw_model
                )
                name = str(item["name"])
                definition = str(item["definition"])
            except (KeyError, TypeError, ValueError, IndexError) as error:
                raise ConnectorIncompleteResultError(
                    "Odoo returned invalid unique-constraint metadata"
                ) from error
            model = model_by_id.get(model_id)
            if model is None or constraint_id in seen_ids:
                raise ConnectorIncompleteResultError(
                    "Odoo returned inconsistent unique-constraint metadata"
                )
            seen_ids.add(constraint_id)
            by_model[model].append(
                UniqueConstraintMetadata(name=name, definition=definition)
            )
        return {
            model: tuple(sorted(items, key=lambda item: item.name))
            for model, items in by_model.items()
        }

    def hierarchy_lookup_domain(
        self,
        metadata: MetadataSnapshot,
        model_name: str,
        parent_field: str,
        company_field: str,
    ) -> tuple[object, ...]:
        """Scope an ordinary self-parent using its captured rule and company field.

        See docs/developer/workflow/01-source-data.md. Company ownership does
        not require the parent value itself to be a company-dependent property.
        """
        model = metadata.models.get(model_name)
        parent = model.fields.get(parent_field) if model is not None else None
        company = model.fields.get(company_field) if model is not None else None
        companies = self._config.context.get("allowed_company_ids")
        key = (model_name, parent_field)
        if (
            not metadata.complete
            or parent is None
            or parent.type != "many2one"
            or parent.relation != model_name
            or company is None
            or company.type != "many2one"
            or company.relation != "res.company"
            or key not in self._company_domains
            or not isinstance(companies, (list, tuple))
            or len(companies) != 1
            or type(companies[0]) is not int
            or companies[0] <= 0
        ):
            raise ConnectorIncompleteResultError(
                "Check the hierarchy's parent relationship and company before choosing a parent."
            )
        domain = hierarchy_parent_domain(
            self._company_domains[key], companies[0], company_field
        )
        if domain is None:
            raise ConnectorIncompleteResultError(
                "Odoo uses a parent field rule that Impodo cannot safely check. Review the parent relationship in Odoo."
            )
        return tuple(domain)

    def linked_lookup_domain(self, parent_model: str, field_name: str, related_model: str) -> tuple[Any, ...]:
        """Read the current company-dependent field rule before fetching choices.

        Odoo supplies its own company predicate through fields_get. This keeps
        company_id, company_ids, shared accounts and branch rules in Odoo's
        metadata rather than assuming one company field on every model.
        """
        snapshot = self.get_model_metadata(
            (MetadataRequest(parent_model, (field_name,)),), include_create_defaults=False,
        )
        model = snapshot.models.get(parent_model)
        field = model.fields.get(field_name) if model is not None else None
        companies = self._config.context.get("allowed_company_ids")
        if (
            field is None or field.type != "many2one" or field.relation != related_model
            or field.company_dependent is not True
            or not isinstance(companies, (list, tuple)) or len(companies) != 1
            or type(companies[0]) is not int
        ):
            raise ConnectorIncompleteResultError(
                "Check the company for this load and refresh the Odoo fields before choosing this record."
            )
        domain = linked_value_domain(self._company_domains.get((parent_model, field_name)), companies[0])
        if domain is None:
            raise ConnectorIncompleteResultError(
                "Odoo uses a field rule that Impodo cannot safely check. Review the linked field in Odoo before choosing a record."
            )
        return tuple(domain)

    def get_records(
        self, requests: Sequence[RecordRequest], *, max_workers: int = 1,
    ) -> RecordSnapshot:
        """Fetch all matching records through deterministic, paginated reads.

        At most ``max_workers`` existing bounded requests run concurrently.
        Pages remain sequential within a request; results and failures are
        consumed in canonical request order. One coordinator owns the pinned
        fingerprint and merges evidence without sharing connector state.
        """

        if type(max_workers) is not int or not 1 <= max_workers <= 4:
            raise ConnectorConfigurationError("record read workers must be between 1 and 4")
        fingerprint = self.get_target_fingerprint()
        records_by_model: dict[str, dict[int, TargetRecord]] = {}
        fields_by_model: dict[str, tuple[str, ...]] = {}
        external_models = frozenset(request.model for request in requests if request.external_ids)
        ordered_requests = tuple(sorted(
            requests,
            key=lambda item: (
                item.model,
                canonical_json_bytes(portable_value(item.domain)),
                item.limit if item.limit is not None else -1,
            ),
        ))
        for request in ordered_requests:
            if request.limit is not None and request.limit <= 0:
                raise ConnectorConfigurationError("record request limit must be positive")
            fields = tuple(dict.fromkeys(("id", *request.fields)))
            projected_fields = tuple(field for field in fields if field != "id")
            if request.model in external_models:
                projected_fields = (*projected_fields, SOURCE_EXTERNAL_IDS_FIELD)
            previous_fields = fields_by_model.setdefault(request.model, projected_fields)
            if previous_fields != projected_fields:
                raise ConnectorConfigurationError(
                    f"record chunks for {request.model} use different fields"
                )
        outcomes = self._record_read_outcomes(ordered_requests, external_models, max_workers)
        try:
            for request, outcome in outcomes:
                if outcome.error is not None:
                    raise outcome.error
                merged = records_by_model.setdefault(request.model, {})
                for record in outcome.records:
                    previous = merged.setdefault(record.odoo_id, record)
                    if previous != record and request.model in external_models:
                        old_values, new_values = dict(previous.values), dict(record.values)
                        old_aliases = source_record_external_ids(old_values)
                        new_aliases = source_record_external_ids(new_values)
                        old_values.pop(SOURCE_EXTERNAL_IDS_FIELD, None)
                        new_values.pop(SOURCE_EXTERNAL_IDS_FIELD, None)
                        if old_values == new_values:
                            merged[record.odoo_id] = replace(record, values=new_values | {SOURCE_EXTERNAL_IDS_FIELD: tuple(sorted(set(old_aliases) | set(new_aliases)))})
                            continue
                    if previous != record:
                        raise ConnectorIncompleteResultError(
                            f"record chunks conflict for {request.model}"
                        )
        finally:
            outcomes.close()
        records = {
            model: tuple(sorted(items.values(), key=lambda record: record.odoo_id))
            for model, items in sorted(records_by_model.items())
        }
        return RecordSnapshot(
            fingerprint=fingerprint,
            records=records,
            requested_fields=fields_by_model,
        )

    def _record_read_outcomes(
        self,
        requests: tuple[RecordRequest, ...],
        external_models: frozenset[str],
        max_workers: int,
    ) -> Generator[tuple[RecordRequest, _RecordReadOutcome], None, None]:
        """Bound submitted work and replay isolated telemetry on the owner."""

        if max_workers == 1 or len(requests) <= 1:
            performance_observe_workers(1 if requests else 0)
            for request in requests:
                with performance_phase("read_record_batch"):
                    records = self._read_record_request(request, request.model in external_models)
                yield request, _RecordReadOutcome(records=records)
            return
        control = _RecordReadControl()
        pending: deque[tuple[RecordRequest, Future[_RecordReadOutcome]]] = deque()
        remaining = iter(requests)
        parent_performance = current_performance()
        performance_spec = (
            (parent_performance.operation_id, parent_performance.operation, parent_performance.configured_workers)
            if parent_performance is not None else None
        )
        executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="impodo-odoo-read")

        def submit(request: RecordRequest) -> None:
            pending.append((request, executor.submit(
                self._run_record_request,
                request,
                request.model in external_models,
                control,
                performance_spec,
            )))

        def observe(outcome: _RecordReadOutcome) -> None:
            performance_merge(outcome.performance)
            for failure in outcome.failures:
                _observe_json2_read_failure(failure)

        try:
            for _ in range(min(max_workers, len(requests))):
                submit(next(remaining))
            while pending:
                request, future = pending.popleft()
                outcome = future.result()
                observe(outcome)
                yield request, outcome
                if not control.failed.is_set() and (following := next(remaining, None)) is not None:
                    submit(following)
        finally:
            # Do not leave network readers running after a failed comparison.
            # Only queued work is cancelled; active calls retain their timeout.
            for _request, future in pending:
                future.cancel()
            executor.shutdown(wait=True, cancel_futures=True)
            performance_observe_workers(control.peak)
            for _request, future in pending:
                if not future.cancelled():
                    observe(future.result())

    def _run_record_request(
        self,
        request: RecordRequest,
        external_model: bool,
        control: _RecordReadControl,
        performance_spec: tuple[str, str, int] | None,
    ) -> _RecordReadOutcome:
        """Use an isolated connector and return failures in request order."""

        performance = (
            OperationPerformance(operation_id=performance_spec[0], operation=performance_spec[1],
                                 configured_workers=performance_spec[2])
            if performance_spec is not None else None
        )
        child = Json2ReadConnector(
            self._config, transport=self._transport_override, now=self._now,
            request_pacer=self._request_pacer,
        )
        failures: list[Json2ReadFailureDiagnostic] = []
        records: tuple[TargetRecord, ...] = ()
        error: Exception | None = None
        with control.lock:
            control.active += 1
            control.peak = max(control.peak, control.active)
        try:
            with (
                bind_performance(performance),
                observe_json2_read_failures(failures.append),
                performance_phase("read_record_batch"),
            ):
                try:
                    records = child._read_record_request(request, external_model)
                except Exception as caught:  # noqa: BLE001 - ordered worker-result boundary
                    control.failed.set()
                    error = caught
        finally:
            with control.lock:
                control.active -= 1
        return _RecordReadOutcome(
            records=records,
            error=error,
            failures=tuple(failures),
            performance=performance.snapshot() if performance is not None else None,
        )

    def _read_record_request(
        self, request: RecordRequest, external_model: bool,
    ) -> tuple[TargetRecord, ...]:
        """Read byte-bounded partitions of one original planner request."""

        parts = bounded_record_requests(
            request, context=self._config.context, page_size=self._config.page_size,
            maximum_bytes=self._config.max_request_bytes,
        )
        if len(parts) == 1:
            return self._read_record_request_chunk(parts[0], external_model)
        records: dict[int, TargetRecord] = {}
        for part in parts:
            for record in self._read_record_request_chunk(part, external_model):
                previous = records.setdefault(record.odoo_id, record)
                if previous != record:
                    raise ConnectorIncompleteResultError(
                        f"record partitions conflict for {request.model}"
                    )
        ordered = tuple(records[key] for key in sorted(records))
        return ordered[:request.limit] if request.limit is not None else ordered

    def _read_record_request_chunk(
        self, request: RecordRequest, external_model: bool,
    ) -> tuple[TargetRecord, ...]:
        """Read one original planner chunk, retaining sequential pagination."""

        performance_count("rpc_batches")
        bindings: dict[int, tuple[str, ...]] = {}
        if request.external_ids:
            binding_rows = self._post_read_method("ir.model.data", "search_read", {
                "domain": external_id_domain(request.external_ids),
                "fields": ["module", "name", "model", "res_id"],
                "offset": 0, "limit": len(request.external_ids) + 1,
                "order": "id asc", "context": dict(self._config.context),
            })
            bindings = external_id_bindings(request.model, request.external_ids, binding_rows)
            request = replace(request, domain=(
                "&", ("id", "in", sorted(bindings)), *request.domain,
            ) if request.domain else (("id", "in", sorted(bindings)),))
        fields = tuple(dict.fromkeys(("id", *request.fields)))
        offset = 0
        collected: list[TargetRecord] = []
        while True:
            remaining = (
                request.limit - len(collected)
                if request.limit is not None
                else self._config.page_size
            )
            if remaining <= 0:
                break
            page_limit = min(self._config.page_size, remaining)
            response = self._post_read_method(
                request.model,
                "search_read",
                {
                    "domain": list(request.domain),
                    "fields": list(fields),
                    "offset": offset,
                    "limit": page_limit,
                    "order": "id asc",
                    "context": dict(self._config.context),
                },
            )
            performance_count("rpc_pages")
            if not isinstance(response, list):
                raise ConnectorIncompleteResultError(
                    f"search_read returned invalid data for {request.model}"
                )
            performance_count("rpc_rows", len(response))
            for item in response:
                if "id" not in item:
                    raise ConnectorIncompleteResultError(
                        f"search_read omitted id for {request.model}"
                    )
                collected.append(
                    TargetRecord(
                        model=request.model,
                        odoo_id=int(item["id"]),
                        values={
                            field: item.get(field)
                            for field in request.fields
                            if field in item
                        } | ({SOURCE_EXTERNAL_IDS_FIELD: bindings.get(int(item["id"]), ())} if external_model else {}),
                    )
                )
            if len(response) < page_limit:
                break
            offset += len(response)
        unique = {record.odoo_id: record for record in collected}
        if request.external_ids and set(unique) != set(bindings):
            raise ConnectorIncompleteResultError("A source record External ID points to a missing or inaccessible Odoo record. Review it before loading; Impodo will not create a replacement.")
        if len(unique) != len(collected):
            raise ConnectorIncompleteResultError(
                f"pagination repeated records for {request.model}"
            )
        return tuple(unique.values())

    def _post_read_method(
        self, model: str, method: str, payload: Mapping[str, Any]
    ) -> Any:
        """POST an allowlisted read method and translate safe status errors.

        Error response bodies are never included in exceptions because Odoo
        may return internal details or business data.
        """

        if method not in self._READ_METHODS:
            raise ConnectorConfigurationError(
                f"method {method!r} is not an approved read operation"
            )
        if method in {"fields_get", "default_get"}:
            performance_count("rpc_metadata_calls")
        elif method == "search_read":
            performance_count("rpc_record_calls")
        encoded_model = quote(model, safe=".")
        url = f"{self._config.base_url}/json/2/{encoded_model}/{quote(method, safe='')}"
        try:
            status, response, attempt_count = self._request_url(
                url,
                method="POST",
                body=canonical_json_bytes(dict(payload)),
            )
        except _Json2TransportFailure as error:
            failure = Json2ReadFailureDiagnostic(
                model=model,
                method=method,
                category=error.category,
                attempt_count=error.attempt_count,
            )
            _observe_json2_read_failure(failure)
            raise ConnectorTransportError(failure.user_message) from error
        if status != 200:
            failure = Json2ReadFailureDiagnostic(
                model=model,
                method=method,
                category="http",
                attempt_count=attempt_count,
                http_status=status,
            )
            _observe_json2_read_failure(failure)
            if status in {401, 403}:
                raise ConnectorAuthenticationError(
                    f"Odoo JSON-2 authorization failed with HTTP {status}"
                )
            raise ConnectorTransportError(failure.user_message)
        return response

    def _request_url(
        self,
        url: str,
        *,
        method: str,
        body: bytes | None,
    ) -> tuple[int, Any, int]:
        """Send one authenticated request with bounded transient retries.

        Authentication/database headers are created only at this boundary.
        Read throttling shares a target cooldown and adaptive start spacing.
        Retry-After is respected within a two-minute retry window; a longer
        cooldown stops this read without sending an early retry. Network and
        other transient failures retain their existing short backoff. Return
        the actual attempt count, including zero for a blocked new read.
        """

        headers = {
            "Authorization": f"bearer {self._config.api_key}",
            "Content-Type": "application/json; charset=utf-8",
            "X-Odoo-Database": self._config.database,
            "User-Agent": "impodo",
        }
        if body is not None and len(body) > self._config.max_request_bytes:
            raise ConnectorRequestSizeError("JSON-2 read request exceeds the safe size limit")
        transient_statuses = {429, 502, 503, 504}
        deadline = self._request_pacer.clock() + REQUEST_WAIT_BUDGET_SECONDS
        last_status, attempts_sent = 429, 0
        last_payload: Any = None
        last_transport_error: HTTPException | OSError | None = None
        for attempt in range(self._config.retries + 1):
            if not self._request_pacer.wait(
                self._request_target_hash, deadline=deadline,
                minimum_interval=self._config.minimum_request_interval_seconds,
            ):
                if not attempts_sent and self._request_pacer.clock() >= deadline:
                    raise ConnectorTransportError(
                        "The read retry window ended before a request could "
                        "start. Try this read again."
                    )
                if attempts_sent:
                    performance_count("rpc_failures")
                if last_transport_error is not None:
                    raise _Json2TransportFailure(
                        category=_json2_transport_failure_category(last_transport_error),
                        attempt_count=attempts_sent,
                    ) from last_transport_error
                return last_status, last_payload, attempts_sent
            performance_count("rpc_calls")
            if attempt:
                performance_count("rpc_retries")
            try:
                self._retry_after = None
                attempts_sent += 1
                status, payload = self._transport(
                    url,
                    headers,
                    body,
                    min(
                        self._config.timeout_seconds,
                        max(0.001, deadline - self._request_pacer.clock()),
                    ),
                    method,
                )
                # The production transport already bounds the raw body before
                # parsing it.  Re-serializing a large parsed response here was
                # both less accurate and expensive.  Keep the canonicalized
                # guard for injected transports, whose byte handling is
                # intentionally unknown.
                if (
                    not self._transport_bounds_response_bytes
                    and len(canonical_json_bytes(payload))
                    > self._config.max_response_bytes
                ):
                    raise ConnectorIncompleteResultError(
                        "JSON-2 response exceeds the safe limit"
                    )
            except (HTTPException, OSError) as exc:
                last_transport_error = exc
                if attempt >= self._config.retries:
                    performance_count("rpc_failures")
                    raise _Json2TransportFailure(
                        category=_json2_transport_failure_category(exc),
                        attempt_count=attempt + 1,
                    ) from exc
                time.sleep(0.05 * (2**attempt))
                continue
            last_transport_error = None
            last_status, last_payload = status, payload
            if status == 429:
                self._request_pacer.defer(
                    self._request_target_hash,
                    attempt=attempt,
                    retry_after=self._retry_after,
                )
                if attempt < self._config.retries:
                    continue
            elif status in transient_statuses and attempt < self._config.retries:
                time.sleep(0.05 * (2**attempt))
                continue
            if status != 200:
                performance_count("rpc_failures")
            return status, payload, attempt + 1
        raise ConnectorTransportError("Odoo JSON-2 read failed")


def _json2_transport_failure_category(
    error: HTTPException | OSError,
) -> str:
    """Classify a transport exception without retaining its message or URL."""

    if isinstance(error, (TimeoutError, socket.timeout)):
        return "timeout"
    reason = error.reason if isinstance(error, URLError) else error
    if isinstance(reason, (TimeoutError, socket.timeout)):
        return "timeout"
    return "unreachable"


class Json2CaptureIdentityProbe:
    """Dedicated closed probe returning ephemeral protected capture context."""

    def __init__(
        self,
        config: Json2Config,
        *,
        transport: Transport | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._reader = Json2ReadConnector(
            config,
            transport=transport,
            now=now,
        )

    def probe_capture_identity(
        self,
        models: Sequence[str],
    ) -> tuple[OdooReadIdentity, ProtectedOdooReadContext]:
        return self._reader._probe_capture_identity(models)


class Json2WriteIdentityConnector:
    """Closed JSON-2 probe for a separate write/read-back credential."""

    def __init__(
        self,
        config: Json2Config,
        *,
        transport: Transport | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._reader = Json2ReadConnector(
            config,
            transport=transport,
            now=now,
        )

    def probe_write_identity(
        self,
        readable_models: Sequence[str],
        writable_models: Sequence[str],
        *,
        creatable_models: Sequence[str] = (),
    ) -> OdooWriteIdentity:
        """Probe read-back plus write access without making a target change."""

        read_identity = self._reader.probe_read_identity(readable_models)
        requested_writes = tuple(sorted(dict.fromkeys(writable_models)))
        if not requested_writes:
            raise ConnectorConfigurationError(
                "write identity probe requires at least one writable model"
            )
        if len(requested_writes) > _MAX_IDENTITY_MODELS:
            raise ConnectorConfigurationError(
                "write identity probe contains too many writable models"
            )
        if any(_TECHNICAL_MODEL.fullmatch(model) is None for model in requested_writes):
            raise ConnectorConfigurationError(
                "write identity probe contains an invalid writable model"
            )
        if not set(requested_writes).issubset(read_identity.readable_models):
            raise ConnectorConfigurationError(
                "every writable model must also be in the read-back scope"
            )
        for model in requested_writes:
            allowed = self._reader._post_read_method(
                model,
                "has_access",
                {
                    "ids": [],
                    "operation": "write",
                    "context": dict(self._reader._config.context),
                },
            )
            if allowed is not True:
                raise ConnectorAuthorizationError(
                    f"Odoo write principal cannot access model {model}"
                )
        requested_creates = tuple(sorted(set(creatable_models)))
        if not set(requested_creates).issubset(requested_writes):
            raise ConnectorConfigurationError("Create checks exceed the reviewed write scope")
        for model in requested_creates:
            allowed = self._reader._post_read_method(model, "has_access", {
                "ids": [], "operation": "create", "context": dict(self._reader._config.context),
            })
            if allowed is not True:
                raise ConnectorAuthorizationError(f"Odoo loading user cannot create records in {model}")
        return OdooWriteIdentity(
            target_hash=read_identity.target_hash,
            principal_hash=read_identity.principal_hash,
            permission_hash=_content_hash(
                {
                    "contract_version": 1,
                    "kind": "ODOO_WRITE_AND_READBACK_ACCESS",
                    "principal_hash": read_identity.principal_hash,
                    "read_permission_hash": read_identity.permission_hash,
                    "readable_models": read_identity.readable_models,
                    "writable_models": requested_writes,
                }
            ),
            context_hash=read_identity.context_hash,
            readable_models=read_identity.readable_models,
            writable_models=requested_writes,
            observed_at=read_identity.observed_at,
        )


def write_metadata_snapshot(
    snapshot: MetadataSnapshot,
    output_path: str | Path,
    *,
    profile_id: str,
) -> None:
    """Serialize a replayable metadata snapshot with stable ordering.

    The profile identifier binds the file to the mapping contract that
    requested it.  :func:`_write_json` performs the final atomic replacement.
    """

    payload = {
        "kind": "metadata",
        "profile": {"id": profile_id},
        "fingerprint": snapshot.fingerprint.portable_dict(),
        "complete": snapshot.complete,
        "limitations": list(snapshot.limitations),
        "models": {
            name: {
                "description": model.description,
                "fields": {
                    field_name: {
                        "type": field.type,
                        "string": field.label,
                        "required": field.required,
                        "readonly": field.readonly,
                        "relation": field.relation,
                        "relation_field": field.relation_field,
                        "selection": [list(item) for item in field.selection],
                        **{key: value for key, value in {
                            "store": field.stored, "compute": field.computed,
                            "inverse": field.has_inverse, "related": field.related,
                            "translate": field.translated, "company_dependent": field.company_dependent,
                            "searchable": field.searchable, "sortable": field.sortable,
                            "exportable": field.exportable, "digits": field.digits,
                            "currency_field": field.currency_field,
                        }.items() if value is not None},
                    }
                    for field_name, field in sorted(model.fields.items())
                },
                "unique_constraints": [
                    {
                        "name": item.name,
                        "definition": item.definition,
                    }
                    for item in model.unique_constraints
                ],
            }
            for name, model in sorted(snapshot.models.items())
        },
    }
    if snapshot.company_checks:
        payload["company_checks"] = [item.to_dict() for item in snapshot.company_checks]
    payload["create_defaults"] = {model: dict(values) for model, values in snapshot.create_defaults.items()}
    _write_json(output_path, payload)


def write_record_snapshot(
    snapshot: RecordSnapshot,
    output_path: str | Path,
    *,
    profile_id: str,
    source_hashes: Mapping[str, str],
) -> None:
    """Serialize target records bound to a profile and exact source hashes."""

    payload = {
        "kind": "records",
        "profile": {"id": profile_id},
        "fingerprint": snapshot.fingerprint.portable_dict(),
        "source_hashes": dict(sorted(source_hashes.items())),
        "complete": snapshot.complete,
        "models": {
            model: {
                "requested_fields": list(snapshot.requested_fields.get(model, ())),
                "records": [
                    {
                        "id": record.odoo_id,
                        "values": dict(sorted(record.values.items())),
                    }
                    for record in snapshot.records[model]
                ],
            }
            for model in sorted(snapshot.records)
        },
    }
    _write_json(output_path, payload)


def _parse_fingerprint(data: Mapping[str, Any]) -> TargetFingerprint:
    """Convert portable snapshot JSON into an exact target fingerprint."""

    return TargetFingerprint(
        target_hash=str(data["target_hash"]),
        connection_mode=str(data["connection_mode"]),
        database=str(data["database"]),
        odoo_version=str(data.get("odoo_version", "unknown")),
        snapshot_timestamp=str(data["snapshot_timestamp"]),
        module_versions={
            str(key): str(value)
            for key, value in data.get("module_versions", {}).items()
        },
    )


def _parse_field_metadata(name: str, data: Mapping[str, Any]) -> FieldMetadata:
    """Convert one ``fields_get``/snapshot mapping to typed field metadata."""

    selection = data.get("selection") or ()
    return FieldMetadata(
        name=name,
        label=str(data.get("string") or name),
        type=str(data.get("type", "unknown")),
        required=bool(data.get("required", False)),
        readonly=bool(data.get("readonly", False)),
        relation=data.get("relation"),
        relation_field=data.get("relation_field"),
        selection=tuple(tuple(item) for item in selection),
        stored=_metadata_bool(data, "store"),
        computed=_metadata_presence(data, "compute"),
        has_inverse=_metadata_presence(data, "inverse"),
        related=_metadata_presence(data, "related"),
        translated=_metadata_bool(data, "translate"),
        company_dependent=_metadata_bool(data, "company_dependent"),
        searchable=_metadata_bool(data, "searchable"),
        sortable=_metadata_bool(data, "sortable"),
        exportable=_metadata_bool(data, "exportable"),
        digits=_metadata_digits(data.get("digits")),
        currency_field=(
            str(data["currency_field"]) if data.get("currency_field") else None
        ),
    )


def _captures_create_default(field_metadata: FieldMetadata) -> bool:
    """Keep runtime-default reads bounded to supported required fields."""

    return supports_create_default_capture(field_metadata)


def _metadata_bool(data: Mapping[str, Any], key: str) -> bool | None:
    value = data.get(key)
    return value if isinstance(value, bool) else None


def _metadata_presence(data: Mapping[str, Any], key: str) -> bool | None:
    if key not in data:
        return None
    return bool(data[key])


def _metadata_digits(value: Any) -> tuple[int, int] | None:
    if (
        not isinstance(value, (list, tuple))
        or len(value) != 2
        or any(isinstance(item, bool) or not isinstance(item, int) for item in value)
    ):
        return None
    return int(value[0]), int(value[1])


def _load_json(path: str | Path) -> dict[str, Any]:
    """Read a JSON snapshot and expose parse/filesystem failures uniformly."""

    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConnectorConfigurationError(
            f"cannot read snapshot {path}: {exc}"
        ) from exc


def _validate_snapshot_binding(
    data: Mapping[str, Any],
    expected_profile_id: str | None,
    expected_source_hashes: Mapping[str, str] | None,
) -> None:
    """Verify exact profile and source-package snapshot bindings."""

    profile = data.get("profile")
    if expected_profile_id is not None and (
        not isinstance(profile, Mapping) or profile.get("id") != expected_profile_id
    ):
        raise ConnectorConfigurationError(
            "snapshot profile ID does not match selected profile"
        )
    if expected_source_hashes is not None:
        if "source_hashes" not in data:
            raise ConnectorConfigurationError(
                "record snapshot has no source-package binding"
            )
        actual = {
            str(key): str(value) for key, value in data.get("source_hashes", {}).items()
        }
        if actual != dict(expected_source_hashes):
            raise ConnectorConfigurationError(
                "record snapshot source hashes do not match current source package"
            )


def _sha256_bytes(value: bytes) -> str:
    """Return the lowercase SHA-256 hex digest used by snapshot hashes."""

    from hashlib import sha256

    return sha256(value).hexdigest()


def _content_hash(value: Mapping[str, Any]) -> str:
    """Return one canonical non-secret evidence hash."""

    return "sha256:" + _sha256_bytes(canonical_json_bytes(value))


def _many2one_id(value: Any) -> int:
    """Parse only the identifier portion of one JSON-2 many2one value."""

    candidate: Any = (
        value[0] if isinstance(value, (list, tuple)) and value else value
    )
    if isinstance(candidate, bool):
        raise TypeError("boolean is not a valid Odoo identifier")
    identifier = int(candidate)
    if identifier <= 0:
        raise ValueError("Odoo identifier must be positive")
    return identifier


def _company_hierarchy_relation_id(value: object) -> int:
    """Parse an exact many2one ID from the company hierarchy response."""
    if (
        not isinstance(value, (list, tuple))
        or len(value) != 2
        or type(value[0]) is not int
        or value[0] <= 0
    ):
        raise ValueError("Odoo company hierarchy relation is invalid")
    return value[0]


def _company_hierarchy_entry(row: object, target_hash: str) -> OdooCompanyHierarchyEntry:
    """Require active evidence and exact parent/root identities for one company."""
    if not isinstance(row, Mapping) or row.get("active") is not True:
        raise ValueError("Odoo company hierarchy row is invalid")
    company = OdooCompanySelection(target_hash, row["id"], row["name"])
    parent = row["parent_id"]
    return OdooCompanyHierarchyEntry(
        company,
        None if parent is False else _company_hierarchy_relation_id(parent),
        _company_hierarchy_relation_id(row["root_id"]),
    )


def _positive_ids(value: Any) -> tuple[int, ...]:
    """Validate one bounded many2many identifier projection."""

    if not isinstance(value, (list, tuple)) or len(value) > 10_000:
        raise ValueError("Odoo identifier collection is invalid")
    identifiers: list[int] = []
    for item in value:
        if isinstance(item, bool):
            raise TypeError("boolean is not a valid Odoo identifier")
        identifier = int(item)
        if identifier <= 0:
            raise ValueError("Odoo identifier must be positive")
        identifiers.append(identifier)
    if len(identifiers) != len(set(identifiers)):
        raise ValueError("Odoo identifier collection contains duplicates")
    return tuple(sorted(identifiers))


def _write_json(path: str | Path, payload: Mapping[str, Any]) -> None:
    """Write canonical JSON through a sibling partial file, then replace."""

    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(destination.suffix + ".partial")
    temporary.write_bytes(canonical_json_bytes(payload) + b"\n")
    temporary.replace(destination)


def _urllib_transport(
    url: str,
    headers: Mapping[str, str],
    body: bytes | None,
    timeout: float,
    method: str,
    *,
    maximum_bytes: int = 8 * 1024 * 1024,
    capture_write_error_type: bool = False,
    observe_retry_after: Callable[[str | None], None] | None = None,
    observe_operator_error: Callable[[str], None] | None = None,
    observe_response_status: Callable[[int], None] | None = None,
) -> tuple[int, Any]:
    """Execute one JSON request without forwarding credentials on redirects.

    The writer can opt in to a bounded, allowlisted exception type. The
    response body and arbitrary Odoo text never leave this transport on error.
    """

    request = Request(
        url=url,
        data=body,
        headers=dict(headers),
        method=method,
    )
    try:
        opener = build_opener(_NoRedirectHandler())
        with opener.open(request, timeout=timeout) as response:
            if observe_response_status is not None:
                observe_response_status(response.status)
            raw = response.read(maximum_bytes + 1)
            if len(raw) > maximum_bytes:
                raise ConnectorIncompleteResultError(
                    "JSON-2 response exceeds the safe limit"
                )
            return response.status, json.loads(raw or b"null")
    except HTTPError as exc:
        with exc:
            if exc.code == 429 and observe_retry_after is not None:
                observe_retry_after(
                    exc.headers.get("Retry-After") if exc.headers is not None else None
                )
            return exc.code, (
                _odoo_write_error_type(exc, observe_operator_error=observe_operator_error)
                if capture_write_error_type and 400 <= exc.code < 600
                else None
            )


def _odoo_write_error_type(error: HTTPError, *, observe_operator_error: Callable[[str], None] | None = None) -> OdooWriteErrorType | None:
    """Extract only a known exception name from a small JSON error body."""
    maximum_bytes = 64 * 1024
    try:
        raw = error.read(maximum_bytes + 1)
        if len(raw) > maximum_bytes:
            return None
        payload = json.loads(raw)
        if isinstance(payload, dict):
            if observe_operator_error is not None and isinstance(payload.get("message"), str):
                observe_operator_error(payload["message"])
            return OdooWriteErrorType(payload.get("name"))
    except (HTTPException, OSError, ValueError, RecursionError):
        return None
    return None


class _NoRedirectHandler(HTTPRedirectHandler):
    """Prevent bearer credentials from being forwarded to any redirect."""

    def redirect_request(
        self,
        req,
        fp,
        code,
        msg,
        headers,
        newurl,
    ):
        """Reject redirects so bearer credentials never reach another URL."""

        return
