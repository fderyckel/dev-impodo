"""Read completed practical loads back from Odoo and classify fallout.

Reconciliation proves the target state with a read-only Odoo scope after an
execution journal has stopped changing.  It publishes a new immutable result
without editing the journal, so a failed or stale recheck cannot disguise the
outcome of the original load.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol
from uuid import uuid4

from impodo.application.reconciliation_evidence_service import (
    ReconciliationEvidenceService,
)
from impodo.application.shared.local_operations import (
    LocalOperation,
    direct_local_operation,
)
from impodo.domain.execution.identity import identity_domain, portable_key
from impodo.domain.execution.models import (
    ExecutionRowAttempt,
    ExecutionRowStatus,
    ExecutionRun,
    ExecutionRunStatus,
)
from impodo.domain.execution.odoo_readback import (
    MAX_READBACK_EXTERNAL_IDS,
    MAX_READBACK_LOOKUPS,
    MAX_READBACK_RECORD_IDS,
    OdooReadbackReader,
    ReadbackLookup,
    ReadbackRecord,
)
from impodo.domain.execution.odoo_scope import execution_api_scope
from impodo.domain.execution.recovery import targeted_recovery_row_ids
from impodo.domain.execution_snapshot import (
    ExecutionDataset,
    ExecutionRow,
    ExecutionSnapshot,
    FieldIntent,
    ScheduledNativeExecutionPlan,
)
from impodo.domain.odoo.html import odoo_html_values_equal
from impodo.domain.odoo.website import matches_default_contact_website
from impodo.domain.reconciliation import (
    ReconciliationRow,
    ReconciliationRowStatus,
    ReconciliationRun,
    ReconciliationRunStatus,
)
from impodo.domain.reconciliation_detail import (
    ReconciliationDetailArtifact,
    ReconciliationDetailManifest,
    ReconciliationFieldDifference,
)
from impodo.domain.shared.access import (
    Actor,
    Capability,
    WorkspaceAuthorizationPolicy,
)
from impodo.domain.shared.models import (
    BusinessReference,
    LogicalReference,
    OdooWriteIdentity,
    target_record_binding_hash,
)
from impodo.domain.workspace.contracts import OdooSchemaCatalog
from impodo.domain.workspace.errors import WorkspaceError

from .identity_lookups import readback_identity_lookup
from .service import (
    ExecutionSnapshotRepository,
)

_SHA256 = re.compile(r"sha256:[0-9a-f]{64}")
_UNWRITTEN = frozenset({ExecutionRowStatus.FAILED, ExecutionRowStatus.BLOCKED})


class ReconciliationExecutionRepository(Protocol):
    def get_current_run(
        self,
        workspace_id: str,
        snapshot_hash: str | None = None,
    ) -> ExecutionRun | None:
        """Return the current journal for reconciliation and recovery checks."""
        ...

    def get_run(self, workspace_id: str, run_id: str) -> ExecutionRun | None:
        """Return one execution journal for an expected reconciliation command."""
        ...


class ReconciliationResultRepository(Protocol):
    def get_current(
        self,
        workspace_id: str,
        execution_run_id: str | None = None,
    ) -> ReconciliationRun | None:
        """Return the current immutable result for ``ReconciliationService.current``."""
        ...

    def publish(
        self,
        workspace_id: str,
        report: ReconciliationRun,
        *,
        actor: Actor,
        detail: ReconciliationDetailManifest | None = None,
    ) -> None:
        """Publish the compact result after optional evidence publication succeeds."""
        ...

    def get_detail_manifest(
        self,
        workspace_id: str,
        reconciliation_id: str,
    ) -> ReconciliationDetailManifest | None:
        """Return protected-detail metadata for the current-result read path."""
        ...


class ReconciliationSchemaReader(Protocol):
    def get_odoo_schema_catalog(
        self,
        workspace_id: str,
    ) -> OdooSchemaCatalog | None:
        """Supply numeric precision only when the snapshot did not preserve it."""
        ...


@dataclass(frozen=True, slots=True)
class _PendingIdentityReference:
    model: str
    domain: tuple[tuple[str, str, Any], ...]


class NativeReadbackVerifier:
    """Shared exact native read-back independent of the owning approval lifecycle."""

    def verify_native_plan(self, run: ExecutionRun, plan: ScheduledNativeExecutionPlan,
                           reader: OdooReadbackReader, actor: Actor, *,
                           write_identity: OdooWriteIdentity,
                           write_credential_binding_hash: str) -> ReconciliationRun:
        """Verify the original admitted journal with its exact native reader and identity."""
        _require_matching_write_identity(run, write_identity, write_credential_binding_hash)
        if (plan.semantic_hash != run.snapshot_hash
            or reader.target_hash != run.target_hash
            or reader.scope_hash != execution_api_scope(plan).semantic_hash
            or write_credential_binding_hash != run.write_credential_binding_hash):
            raise WorkspaceError("Native verification is not bound to the original load")
        return self._read_back(run, plan, reader, actor,
            write_identity=write_identity, write_credential_binding_hash=write_credential_binding_hash)

    def _read_back(
        self,
        run: ExecutionRun,
        snapshot: ScheduledNativeExecutionPlan,
        reader: OdooReadbackReader,
        actor: Actor,
        *,
        write_identity: OdooWriteIdentity | None,
        write_credential_binding_hash: str,
        difference_sink: list[ReconciliationFieldDifference] | None = None,
        target_digits: Mapping[tuple[str, str], tuple[int, int]] | None = None,
        protected_values: Mapping[str, Any] | None = None,
        row_ids: frozenset[str] | None = None,
    ) -> ReconciliationRun:
        rows = {
            row.row_id: row
            for row in snapshot.rows
            if row.disposition in {"CREATE", "UPDATE"}
        }
        attempts = {item.row_id: item for item in run.rows}
        if set(rows) != set(attempts):
            raise WorkspaceError("The saved load rows do not match the preview")
        checked_row_ids = row_ids if row_ids is not None else frozenset(rows)
        if not checked_row_ids.issubset(rows):
            raise WorkspaceError("Recovery selected a row outside the preview")
        metadata = {item.dataset: item for item in snapshot.datasets}
        by_source = {
            (row.dataset, portable_key(row.source_identity)): row
            for row in snapshot.rows
        }

        actual_by_row: dict[str, ReadbackRecord] = {}
        resolved_ids: dict[str, int] = {
            item.row_id: item.odoo_id
            for item in run.rows
            if item.odoo_id is not None
        }
        self._read_committed(
            rows, attempts, actual_by_row, reader, checked_row_ids,
        )
        uncertain_matches = self._match_uncertain(
            rows,
            attempts,
            metadata,
            reader,
        )
        for row_id, matches in uncertain_matches.items():
            if len(matches) == 1:
                actual_by_row[row_id] = matches[0]
                resolved_ids[row_id] = matches[0].odoo_id
        external_id_issues = self._external_id_issues(
            rows,
            attempts,
            resolved_ids,
            reader,
            checked_row_ids,
            full_verification=row_ids is None,
        )

        identity_cache = self._preload_reference_ids(
            rows,
            actual_by_row,
            metadata,
            by_source,
            resolved_ids,
            reader,
        )
        outcomes = []
        for dataset in sorted(snapshot.datasets, key=lambda item: item.sequence):
            dataset_rows = sorted(
                (row for row in rows.values() if row.dataset == dataset.dataset),
                key=lambda item: item.source_row,
            )
            for row in dataset_rows:
                if row.row_id not in checked_row_ids:
                    continue
                outcome = self._row_outcome(
                    row,
                    attempts[row.row_id],
                    actual_by_row.get(row.row_id),
                    uncertain_matches.get(row.row_id),
                    metadata,
                    by_source,
                    resolved_ids,
                    identity_cache,
                    protected_values=protected_values,
                    difference_sink=difference_sink,
                    target_digits=target_digits or {},
                )
                issue = external_id_issues.get(row.row_id)
                if (
                    issue is not None
                    and outcome.status is ReconciliationRowStatus.VERIFIED
                ):
                    outcome = replace(
                        outcome,
                        status=ReconciliationRowStatus.DIFFERENT,
                        differing_fields=("External ID",),
                        message=issue,
                    )
                elif (
                    issue is not None
                    and outcome.status is ReconciliationRowStatus.NOT_APPLIED
                ):
                    outcome = replace(
                        outcome,
                        status=ReconciliationRowStatus.OUTCOME_UNKNOWN,
                        message=issue,
                        retry_safe=False,
                    )
                outcomes.append(outcome)

        outcome_rows = tuple(outcomes)
        status = (
            ReconciliationRunStatus.OUTCOME_UNKNOWN
            if any(
                item.status is ReconciliationRowStatus.OUTCOME_UNKNOWN
                for item in outcome_rows
            )
            else (
                ReconciliationRunStatus.FALLOUT
                if any(
                    item.status is not ReconciliationRowStatus.VERIFIED
                    for item in outcome_rows
                )
                else ReconciliationRunStatus.VERIFIED
            )
        )
        return ReconciliationRun(
            reconciliation_id=str(uuid4()),
            workspace_id=run.workspace_id,
            execution_run_id=run.run_id,
            snapshot_hash=run.snapshot_hash,
            target_hash=run.target_hash,
            target_database=run.target_database,
            status=status,
            verified_at=datetime.now(UTC),
            verified_by=actor.identity.display_name,
            unchanged_count=sum(row.disposition == "UNCHANGED" for row in snapshot.rows),
            rows=outcome_rows,
            readback_scope=(
                "RECOVERY_TARGETED" if row_ids is not None else "FULL"
            ),
            verification_credential_binding_hash=(
                write_credential_binding_hash
            ),
            verification_principal_hash=(
                write_identity.principal_hash
                if write_identity is not None
                else ""
            ),
            verification_permission_hash=(
                write_identity.permission_hash
                if write_identity is not None
                else ""
            ),
            verification_context_hash=(
                write_identity.context_hash
                if write_identity is not None
                else ""
            ),
        )

    @staticmethod
    def _read_committed(
        rows: Mapping[str, ExecutionRow],
        attempts: Mapping[str, ExecutionRowAttempt],
        actual_by_row: dict[str, ReadbackRecord],
        reader: OdooReadbackReader,
        checked_row_ids: frozenset[str],
    ) -> None:
        by_scope: dict[tuple[str, tuple[str, ...]], list[ExecutionRow]] = {}
        seen_ids: dict[str, set[int]] = {}
        for row_id, attempt in attempts.items():
            if (
                attempt.status is ExecutionRowStatus.COMMITTED
                and attempt.odoo_id is None
            ):
                raise WorkspaceError("A committed load row has no Odoo record")
            if attempt.odoo_id is not None:
                model_ids = seen_ids.setdefault(attempt.target_model, set())
                if attempt.odoo_id in model_ids:
                    raise WorkspaceError("Load rows refer to the same Odoo record")
                model_ids.add(attempt.odoo_id)
                if row_id not in checked_row_ids or attempt.status in _UNWRITTEN:
                    continue
                row = rows[row_id]
                fields = tuple(
                    sorted(
                        intent.field
                        for intent in row.fields
                        if intent.action != "OMIT"
                    )
                )
                by_scope.setdefault((attempt.target_model, fields), []).append(row)
        for (model, fields), model_rows in by_scope.items():
            identifiers = {
                attempts[row.row_id].odoo_id: row.row_id for row in model_rows
            }
            ids = tuple(identifier for identifier in identifiers if identifier)
            for start in range(0, len(ids), MAX_READBACK_RECORD_IDS):
                records = reader.read_ids(
                    model,
                    ids[start : start + MAX_READBACK_RECORD_IDS],
                    fields,
                )
                for record in records:
                    row_id = identifiers.get(record.odoo_id)
                    if row_id is not None:
                        actual_by_row[row_id] = record

    @staticmethod
    def _match_uncertain(
        rows: Mapping[str, ExecutionRow],
        attempts: Mapping[str, ExecutionRowAttempt],
        metadata: Mapping[str, ExecutionDataset],
        reader: OdooReadbackReader,
    ) -> dict[str, tuple[ReadbackRecord, ...]]:
        # An interrupted create may use relational identity components (for
        # example, a BOM line identified by product within one BOM). Resolve
        # those components to exact Odoo IDs before looking for the line.
        nested = readback_identity_lookup(rows.values(), metadata, reader)
        receipt_ids: dict[tuple[str, str, str], set[int]] = {}
        by_source = {
            (row.dataset, portable_key(row.source_identity)): row
            for row in rows.values()
        }
        for row_id, row in rows.items():
            identifier = attempts[row_id].odoo_id
            if identifier is not None:
                receipt_ids.setdefault(
                    (
                        row.target_model,
                        portable_key(row.business_identity),
                        portable_key(row.business_scope),
                    ),
                    set(),
                ).add(identifier)

        pending: dict[str, list[tuple[str, Any]]] = {}
        reference_lookups: dict[str, set[_PendingIdentityReference]] = {}
        for row_id, attempt in attempts.items():
            if (
                attempt.status
                not in {
                    ExecutionRowStatus.OUTCOME_UNKNOWN,
                    ExecutionRowStatus.IN_FLIGHT,
                }
                or attempt.odoo_id is not None
            ):
                continue
            row = rows[row_id]
            dataset = metadata[row.dataset]
            if (
                len(dataset.identity_fields) != len(row.business_identity)
                or len(dataset.scope_fields) != len(row.business_scope)
            ):
                raise WorkspaceError("The Odoo business-key shape is incomplete")
            components = []
            for field, value in zip(
                (*dataset.identity_fields, *dataset.scope_fields),
                (*row.business_identity, *row.business_scope),
                strict=True,
            ):
                if not isinstance(value, BusinessReference | LogicalReference):
                    components.append((field, value))
                    continue
                intent = next(
                    (
                        item for item in row.fields
                        if item.field == field and item.kind == "relation"
                    ),
                    None,
                )
                if intent is None:
                    raise WorkspaceError(
                        "A relational load identity has no reviewed lookup field"
                    )
                if (
                    isinstance(value, LogicalReference)
                    and value.origin == "incoming"
                ):
                    referenced = by_source.get(
                        (value.dataset or "", portable_key(value.key))
                    )
                    identifier = (
                        attempts[referenced.row_id].odoo_id
                        if referenced is not None and referenced.row_id in attempts
                        else None
                    )
                    if identifier is None:
                        raise WorkspaceError(
                            "A related Odoo record has no saved load receipt"
                        )
                    components.append((field, identifier))
                    continue
                if value.model is not None and value.model != intent.related_model:
                    raise WorkspaceError(
                        "A relational load identity targets another Odoo model"
                    )
                receipt_key = (
                    intent.related_model,
                    portable_key(value.key),
                    portable_key(value.scope),
                )
                identifiers = receipt_ids.get(receipt_key, set())
                if len(identifiers) > 1:
                    raise WorkspaceError(
                        "A related Odoo business key matches several saved records"
                    )
                if identifiers:
                    components.append((field, next(iter(identifiers))))
                    continue
                reference = _PendingIdentityReference(
                    intent.related_model,
                    identity_domain(
                        intent.related_identity_fields,
                        value.key,
                        intent.related_scope_fields,
                        value.scope,
                    ),
                )
                reference_lookups.setdefault(reference.model, set()).add(reference)
                components.append((field, reference))
            pending[row_id] = components

        reference_ids: dict[_PendingIdentityReference, int] = {}
        for model, references in reference_lookups.items():
            ordered = sorted(references, key=lambda item: repr(item.domain))
            for start in range(0, len(ordered), MAX_READBACK_LOOKUPS):
                batch = ordered[start : start + MAX_READBACK_LOOKUPS]
                results = reader.find_records_many(
                    model,
                    tuple(ReadbackLookup(domain=domain) for domain in nested.translate(
                        model, tuple(item.domain for item in batch))),
                )
                if len(results) != len(batch):
                    raise WorkspaceError(
                        "Odoo verification returned incomplete related key results"
                    )
                for reference, matches in zip(batch, results, strict=True):
                    if len(matches) != 1:
                        raise WorkspaceError(
                            "A related Odoo business key no longer matches one record"
                        )
                    reference_ids[reference] = matches[0].odoo_id

        by_model: dict[str, list[tuple[str, ReadbackLookup]]] = {}
        for row_id, components in pending.items():
            row = rows[row_id]
            dataset = metadata[row.dataset]
            values = tuple(
                reference_ids[value]
                if isinstance(value, _PendingIdentityReference)
                else value
                for _field, value in components
            )
            domain = identity_domain(
                dataset.identity_fields,
                values[:len(dataset.identity_fields)],
                dataset.scope_fields,
                values[len(dataset.identity_fields):],
            )
            fields = tuple(
                intent.field for intent in row.fields if intent.action != "OMIT"
            )
            by_model.setdefault(row.target_model, []).append(
                (
                    row_id,
                    ReadbackLookup(domain=domain, fields=fields),
                )
            )
        matches = {}
        for model, model_lookups in by_model.items():
            for start in range(0, len(model_lookups), MAX_READBACK_LOOKUPS):
                batch = model_lookups[start : start + MAX_READBACK_LOOKUPS]
                results = reader.find_records_many(
                    model,
                    tuple(lookup for _row_id, lookup in batch),
                )
                if len(results) != len(batch):
                    raise WorkspaceError(
                        "Odoo verification returned incomplete key results"
                    )
                for (row_id, _lookup), row_matches in zip(
                    batch,
                    results,
                    strict=True,
                ):
                    matches[row_id] = row_matches
        return matches

    def _preload_reference_ids(
        self,
        rows: Mapping[str, ExecutionRow],
        actual_by_row: Mapping[str, ReadbackRecord],
        metadata: Mapping[str, ExecutionDataset],
        by_source: Mapping[tuple[str, str], ExecutionRow],
        resolved_ids: Mapping[str, int],
        reader: OdooReadbackReader,
    ) -> dict[tuple[str, tuple[tuple[str, str, Any], ...]], tuple[int, ...]]:
        """Resolve every relationship key in bounded model batches."""

        nested = readback_identity_lookup(by_source.values(), metadata, reader)
        requested: dict[
            str,
            dict[tuple[tuple[str, str, Any], ...], ReadbackLookup],
        ] = {}
        for row_id, row in rows.items():
            if row_id not in actual_by_row:
                continue
            for intent in row.fields:
                if intent.kind == "scalar" or intent.action != "SET_VALUE":
                    continue
                values = intent.value if isinstance(intent.value, tuple) else (
                    intent.value,
                )
                for value in values:
                    try:
                        lookup = self._reference_lookup(
                            value,
                            intent,
                            metadata,
                            by_source,
                            resolved_ids,
                        )
                    except WorkspaceError:
                        continue
                    if lookup is None:
                        continue
                    model, domain = lookup
                    requested.setdefault(model, {})[domain] = ReadbackLookup(
                        domain=domain
                    )

        cache: dict[
            tuple[str, tuple[tuple[str, str, Any], ...]],
            tuple[int, ...],
        ] = {}
        for model, lookups_by_domain in requested.items():
            items = tuple(lookups_by_domain.items())
            for start in range(0, len(items), MAX_READBACK_LOOKUPS):
                batch = items[start : start + MAX_READBACK_LOOKUPS]
                results = reader.find_records_many(
                    model,
                    tuple(ReadbackLookup(domain=domain, fields=lookup.fields)
                          for (_original, lookup), domain in zip(batch, nested.translate(
                              model, tuple(lookup.domain for _original, lookup in batch)), strict=True)),
                )
                if len(results) != len(batch):
                    raise WorkspaceError(
                        "Odoo verification returned incomplete key results"
                    )
                for (domain, _lookup), matches in zip(
                    batch,
                    results,
                    strict=True,
                ):
                    cache[(model, domain)] = tuple(
                        match.odoo_id for match in matches
                    )
        return cache

    @staticmethod
    def _reference_lookup(
        value: object,
        intent: FieldIntent,
        metadata: Mapping[str, ExecutionDataset],
        by_source: Mapping[tuple[str, str], ExecutionRow],
        resolved_ids: Mapping[str, int],
    ) -> tuple[str, tuple[tuple[str, str, Any], ...]] | None:
        if isinstance(value, LogicalReference) and value.origin == "incoming":
            if value.dataset is None:
                raise WorkspaceError("An incoming relationship is incomplete")
            related = by_source.get((value.dataset, portable_key(value.key)))
            if related is None:
                raise WorkspaceError("A related prepared row could not be found")
            if related.row_id in resolved_ids:
                return None
            dataset = metadata[related.dataset]
            return (
                related.target_model,
                identity_domain(
                    dataset.identity_fields,
                    related.business_identity,
                    dataset.scope_fields,
                    related.business_scope,
                ),
            )
        if isinstance(value, BusinessReference | LogicalReference):
            return (
                intent.related_model,
                identity_domain(
                    intent.related_identity_fields,
                    value.key,
                    intent.related_scope_fields,
                    value.scope,
                ),
            )
        raise WorkspaceError("A relationship is not expressed by a business key")

    @staticmethod
    def _external_id_issues(
        rows: Mapping[str, ExecutionRow],
        attempts: Mapping[str, ExecutionRowAttempt],
        resolved_ids: Mapping[str, int],
        reader: OdooReadbackReader,
        checked_row_ids: frozenset[str],
        *,
        full_verification: bool,
    ) -> dict[str, str]:
        if not reader.imports_external_ids:
            return {}

        expected: dict[str, tuple[str, str, int | None]] = {}
        for row_id, row in rows.items():
            if row_id not in checked_row_ids:
                continue
            attempt = attempts[row_id]
            resolved_id = resolved_ids.get(row_id)
            if (
                row.disposition == "CREATE"
                and attempt.status
                in {
                    ExecutionRowStatus.COMMITTED,
                    ExecutionRowStatus.PARTIALLY_APPLIED,
                    ExecutionRowStatus.OUTCOME_UNKNOWN,
                    ExecutionRowStatus.IN_FLIGHT,
                }
                and (
                    full_verification
                    or attempt.status
                    in {
                        ExecutionRowStatus.OUTCOME_UNKNOWN,
                        ExecutionRowStatus.IN_FLIGHT,
                    }
                )
                and (
                    resolved_id is not None
                    or attempt.status in {
                        ExecutionRowStatus.OUTCOME_UNKNOWN,
                        ExecutionRowStatus.IN_FLIGHT,
                    }
                )
            ):
                expected[row.proposed_external_id] = (
                    row_id,
                    row.target_model,
                    resolved_id,
                )

        bindings = {}
        external_ids = tuple(expected)
        for start in range(0, len(external_ids), MAX_READBACK_EXTERNAL_IDS):
            for binding in reader.read_external_ids(
                external_ids[start : start + MAX_READBACK_EXTERNAL_IDS]
            ):
                bindings[binding.external_id] = binding

        issues = {}
        for external_id, (row_id, model, odoo_id) in expected.items():
            binding = bindings.get(external_id)
            if binding is None and odoo_id is not None:
                issues[row_id] = (
                    "Odoo matches the load preview, but its expected External ID "
                    "is missing"
                )
            elif binding is not None and odoo_id is None:
                issues[row_id] = (
                    "The interrupted create has an External ID but no matching "
                    "business key; its outcome remains uncertain"
                )
            elif binding is not None and (
                binding.model != model or binding.odoo_id != odoo_id
            ):
                issues[row_id] = (
                    "Odoo matches the load preview, but its External ID points "
                    "to another model or record"
                )
        return issues

    def _row_outcome(
        self,
        row: ExecutionRow,
        attempt: ExecutionRowAttempt,
        actual: ReadbackRecord | None,
        uncertain_matches: tuple[ReadbackRecord, ...] | None,
        metadata: Mapping[str, ExecutionDataset],
        by_source: Mapping[tuple[str, str], ExecutionRow],
        resolved_ids: Mapping[str, int],
        identity_cache: dict[
            tuple[str, tuple[tuple[str, str, Any], ...]],
            tuple[int, ...],
        ],
        *,
        protected_values: Mapping[str, Any] | None = None,
        difference_sink: list[ReconciliationFieldDifference] | None = None,
        target_digits: Mapping[tuple[str, str], tuple[int, int]] | None = None,
    ) -> ReconciliationRow:
        common = {
            "row_id": row.row_id,
            "dataset": row.dataset,
            "source_row": row.source_row,
            "target_model": row.target_model,
            "operation": row.disposition,
            "execution_status": attempt.status.value,
            "odoo_id": actual.odoo_id if actual is not None else attempt.odoo_id,
        }
        if attempt.status in {
            ExecutionRowStatus.PLANNED,
            ExecutionRowStatus.RETRY_READY,
        }:
            return ReconciliationRow(
                **common,
                status=ReconciliationRowStatus.NOT_WRITTEN,
                message="This row was not reached before the load stopped",
            )
        if attempt.status in _UNWRITTEN:
            return ReconciliationRow(
                **common,
                status=ReconciliationRowStatus.NOT_WRITTEN,
                message=attempt.safe_error or (
                    "Odoo rejected this write"
                    if attempt.status is ExecutionRowStatus.FAILED
                    else "Odoo did not receive this row"
                ),
            )
        if (
            attempt.status
            in {
                ExecutionRowStatus.OUTCOME_UNKNOWN,
                ExecutionRowStatus.IN_FLIGHT,
            }
            and actual is None
            and attempt.odoo_id is None
        ):
            if uncertain_matches is not None and len(uncertain_matches) > 1:
                message = "The business key now matches more than one Odoo record"
            elif row.disposition == "CREATE":
                return ReconciliationRow(
                    **common,
                    status=ReconciliationRowStatus.NOT_APPLIED,
                    message=(
                        "No matching Odoo record was found. A fresh comparison "
                        "may safely plan it again."
                    ),
                    retry_safe=True,
                )
            else:
                message = "The uncertain update could not be matched in Odoo"
            return ReconciliationRow(
                **common,
                status=ReconciliationRowStatus.OUTCOME_UNKNOWN,
                message=message,
            )
        if actual is None:
            return ReconciliationRow(
                **common,
                status=ReconciliationRowStatus.MISSING,
                message="Odoo accepted the write but the record is now missing",
            )

        differing = []
        row_differences: list[ReconciliationFieldDifference] = []
        try:
            field_types = dict(metadata[row.dataset].field_types)
            for intent in row.fields:
                if intent.action == "OMIT":
                    continue
                field_type = field_types.get(intent.field, "")
                expected = self._expected_value(
                    intent,
                    metadata,
                    by_source,
                    resolved_ids,
                    identity_cache,
                    protected_values=protected_values,
                )
                actual_value = actual.values[intent.field]
                if intent.kind != "scalar" and intent.action in {
                    "SET_NULL", "SET_VALUE", "SET_PROTECTED", "EXPECT_PROTECTED"
                }:
                    if field_type in {"many2many", "one2many"} or isinstance(
                        expected, tuple
                    ):
                        actual_value = _many2many_ids(actual_value)
                        if expected is None:
                            expected = ()
                    else:
                        actual_value = _many2one_id(actual_value)
                if not (
                    _values_equal(expected, actual_value, field_type=field_type)
                    or matches_default_contact_website(
                        row.target_model, intent.field, expected, actual_value
                    )
                ):
                    differing.append(intent.field)
                    if difference_sink is not None:
                        digits = (target_digits or {}).get(
                            (row.dataset, intent.field)
                        )
                        row_differences.append(
                            ReconciliationFieldDifference(
                                row_id=row.row_id,
                                dataset=row.dataset,
                                source_row=row.source_row,
                                source_trace_id=row.source_trace_id,
                                target_model=row.target_model,
                                operation=row.disposition,
                                odoo_id=actual.odoo_id,
                                field=intent.field,
                                expected_value=(
                                    "[protected]"
                                    if intent.protected_value_hash
                                    else expected
                                ),
                                observed_value=(
                                    "[protected]"
                                    if intent.protected_value_hash
                                    else actual_value
                                ),
                                field_type=field_type,
                                target_digits=digits,
                                reason_code=_difference_reason(
                                    expected,
                                    actual_value,
                                    field_type=field_types.get(intent.field, ""),
                                    target_digits=digits,
                                ),
                            )
                        )
        except (KeyError, WorkspaceError) as error:
            return ReconciliationRow(
                **common,
                status=ReconciliationRowStatus.OUTCOME_UNKNOWN,
                message=str(error),
            )
        if differing:
            if difference_sink is not None:
                difference_sink.extend(row_differences)
            return ReconciliationRow(
                **common,
                status=ReconciliationRowStatus.DIFFERENT,
                differing_fields=tuple(sorted(differing)),
                message="Odoo differs from the confirmed load preview",
            )
        return ReconciliationRow(
            **common,
            status=ReconciliationRowStatus.VERIFIED,
            message=(
                "The interrupted response was resolved by read-back"
                if attempt.status
                in {
                    ExecutionRowStatus.OUTCOME_UNKNOWN,
                    ExecutionRowStatus.IN_FLIGHT,
                }
                else "Odoo matches the confirmed load preview"
            ),
        )

    def _expected_value(
        self,
        intent: FieldIntent,
        metadata: Mapping[str, ExecutionDataset],
        by_source: Mapping[tuple[str, str], ExecutionRow],
        resolved_ids: Mapping[str, int],
        identity_cache: dict[
            tuple[str, tuple[tuple[str, str, Any], ...]],
            tuple[int, ...],
        ],
        *,
        protected_values: Mapping[str, Any] | None = None,
    ) -> Any:
        if intent.action == "SET_NULL":
            return None
        if intent.action in {"SET_PROTECTED", "EXPECT_PROTECTED"}:
            if (
                protected_values is None
                or intent.protected_value_hash not in protected_values
            ):
                raise WorkspaceError(
                    f"Protected expectation is unavailable for {intent.field}"
                )
            return protected_values[intent.protected_value_hash]
        if intent.kind == "scalar":
            return intent.value
        value = intent.value
        values = value if isinstance(value, tuple) else (value,)
        identifiers = tuple(
            self._expected_reference_id(
                item,
                intent,
                metadata,
                by_source,
                resolved_ids,
                identity_cache,
            )
            for item in values
        )
        bindings = intent.target_binding_hashes
        if bindings and (
            len(bindings) != len(identifiers)
            or any(
                binding and target_record_binding_hash(intent.related_model, identifier) != binding
                for binding, identifier in zip(bindings, identifiers, strict=True)
            )
        ):
            raise WorkspaceError("A related Odoo business key now targets a different record; compare again")
        if isinstance(value, tuple):
            return () if intent.relation_operation == "remove" else tuple(
                sorted(set(identifiers))
            )
        return identifiers[0]

    def _expected_reference_id(
        self,
        value: object,
        intent: FieldIntent,
        metadata: Mapping[str, ExecutionDataset],
        by_source: Mapping[tuple[str, str], ExecutionRow],
        resolved_ids: Mapping[str, int],
        identity_cache: dict[
            tuple[str, tuple[tuple[str, str, Any], ...]],
            tuple[int, ...],
        ],
    ) -> int:
        if isinstance(value, LogicalReference) and value.origin == "incoming":
            if value.dataset is None:
                raise WorkspaceError("An incoming relationship is incomplete")
            related = by_source.get((value.dataset, portable_key(value.key)))
            if related is None:
                raise WorkspaceError("A related prepared row could not be found")
            if related.row_id in resolved_ids:
                return resolved_ids[related.row_id]
            dataset = metadata[related.dataset]
            domain = identity_domain(
                dataset.identity_fields,
                related.business_identity,
                dataset.scope_fields,
                related.business_scope,
            )
            return self._find_unique(
                related.target_model,
                domain,
                identity_cache,
            )
        if isinstance(value, BusinessReference | LogicalReference):
            domain = identity_domain(
                intent.related_identity_fields,
                value.key,
                intent.related_scope_fields,
                value.scope,
            )
            return self._find_unique(
                intent.related_model,
                domain,
                identity_cache,
            )
        raise WorkspaceError("A relationship is not expressed by a business key")

    @staticmethod
    def _find_unique(
        model: str,
        domain: tuple[tuple[str, str, Any], ...],
        cache: dict[
            tuple[str, tuple[tuple[str, str, Any], ...]],
            tuple[int, ...],
        ],
    ) -> int:
        cache_key = (model, domain)
        identifiers = cache.get(cache_key)
        if identifiers is None:
            raise WorkspaceError(
                "A related Odoo business key could not be checked"
            )
        if not identifiers:
            raise WorkspaceError(
                "A related Odoo business key no longer matches any record"
            )
        if len(identifiers) > 1:
            raise WorkspaceError(
                "A related Odoo business key now matches more than one record"
            )
        return next(iter(identifiers))



@dataclass(slots=True)
class ReconciliationService(NativeReadbackVerifier):
    """Bind a bounded read-back result to one immutable execution journal.

    The service reads only the identifiers and fields frozen by the reviewed
    execution snapshot.  Final verification may publish compact browser-safe
    evidence and a protected difference artifact, but recovery assessment
    returns an ephemeral report for the execution service to use.
    """

    preflight: ExecutionSnapshotRepository
    execution: ReconciliationExecutionRepository
    results: ReconciliationResultRepository
    authorization: WorkspaceAuthorizationPolicy
    database_admission: Callable[[str, Actor], None]
    evidence: ReconciliationEvidenceService | None = None
    schemas: ReconciliationSchemaReader | None = None
    local_operation: LocalOperation = direct_local_operation

    def current(self, workspace_id: str) -> ReconciliationRun | None:
        """Return the latest published result for the current execution run."""

        run = self.execution.get_current_run(workspace_id)
        if run is None:
            return None
        return self.results.get_current(workspace_id, run.run_id)

    def _current_admitted_run(
        self, workspace_id: str, expected_execution_run_id: str, actor: Actor,
        *, message: str,
    ) -> ExecutionRun:
        """Read the exact current journal once inside the caller's local phase."""
        self.authorization.require(
            actor, Capability.EXPORT_PLAN_EXECUTE, workspace_id=workspace_id,
        )
        self.database_admission(workspace_id, actor)
        run = self.execution.get_current_run(workspace_id)
        if (
            run is None
            or run.workspace_id != workspace_id
            or run.run_id != expected_execution_run_id
        ):
            raise WorkspaceError(message)
        return run

    def reconcile(
        self,
        workspace_id: str,
        *,
        expected_execution_run_id: str,
        reader: OdooReadbackReader,
        actor: Actor,
        write_identity: OdooWriteIdentity | None = None,
        write_credential_binding_hash: str = "",
        protected_values: Mapping[str, Any] | None = None,
        refresh: bool = False,
    ) -> ReconciliationRun:
        """Verify one completed run and publish a replacement result when needed.

        The run, reviewed snapshot, write identity, target, and reader scope
        must still agree.  A normal call reuses an existing result; ``refresh``
        deliberately creates a new immutable re-verification instead.
        """

        def admit():
            run = self._current_admitted_run(
                workspace_id, expected_execution_run_id, actor,
                message="The saved load outcome is no longer current",
            )
            _require_matching_write_identity(
                run, write_identity, write_credential_binding_hash,
            )
            existing = self.results.get_current(workspace_id, run.run_id)
            if existing is not None and not refresh:
                self.database_admission(workspace_id, actor)
                return run, existing, None, {}
            if run.status is ExecutionRunStatus.RUNNING or run.planned_count:
                raise WorkspaceError("The Odoo load is not finished yet")
            snapshot = self.preflight.execution_snapshot(workspace_id, run.preflight_run_id)
            if (
                snapshot.semantic_hash != run.snapshot_hash
                or snapshot.root_hash != run.snapshot_root_hash
                or snapshot.target_hash != run.target_hash
                or snapshot.target_database != run.target_database
                or reader.target_hash != run.target_hash
            ):
                raise WorkspaceError("The verification connection or preview changed")
            if reader.scope_hash != execution_api_scope(snapshot).semantic_hash:
                raise WorkspaceError(
                    "Verification is not bound to this reviewed load preview"
                )
            return run, None, snapshot, self._target_digits(workspace_id, snapshot)

        run, existing, snapshot, target_digits = self.local_operation(admit)
        if existing is not None:
            return existing
        if snapshot is None:
            raise WorkspaceError("The verification preview is unavailable")
        differences: list[ReconciliationFieldDifference] = []
        report = self._read_back(
            run,
            snapshot,
            reader,
            actor,
            write_identity=write_identity,
            write_credential_binding_hash=write_credential_binding_hash,
            difference_sink=differences,
            target_digits=target_digits,
            protected_values=protected_values,
        )
        # Exercise the portable contract before it reaches durable storage.
        report = ReconciliationRun.from_json(report.to_json())
        candidate = None
        evidence = self.evidence
        if evidence is not None:
            detail = ReconciliationDetailArtifact(
                reconciliation_id=report.reconciliation_id,
                workspace_id=report.workspace_id,
                execution_run_id=report.execution_run_id,
                snapshot_hash=report.snapshot_hash,
                target_hash=report.target_hash,
                differences=tuple(
                    sorted(
                        differences,
                        key=lambda item: (
                            item.dataset,
                            item.source_row,
                            item.field,
                            item.row_id,
                        ),
                    )
                ),
            )
            detail = ReconciliationDetailArtifact.from_json(detail.to_json())
            def prepare_evidence():
                self.database_admission(workspace_id, actor)
                prepared = evidence.prepare(report, detail, actor=actor)
                self.database_admission(workspace_id, actor)
                return prepared

            candidate = self.local_operation(prepare_evidence)
            evidence.publish(report, candidate)
        try:
            def publish_result():
                self.database_admission(workspace_id, actor)
                if candidate is None:
                    self.results.publish(workspace_id, report, actor=actor)
                else:
                    self.results.publish(
                        workspace_id, report, actor=actor, detail=candidate.manifest,
                    )

            self.local_operation(publish_result)
        except Exception:
            # The protected detail file has no current-pointer meaning until
            # its matching compact result is durable, so compensate on failure.
            if candidate is not None and evidence is not None:
                try:
                    evidence.delete(report)
                except Exception:
                    logging.getLogger(__name__).exception(
                        "Could not remove incomplete reconciliation evidence"
                    )
            raise
        return report

    def reverify(
        self,
        workspace_id: str,
        *,
        expected_execution_run_id: str,
        reader: OdooReadbackReader,
        actor: Actor,
        write_identity: OdooWriteIdentity | None = None,
        write_credential_binding_hash: str = "",
        protected_values: Mapping[str, Any] | None = None,
    ) -> ReconciliationRun:
        """Append a fresh read-only verification for one completed load."""

        return self.reconcile(
            workspace_id,
            expected_execution_run_id=expected_execution_run_id,
            reader=reader,
            actor=actor,
            write_identity=write_identity,
            write_credential_binding_hash=write_credential_binding_hash,
            protected_values=protected_values,
            refresh=True,
        )

    def current_detail(
        self,
        workspace_id: str,
        *,
        actor: Actor,
    ) -> ReconciliationDetailArtifact | None:
        """Open protected difference details only for the current published run."""

        report = self.current(workspace_id)
        return self.detail_for(report, actor=actor) if report is not None else None

    def detail_for(
        self, report: ReconciliationRun, *, actor: Actor,
    ) -> ReconciliationDetailArtifact | None:
        """Open only the protected evidence bound to this immutable attempt."""

        if self.evidence is None:
            return None
        manifest = self.results.get_detail_manifest(
            report.workspace_id, report.reconciliation_id,
        )
        if manifest is None:
            return None
        return self.evidence.open(report, manifest, actor=actor)

    def _target_digits(
        self,
        workspace_id: str,
        snapshot: ExecutionSnapshot,
    ) -> dict[tuple[str, str], tuple[int, int]]:
        result = {
            (dataset.dataset, field): digits
            for dataset in snapshot.datasets
            for field, digits in getattr(dataset, "field_digits", ())
        }
        if result or self.schemas is None:
            return result
        catalog = self.schemas.get_odoo_schema_catalog(workspace_id)
        if catalog is None or (
            catalog.connection_target_hash != snapshot.target_hash
            or catalog.database != snapshot.target_database
        ):
            return result
        by_model = {model.name: model for model in catalog.models}
        for dataset in snapshot.datasets:
            model = by_model.get(dataset.target_model)
            if model is None:
                continue
            for field in model.fields:
                if field.digits is not None:
                    result[(dataset.dataset, field.name)] = field.digits
        return result

    def assess_recovery(
        self,
        workspace_id: str,
        *,
        expected_execution_run_id: str,
        reader: OdooReadbackReader,
        actor: Actor,
        write_identity: OdooWriteIdentity | None = None,
        write_credential_binding_hash: str = "",
        protected_values: Mapping[str, Any] | None = None,
        targeted: bool = False,
    ) -> ReconciliationRun:
        """Read an interrupted run without publishing final reconciliation.

        The returned report is intentionally ephemeral.  ``ExecutionService``
        alone binds it to a journal before a safe retry can begin.
        """

        def admit():
            run = self._current_admitted_run(
                workspace_id, expected_execution_run_id, actor,
                message="The interrupted Odoo load is no longer current",
            )
            if run.status is not ExecutionRunStatus.RUNNING:
                raise WorkspaceError("The interrupted Odoo load is no longer current")
            _require_matching_write_identity(
                run, write_identity, write_credential_binding_hash,
            )
            snapshot = self.preflight.execution_snapshot(workspace_id, run.preflight_run_id)
            if (
                snapshot.semantic_hash != run.snapshot_hash
                or snapshot.root_hash != run.snapshot_root_hash
                or snapshot.target_hash != run.target_hash
                or snapshot.target_database != run.target_database
                or reader.target_hash != run.target_hash
                or reader.scope_hash != execution_api_scope(snapshot).semantic_hash
            ):
                raise WorkspaceError("The recovery connection or preview changed")
            return run, snapshot

        run, snapshot = self.local_operation(admit)
        report = self._read_back(
            run,
            snapshot,
            reader,
            actor,
            write_identity=write_identity,
            write_credential_binding_hash=write_credential_binding_hash,
            protected_values=protected_values,
            row_ids=(
                targeted_recovery_row_ids(snapshot, run)
                if targeted else None
            ),
        )
        result = ReconciliationRun.from_json(report.to_json())
        self.local_operation(lambda: self.database_admission(workspace_id, actor))
        return result


