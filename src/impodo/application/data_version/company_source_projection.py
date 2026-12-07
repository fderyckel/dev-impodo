"""Read accepted multi-company records once for group-aware planning.

The capture verifier owns typed artifact authentication. This service binds
its logical and context-specific projections to committed source acceptance
and releases no successful receipt until the entire scan and authorization
recheck finish. It creates no ordinary source projection or write authority.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass, field

from impodo.application.data_version.company_acceptance_receipt import (
    CompanySourceAcceptanceReceipt,
)
from impodo.application.data_version.company_capture_evidence import (
    CompanyCaptureEvidenceVerifier,
    CompanyVerifiedCaptureModel,
)
from impodo.application.data_version.company_projection_admission import (
    CompanyProjectionAdmissionService,
)
from impodo.domain.odoo.company_capture_manifest import (
    COMPANY_CAPTURE_MANIFEST_KEY,
    OdooCompanyCaptureManifest,
)
from impodo.domain.odoo.company_scoped_capture import OdooCapturedCompanyRecord
from impodo.domain.odoo.company_source_projection import (
    CompanyContextRecord,
    CompanyLogicalRecord,
    CompanyProjectionModel,
)
from impodo.domain.odoo_source_capture import CancellationProbe, require_not_cancelled
from impodo.domain.project.foundation import (
    MigrationFoundationError,
    require_hash,
    required_text,
)
from impodo.domain.serialization import content_hash
from impodo.domain.shared.access import Actor


@dataclass(frozen=True, slots=True)
class CompanyModelProjectionReceipt:
    """Value-free counts and evidence for one authenticated logical dataset."""

    dataset_id: str
    plan_hash: str
    snapshot_hash: str
    logical_row_count: int
    context_row_counts: tuple[tuple[str, int], ...]

    def __post_init__(self) -> None:
        if required_text(self.dataset_id, "dataset_id", maximum=300) != self.dataset_id:
            raise MigrationFoundationError(
                "Company projection dataset identity is invalid"
            )
        require_hash(self.plan_hash, "company_capture_plan_hash")
        require_hash(self.snapshot_hash, "snapshot_hash")
        contexts = tuple(key for key, _ in self.context_row_counts)
        if (
            type(self.logical_row_count) is not int
            or self.logical_row_count < 0
            or not contexts
            or len(set(contexts)) != len(contexts)
            or any(
                type(count) is not int or not 0 <= count <= self.logical_row_count
                for _, count in self.context_row_counts
            )
        ):
            raise MigrationFoundationError(
                "Company source projection counts are incomplete"
            )
        for key in contexts:
            require_hash(key, "company_context_hash")


@dataclass(frozen=True, slots=True)
class CompanySourceProjectionReceipt:
    """Bind a successful complete read to the accepted source and exact views."""

    acceptance: CompanySourceAcceptanceReceipt
    models: tuple[CompanyModelProjectionReceipt, ...]

    def __post_init__(self) -> None:
        ids = tuple(model.dataset_id for model in self.models)
        if not ids or ids != tuple(sorted(set(ids))):
            raise MigrationFoundationError(
                "Company source projection model set is incomplete"
            )
        contexts = tuple(key for key, _ in self.models[0].context_row_counts)
        if any(
            tuple(key for key, _ in model.context_row_counts) != contexts
            for model in self.models
        ):
            raise MigrationFoundationError(
                "Company source projection context set is incomplete"
            )

    def to_dict(self) -> dict[str, object]:
        """Return only local control evidence; no Odoo IDs, values or relationships."""
        return {
            "contract_version": 1,
            "acceptance_request_hash": self.acceptance.request_hash,
            "source_package_hash": self.acceptance.package_hash,
            "source_scope_hash": self.acceptance.scope_hash,
            "models": [asdict(model) for model in self.models],
        }

    @property
    def content_hash(self) -> str:
        """Return one deterministic receipt for the same accepted source read."""
        return content_hash(self.to_dict())


@dataclass(frozen=True, slots=True)
class CompanySourceProjection:
    """Authenticated model descriptions, including models with no records."""

    receipt: CompanySourceProjectionReceipt
    models: tuple[CompanyProjectionModel, ...] = field(repr=False)
    verified_models: tuple[CompanyVerifiedCaptureModel, ...] = field(repr=False)


class CompanySourceProjectionService:
    """Supply the shared logical population and its observed company views."""

    def __init__(
        self,
        admission: CompanyProjectionAdmissionService,
        verifier: CompanyCaptureEvidenceVerifier,
    ) -> None:
        self._admission = admission
        self._verifier = verifier

    def scan(
        self,
        source_workspace_id: str,
        *,
        actor: Actor,
        consume_logical: Callable[[CompanyLogicalRecord], None] | None = None,
        consume_context: Callable[[CompanyContextRecord, int], None] | None = None,
        cancellation: CancellationProbe | None = None,
    ) -> CompanySourceProjection:
        """Scan once; callbacks receive provisional, protected planning data.

        Each consumer must retain only disposable bounded candidate state and
        must not publish results or perform writes before successful return.
        A context's row number is contiguous within its model and company;
        the protected origin still identifies the original logical row.
        """
        if consume_logical is None and consume_context is None:
            raise MigrationFoundationError(
                "Choose a company source projection consumer"
            )
        require_not_cancelled(cancellation)
        accepted = self._admission.admit(source_workspace_id, actor=actor)
        models = tuple(
            CompanyProjectionModel(
                OdooCompanyCaptureManifest.from_dict(
                    dataset.manifest.get(COMPANY_CAPTURE_MANIFEST_KEY)
                ),
                accepted.scope,
                accepted.receipt.package_hash,
                accepted.receipt.request_hash,
            )
            for dataset in accepted.package.datasets
        )
        counts = {
            model.manifest.dataset_id: _ProjectionCounts(model) for model in models
        }

        def emit(
            manifest: OdooCompanyCaptureManifest,
            ordinal: int,
            record: OdooCapturedCompanyRecord,
        ) -> None:
            accumulator = counts.get(manifest.dataset_id)
            if accumulator is None:
                raise MigrationFoundationError(
                    "Company projection model binding changed"
                )
            accumulator.require_manifest(manifest)
            logical = CompanyLogicalRecord(accumulator.model, ordinal, record)
            accumulator.add(logical, consume_logical, consume_context, cancellation)

        verified_models = self._verifier.scan_accepted_rows(
            accepted.package,
            accepted.scope,
            emit,
            cancellation=cancellation,
        )
        summaries = tuple(
            counts[model.manifest.dataset_id].receipt() for model in models
        )
        require_not_cancelled(cancellation)
        self._admission.assert_current(accepted, actor=actor)
        require_not_cancelled(cancellation)
        return CompanySourceProjection(
            CompanySourceProjectionReceipt(accepted.receipt, summaries),
            models,
            verified_models,
        )


class _ProjectionCounts:
    """Bounded ordinal counters, never a materialized table of business values."""

    def __init__(self, model: CompanyProjectionModel) -> None:
        self.model = model
        self.logical_count = 0
        self.context_counts = {context.context_hash: 0 for context in model.contexts}
        self._verified_manifest: OdooCompanyCaptureManifest | None = None

    def require_manifest(self, manifest: OdooCompanyCaptureManifest) -> None:
        # The verifier reuses its manifest for every row. Compare the complete
        # page inventory once, not once per captured record.
        if manifest is not self._verified_manifest:
            if manifest != self.model.manifest:
                raise MigrationFoundationError(
                    "Company projection model binding changed"
                )
            self._verified_manifest = manifest

    def add(
        self,
        logical: CompanyLogicalRecord,
        consume_logical: Callable[[CompanyLogicalRecord], None] | None,
        consume_context: Callable[[CompanyContextRecord, int], None] | None,
        cancellation: CancellationProbe | None,
    ) -> None:
        self.logical_count += 1
        if logical.origin.row_ordinal != self.logical_count:
            raise MigrationFoundationError(
                "Company logical rows are incomplete or reordered"
            )
        if consume_logical is not None:
            consume_logical(logical)
        if consume_context is None:
            for context_hash in logical.visible_contexts:
                require_not_cancelled(cancellation)
                self.context_counts[context_hash] += 1
        else:
            for context in logical.visible_records():
                require_not_cancelled(cancellation)
                context_hash = context.context.context_hash
                self.context_counts[context_hash] += 1
                consume_context(context, self.context_counts[context_hash])

    def receipt(self) -> CompanyModelProjectionReceipt:
        manifest = self.model.manifest
        expected = (
            manifest.context_row_counts
            if len(manifest.context_hashes) == 1
            else manifest.context_row_counts[1:]
        )
        actual = tuple(self.context_counts.values())
        if self.logical_count != manifest.row_count or actual != expected:
            raise MigrationFoundationError(
                "Company source projection counts differ from capture"
            )
        return CompanyModelProjectionReceipt(
            manifest.dataset_id,
            manifest.plan_hash,
            manifest.snapshot_hash,
            self.logical_count,
            tuple(self.context_counts.items()),
        )
