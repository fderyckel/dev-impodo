"""Immutable control references for group-owned child DRAFT workspaces."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from uuid import UUID, uuid5

from impodo.domain.odoo.company import OdooCompanySelection
from impodo.domain.project.foundation import (
    MigrationFoundationError,
    require_hash,
    require_revision,
    require_uuid,
)
from impodo.domain.run.models import MigrationRunPurpose
from impodo.domain.run.setup import MigrationRunTargetSetup
from impodo.domain.serialization import canonical_json, content_hash
from impodo.domain.shared.models import target_identity_hash
from impodo.domain.workspace.models import MigrationWorkspace


@dataclass(frozen=True, slots=True)
class CompanyChildContextProjection:
    """Reference a singleton of the accepted source, not a new source snapshot."""

    source_context_hash: str
    destination_context_hash: str
    source_selection_hash: str
    source_schema_hash: str
    source_origins_hash: str
    relationship_scope_hash: str
    match_plan_hash: str
    datasets: tuple[tuple[str, str, str, int], ...]

    def __post_init__(self) -> None:
        for name in (
            "source_context_hash",
            "destination_context_hash",
            "source_selection_hash",
            "source_schema_hash",
            "source_origins_hash",
            "relationship_scope_hash",
            "match_plan_hash",
        ):
            require_hash(getattr(self, name), name)
        ids = tuple(item[0] for item in self.datasets)
        if (
            not ids
            or len(set(ids)) != len(ids)
            or any(
                not dataset or type(count) is not int or count < 0
                for dataset, _, _, count in self.datasets
            )
        ):
            raise MigrationFoundationError(
                "Company child source projection is incomplete"
            )
        for _, plan_hash, snapshot_hash, _ in self.datasets:
            require_hash(plan_hash, "capture_plan_hash")
            require_hash(snapshot_hash, "capture_snapshot_hash")

    @property
    def content_hash(self) -> str:
        return content_hash(asdict(self))


def company_child_owner_id(
    group_id: str, draft_revision: int, source_context_hash: str, *, workspace: bool,
) -> str:
    """Derive one deterministic prospective local child identity, not an admission."""
    kind = "workspace" if workspace else "run"
    return str(uuid5(UUID(group_id), f"draft-{draft_revision}:{source_context_hash}:{kind}"))


@dataclass(frozen=True, slots=True)
class CompanyGroupChildDraftRequest:
    """Exact group-revision provisioning intent, never child transfer authority."""

    group_id: str
    project_id: str
    data_version_id: str
    draft_revision: int
    draft_hash: str
    operation_id: str
    purpose: MigrationRunPurpose
    contexts: tuple[CompanyChildContextProjection, ...]

    def __post_init__(self) -> None:
        for name in ("group_id", "project_id", "data_version_id", "operation_id"):
            require_uuid(getattr(self, name), name)
        require_revision(self.draft_revision, "draft_revision")
        require_hash(self.draft_hash, "draft_hash")
        if not isinstance(self.purpose, MigrationRunPurpose):
            raise MigrationFoundationError("Choose a supported child run purpose")
        if not self.contexts or len(
            {item.source_context_hash for item in self.contexts}
        ) != len(self.contexts):
            raise MigrationFoundationError("Company child contexts are incomplete")

    def to_dict(self) -> dict[str, object]:
        return asdict(self)

    @property
    def request_hash(self) -> str:
        return content_hash(self.to_dict())

    def owner_id(
        self, context: CompanyChildContextProjection, *, workspace: bool
    ) -> str:
        """Derive stable local identities from this actual immutable draft revision."""
        return company_child_owner_id(
            self.group_id, self.draft_revision, context.source_context_hash,
            workspace=workspace,
        )


@dataclass(frozen=True, slots=True)
class CompanyGroupChildDraft:
    projection: CompanyChildContextProjection
    migration_run_id: str
    workspace_id: str
    run_number: int

    def __post_init__(self) -> None:
        require_uuid(self.migration_run_id, "migration_run_id")
        require_uuid(self.workspace_id, "workspace_id")
        if type(self.run_number) is not int or self.run_number < 1:
            raise MigrationFoundationError("Invalid company child run number")


@dataclass(frozen=True, slots=True, repr=False)
class CompanyGroupChildTargetContext:
    """Group-owned setup and its protected singleton; not a TargetBinding."""

    child: CompanyGroupChildDraft
    setup: MigrationRunTargetSetup
    company: OdooCompanySelection

    def __post_init__(self) -> None:
        if (
            self.setup.migration_run_id != self.child.migration_run_id
            or self.setup.company_workspace_id != self.child.workspace_id
            or self.setup.revision != 1
            or self.setup.company_binding_hash != self.company.binding_hash
            or self.company.context_hash
            != self.child.projection.destination_context_hash
            or self.company.target_hash
            != target_identity_hash(
                connection_mode=self.setup.connection_mode,
                base_url=self.setup.base_url,
                database=self.setup.database,
            )
        ):
            raise MigrationFoundationError("Company child target context changed")


@dataclass(frozen=True, slots=True)
class CompanyGroupChildDraftReceipt:
    """Immutable DRAFT roots and context references, even before stores are linked."""

    request: CompanyGroupChildDraftRequest
    children: tuple[CompanyGroupChildDraft, ...]

    def __post_init__(self) -> None:
        if tuple(child.projection for child in self.children) != self.request.contexts:
            raise MigrationFoundationError("Company child contexts changed")
        if len({child.run_number for child in self.children}) != len(self.children):
            raise MigrationFoundationError("Duplicate company child run numbers")
        for child in self.children:
            if child.migration_run_id != self.request.owner_id(
                child.projection, workspace=False
            ) or child.workspace_id != self.request.owner_id(
                child.projection, workspace=True
            ):
                raise MigrationFoundationError("Company child draft identity changed")

    def to_dict(self) -> dict[str, object]:
        return {
            "contract_version": 1,
            "request": self.request.to_dict(),
            "children": [asdict(child) for child in self.children],
        }

    @property
    def content_hash(self) -> str:
        return content_hash(self.to_dict())

    @classmethod
    def from_dict(cls, value: object) -> CompanyGroupChildDraftReceipt:
        try:
            payload = _mapping(value)
            request = _mapping(payload["request"])
            checked = CompanyGroupChildDraftRequest(
                group_id=request["group_id"],
                project_id=request["project_id"],
                data_version_id=request["data_version_id"],
                draft_revision=request["draft_revision"],
                draft_hash=request["draft_hash"],
                operation_id=request["operation_id"],
                purpose=MigrationRunPurpose(request["purpose"]),
                contexts=tuple(_projection(item) for item in request["contexts"]),
            )
            receipt = cls(
                checked,
                tuple(
                    CompanyGroupChildDraft(
                        projection=_projection(child["projection"]),
                        migration_run_id=child["migration_run_id"],
                        workspace_id=child["workspace_id"],
                        run_number=child["run_number"],
                    )
                    for child in payload["children"]
                ),
            )
            if canonical_json(receipt.to_dict()) != canonical_json(payload):
                raise ValueError("shape")
            return receipt
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            raise MigrationFoundationError(
                "Stored company child draft receipt is invalid"
            ) from error


@dataclass(frozen=True, slots=True)
class CompanyGroupChildReservation:
    """Internal exact reserved roots; only the linked committed receipt is public."""

    receipt: CompanyGroupChildDraftReceipt
    workspaces: tuple[MigrationWorkspace, ...]
    committed: bool


def _mapping(value: object) -> dict:
    if not isinstance(value, dict):
        raise TypeError("mapping")
    return value


def _projection(value: object) -> CompanyChildContextProjection:
    payload = _mapping(value)
    return CompanyChildContextProjection(
        **{
            **payload,
            "datasets": tuple(tuple(item) for item in payload["datasets"]),
        }
    )
