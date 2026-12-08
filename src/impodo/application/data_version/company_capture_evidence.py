"""Reopen exact company-capture artifacts before group acceptance.

Only one bounded snapshot batch and one protected record's visible contexts
are retained. No local database owner is acquired here and no Odoo call is
needed: the published capture and its protected scope are the authority.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from itertools import groupby, zip_longest
from pathlib import Path
from typing import Protocol

import polars as pl

from impodo.application.data_version.source_packages import (
    DataVersionSourcePackage,
    SourcePackageDataset,
    SourcePackageOrigin,
    SourcePackageState,
)
from impodo.application.data_version.source_snapshots import (
    SourceSnapshotDataHasher,
    open_source_snapshot_batches,
    source_snapshot_batch_rows,
)
from impodo.application.shared.artifacts import (
    ArtifactStoreError,
)
from impodo.domain.odoo.company_capture_manifest import (
    COMPANY_CAPTURE_INTERNAL_ANCHOR,
    COMPANY_CAPTURE_MANIFEST_KEY,
    CompanyCaptureFact,
    OdooCompanyCaptureManifest,
    company_capture_columns,
)
from impodo.domain.odoo.company_capture_schema import CompanyCaptureModelSchema
from impodo.domain.odoo.company_scoped_capture import (
    CompanyContextDigest,
    CompanyScalarValues,
    OdooCapturedCompanyRecord,
    OdooCompanyModelSpec,
    OdooCompanyObservation,
    OdooCompanyScopedCapturePlan,
    company_capture_contexts,
    qualify_company_schema,
)
from impodo.domain.odoo.company_transfer import OdooCompanyValueScope
from impodo.domain.odoo.source_company_scope import OdooSourceCompanyScope
from impodo.domain.odoo_capture import MAX_ODOO_CAPTURE_ROOT_DATASETS, odoo_dataset_id
from impodo.domain.odoo_source_capture import (
    CancellationProbe,
    CaptureScalar,
    OdooCaptureRelationshipColumn,
    OdooCaptureValueColumn,
    OdooSourceCaptureConfigurationError,
    OdooSourceCaptureConsistencyError,
    require_not_cancelled,
)
from impodo.domain.odoo_source_policy import odoo_source_policy
from impodo.domain.preparation.source import SourceLoadError, SourceRow
from impodo.domain.project.foundation import MigrationFoundationError
from impodo.domain.serialization import content_hash
from impodo.domain.source_binding import OdooSourceBinding
from impodo.domain.source_snapshot import (
    SourceSnapshot,
    SourceSnapshotColumn,
    SourceSnapshotSchema,
)


class CompanyCaptureObservationReader(Protocol):
    """Read authenticated typed observations through the protected storage port."""

    def read(
        self, manifest: OdooCompanyCaptureManifest
    ) -> Iterator[CompanyCaptureFact]: ...

    def read_schema(
        self, manifest: OdooCompanyCaptureManifest
    ) -> CompanyCaptureModelSchema: ...


class CompanyCaptureSnapshotReader(Protocol):
    """The small immutable-reader subset, also usable by verified archives."""

    def materialize_source_snapshot(
        self,
        data_version_id: str,
        storage_key: str,
        *,
        expected_sha256: str,
    ) -> AbstractContextManager[Path]: ...

    def source_snapshot_size(self, data_version_id: str, storage_key: str) -> int: ...


@dataclass(frozen=True, slots=True, repr=False)
class CompanyVerifiedCaptureModel:
    """Authenticated reviewed metadata and binding for one complete model."""

    manifest: OdooCompanyCaptureManifest
    schema: CompanyCaptureModelSchema
    source_binding: OdooSourceBinding


CompanyCaptureRowConsumer = Callable[
    [OdooCompanyCaptureManifest, int, OdooCapturedCompanyRecord], None
]


class _RowConsumptionError(RuntimeError):
    """Keep consumer failures separate from authenticated-evidence failures."""

    def __init__(self, error: Exception) -> None:
        super().__init__("Company projection consumer failed")
        self.error = error


class CompanyCaptureEvidenceVerifier:
    """Authenticate the complete retained model set against the protected scope."""

    def __init__(
        self,
        artifacts: CompanyCaptureSnapshotReader,
        observations: CompanyCaptureObservationReader,
    ) -> None:
        self._artifacts = artifacts
        self._observations = observations

    def verify(
        self,
        package: DataVersionSourcePackage,
        scope: OdooSourceCompanyScope,
        *,
        cancellation: CancellationProbe | None = None,
    ) -> None:
        """Return only after every exact reviewed plan and artifact is authenticated."""
        self._scan(package, scope, None, cancellation)

    def scan_accepted_rows(
        self,
        package: DataVersionSourcePackage,
        scope: OdooSourceCompanyScope,
        consume: CompanyCaptureRowConsumer,
        *,
        cancellation: CancellationProbe | None = None,
    ) -> tuple[CompanyVerifiedCaptureModel, ...]:
        """Scan one logical row per origin from an accepted, admitted package.

        The caller first checks the durable acceptance and its authorization.
        The synchronous callback may only accumulate provisional local results:
        it must not publish, persist or use any row as writer authority. Only
        successful return authenticates the complete model set, including final
        snapshot hashes, counts and context digests. On failure or cancellation
        all provisional results must be discarded.
        """
        require_not_cancelled(cancellation)
        receipt = package.company_acceptance
        if package.state is not SourcePackageState.FROZEN or receipt is None:
            raise MigrationFoundationError(
                "Company projection requires an accepted source"
            )
        package.require_company_acceptance(receipt)
        if scope.authoring is not None:
            scope.authoring.require_binding(receipt.source_workspace_id, receipt.source_binding_hash)
        if (
            receipt.generation_hash != scope.generation_hash
            or receipt.database_scope_hash != scope.choice.database_scope_hash
        ):
            raise MigrationFoundationError(
                "Company projection scope does not match acceptance"
            )
        return self._scan(package, scope, consume, cancellation)

    def scan_archive_accepted_rows(
        self, package: DataVersionSourcePackage, scope: OdooSourceCompanyScope,
        consume: CompanyCaptureRowConsumer, *, cancellation: CancellationProbe | None = None,
    ) -> tuple[CompanyVerifiedCaptureModel, ...]:
        """Authenticate re-owned archive rows after independent local admission."""
        require_not_cancelled(cancellation)
        _require_archive_accepted_scope(package, scope)
        return self._scan(package, scope, consume, cancellation)

    def _scan(
        self,
        package: DataVersionSourcePackage,
        scope: OdooSourceCompanyScope,
        consume: CompanyCaptureRowConsumer | None,
        cancellation: CancellationProbe | None,
    ) -> tuple[CompanyVerifiedCaptureModel, ...]:
        require_not_cancelled(cancellation)
        try:
            plans = _reviewed_models(package, scope)
        except (
            OdooSourceCaptureConfigurationError,
            OdooSourceCaptureConsistencyError,
        ) as error:
            raise MigrationFoundationError(
                "The reviewed company capture plan changed. Capture the selected companies again."
            ) from error
        verified = []
        for dataset, manifest, plan in plans:
            require_not_cancelled(cancellation)
            reviewed = self._read_verified_model(
                package, scope, dataset, manifest, plan, consume, cancellation
            )
            if consume is not None:
                verified.append(reviewed)
        require_not_cancelled(cancellation)
        return tuple(verified)

    def read_reviewed_schemas(
        self, package: DataVersionSourcePackage, scope: OdooSourceCompanyScope,
        *, cancellation: CancellationProbe | None = None,
    ) -> tuple[CompanyVerifiedCaptureModel, ...]:
        """Authenticate reviewed metadata only; this confers no row or write evidence."""
        if package.company_archive_acceptance is not None:
            # The receiving acceptance authenticates the historical source
            # authoring review. Never pretend that its original workspace or
            # database binding belongs to the receiving installation.
            _require_archive_accepted_scope(package, scope)
        else:
            receipt = package.company_acceptance
            if package.state is not SourcePackageState.FROZEN or receipt is None:
                raise MigrationFoundationError("Company source metadata requires an accepted source")
            package.require_company_acceptance(receipt)
            if scope.authoring is not None:
                scope.authoring.require_binding(receipt.source_workspace_id, receipt.source_binding_hash)
            if (receipt.generation_hash != scope.generation_hash
                    or receipt.database_scope_hash != scope.choice.database_scope_hash):
                raise MigrationFoundationError("Company source metadata scope changed")
        models = []
        for dataset, manifest, plan in _reviewed_models(package, scope):
            require_not_cancelled(cancellation)
            models.append(self._qualify_model_schema(scope, dataset, manifest, plan))
        require_not_cancelled(cancellation)
        return tuple(models)

    def _qualify_model_schema(
        self, scope: OdooSourceCompanyScope, dataset: SourcePackageDataset,
        manifest: OdooCompanyCaptureManifest, plan: OdooCompanyScopedCapturePlan,
    ) -> CompanyVerifiedCaptureModel:
        source = dataset.source
        if not isinstance(source, OdooSourceBinding):
            raise MigrationFoundationError("Company capture source binding is unavailable")
        schema = self._observations.read_schema(manifest)
        if qualify_company_schema(scope, plan.selection, schema) != plan.spec:
            raise MigrationFoundationError(
                "Company captured model metadata changed. Capture the selected companies again."
            )
        return CompanyVerifiedCaptureModel(manifest, schema, source)

    def iter_verified_archive_models(
        self,
        package: DataVersionSourcePackage,
        scope: OdooSourceCompanyScope,
        *,
        cancellation: CancellationProbe | None = None,
    ) -> Iterator[tuple[CompanyVerifiedCaptureModel, tuple[OdooCapturedCompanyRecord, ...]]]:
        """Reauthenticate one historical model before handing its bounded rows to a publisher.

        The caller must first verify the full transported archive and independently
        admit the receiving owner. The original acceptance proves historical
        evidence only; this method does not grant current source authority.
        """
        receipt = package.company_acceptance
        if package.state is not SourcePackageState.FROZEN or receipt is None:
            raise MigrationFoundationError("Company archive source evidence is not accepted")
        package.require_company_acceptance(receipt)
        if scope.authoring is not None:
            scope.authoring.require_binding(receipt.source_workspace_id, receipt.source_binding_hash)
        if (receipt.generation_hash != scope.generation_hash
                or receipt.database_scope_hash != scope.choice.database_scope_hash):
            raise MigrationFoundationError("Company archive source scope changed")
        for dataset, manifest, plan in _reviewed_models(package, scope):
            records: list[OdooCapturedCompanyRecord] = []

            def collect(_manifest: OdooCompanyCaptureManifest, _ordinal: int, record: OdooCapturedCompanyRecord, rows=records) -> None:
                rows.append(record)

            require_not_cancelled(cancellation)
            verified = self._read_verified_model(
                package, scope, dataset, manifest, plan, collect, cancellation,
            )
            yield verified, tuple(records)

    def _read_verified_model(
        self,
        package: DataVersionSourcePackage,
        scope: OdooSourceCompanyScope,
        dataset: SourcePackageDataset,
        manifest: OdooCompanyCaptureManifest,
        plan: OdooCompanyScopedCapturePlan,
        consume: CompanyCaptureRowConsumer | None,
        cancellation: CancellationProbe | None,
    ) -> CompanyVerifiedCaptureModel:
        try:
            return self._verify_model(package, scope, dataset, manifest, plan, consume, cancellation)
        except _RowConsumptionError as error:
            raise error.error from None
        except (
            ArtifactStoreError,
            OSError,
            ValueError,
            KeyError,
            TypeError,
            SourceLoadError,
            OdooSourceCaptureConfigurationError,
            OdooSourceCaptureConsistencyError,
            pl.exceptions.PolarsError,
        ) as error:
            raise MigrationFoundationError(
                "Company capture evidence is unavailable or changed. Capture the selected companies again."
            ) from error

    def _verify_model(
        self,
        package: DataVersionSourcePackage,
        scope: OdooSourceCompanyScope,
        dataset: SourcePackageDataset,
        manifest: OdooCompanyCaptureManifest,
        plan: OdooCompanyScopedCapturePlan,
        consume: CompanyCaptureRowConsumer | None,
        cancellation: CancellationProbe | None,
    ) -> CompanyVerifiedCaptureModel:
        snapshot = _snapshot(package, dataset, manifest)
        policy = odoo_source_policy(plan.odoo_major)
        if policy is None or (
            self._artifacts.source_snapshot_size(
                package.data_version_id, snapshot.parquet_storage_key
            )
            + manifest.protected_size_bytes
            > policy.max_snapshot_bytes
        ):
            raise MigrationFoundationError(
                "Company capture evidence exceeds the reviewed model limit"
            )
        reviewed = self._qualify_model_schema(scope, dataset, manifest, plan)
        require_not_cancelled(cancellation)
        hasher = SourceSnapshotDataHasher()
        verifier = _RecordVerifier(scope, plan.spec, manifest)
        with (
            self._artifacts.materialize_source_snapshot(
                package.data_version_id,
                snapshot.parquet_storage_key,
                expected_sha256=snapshot.parquet_sha256,
            ) as path,
            open_source_snapshot_batches(
                path,
                snapshot,
                batch_size=min(
                    policy.page_size,
                    source_snapshot_batch_rows(len(snapshot.schema.columns)),
                ),
            ) as stream,
        ):
            rows = (row for batch in stream.iter_batches() for row in batch)
            groups = groupby(
                self._observations.read(manifest), key=lambda fact: fact.row_ordinal
            )
            for ordinal, (row, group) in enumerate(zip_longest(rows, groups), 1):
                require_not_cancelled(cancellation)
                if (
                    row is None
                    or group is None
                    or row.number != ordinal
                    or group[0] != ordinal
                ):
                    raise MigrationFoundationError(
                        "Company shared and protected row coverage differs"
                    )
                hasher.add_source_row(row, snapshot.schema)
                logical = verifier.add(row, group[1], collect=consume is not None)
                if consume is not None and logical is not None:
                    try:
                        consume(manifest, ordinal, logical)
                    except Exception as error:
                        raise _RowConsumptionError(error) from error
                    require_not_cancelled(cancellation)
        if hasher.hexdigest() != snapshot.data_logical_hash:
            raise MigrationFoundationError("Company shared snapshot content differs")
        verifier.finish()
        return reviewed


def _require_archive_accepted_scope(
    package: DataVersionSourcePackage, scope: OdooSourceCompanyScope,
) -> None:
    """The same exact re-owned archive scope is required for rows and metadata."""
    receipt = package.company_archive_acceptance
    if package.state is not SourcePackageState.FROZEN or receipt is None:
        raise MigrationFoundationError("Company archive projection requires a receiving acceptance")
    package.require_archive_company_acceptance(receipt)
    if scope.archive_origin != receipt.archive_origin:
        raise MigrationFoundationError("Company archive projection scope differs from its historical origin")


def _reviewed_models(
    package: DataVersionSourcePackage,
    scope: OdooSourceCompanyScope,
) -> tuple[
    tuple[
        SourcePackageDataset, OdooCompanyCaptureManifest, OdooCompanyScopedCapturePlan
    ],
    ...,
]:
    reference = package.odoo_company_scope
    if (
        package.origin is not SourcePackageOrigin.ODOO
        or reference is None
        or reference.archive_origin != scope.archive_origin
        or (package.project_id, package.data_version_id, reference.logical_hash)
        != (scope.project_id, scope.data_version_id, scope.content_hash)
        or not 1 <= len(package.datasets) <= MAX_ODOO_CAPTURE_ROOT_DATASETS
    ):
        raise MigrationFoundationError(
            "The reviewed company capture set is unavailable. Capture again."
        )
    models: list[
        tuple[
            SourcePackageDataset,
            OdooCompanyCaptureManifest,
            OdooCompanyScopedCapturePlan,
        ]
    ] = []
    offset = 2 if package.state is SourcePackageState.FROZEN else 1
    for dataset in package.datasets:
        if not isinstance(dataset.source, OdooSourceBinding):
            raise MigrationFoundationError(
                "Company capture source binding is unavailable"
            )
        manifest = OdooCompanyCaptureManifest.from_dict(
            dataset.manifest.get(COMPANY_CAPTURE_MANIFEST_KEY)
        )
        plan = manifest.reconstruct_plan(dataset.source)
        plan.require_scope(scope)
        if (
            manifest.project_id != package.project_id
            or manifest.data_version_id != package.data_version_id
            or manifest.plan_revision + offset != package.revision
            or dataset.dataset_id != manifest.dataset_id
            or dataset.dataset_id
            != odoo_dataset_id(
                package.data_version_id, manifest.model, slot="company-group"
            )
            or dataset.display_name != manifest.model
            or dataset.row_count != manifest.row_count
            or dataset.snapshot_hash != manifest.snapshot_hash
            or dataset.columns != company_capture_columns(plan)
            or dataset.manifest.get("physical_selection_hash")
            != manifest.capture_set_hash
            or dataset.manifest.get("parquet_sha256") != manifest.snapshot_artifact_hash
        ):
            raise MigrationFoundationError(
                "Company capture reviewed model bindings changed. Capture again."
            )
        models.append((dataset, manifest, plan))
    if scope.authoring is not None:
        scope.authoring.require_model_set([manifest.model for _, manifest, _ in models])
    hashes = tuple(sorted(manifest.plan_hash for _, manifest, _ in models))
    if (
        len({manifest.model for _, manifest, _ in models}) != len(models)
        or len({manifest.publication_id for _, manifest, _ in models}) != 1
        or any(manifest.set_plan_hashes != hashes for _, manifest, _ in models)
    ):
        raise MigrationFoundationError(
            "Company capture model set is incomplete or stale"
        )
    return tuple(models)


def _snapshot(
    package: DataVersionSourcePackage,
    dataset: SourcePackageDataset,
    manifest: OdooCompanyCaptureManifest,
) -> SourceSnapshot:
    return SourceSnapshot(
        data_version_id=package.data_version_id,
        dataset_id=dataset.dataset_id,
        dataset_name=dataset.display_name,
        source=dataset.source,
        physical_selection_hash=manifest.capture_set_hash,
        reader_contract_version=int(str(dataset.manifest["reader_contract_version"])),
        schema=SourceSnapshotSchema.create(
            SourceSnapshotColumn.create(
                ordinal=column.ordinal,
                stable_key=column.stable_key,
                source_name=column.source_name,
                candidate_type=column.candidate_type,
            )
            for column in dataset.columns
        ),
        row_count=dataset.row_count,
        data_logical_hash=str(dataset.manifest["data_logical_hash"]),
        logical_hash=dataset.snapshot_hash,
        parquet_storage_key=dataset.snapshot_storage_key,
        parquet_sha256=manifest.snapshot_artifact_hash,
        created_at=package.updated_at,
    )


@dataclass(slots=True)
class _ContextAccumulator:
    digest: CompanyContextDigest = field(default_factory=CompanyContextDigest)
    count: int = 0
    high_water: int = 0

    def add(self, fact: CompanyCaptureFact, values: CompanyScalarValues) -> None:
        if type(fact.record_id) is not int or fact.record_id <= self.high_water:
            raise MigrationFoundationError(
                "Company capture origins are duplicated or reordered"
            )
        if fact.write_date is not None and fact.write_date.tzinfo is None:
            raise MigrationFoundationError("Company capture origin date is invalid")
        self.count += 1
        self.high_water = fact.record_id
        self.digest.add(fact.record_id, fact.write_date, values, fact.relationships)


class _RecordVerifier:
    """Reconcile each unique row with its visible contexts and bounded digests."""

    def __init__(
        self,
        scope: OdooSourceCompanyScope,
        spec: OdooCompanyModelSpec,
        manifest: OdooCompanyCaptureManifest,
    ) -> None:
        self._manifest = manifest
        self._spec = spec
        self._companies = scope.choice.selected.context.allowed_company_ids
        self._selected_companies = frozenset(self._companies)
        self._ordinals = {
            company: index for index, company in enumerate(self._companies)
        }
        self._roots = {
            entry.company.company_id: entry.root_company_id
            for entry in scope.choice.selected.companies
        }
        self._contexts = tuple(
            _ContextAccumulator() for _ in company_capture_contexts(scope)
        )

    def add(
        self, row: SourceRow, facts: Iterator[CompanyCaptureFact], *, collect: bool
    ) -> OdooCapturedCompanyRecord | None:
        broad = next(facts, None)
        if broad is None or broad.company_id is not None or broad.values:
            raise MigrationFoundationError("Company capture broad origin is missing")
        self._validate_relationships(broad)
        if self._manifest.internal_anchor:
            anchor = row.values.get(COMPANY_CAPTURE_INTERNAL_ANCHOR)
            if type(anchor) is not int or anchor != row.number:
                raise MigrationFoundationError(
                    "Company capture internal ordinal anchor differs"
                )
            shared = ()
        else:
            shared = self._scalars(row.values, self._spec.shared_fields)
        members = self._members(broad)
        seen: set[int] = set()
        root_values: dict[tuple[str, int], CaptureScalar] = {}
        observations: list[OdooCompanyObservation] | None = [] if collect else None
        previous_ordinal = -1
        if len(self._companies) > 1:
            self._contexts[0].add(broad, shared)
        for fact in facts:
            company = fact.company_id
            company_ordinal = (
                self._ordinals.get(company, -1) if company is not None else -1
            )
            if (
                type(company) is not int
                or company_ordinal <= previous_ordinal
                or fact.record_id != broad.record_id
                or fact.write_date != broad.write_date
            ):
                raise MigrationFoundationError(
                    "Company capture visibility or origin changed"
                )
            previous_ordinal = company_ordinal
            seen.add(company)
            self._validate_relationships(fact)
            current_members = self._members(fact)
            if (
                members is not None
                and current_members is not None
                and (
                    not current_members <= members
                    or (company in members) != (company in current_members)
                )
            ):
                raise MigrationFoundationError(
                    "Company capture membership differs between contexts"
                )
            scoped = self._scalars(dict(fact.values), self._manifest.scoped_fields)
            if tuple(name for name, _ in fact.values) != self._manifest.scoped_fields:
                raise MigrationFoundationError(
                    "Company capture scoped field order changed"
                )
            scoped_values = dict(scoped)
            for rule in self._spec.scoped_fields:
                if rule.scope is OdooCompanyValueScope.ROOT_COMPANY:
                    key = (rule.projection.name, self._roots[company])
                    value = scoped_values[rule.projection.name]
                    if key in root_values and root_values[key] != value:
                        raise MigrationFoundationError(
                            "Company capture root-scoped values differ"
                        )
                    root_values[key] = value
            combined = tuple(sorted((*shared, *scoped)))
            if len(self._companies) == 1:
                if fact.relationships != broad.relationships:
                    raise MigrationFoundationError(
                        "Company singleton origin relationships differ"
                    )
                self._contexts[0].add(broad, combined)
            else:
                self._contexts[company_ordinal + 1].add(fact, combined)
            if observations is not None:
                observations.append(
                    OdooCompanyObservation(company, scoped, fact.relationships)
                )
        if not seen or (
            members is not None
            and not members.intersection(self._selected_companies) <= seen
        ):
            raise MigrationFoundationError("Company capture visibility is incomplete")
        if observations is None:
            return None
        return OdooCapturedCompanyRecord(
            broad.record_id,
            broad.write_date,
            shared,
            broad.relationships,
            tuple(observations),
        )

    def _scalars(
        self, values: Mapping[str, CaptureScalar], fields: tuple[str, ...]
    ) -> CompanyScalarValues:
        if set(values) != set(fields):
            raise MigrationFoundationError(
                "Company capture scalar projection is incomplete"
            )
        result: list[tuple[str, CaptureScalar]] = []
        for rule in self._spec.scalars:
            projection = rule.projection
            if projection.name in values:
                # Reuse capture's exact scalar type validation, including blanks.
                column = OdooCaptureValueColumn(
                    projection.name, projection.field_type, (values[projection.name],)
                )
                result.append((projection.name, column.values[0]))
        return tuple(result)

    def _validate_relationships(self, fact: CompanyCaptureFact) -> None:
        if (
            tuple(name for name, _ in fact.relationships)
            != self._manifest.relationship_fields
        ):
            raise MigrationFoundationError(
                "Company capture relationship projection is incomplete"
            )
        for (name, ids), rule in zip(
            fact.relationships, self._spec.relationships, strict=True
        ):
            OdooCaptureRelationshipColumn(name, rule.kind, rule.relation_model, (ids,))

    def _members(self, fact: CompanyCaptureFact) -> set[int] | None:
        field_name = self._spec.membership_field
        return (
            set(dict(fact.relationships)[field_name])
            if field_name is not None
            else None
        )

    def finish(self) -> None:
        if (
            tuple(context.count for context in self._contexts)
            != self._manifest.context_row_counts
            or tuple(context.digest.hexdigest() for context in self._contexts)
            != self._manifest.context_digests
            or content_hash(tuple(context.high_water for context in self._contexts))
            != self._manifest.context_high_water_hash
        ):
            raise MigrationFoundationError(
                "Company capture counts, high-water or context digests changed"
            )
