"""Value-free group draft ownership and immutable protected revision receipts."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import datetime

from impodo.application.data_version.company_acceptance_receipt import (
    CompanySourceAcceptanceReceipt,
)
from impodo.application.data_version.company_group_review_service import (
    CompanyGroupReviewTotals,
)
from impodo.domain.project.foundation import (
    MigrationFoundationError,
    require_aware,
    require_hash,
    require_revision,
    require_uuid,
)
from impodo.domain.serialization import canonical_json, content_hash
from impodo.domain.shared.access import ActorIdentity


@dataclass(frozen=True, slots=True)
class CompanyGroupDraftOwner:
    """A group over one accepted DataVersion and the actual setup workspaces."""

    group_id: str
    project_id: str
    data_version_id: str
    source_workspace_id: str
    destination_workspace_id: str

    def __post_init__(self) -> None:
        for name in self.__dataclass_fields__:
            require_uuid(getattr(self, name), name)


@dataclass(frozen=True, slots=True)
class CompanyGroupDraftAuthority:
    """Exact checked destination verification, not a credential or write grant."""

    destination_binding_hash: str
    destination_scope_hash: str
    destination_generation_hash: str
    destination_target_hash: str
    destination_read_principal_hash: str
    destination_credential_binding_hash: str
    destination_workspace_revision: int
    odoo_major: int

    def __post_init__(self) -> None:
        for name in self.__dataclass_fields__:
            if name.endswith("_hash"):
                require_hash(getattr(self, name), name)
        require_revision(
            self.destination_workspace_revision, "destination_workspace_revision"
        )
        if type(self.odoo_major) is not int or self.odoo_major not in (19, 20):
            raise MigrationFoundationError(
                "Company group draft destination version is unsupported"
            )


@dataclass(frozen=True, slots=True)
class CompanyGroupDraftRequest:
    """One exact checked draft publication request; no native operation is authorized."""

    owner: CompanyGroupDraftOwner
    operation_id: str
    expected_revision: int | None
    acceptance: CompanySourceAcceptanceReceipt
    projection_hash: str
    mapping_hash: str
    review_hash: str
    order_hash: str
    ownership_hash: str
    context_plan_hashes: tuple[tuple[str, str], ...]
    authority: CompanyGroupDraftAuthority
    totals: CompanyGroupReviewTotals

    def __post_init__(self) -> None:
        require_uuid(self.operation_id, "operation_id")
        if self.expected_revision is not None:
            require_revision(self.expected_revision)
        for value in (
            self.projection_hash,
            self.mapping_hash,
            self.review_hash,
            self.order_hash,
            self.ownership_hash,
        ):
            require_hash(value, "company_group_draft_evidence_hash")
        contexts = set()
        for context_hash, plan_hash in self.context_plan_hashes:
            require_hash(context_hash, "company_context_hash")
            require_hash(plan_hash, "destination_match_plan_hash")
            if context_hash in contexts:
                raise MigrationFoundationError(
                    "Company group draft context is duplicated"
                )
            contexts.add(context_hash)
        if not contexts or (
            self.owner.project_id != self.acceptance.project_id
            or self.owner.data_version_id != self.acceptance.data_version_id
            or self.owner.source_workspace_id != self.acceptance.source_workspace_id
            or self.authority.destination_scope_hash
            == self.acceptance.database_scope_hash
            or any(
                type(value) is not int or value < 0
                for value in asdict(self.totals).values()
            )
        ):
            raise MigrationFoundationError(
                "Company group draft authority or totals are invalid"
            )

    @property
    def revision(self) -> int:
        """An initial draft starts at one; later drafts append exactly one revision."""
        return (self.expected_revision or 0) + 1

    @property
    def row_count(self) -> int:
        """The number of protected logical rows in the draft."""
        return sum(asdict(self.totals).values())

    @property
    def request_hash(self) -> str:
        """Bind exact group, operation identity, authority and reviewed intent."""
        return content_hash(self.to_dict())

    def to_dict(self) -> dict[str, object]:
        """Encode local control facts only, without private record/company IDs."""
        return {
            "contract_version": 1,
            "owner": asdict(self.owner),
            "operation_id": self.operation_id,
            "expected_revision": self.expected_revision,
            "acceptance": self.acceptance.to_dict(),
            "projection_hash": self.projection_hash,
            "mapping_hash": self.mapping_hash,
            "review_hash": self.review_hash,
            "order_hash": self.order_hash,
            "ownership_hash": self.ownership_hash,
            "context_plan_hashes": self.context_plan_hashes,
            "authority": asdict(self.authority),
            "totals": asdict(self.totals),
        }

    @classmethod
    def from_dict(cls, value: object) -> CompanyGroupDraftRequest:
        """Reject unknown or incomplete contracts instead of inferring lost evidence."""
        try:
            payload = _mapping(value)
            request = cls(
                owner=CompanyGroupDraftOwner(**_mapping(payload["owner"])),
                operation_id=payload["operation_id"],
                expected_revision=payload["expected_revision"],
                acceptance=CompanySourceAcceptanceReceipt.from_dict(
                    payload["acceptance"]
                ),
                projection_hash=payload["projection_hash"],
                mapping_hash=payload["mapping_hash"],
                review_hash=payload["review_hash"],
                order_hash=payload["order_hash"],
                ownership_hash=payload["ownership_hash"],
                context_plan_hashes=tuple(
                    tuple(item) for item in payload["context_plan_hashes"]
                ),
                authority=CompanyGroupDraftAuthority(**_mapping(payload["authority"])),
                totals=CompanyGroupReviewTotals(**_mapping(payload["totals"])),
            )
            if canonical_json(request.to_dict()) != canonical_json(payload):
                raise ValueError("shape")
            return request
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            raise MigrationFoundationError(
                "Stored company group draft request is invalid"
            ) from error


@dataclass(frozen=True, slots=True)
class CompanyGroupDraftArtifactReference:
    """Authenticated immutable artifact pointer, never the protected contents."""

    artifact_id: str
    logical_hash: str
    artifact_hash: str
    size_bytes: int

    def __post_init__(self) -> None:
        require_uuid(self.artifact_id, "artifact_id")
        require_hash(self.logical_hash, "logical_hash")
        require_hash(self.artifact_hash, "artifact_hash")
        if type(self.size_bytes) is not int or self.size_bytes < 1:
            raise MigrationFoundationError(
                "Company group draft artifact size is invalid"
            )


@dataclass(frozen=True, slots=True, repr=False)
class CompanyGroupDraftRevision:
    """A committed DRAFT receipt; neither child ownership nor transfer approval."""

    request: CompanyGroupDraftRequest
    manifest: CompanyGroupDraftArtifactReference
    actor: ActorIdentity
    created_at: datetime

    def __post_init__(self) -> None:
        require_aware(self.created_at, "created_at")

    @property
    def content_hash(self) -> str:
        """Identify the exact committed draft and protected evidence."""
        return content_hash(self.to_dict())

    @property
    def revision(self) -> int:
        """The committed optimistic group revision."""
        return self.request.revision

    def to_dict(self) -> dict[str, object]:
        """Persist only DRAFT state, exact request, actor and artifact reference."""
        return {
            "contract_version": 1,
            "state": "DRAFT",
            "request": self.request.to_dict(),
            "manifest": asdict(self.manifest),
            "actor": asdict(self.actor),
            "created_at": self.created_at.isoformat(),
        }

    @classmethod
    def from_dict(cls, value: object) -> CompanyGroupDraftRevision:
        """Read only this DRAFT contract; other lifecycle states are unsupported."""
        try:
            payload = _mapping(value)
            revision = cls(
                request=CompanyGroupDraftRequest.from_dict(payload["request"]),
                manifest=CompanyGroupDraftArtifactReference(
                    **_mapping(payload["manifest"])
                ),
                actor=ActorIdentity(**_mapping(payload["actor"])),
                created_at=datetime.fromisoformat(payload["created_at"]),
            )
            if canonical_json(revision.to_dict()) != canonical_json(payload):
                raise ValueError("shape")
            return revision
        except (ValueError, TypeError, KeyError, AttributeError) as error:
            raise MigrationFoundationError(
                "Stored company group draft revision is invalid"
            ) from error


def _mapping(value: object) -> dict:
    if not isinstance(value, Mapping):
        raise TypeError("mapping")
    return dict(value)


@dataclass(frozen=True, slots=True)
class CompanyGroupDraftPageReference:
    """One ordered bounded page of protected logical review rows."""

    page_number: int
    row_count: int
    artifact: CompanyGroupDraftArtifactReference

    def __post_init__(self) -> None:
        require_revision(self.page_number, "page_number")
        require_revision(self.row_count, "row_count")


@dataclass(frozen=True, slots=True, repr=False)
class CompanyGroupDraftManifest:
    """Authenticated protected draft presentation and its complete page references."""

    request_hash: str
    header: Mapping[str, object]
    pages: tuple[CompanyGroupDraftPageReference, ...]
    row_count: int

    def __post_init__(self) -> None:
        require_hash(self.request_hash, "request_hash")
        if (
            type(self.row_count) is not int
            or self.row_count < 0
            or sum(item.row_count for item in self.pages) != self.row_count
            or any(
                item.page_number != index for index, item in enumerate(self.pages, 1)
            )
            or len({item.artifact.artifact_id for item in self.pages})
            != len(self.pages)
        ):
            raise MigrationFoundationError("Company group draft pages are incomplete")

    def to_dict(self) -> dict[str, object]:
        """Encode protected evidence only for the authenticated store."""
        return {
            "contract_version": 1,
            "request_hash": self.request_hash,
            "header": dict(self.header),
            "pages": [asdict(page) for page in self.pages],
            "row_count": self.row_count,
        }

    @classmethod
    def from_dict(cls, value: object) -> CompanyGroupDraftManifest:
        """Read the exact protected manifest and page contract."""
        try:
            payload = _mapping(value)
            manifest = cls(
                request_hash=payload["request_hash"],
                header=_mapping(payload["header"]),
                pages=tuple(
                    CompanyGroupDraftPageReference(
                        page_number=item["page_number"],
                        row_count=item["row_count"],
                        artifact=CompanyGroupDraftArtifactReference(
                            **_mapping(item["artifact"])
                        ),
                    )
                    for item in payload["pages"]
                ),
                row_count=payload["row_count"],
            )
            if canonical_json(manifest.to_dict()) != canonical_json(payload):
                raise ValueError("shape")
            return manifest
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            raise MigrationFoundationError(
                "Protected company group draft manifest is invalid"
            ) from error


@dataclass(frozen=True, slots=True, repr=False)
class CompanyGroupDraftStagedEvidence:
    """Caller-owned unpublished bytes plus exact manifest reference."""

    reference: CompanyGroupDraftArtifactReference
    manifest: CompanyGroupDraftManifest
