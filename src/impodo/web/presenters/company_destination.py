"""Present a compact collective company decision without exposing private IDs."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from itertools import islice
from typing import TYPE_CHECKING

from impodo.application.data_version.company_group_review_service import (
    CompanyReviewKeepControls,
    company_review_keep_controls,
)
from impodo.domain.odoo.company_transfer import (
    OdooCompanyHierarchyEntry,
    OdooCompanyTransferAccess,
)
from impodo.domain.project.foundation import MigrationFoundationError
from impodo.domain.shared.access import Actor, Capability
from impodo.domain.source_snapshot import EncodedSourceCell, SourceCellKind
from impodo.domain.workspace.workbench import SourceMode
from impodo.web.company_destination_review import CompanyDestinationReview

from .project_workspace_action import ProjectOverviewAction

if TYPE_CHECKING:
    from impodo.application.data_version.company_group_approval_service import (
        CompanyGroupReviewStatus,
    )
    from impodo.application.data_version.company_group_draft_contracts import (
        CompanyGroupDraftManifest,
    )
    from impodo.application.data_version.company_group_execution_service import (
        CompanyGroupExecutionStatus,
    )
    from impodo.application.data_version.company_source_projection import (
        CompanySourceMatchingDescription,
    )
    from impodo.domain.odoo.company_projection_mapping import CompanyProjectionMapping
    from impodo.web.company_group_review_jobs import CompanyGroupReviewJob


@dataclass(frozen=True, slots=True)
class CompanyOption:
    ordinal: int
    name: str


@dataclass(frozen=True, slots=True)
class CompanyMappingRow:
    source: str
    selected: int | None
    selected_name: str


@dataclass(frozen=True, slots=True)
class CompanyDestinationReviewView:
    token: str
    operation_id: str
    expected_revision: int
    rows: tuple[CompanyMappingRow, ...]
    choices: tuple[CompanyOption, ...]
    checked: bool
    searchable: bool


def _labels(access: OdooCompanyTransferAccess, entries: tuple[OdooCompanyHierarchyEntry, ...]) -> tuple[str, ...]:
    by_id = {entry.company.company_id: entry.company.name for entry in access.companies}
    labels = tuple(
        entry.company.name + (
            f" — branch of {by_id.get(entry.parent_company_id, 'unavailable parent')}"
            if entry.parent_company_id is not None else ""
        )
        for entry in entries
    )
    # The reader may see identical names/hierarchies. Do not infer a match.
    # Distinct stable option numbers identify the reviewed list, never an Odoo ID.
    counts = Counter(labels)
    return tuple(
        f"{label} (option {ordinal})" if counts[label] > 1 else label
        for ordinal, label in enumerate(labels, 1)
    )


def company_destination_review_view(review: CompanyDestinationReview) -> CompanyDestinationReviewView:
    """Project just visible company labels and opaque list ordinals for one form."""
    discovery = review.discovery
    source = _labels(discovery.source_scope.choice.discovery, discovery.source_scope.choice.selected.companies)
    destination = _labels(discovery.access, discovery.access.companies)
    # Retain ordinary selects for modest choices; large groups share one
    # searchable list instead of source×destination repeated option elements.
    searchable = len(source) * len(destination) > 10_000
    if searchable:
        destination = tuple(f"{name} — choice {ordinal}" for ordinal, name in enumerate(destination, 1))
    selected = review.selections if len(review.selections) == len(source) else (None,) * len(source)
    return CompanyDestinationReviewView(
        review.token, review.operation_id, review.expected_revision or 0,
        tuple(CompanyMappingRow(
            name, ordinal, destination[ordinal - 1] if ordinal is not None and 1 <= ordinal <= len(destination) else "",
        ) for name, ordinal in zip(source, selected, strict=True)),
        tuple(CompanyOption(ordinal, name) for ordinal, name in enumerate(destination, 1)),
        review.receipt is not None,
        searchable,
    )


def company_destination_href(project_id: str, source_workspace_id: str) -> str:
    """Use the project-owned Stage 4 entry, never an ordinary workspace route."""
    return f"/projects/{project_id}/company-transfer/{source_workspace_id}/destination"


def company_destination_project_action(
    project_id: str,
    source_workspace_id: str,
    *,
    actor: Actor,
    has_saved_draft: bool = False,
    review: CompanyGroupReviewStatus | None = None,
    execution: CompanyGroupExecutionStatus | None = None,
    active: CompanyGroupReviewJob | None = None,
) -> ProjectOverviewAction:
    """Navigate to recorded group progress without granting any load authority."""
    can_review = all(actor.has(capability) for capability in (
        Capability.PROJECT_EDIT, Capability.PROTECTED_EVIDENCE_READ,
        Capability.SCHEMA_DISCOVER, Capability.MAPPING_EDIT, Capability.EXPORT_PLAN_APPROVE,
    ))
    href = company_destination_href(project_id, source_workspace_id)
    if can_review and active is not None:
        labels = {
            "matching": (4, "Checking company records"),
            "keep": (5, "Saving company review choice"),
            "prepare": (5, "Preparing group review"),
            "preflight": (5, "Checking group review"),
            "approve": (5, "Recording group approval"),
            "execute": (6, "Loading company updates"),
            "recover": (6, "Verifying original group load"),
        }
        stage, title = labels[active.phase]
        return ProjectOverviewAction(
            "current", "In progress", title, f"Stage {stage} of 6", "View progress",
            href + f"/matching/progress/{active.operation_id}", SourceMode.ODOO,
        )
    if can_review and has_saved_draft:
        return _saved_group_action(href + "/matching", review, execution)
    return ProjectOverviewAction(
        "current", "In progress", "Connect and match destination",
        "Stage 4 of 6 · Accepted company source",
        "Continue destination" if can_review else None,
        href if can_review else None,
        SourceMode.ODOO,
    )


def _saved_group_action(
    href: str,
    review: CompanyGroupReviewStatus | None,
    execution: CompanyGroupExecutionStatus | None,
) -> ProjectOverviewAction:
    """Summarize only committed controls; the matching route rechecks current authority."""
    if execution is not None and execution.stage in {
        "GROUP_NATIVE_DISPATCH_STARTED", "GROUP_NATIVE_DISPATCH_VERIFIED"
    }:
        verified = execution.stage == "GROUP_NATIVE_DISPATCH_VERIFIED"
        return ProjectOverviewAction(
            "complete" if verified else "attention",
            "Verified" if verified else "Needs attention",
            "Group transfer verified" if verified else "Verify original group load",
            f"Stage 6 of 6 · {execution.verified_children} of {execution.total_children} company loads verified",
            "View group results" if verified else "Review original load",
            href, SourceMode.ODOO,
        )
    if execution is not None and execution.stage == "INTENT_RESERVED":
        title, detail, label = (
            "Original group load reserved", "Stage 6 of 6 · Review original reservation", "Open group load"
        )
    elif review is not None and review.approval is not None:
        title, detail, label = (
            "Approved group review", "Stage 6 of 6 · Review current load authority", "Open group review"
        )
    elif review is not None and review.compilation is not None:
        title, detail, label = (
            "Review group transfer", "Stage 5 of 6 · Prepared company contexts", "Continue group review"
        )
    else:
        title, detail, label = (
            "Review company matches", "Stage 4 of 6 · Saved group draft", "Continue group review"
        )
    return ProjectOverviewAction("current", "In progress", title, detail, label, href, SourceMode.ODOO)


_FIELD_PAGE_SIZE = 20


@dataclass(frozen=True, slots=True, repr=False)
class CompanyReviewField:
    """One saved scalar comparison and its reviewed operation, without native IDs."""

    field: str
    scope: str
    companies: tuple[str, ...]
    source: str
    destination: str
    status: str
    action: str
    issues: tuple[str, ...]
    keep_effect_key: str | None = None
    keep_selected: bool = False


@dataclass(frozen=True, slots=True, repr=False)
class CompanyReviewRecord:
    """Value-safe presentation of one authenticated logical record and field page."""

    model: str
    row_ordinal: int
    record_number: int
    record_count: int
    revision: int
    draft_hash: str
    status: str
    issues: tuple[str, ...]
    matches: tuple[tuple[str, tuple[str, ...]], ...]
    membership: tuple[tuple[str, str], ...]
    field_page: int
    field_pages: int
    fields: tuple[CompanyReviewField, ...]
    comparison_hash: str | None = None
    membership_keep_selected: bool | None = None


def company_review_record_position(
    manifest: CompanyGroupDraftManifest, record_number: int
) -> tuple[int, int]:
    """Find one logical record in one protected storage page without reading rows."""
    if not 1 <= record_number <= manifest.row_count:
        raise MigrationFoundationError("Choose a record in this saved group review")
    remaining = record_number
    for page in manifest.pages:
        if remaining <= page.row_count:
            return page.page_number, remaining - 1
        remaining -= page.row_count
    raise MigrationFoundationError("Saved group review record coverage changed")


def _review_mapping(value: object) -> dict:
    if not isinstance(value, dict):
        raise MigrationFoundationError("Saved company record review is unavailable")
    return value


def _review_label(value: object) -> str:
    names = {
        "UPDATE_CANDIDATE": "Proposed update", "CREATE_CANDIDATE": "Proposed creation",
        "KEEP_DESTINATION": "Keep destination", "BLOCKED": "Needs attention",
        "REUSE": "Use existing", "SHARED": "Shared across companies",
        "COMPANY": "Per company", "ROOT_COMPANY": "Company root",
    }
    if not isinstance(value, str):
        raise MigrationFoundationError("Saved company review decision is unavailable")
    return names.get(value, value.replace("_", " ").capitalize())


def _review_cell(value: object) -> str:
    raw = _review_mapping(value)
    try:
        if type(raw["kind"]) is not int or (raw["text"] is not None and not isinstance(raw["text"], str)):
            raise ValueError("cell")
        kind = SourceCellKind(raw["kind"])
        cell = EncodedSourceCell(kind, raw["text"])
        # Validate the type rather than displaying an untyped Boolean or number.
        cell.to_python()
    except (KeyError, ValueError, TypeError) as error:
        raise MigrationFoundationError("Saved company review cell is unavailable") from error
    if kind is SourceCellKind.NULL:
        return "(Blank)"
    if kind is SourceCellKind.STRING:
        return cell.text or "(Empty text)"
    return f"{cell.text} ({kind.name.lower()})"


def _company_names(identifiers, known: Mapping[int, str]) -> str:
    if identifiers is None:
        return "Unavailable"
    if not identifiers:
        return "None observed"
    names = tuple(known.get(identifier) for identifier in identifiers)
    missing = names.count(None)
    display = [name for name in names if name is not None]
    if missing:
        display.append(f"{missing} company names unavailable")
    return ", ".join(display)


def _review_membership(row: dict, mapping: CompanyProjectionMapping) -> tuple[tuple[str, str], ...]:
    source = _review_mapping(row["source_membership"])
    if source["field_name"] is None:
        return ()
    source_names = {entry.company.company_id: entry.company.name for entry in mapping.source_scope.choice.discovery.companies}
    dest_names = {entry.company.company_id: entry.company.name for entry in mapping.destination_choice.discovery.companies}
    direct = _review_mapping(_review_mapping(row["impact"])["direct"])
    decision = _review_mapping(_review_mapping(row["decision"])["membership"])
    return (
        ("Observed source memberships", _company_names(source["observed_source_company_ids"], source_names)),
        ("Mapped destination memberships", _company_names(tuple(item["destination_company_id"] for item in source["mapped_memberships"]), dest_names)),
        ("Observed destination memberships", _company_names((*direct["observed_selected_company_ids"], *direct["observed_outside_company_ids"]), dest_names)),
        ("Saved membership decision", _review_label(decision["action"])),
    )


def _review_fields(
    row: dict, labels: Mapping[str, str], contexts: Mapping[str, str],
    controls: CompanyReviewKeepControls | None,
) -> Iterator[CompanyReviewField]:
    decision = _review_mapping(row["decision"])
    available = dict(controls.effects) if controls is not None else {}
    for item, effect_decision in zip(row["comparisons"], decision["effects"], strict=True):
        effect = _review_mapping(item["effect"])
        name = effect["field_name"]
        raw_key = effect_decision.get("effect_key") if controls is not None else None
        key = raw_key if isinstance(raw_key, str) and raw_key in available else None
        for comparison in item["comparisons"]:
            status = comparison["status"]
            dest = (
                "Unavailable" if status in {"UNAVAILABLE", "IDENTITY_BLOCKED", "TARGET_MISSING"}
                else _review_cell(comparison["destination_value"])
            )
            yield CompanyReviewField(
                labels.get(name, name), _review_label(effect["value_scope"]),
                tuple(contexts[key] for key in comparison["source_context_hashes"]),
                _review_cell(comparison["source_value"]), dest, _review_label(status),
                _review_label(effect_decision["action"]),
                tuple(_review_label(issue) for issue in effect_decision["issues"]),
                key, available.get(key, False) if key is not None else False,
            )


def company_review_record(
    row: dict[str, object],
    description: CompanySourceMatchingDescription,
    mapping: CompanyProjectionMapping,
    *,
    record_number: int,
    record_count: int,
    revision: int,
    draft_hash: str,
    field_page: int,
    editable: bool = False,
) -> CompanyReviewRecord:
    """Present exact saved values/decisions for one logical record, never writer inputs."""
    try:
        raw = _review_mapping(row)
        dataset = next(item for item in description.datasets if item.dataset_id == row["dataset_id"])
        model = next(item for item in description.models if item.name == dataset.name)
        labels = {field.name: f"{field.label} ({field.name})" if field.label != field.name else field.name for field in model.fields}
        source_names = {entry.company.company_id: entry.company.name for entry in mapping.source_scope.choice.selected.companies}
        contexts = {
            item.source.context_hash: f"{source_names[item.source.company_id]} → {item.destination_company.name}"
            for item in mapping.contexts
        }
        identity = _review_mapping(row["identity"])
        groups: dict[str, list[str]] = {}
        for check in identity["decisions"]:
            groups.setdefault(_review_label(check["status"]), []).append(contexts[check["context_hash"]])
        field_count = sum(len(item["comparisons"]) for item in raw["comparisons"])
        pages = max(1, (field_count + _FIELD_PAGE_SIZE - 1) // _FIELD_PAGE_SIZE)
        if not 1 <= field_page <= pages:
            raise MigrationFoundationError("Choose a field page in this saved record")
        first = (field_page - 1) * _FIELD_PAGE_SIZE
        controls = company_review_keep_controls(row) if editable else None
        fields = tuple(islice(_review_fields(raw, labels, contexts, controls), first, first + _FIELD_PAGE_SIZE))
        decision = _review_mapping(row["decision"])
        return CompanyReviewRecord(
            f"{model.label} ({model.name})", raw["row_ordinal"], record_number, record_count,
            revision, draft_hash, _review_label(decision["status"]),
            tuple(_review_label(issue) for issue in decision["issues"]),
            tuple((status, tuple(names)) for status, names in groups.items()),
            _review_membership(row, mapping), field_page, pages, fields,
            controls.comparison_hash if controls is not None else None,
            controls.membership if controls is not None else None,
        )
    except (KeyError, TypeError, ValueError, StopIteration) as error:
        raise MigrationFoundationError("Saved company record review changed") from error
