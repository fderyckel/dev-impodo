"""Publish all reviewed company model candidates under one immutable draft pointer."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from contextlib import ExitStack
from dataclasses import dataclass
from itertools import batched, zip_longest
from typing import Protocol
from uuid import uuid4

from impodo.application.data_version.company_scoped_capture import (
    CompanyScopedCaptureGateway,
    CompanyScopedCaptureService,
)
from impodo.application.data_version.odoo_company_scope import (
    DataVersionOdooCompanyScopeService,
)
from impodo.application.data_version.source_packages import (
    DataVersionSourcePackage,
    SourcePackageDataset,
    source_column_contract_hash,
)
from impodo.application.data_version.source_snapshots import (
    SourceSnapshotCandidateWriter,
)
from impodo.application.shared.artifacts import DataVersionSourceArtifactStore
from impodo.domain.odoo.company_capture_manifest import (
    COMPANY_CAPTURE_INTERNAL_ANCHOR,
    COMPANY_CAPTURE_MANIFEST_KEY,
    CompanyCaptureFact,
    CompanyCapturePageReference,
    CompanyCaptureSchemaReference,
    OdooCompanyCaptureManifest,
    company_capture_columns,
    company_capture_set_hash,
)
from impodo.domain.odoo.company_capture_schema import CompanyCaptureModelSchema
from impodo.domain.odoo.company_scoped_capture import (
    OdooCapturedCompanyRecord,
    OdooCompanyScopedCapturePlan,
)
from impodo.domain.odoo_capture import (
    MAX_ODOO_CAPTURE_ROOT_DATASETS,
    odoo_dataset_id,
)
from impodo.domain.odoo_database_binding import OdooDatabaseBinding
from impodo.domain.odoo_source_capture import (
    CancellationProbe,
    OdooSourceCaptureConsistencyError,
    OdooSourceCaptureLimitError,
    require_not_cancelled,
)
from impodo.domain.odoo_source_policy import (
    OdooSourcePolicy,
    odoo_source_policy,
    odoo_source_policy_hash,
)
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationFoundationError,
    utc_now,
)
from impodo.domain.serialization import content_hash
from impodo.domain.shared.access import Actor
from impodo.domain.source_binding import OdooSourceBinding
from impodo.domain.source_snapshot import (
    SourceSnapshot,
    SourceSnapshotColumn,
    SourceSnapshotSchema,
)
from impodo.domain.workspace.contracts import SourceDatasetColumn


class CompanyCaptureObservationStore(Protocol):
    """Store typed restricted pages without revealing ids or values to the package."""

    def put_schema(
        self,
        project_id: str,
        publication_id: str,
        plan_hash: str,
        snapshot_hash: str,
        schema: CompanyCaptureModelSchema,
        *,
        maximum_bytes: int,
    ) -> CompanyCaptureSchemaReference: ...

    def read_schema(self, manifest: OdooCompanyCaptureManifest) -> CompanyCaptureModelSchema: ...

    def discard_schema(
        self,
        project_id: str,
        publication_id: str,
        plan_hash: str,
        reference: CompanyCaptureSchemaReference,
    ) -> None: ...

    def put(
        self,
        project_id: str,
        publication_id: str,
        plan_hash: str,
        snapshot_hash: str,
        facts: Iterable[CompanyCaptureFact],
        *,
        scoped_fields: tuple[str, ...],
        relationship_fields: tuple[str, ...],
        batch_rows: int,
        maximum_bytes: int,
    ) -> tuple[CompanyCapturePageReference, ...]: ...

    def inventory_bytes(self, project_id: str) -> int: ...

    def discard(
        self,
        project_id: str,
        publication_id: str,
        plan_hash: str,
        references: tuple[CompanyCapturePageReference, ...],
    ) -> None: ...

    def read(
        self, manifest: OdooCompanyCaptureManifest
    ) -> Iterator[CompanyCaptureFact]: ...


class CompanyCapturePublicationRows(Protocol):
    """Authenticated typed model bytes; either live capture or verified archive rows."""

    @property
    def model(self) -> str: ...
    @property
    def scope_hash(self) -> str: ...
    @property
    def plan_hash(self) -> str: ...
    @property
    def membership_field(self) -> str | None: ...
    @property
    def records(self) -> tuple[OdooCapturedCompanyRecord, ...]: ...
    @property
    def context_row_counts(self) -> tuple[int, ...]: ...
    @property
    def context_digests(self) -> tuple[str, ...]: ...
    @property
    def context_high_water_ids(self) -> tuple[int, ...]: ...
    @property
    def schema(self) -> CompanyCaptureModelSchema: ...
    @property
    def row_count(self) -> int: ...


@dataclass(frozen=True, slots=True)
class _SetReceipt:
    plan: OdooCompanyScopedCapturePlan
    counts: tuple[int, ...]
    digests: tuple[str, ...]
    high_water_ids: tuple[int, ...]


class CompanyCapturePublicationService:
    """Reuse source artifacts and draft CAS; never confer ordinary transfer authority."""

    def __init__(
        self,
        scopes: DataVersionOdooCompanyScopeService,
        captures: CompanyScopedCaptureService,
        artifacts: DataVersionSourceArtifactStore,
        observations: CompanyCaptureObservationStore,
    ) -> None:
        self._scopes = scopes
        self._captures = captures
        self._artifacts = artifacts
        self._publisher = CompanyCaptureArtifactPublisher(artifacts, observations)

    def publish(
        self,
        binding: OdooDatabaseBinding,
        gateway: CompanyScopedCaptureGateway,
        plans: tuple[OdooCompanyScopedCapturePlan, ...],
        *,
        actor: Actor,
        cancellation: CancellationProbe | None = None,
        source_authority_hash: str | None = None,
        expected_reviewed_selection_hash: str | None = None,
        validate_source_authority: Callable[[], None] | None = None,
    ) -> DataVersionSourcePackage:
        """Capture, authenticate and promote one exact reviewed model set atomically."""
        require_not_cancelled(cancellation)
        ordered, policy = _require_plan_set(plans)
        revision = ordered[0].package_revision
        admission = self._scopes.admit_capture(
            binding,
            expected_package_revision=revision,
            actor=actor,
            publish=True,
        )
        scope = admission.scope
        if scope.authoring is not None:
            scope.authoring.require_authority(source_authority_hash)
            scope.authoring.require_model_set([plan.selection.model for plan in ordered])
            if (
                expected_reviewed_selection_hash != scope.authoring.selection_set_hash
                or validate_source_authority is None
            ):
                raise MigrationConflictError("Review the exact company source model set before publishing it.")
        elif expected_reviewed_selection_hash is not None:
            raise MigrationConflictError("Save the reviewed company source choice before publishing it.")
        for plan in ordered:
            plan.require_scope(scope)
        initial_bytes = self._publisher.retained_bytes(scope.project_id, scope.data_version_id)
        remaining = policy.max_project_history_bytes - initial_bytes
        if remaining <= 0:
            raise OdooSourceCaptureLimitError(
                "Company capture history quota would be exceeded"
            )
        self._artifacts.ensure_source_snapshot_capacity(
            scope.data_version_id,
            required_bytes=min(remaining, len(ordered) * policy.max_snapshot_bytes)
            + policy.max_temporary_bytes,
        )
        set_plan_hashes = tuple(sorted(plan.content_hash for plan in ordered))
        publication_id = str(uuid4())
        with ExitStack() as cleanup:
            datasets: list[SourcePackageDataset] = []
            receipts: list[_SetReceipt] = []
            # Only one model's protected value candidate is retained at a time.
            for plan in ordered:
                require_not_cancelled(cancellation)
                if remaining <= 0:
                    raise OdooSourceCaptureLimitError(
                        "Company capture history quota would be exceeded"
                    )
                result = self._captures.capture(
                    binding,
                    gateway,
                    plan,
                    actor=actor,
                    cancellation=cancellation,
                    admission=admission,
                    source_authority_hash=source_authority_hash,
                )
                dataset, model_bytes = self._publisher.publish_model(
                    scope.project_id,
                    publication_id,
                    plan,
                    result,
                    set_plan_hashes,
                    policy=policy,
                    maximum_bytes=min(remaining, policy.max_snapshot_bytes),
                    cleanup=cleanup,
                    cancellation=cancellation,
                )
                remaining -= model_bytes
                datasets.append(dataset)
                receipts.append(
                    _SetReceipt(
                        plan,
                        result.context_row_counts,
                        result.context_digests,
                        result.context_high_water_ids,
                    )
                )
                del result
            # Earlier models could drift while the remaining models were read.
            gateway.recheck_scope(scope, cancellation=cancellation)
            for receipt in receipts:
                self._captures.recheck_receipts(
                    binding,
                    gateway,
                    receipt.plan,
                    expected_counts=receipt.counts,
                    expected_digests=receipt.digests,
                    expected_high_water_ids=receipt.high_water_ids,
                    actor=actor,
                    admission=admission,
                    cancellation=cancellation,
                    source_authority_hash=source_authority_hash,
                )
            gateway.recheck_scope(scope, cancellation=cancellation)
            if (
                self._publisher.retained_bytes(scope.project_id, scope.data_version_id)
                > policy.max_project_history_bytes
            ):
                raise OdooSourceCaptureLimitError(
                    "Company capture history quota would be exceeded"
                )
            require_not_cancelled(cancellation)
            try:
                saved = self._scopes.publish_capture_set(
                    binding, admission, tuple(datasets), actor=actor,
                    validate_source_authority=validate_source_authority,
                    source_authority_hash=source_authority_hash,
                )
            except BaseException:
                # A lost reply after a successful CAS must not delete its
                # promoted immutable artifacts. Retain unknown outcomes.
                absent = False
                try:
                    absent = self._scopes.confirm_unpublished_attempt(
                        binding,
                        admission,
                        publication_id,
                        actor=actor,
                    )
                finally:
                    if not absent:
                        cleanup.pop_all()
                raise
            cleanup.pop_all()
            return saved


class CompanyCaptureArtifactPublisher:
    """One snapshot/protected-page writer for all authenticated capture origins."""

    def __init__(self, artifacts: DataVersionSourceArtifactStore, observations: CompanyCaptureObservationStore) -> None:
        self._artifacts = artifacts
        self._observations = observations

    def retained_bytes(self, project_id: str, data_version_id: str) -> int:
        return self._artifacts.source_snapshot_inventory_bytes(
            data_version_id
        ) + self._observations.inventory_bytes(project_id)

    def publish_model(
        self,
        project_id: str,
        publication_id: str,
        plan: OdooCompanyScopedCapturePlan,
        result: CompanyCapturePublicationRows,
        set_plan_hashes: tuple[str, ...],
        *,
        policy: OdooSourcePolicy,
        maximum_bytes: int,
        cleanup: ExitStack,
        cancellation: CancellationProbe | None,
    ) -> tuple[SourcePackageDataset, int]:
        if (result.model, result.scope_hash, result.plan_hash, result.membership_field) != (plan.spec.model, plan.scope_hash, plan.content_hash, plan.spec.membership_field):
            raise MigrationFoundationError("Authenticated company model rows do not match their publication plan")
        dataset_id = odoo_dataset_id(
            plan.data_version_id, plan.spec.model, slot="company-group"
        )
        columns = company_capture_columns(plan)
        internal_anchor = not plan.spec.shared_fields
        schema = SourceSnapshotSchema.create(
            SourceSnapshotColumn.create(
                ordinal=column.ordinal,
                stable_key=column.stable_key,
                source_name=column.source_name,
                candidate_type=column.candidate_type,
            )
            for column in columns
        )
        set_hash = company_capture_set_hash(
            plan.scope_hash, plan.package_revision, set_plan_hashes, publication_id
        )
        source = _source(plan)
        with self._artifacts.prepare_source_snapshot(plan.data_version_id) as workspace:
            writer = SourceSnapshotCandidateWriter(
                workspace,
                schema,
                batch_rows=policy.page_size,
                maximum_snapshot_bytes=maximum_bytes,
                maximum_temporary_bytes=policy.max_temporary_bytes,
            )
            _append_shared_rows(
                writer, result, columns, policy.page_size, internal_anchor, cancellation
            )
            candidate = writer.finalize()
            if candidate.row_count != result.row_count:
                raise OdooSourceCaptureConsistencyError(
                    "Company shared snapshot row count differs"
                )
            snapshot = SourceSnapshot.create(
                data_version_id=plan.data_version_id,
                dataset_id=dataset_id,
                dataset_name=plan.spec.model,
                source=source,
                physical_selection_hash=set_hash,
                schema=schema,
                row_count=candidate.row_count,
                data_logical_hash=candidate.data_logical_hash,
                parquet_sha256=candidate.parquet_sha256,
                created_at=utc_now(),
            )
            self._artifacts.publish_source_snapshot(
                plan.data_version_id,
                candidate.path,
                snapshot.parquet_storage_key,
                expected_sha256=candidate.parquet_sha256,
            )
            cleanup.callback(
                self._artifacts.discard_source_snapshot,
                plan.data_version_id,
                snapshot.parquet_storage_key,
                expected_sha256=snapshot.parquet_sha256,
            )
            scoped_fields = tuple(
                rule.projection.name for rule in plan.spec.scoped_fields
            )
            relationship_fields = tuple(rule.name for rule in plan.spec.relationships)
            require_not_cancelled(cancellation)
            schema_reference = self._observations.put_schema(
                project_id,
                publication_id,
                plan.content_hash,
                snapshot.logical_hash,
                result.schema,
                maximum_bytes=maximum_bytes - candidate.size_bytes,
            )
            cleanup.callback(
                self._observations.discard_schema,
                project_id,
                publication_id,
                plan.content_hash,
                schema_reference,
            )
            pages = self._observations.put(
                project_id,
                publication_id,
                plan.content_hash,
                snapshot.logical_hash,
                _facts(result, cancellation),
                scoped_fields=scoped_fields,
                relationship_fields=relationship_fields,
                batch_rows=policy.page_size,
                maximum_bytes=maximum_bytes - candidate.size_bytes - schema_reference.size_bytes,
            )
            cleanup.callback(
                self._observations.discard,
                project_id,
                publication_id,
                plan.content_hash,
                pages,
            )
            manifest = OdooCompanyCaptureManifest(
                publication_id=publication_id,
                project_id=project_id,
                data_version_id=plan.data_version_id,
                dataset_id=dataset_id,
                model=result.model,
                odoo_major=plan.odoo_major,
                scope_hash=result.scope_hash,
                plan_hash=result.plan_hash,
                plan_revision=plan.package_revision,
                set_plan_hashes=set_plan_hashes,
                context_hashes=tuple(proof.context_hash for proof in plan.contexts),
                context_row_counts=result.context_row_counts,
                context_digests=result.context_digests,
                context_high_water_hash=content_hash(result.context_high_water_ids),
                reviewed_selection=plan.selection,
                scoped_fields=scoped_fields,
                relationship_fields=relationship_fields,
                scalar_rules=tuple(
                    (rule.projection.name, rule.projection.field_type, rule.scope.value)
                    for rule in plan.spec.scalars
                ),
                relationship_rules=tuple(
                    (rule.name, rule.kind, rule.relation_model, rule.inverse_field)
                    for rule in plan.spec.relationships
                ),
                membership_field=result.membership_field,
                snapshot_hash=snapshot.logical_hash,
                snapshot_artifact_hash=snapshot.parquet_sha256,
                schema=schema_reference,
                pages=pages,
                internal_anchor=internal_anchor,
            )
            self._verify_protected(manifest, result, cancellation)
            dataset = SourcePackageDataset(
                dataset_id=dataset_id,
                display_name=plan.spec.model,
                source_file_ids=(),
                source=source,
                row_count=result.row_count,
                columns=columns,
                schema_hash=source_column_contract_hash(columns),
                snapshot_hash=snapshot.logical_hash,
                snapshot_storage_key=snapshot.parquet_storage_key,
                manifest={
                    "data_logical_hash": snapshot.data_logical_hash,
                    "parquet_sha256": snapshot.parquet_sha256,
                    "physical_selection_hash": snapshot.physical_selection_hash,
                    "reader_contract_version": snapshot.reader_contract_version,
                    COMPANY_CAPTURE_MANIFEST_KEY: manifest.to_dict(),
                },
            )
            return dataset, candidate.size_bytes + manifest.protected_size_bytes

    def _verify_protected(
        self,
        manifest: OdooCompanyCaptureManifest,
        result: CompanyCapturePublicationRows,
        cancellation: CancellationProbe | None,
    ) -> None:
        # Independently authenticate stored bytes and compare lossless typed
        # projections before publishing the manifest; never trust a write receipt alone.
        require_not_cancelled(cancellation)
        if self._observations.read_schema(manifest) != result.schema:
            raise MigrationFoundationError("Company protected schema differs from capture")
        for expected, actual in zip_longest(
            _facts(result, cancellation), self._observations.read(manifest)
        ):
            if actual != expected:
                raise MigrationFoundationError(
                    "Company protected observation differs from capture"
                )


def _require_plan_set(
    plans: tuple[OdooCompanyScopedCapturePlan, ...],
) -> tuple[tuple[OdooCompanyScopedCapturePlan, ...], OdooSourcePolicy]:
    ordered = tuple(sorted(plans, key=lambda plan: plan.spec.model))
    if (
        not ordered
        or len(ordered) > MAX_ODOO_CAPTURE_ROOT_DATASETS
        or len({plan.spec.model for plan in ordered}) != len(ordered)
    ):
        raise MigrationFoundationError(
            "Choose a bounded set of distinct company capture models"
        )
    first = ordered[0]
    policy = odoo_source_policy(first.odoo_major)
    if policy is None or any(
        (plan.data_version_id, plan.scope_hash, plan.package_revision, plan.odoo_major)
        != (
            first.data_version_id,
            first.scope_hash,
            first.package_revision,
            first.odoo_major,
        )
        for plan in ordered
    ):
        raise OdooSourceCaptureConsistencyError(
            "Company capture plans belong to another scope or revision"
        )
    return ordered, policy


def _source(plan: OdooCompanyScopedCapturePlan) -> OdooSourceBinding:
    proof = plan.contexts[0]
    policy_hash = odoo_source_policy_hash(plan.odoo_major)
    if policy_hash is None:
        raise OdooSourceCaptureConsistencyError("Company source policy is unavailable")
    return OdooSourceBinding(
        capture_selection_hash=plan.content_hash,
        model=plan.spec.model,
        policy_hash=policy_hash,
        connection_target_hash=proof.target_hash,
        schema_scope_hash=proof.schema_hash,
        read_principal_hash=proof.principal_hash,
        read_permission_hash=proof.permission_hash,
        context_hash=proof.context_hash,
    )


def _append_shared_rows(
    writer: SourceSnapshotCandidateWriter,
    result: CompanyCapturePublicationRows,
    columns: tuple[SourceDatasetColumn, ...],
    batch_rows: int,
    internal_anchor: bool,
    cancellation: CancellationProbe | None,
) -> None:
    offset = 1
    for batch in batched(result.records, batch_rows):
        require_not_cancelled(cancellation)
        if internal_anchor:
            values = {
                COMPANY_CAPTURE_INTERNAL_ANCHOR: tuple(
                    range(offset, offset + len(batch))
                )
            }
        else:
            rows = tuple(dict(record.shared_values) for record in batch)
            values = {
                column.source_name: tuple(row[column.source_name] for row in rows)
                for column in columns
            }
        writer.append_columnar_page(first_row_ordinal=offset, values_by_name=values)
        offset += len(batch)


def _facts(
    result: CompanyCapturePublicationRows, cancellation: CancellationProbe | None
) -> Iterator[CompanyCaptureFact]:
    for ordinal, record in enumerate(result.records, 1):
        require_not_cancelled(cancellation)
        yield CompanyCaptureFact(
            ordinal,
            record.record_id,
            None,
            record.write_date,
            (),
            record.broad_relationships,
        )
        for observation in record.observations:
            yield CompanyCaptureFact(
                ordinal,
                record.record_id,
                observation.company_id,
                record.write_date,
                observation.values,
                observation.relationships,
            )
