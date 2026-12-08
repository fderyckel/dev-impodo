"""Independently verify one native Account create without granting continuation.

This consumes a journal projection, not a new journal or retry mechanism.
Restricted Odoo membership observations never prove global membership.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Protocol

from impodo.application.data_version.company_account_native_create import (
    CompanyAccountCreateCandidate,
    PreparedCompanyAccountCreate,
)
from impodo.domain.execution.models import ExecutionRowAttempt, ExecutionRowStatus
from impodo.domain.execution.odoo_readback import OdooReadbackError, OdooReadbackReader
from impodo.domain.execution.odoo_scope import OdooApiScope, OdooModelScope
from impodo.domain.mapping.source_record_identity import SOURCE_EXTERNAL_IDS_FIELD
from impodo.domain.odoo.company import odoo_company_context_hash
from impodo.domain.odoo.company_projection_mapping import CompanyProjectionMapping
from impodo.domain.odoo.company_transfer import OdooCompanyTransferScopeError
from impodo.domain.odoo.contracts import ConnectorError
from impodo.domain.odoo_source_capture import (
    CancellationProbe,
    OdooSourceCaptureCancelled,
    OdooSourceCaptureError,
    decode_odoo_capture_relationship,
    decode_odoo_capture_value,
    require_not_cancelled,
)
from impodo.domain.odoo_source_policy import odoo_source_policy
from impodo.domain.project.foundation import require_aware, require_hash, require_uuid
from impodo.domain.serialization import content_hash
from impodo.domain.shared.models import OdooReadIdentity

_ACCOUNT_MODEL = "account.account"
_MODEL_READABLE = ("account.account", "account.code.mapping", "res.company")
_SHARED_FIELDS = ("account_type", "company_ids", "name")
_CONTEXT_FIELDS = ("account_type", "code", "company_ids", "name")


class CompanyAccountReadbackSession(Protocol):
    """One read-only verified context and a fresh final access check."""

    @property
    def read_identity(self) -> OdooReadIdentity: ...

    @property
    def reader(self) -> OdooReadbackReader: ...

    def finish(self) -> OdooReadIdentity: ...


class CompanyAccountReadbackGateway(Protocol):
    """Open only the reviewed company set or its exact affected singletons."""

    def recheck_company_choice(
        self, mapping: CompanyProjectionMapping, require_current: Callable[[], None]
    ) -> None: ...

    def begin_context(
        self,
        mapping: CompanyProjectionMapping,
        company_ids: tuple[int, ...],
        scope: OdooApiScope,
        require_current: Callable[[], None],
    ) -> CompanyAccountReadbackSession: ...


@dataclass(frozen=True, slots=True, repr=False)
class CompanyAccountCreateJournalReceipt:
    """Projection of one already journalled Account attempt, not a persisted journal.

    The future group journal must produce this from its admitted owner row.
    It binds the immutable native intent without storing protected field values.
    """

    candidate: CompanyAccountCreateCandidate
    journal_run_id: str
    journal_snapshot_hash: str
    row: ExecutionRowAttempt = field(repr=False)

    @property
    def content_hash(self) -> str:
        """Bind the exact received or uncertain row receipt."""
        return content_hash(
            (
                asdict(self.candidate),
                self.journal_run_id,
                self.journal_snapshot_hash,
                self.row.to_json(),
            )
        )


class CompanyAccountReadbackStatus(StrEnum):
    """Read-back evidence statuses, never group verification or retry authority."""

    OBSERVED_MATCH = "OBSERVED_MATCH"
    MISMATCH = "MISMATCH"
    UNKNOWN = "UNKNOWN"


class CompanyAccountReadbackIssue(StrEnum):
    READ_AUTHORITY_UNAVAILABLE = "READ_AUTHORITY_UNAVAILABLE"
    EXTERNAL_ID_UNAVAILABLE = "EXTERNAL_ID_UNAVAILABLE"
    EXTERNAL_ID_MISMATCH = "EXTERNAL_ID_MISMATCH"
    TARGET_UNAVAILABLE = "TARGET_UNAVAILABLE"
    SHARED_FIELDS_MISMATCH = "SHARED_FIELDS_MISMATCH"
    ROOT_CODE_MISMATCH = "ROOT_CODE_MISMATCH"
    MEMBERSHIP_MISMATCH = "MEMBERSHIP_MISMATCH"


@dataclass(frozen=True, slots=True, repr=False)
class CompanyAccountReadbackCandidate:
    """Value-free observed verification, with a protected identity candidate."""

    native_intent_hash: str
    journal_receipt_hash: str
    status: CompanyAccountReadbackStatus
    issue: CompanyAccountReadbackIssue | None
    checked_context_count: int
    observed_membership_count: int | None
    recovered_from_unknown: bool
    _observed_target_id: int | None = field(repr=False)

    @property
    def observed_target_id(self) -> int | None:
        """Return only an exact observed identity; no continuation is authorized."""
        return self._observed_target_id

    @property
    def global_membership_complete(self) -> bool:
        """Selected/accessible company reads cannot prove hidden membership absence."""
        return False

    @property
    def continuation_authorized(self) -> bool:
        """This capability alone cannot authorize any dependent operations."""
        return False

    def __repr__(self) -> str:
        return "<CompanyAccountReadbackCandidate protected>"


@dataclass(frozen=True, slots=True, repr=False)
class _ExpectedAccount:
    external_id: str
    name: str
    account_type: str
    direct_members: tuple[int, ...]
    codes: Mapping[int, str]
    contexts: tuple[tuple[int, int], ...]


def _expected_account(
    prepared: PreparedCompanyAccountCreate, mapping: CompanyProjectionMapping
) -> _ExpectedAccount:
    candidate = prepared.candidate
    company_ids, data = prepared.protected_readback_rows()
    selected = mapping.destination_choice.selected
    if (
        candidate.mapping_hash != mapping.content_hash
        or candidate.destination_binding_hash
        != mapping.destination_binding.content_hash
        or candidate.destination_target_hash != selected.identity.target_hash
        or candidate.destination_read_principal_hash != selected.identity.principal_hash
        or candidate.odoo_major != selected.odoo_major
        or prepared.model != _ACCOUNT_MODEL
        or prepared.method != "load"
        or not company_ids
        or any(type(item) is not int or item <= 0 for item in company_ids)
        or len(set(company_ids)) != len(company_ids)
        or len(data) != len(company_ids)
        or any(
            len(row) != 6 or any(not isinstance(value, str) for value in row)
            for row in data
        )
        or not all(data[0][:4])
        or data[0][3] != ",".join(map(str, company_ids))
        or any(row[:4] != ("", "", "", "") for row in data[1:])
        or tuple(row[4] for row in data) != tuple(map(str, company_ids))
        or any(not row[5] for row in data)
    ):
        raise OdooCompanyTransferScopeError(
            "Prepared Account read-back evidence changed."
        )
    roots = frozenset(company_ids)
    contexts = tuple(
        (context.destination_company.company_id, context.destination_root_company_id)
        for context in mapping.contexts
        if context.destination_root_company_id in roots
    )
    if not roots <= {company for company, root in contexts if company == root}:
        raise OdooCompanyTransferScopeError("Account read-back root scope changed.")
    return _ExpectedAccount(
        data[0][0],
        data[0][1],
        data[0][2],
        company_ids,
        {company: row[5] for company, row in zip(company_ids, data, strict=True)},
        contexts,
    )


def _require_journal(
    prepared: PreparedCompanyAccountCreate,
    receipt: CompanyAccountCreateJournalReceipt,
    expected: _ExpectedAccount,
) -> None:
    row = receipt.row
    require_uuid(receipt.journal_run_id, "account_create_journal_run_id")
    require_hash(receipt.journal_snapshot_hash, "account_create_journal_snapshot_hash")
    if (
        receipt.candidate != prepared.candidate
        or row.row_id != prepared.candidate.owner_key
        or row.target_model != _ACCOUNT_MODEL
        or row.operation != "CREATE"
        or row.field_names != _CONTEXT_FIELDS
        or row.proposed_external_id != expected.external_id
        or row.attempt < 1
        or row.projected_receipts
        or (
            row.status is ExecutionRowStatus.COMMITTED
            and (type(row.odoo_id) is not int or row.odoo_id <= 0)
        )
        or (
            row.status is ExecutionRowStatus.OUTCOME_UNKNOWN and row.odoo_id is not None
        )
        or row.status
        not in (ExecutionRowStatus.COMMITTED, ExecutionRowStatus.OUTCOME_UNKNOWN)
    ):
        raise OdooCompanyTransferScopeError(
            "Account journal receipt does not match this intent."
        )


def _require_identity(
    candidate: CompanyAccountCreateCandidate,
    identity: OdooReadIdentity,
    company_ids: tuple[int, ...],
) -> None:
    try:
        require_aware(datetime.fromisoformat(identity.observed_at), "observed_at")
    except ValueError as error:
        raise OdooReadbackError(
            "The Account read-back identity is malformed."
        ) from error
    if (
        identity.target_hash != candidate.destination_target_hash
        or identity.principal_hash != candidate.destination_read_principal_hash
        or identity.permission_hash != candidate.destination_read_permission_hash
        or identity.context_hash
        != odoo_company_context_hash(company_ids[0], company_ids)
        or identity.readable_models != _MODEL_READABLE
    ):
        raise OdooReadbackError("The Account read-back authority changed.")


def _require_reader(
    reader: OdooReadbackReader,
    scope: OdooApiScope,
    candidate: CompanyAccountCreateCandidate,
) -> None:
    if (
        reader.target_hash != candidate.destination_target_hash
        or reader.scope_hash != scope.semantic_hash
        or not reader.imports_external_ids
    ):
        raise OdooReadbackError("The Account read-back scope changed.")


def _observed_values(
    reader: OdooReadbackReader,
    target_id: int,
    fields: tuple[str, ...],
    major: int,
) -> dict[str, object] | None:
    records = reader.read_ids(_ACCOUNT_MODEL, (target_id,), fields)
    if not records:
        return None
    if (
        len(records) != 1
        or type(records[0].odoo_id) is not int
        or records[0].odoo_id != target_id
        or set(records[0].values) != set(fields)
    ):
        raise OdooReadbackError("The Account read-back returned inconsistent records.")
    policy = odoo_source_policy(major)
    if policy is None:
        raise OdooReadbackError("Account read-back is not qualified for this version.")
    values = records[0].values
    result: dict[str, object] = {}
    for key, kind in (
        ("account_type", "selection"),
        ("code", "char"),
        ("name", "char"),
    ):
        if key in fields:
            result[key], _ = decode_odoo_capture_value(
                kind, values[key], maximum_bytes=policy.max_value_bytes
            )
    result["company_ids"] = decode_odoo_capture_relationship(
        "many2many",
        values["company_ids"],
        maximum_members=policy.max_relationship_members_per_row,
    )
    return result


def _check_observed(
    values: Mapping[str, object],
    expected: _ExpectedAccount,
    *,
    company: int | None = None,
    root: int | None = None,
) -> CompanyAccountReadbackIssue | None:
    if (
        values["name"] != expected.name
        or values["account_type"] != expected.account_type
    ):
        return CompanyAccountReadbackIssue.SHARED_FIELDS_MISMATCH
    observed = values["company_ids"]
    if not isinstance(observed, tuple):
        raise OdooReadbackError("The Account membership read-back is incomplete.")
    members = set(expected.direct_members)
    # A singleton may filter other direct members. Positive unexpected values
    # contradict the intent, but absence outside that singleton proves nothing.
    if (
        set(observed) - members
        or (company is None and set(observed) != members)
        or (company in members and company not in observed)
    ):
        return CompanyAccountReadbackIssue.MEMBERSHIP_MISMATCH
    if root is not None and values["code"] != expected.codes[root]:
        return CompanyAccountReadbackIssue.ROOT_CODE_MISMATCH
    return None


def _assert_current(require_current: Callable[[], None]) -> None:
    try:
        require_current()
    except Exception as error:
        raise OdooReadbackError("The Account read-back binding changed.") from error


def readback_company_account_create(
    prepared: PreparedCompanyAccountCreate,
    mapping: CompanyProjectionMapping,
    receipt: CompanyAccountCreateJournalReceipt,
    gateway: CompanyAccountReadbackGateway,
    *,
    require_current: Callable[[], None],
    cancellation: CancellationProbe | None = None,
) -> CompanyAccountReadbackCandidate:
    """Observe one Account by exact External ID and independently verify its contexts.

    For an unknown create response, only the exact External ID can propose a
    recovered identity. Empty/malformed reads do not authorize a retry.
    """
    expected = _expected_account(prepared, mapping)
    _require_journal(prepared, receipt, expected)
    candidate = prepared.candidate
    scope = OdooApiScope(
        candidate.native_intent_hash,
        (
            OdooModelScope(
                _ACCOUNT_MODEL,
                read_fields=_CONTEXT_FIELDS,
                lookup_fields=(SOURCE_EXTERNAL_IDS_FIELD,),
            ),
        ),
    )
    checked_contexts = 0
    observed_membership_count = None
    target_id = receipt.row.odoo_id
    recovered = receipt.row.status is ExecutionRowStatus.OUTCOME_UNKNOWN

    def result(
        status: CompanyAccountReadbackStatus, issue: CompanyAccountReadbackIssue | None
    ) -> CompanyAccountReadbackCandidate:
        return CompanyAccountReadbackCandidate(
            candidate.native_intent_hash,
            receipt.content_hash,
            status,
            issue,
            checked_contexts,
            observed_membership_count,
            recovered and status is CompanyAccountReadbackStatus.OBSERVED_MATCH,
            target_id
            if status is CompanyAccountReadbackStatus.OBSERVED_MATCH
            else None,
        )

    def begin(company_ids: tuple[int, ...]) -> CompanyAccountReadbackSession:
        require_not_cancelled(cancellation)
        _assert_current(require_current)
        session = gateway.begin_context(mapping, company_ids, scope, require_current)
        _require_identity(candidate, session.read_identity, company_ids)
        _require_reader(session.reader, scope, candidate)
        return session

    def finish(
        session: CompanyAccountReadbackSession, company_ids: tuple[int, ...]
    ) -> None:
        _require_identity(candidate, session.finish(), company_ids)
        _assert_current(require_current)
        require_not_cancelled(cancellation)

    try:
        require_not_cancelled(cancellation)
        _assert_current(require_current)
        gateway.recheck_company_choice(mapping, require_current)
        # Broad *reviewed selection* is necessary to see positive unexpected
        # membership in a selected branch or an independent selected company.
        # It still cannot prove absence in a restricted/unavailable context.
        selected_ids = mapping.destination_choice.selected.context.allowed_company_ids
        broad = begin(selected_ids)
        bindings = broad.reader.read_external_ids((expected.external_id,))
        if not bindings:
            finish(broad, selected_ids)
            return result(
                CompanyAccountReadbackStatus.UNKNOWN,
                CompanyAccountReadbackIssue.EXTERNAL_ID_UNAVAILABLE,
            )
        if (
            len(bindings) != 1
            or bindings[0].external_id != expected.external_id
            or bindings[0].model != _ACCOUNT_MODEL
            or type(bindings[0].odoo_id) is not int
            or bindings[0].odoo_id <= 0
            or (target_id is not None and bindings[0].odoo_id != target_id)
        ):
            finish(broad, selected_ids)
            return result(
                CompanyAccountReadbackStatus.MISMATCH,
                CompanyAccountReadbackIssue.EXTERNAL_ID_MISMATCH,
            )
        target_id = bindings[0].odoo_id
        values = _observed_values(
            broad.reader, target_id, _SHARED_FIELDS, candidate.odoo_major
        )
        finish(broad, selected_ids)
        if values is None:
            return result(
                CompanyAccountReadbackStatus.UNKNOWN,
                CompanyAccountReadbackIssue.TARGET_UNAVAILABLE,
            )
        membership = values["company_ids"]
        if not isinstance(membership, tuple):
            raise OdooReadbackError("The Account membership read-back is incomplete.")
        observed_membership_count = len(membership)
        issue = _check_observed(values, expected)
        if issue is not None:
            return result(CompanyAccountReadbackStatus.MISMATCH, issue)
        for company, root in expected.contexts:
            singleton = begin((company,))
            values = _observed_values(
                singleton.reader, target_id, _CONTEXT_FIELDS, candidate.odoo_major
            )
            finish(singleton, (company,))
            if values is None:
                return result(
                    CompanyAccountReadbackStatus.UNKNOWN,
                    CompanyAccountReadbackIssue.TARGET_UNAVAILABLE,
                )
            checked_contexts += 1
            issue = _check_observed(values, expected, company=company, root=root)
            if issue is not None:
                return result(CompanyAccountReadbackStatus.MISMATCH, issue)
        gateway.recheck_company_choice(mapping, require_current)
        _assert_current(require_current)
        require_not_cancelled(cancellation)
    except OdooSourceCaptureCancelled:
        raise
    except (
        ConnectorError,
        OdooReadbackError,
        OdooCompanyTransferScopeError,
        OdooSourceCaptureError,
    ):
        # Cancellation is intentionally probed outside normal transport calls.
        require_not_cancelled(cancellation)
        return result(
            CompanyAccountReadbackStatus.UNKNOWN,
            CompanyAccountReadbackIssue.READ_AUTHORITY_UNAVAILABLE,
        )
    return result(CompanyAccountReadbackStatus.OBSERVED_MATCH, None)