def _require_matching_write_identity(
    run: ExecutionRun,
    identity: OdooWriteIdentity | None,
    credential_binding_hash: str,
) -> None:
    """Reject read-back under a changed execution principal or context."""

    expected = (
        run.write_principal_hash,
        run.write_permission_hash,
        run.write_context_hash,
    )
    if not any(expected):
        return
    if identity is None:
        raise WorkspaceError(
            "Re-probe the approved write principal before verification"
        )
    actual = (
        identity.principal_hash,
        identity.permission_hash,
        identity.context_hash,
    )
    if actual != expected or identity.target_hash != run.target_hash:
        raise WorkspaceError(
            "The write principal, permission, or context changed after execution"
        )
    if not _SHA256.fullmatch(credential_binding_hash):
        raise WorkspaceError(
            "The verification principal has no credential-generation binding"
        )


def _many2one_id(value: Any) -> int | None:
    if value is None or value is False:
        return None
    if type(value) is int and value > 0:
        return value
    if isinstance(value, (tuple, list)) and value and type(value[0]) is int:
        return int(value[0])
    return None


def _many2many_ids(value: Any) -> tuple[int, ...]:
    if value is None or value is False:
        return ()
    if not isinstance(value, (tuple, list)) or any(
        type(item) is not int or item <= 0 for item in value
    ):
        raise WorkspaceError("Odoo returned an invalid many-to-many value")
    return tuple(sorted(set(value)))


def _values_equal(
    expected: Any,
    actual: Any,
    *,
    field_type: str = "",
) -> bool:
    if expected is None:
        return actual is None or actual is False or actual == ""
    if expected == "" and actual is False:
        return True
    if field_type == "html":
        return odoo_html_values_equal(expected, actual)
    if type(expected) is bool:
        return actual is expected
    if isinstance(expected, datetime):
        try:
            actual_datetime = (
                actual if isinstance(actual, datetime) else datetime.fromisoformat(str(actual))
            )
        except (TypeError, ValueError):
            return False
        return _utc_naive(expected) == _utc_naive(actual_datetime)
    if isinstance(expected, date):
        try:
            actual_date = actual if isinstance(actual, date) else date.fromisoformat(str(actual))
        except (TypeError, ValueError):
            return False
        return expected == actual_date
    if isinstance(expected, (Decimal, int, float)) and type(expected) is not bool:
        try:
            return Decimal(str(expected)) == Decimal(str(actual))
        except (InvalidOperation, ValueError):
            return False
    return expected == actual


def _difference_reason(
    expected: Any,
    actual: Any,
    *,
    field_type: str,
    target_digits: tuple[int, int] | None,
) -> str:
    if field_type == "html":
        return "HTML_CONTENT_DIFFERENT"
    if target_digits is not None and field_type in {"float", "monetary"}:
        try:
            expected_decimal = Decimal(str(expected))
            quantum = Decimal(1).scaleb(-target_digits[1])
            if expected_decimal.quantize(quantum) != expected_decimal:
                return "TARGET_NUMERIC_PRECISION_LOSS"
        except (InvalidOperation, TypeError, ValueError):
            pass
    del actual
    return "VALUE_DIFFERENT"


def _utc_naive(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)
