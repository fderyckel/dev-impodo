"""Consolidate protected logical review decisions without approving any write.

This candidate retains the shared per-context dependency projections and the
exact source/destination comparison meaning. A later persisted group and child
review lifecycle must independently re-admit authority, order and preflight.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field, replace

from impodo.application.data_version.company_group_identity_service import (
    CompanyContextMatchEvidence,
    CompanyGroupIdentityCandidate,
)
from impodo.application.data_version.company_group_order_review import (
    CompanyGroupOrderCandidate,
)
from impodo.domain.odoo.company_group_identity import CompanyLogicalIdentityStatus
from impodo.domain.odoo.company_group_review_decisions import (
    CompanyLogicalReviewDecision,
    CompanyLogicalReviewStatus,
    CompanyReviewKeepChoices,
    review_company_logical_decision,
)
from impodo.domain.odoo_source_capture import CancellationProbe, require_not_cancelled
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationFoundationError,
    require_hash,
)
from impodo.domain.serialization import CanonicalJsonObjectHasher, canonical_json


@dataclass(frozen=True, slots=True, repr=False)
class CompanyGroupReviewChoice:
    """Explicit keep decisions for one exact protected logical candidate row."""

    dataset_id: str
    row_ordinal: int
    keep: CompanyReviewKeepChoices


@dataclass(frozen=True, slots=True, repr=False)
class CompanyGroupKeepEdit:
    """One exact immutable-row KEEP toggle; no destination value input."""

    dataset_id: str
    row_ordinal: int
    comparison_hash: str
    effect_key: str | None
    keep: bool

    def __post_init__(self) -> None:
        if (
            not isinstance(self.dataset_id, str) or not self.dataset_id
            or type(self.row_ordinal) is not int
            or self.row_ordinal < 1 or type(self.keep) is not bool
        ):
            raise MigrationFoundationError("Invalid company review choice")
        require_hash(self.comparison_hash, "company_comparison_hash")
        if self.effect_key is not None:
            require_hash(self.effect_key, "company_effect_key")


def company_keep_toggle_available(
    identity_status: str,
    handling: str,
    action: str,
    *,
    already_kept: bool,
    membership: bool = False,
) -> bool:
    """Only explicit choices on a matched, editable record may be toggled."""
    return (
        identity_status == CompanyLogicalIdentityStatus.MATCHED
        and handling == "transfer"
        and (
            already_kept or action == "BLOCKED"
            or (membership and action == "PRESERVE_OBSERVED")
            or (not membership and action == "UPDATE_CANDIDATE")
        )
    )


@dataclass(frozen=True, slots=True, repr=False)
class CompanyReviewKeepControls:
    """Opaque controls derived from an authenticated saved logical row."""

    comparison_hash: str
    effects: tuple[tuple[str, bool], ...]
    membership: bool | None


def company_review_keep_controls(row: dict[str, object]) -> CompanyReviewKeepControls:
    """Extract only eligible toggles, never business values or native IDs."""
    try:
        identity = row["identity"]
        decision = row["decision"]
        membership = row["source_membership"]
        if not isinstance(identity, dict) or not isinstance(decision, dict) or not isinstance(membership, dict):
            raise TypeError("review")
        comparison_hash = require_hash(decision["comparison_hash"], "company_comparison_hash")
        raw_keep = decision["keep"]
        keep = CompanyReviewKeepChoices(
            raw_keep["comparison_hash"], tuple(raw_keep["keep_effect_keys"]),
            raw_keep["keep_membership"],
        )
        if keep.comparison_hash != comparison_hash:
            raise ValueError("comparison")
        selected = set(keep.keep_effect_keys)
        keys = tuple(effect["effect_key"] for effect in decision["effects"])
        if len(set(keys)) != len(keys) or not selected <= set(keys):
            raise ValueError("effect coverage")
        effects = tuple(
            (require_hash(effect["effect_key"], "company_effect_key"), effect["effect_key"] in selected)
            for effect in decision["effects"]
            if company_keep_toggle_available(
                identity["status"], decision["destination_handling"], effect["action"],
                already_kept=effect["effect_key"] in selected,
            )
        )
        membership_control = (
            keep.keep_membership
            if membership["field_name"] is not None and company_keep_toggle_available(
                identity["status"], decision["destination_handling"], decision["membership"]["action"],
                already_kept=keep.keep_membership, membership=True,
            ) else None
        )
        return CompanyReviewKeepControls(comparison_hash, effects, membership_control)
    except (KeyError, TypeError, ValueError) as error:
        raise MigrationFoundationError("Saved company review controls changed") from error


def company_group_keep_edit_from_row(
    row: dict[str, object], *, comparison_hash: str, effect_key: str | None, keep: bool,
) -> CompanyGroupKeepEdit:
    """Reject forged or stale opaque controls before fresh destination reads."""
    controls = company_review_keep_controls(row)
    selected = controls.membership if effect_key is None else dict(controls.effects).get(effect_key)
    dataset_id, row_ordinal = row["dataset_id"], row["row_ordinal"]
    if (
        comparison_hash != controls.comparison_hash
        or selected is None or selected == keep
        or not isinstance(dataset_id, str) or type(row_ordinal) is not int
    ):
        raise MigrationConflictError("The company review choice changed")
    return CompanyGroupKeepEdit(dataset_id, row_ordinal, comparison_hash, effect_key, keep)


@dataclass(frozen=True, slots=True)
class CompanyGroupReviewTotals:
    """Logical record dispositions, not native writes or RPC call counts."""

    logical_creates: int
    logical_updates: int
    unchanged: int
    reuse_only: int
    blocked: int


@dataclass(frozen=True, slots=True, repr=False)
class CompanyGroupReviewCandidate:
    """A protected draft of the group review, distinct from child approvals."""

    projection_hash: str
    mapping_hash: str
    context_plan_hashes: tuple[tuple[str, str], ...]
    order: CompanyGroupOrderCandidate
    models: tuple[tuple[str, tuple[CompanyLogicalReviewDecision, ...]], ...]
    totals: CompanyGroupReviewTotals
    content_hash: str = field(repr=False)

    @property
    def decisions_complete(self) -> bool:
        """Review intent is unblocked, but not ready for execution or approval."""
        return self.totals.blocked == 0 and self.order.ready


def updated_company_group_keep_choices(
    identity: CompanyGroupIdentityCandidate,
    review: CompanyGroupReviewCandidate,
    edit: CompanyGroupKeepEdit,
    *,
    cancellation: CancellationProbe | None = None,
) -> tuple[CompanyGroupReviewChoice, ...]:
    """Preserve every existing choice and toggle only the exact checked row/effect."""
    if (
        identity.projection_hash != review.projection_hash
        or identity.mapping_hash != review.mapping_hash
        or identity.context_plan_hashes != review.context_plan_hashes
    ):
        raise MigrationConflictError("The checked company review changed")
    result = []
    found = False
    for (dataset_id, logical), (review_dataset, decisions) in zip(
        identity.review_models, review.models, strict=True
    ):
        require_not_cancelled(cancellation)
        if dataset_id != review_dataset:
            raise MigrationConflictError("The checked company review models changed")
        for row, decision in zip(logical, decisions, strict=True):
            require_not_cancelled(cancellation)
            if row.identity.origin != decision.origin:
                raise MigrationConflictError("The checked company review row changed")
            ordinal = decision.origin.row_ordinal
            keep = decision.keep_choices
            if dataset_id == edit.dataset_id and ordinal == edit.row_ordinal:
                if found or keep.comparison_hash != edit.comparison_hash:
                    raise MigrationConflictError("The company choice no longer matches this record")
                keep = _edited_keep_choice(row, decision, edit)
                found = True
            if keep.keep_effect_keys or keep.keep_membership:
                result.append(CompanyGroupReviewChoice(dataset_id, ordinal, keep))
    if not found:
        raise MigrationConflictError("The checked company review record is unavailable")
    return tuple(result)


def _edited_keep_choice(row, decision: CompanyLogicalReviewDecision, edit: CompanyGroupKeepEdit) -> CompanyReviewKeepChoices:
    keep = decision.keep_choices
    membership = edit.effect_key is None
    if membership:
        if row.membership.field_name is None:
            raise MigrationConflictError("This record has no reviewed company membership")
        selected = keep.keep_membership
        action = decision.membership.action
    else:
        effect = next((item for item in decision.effects if item.effect_key == edit.effect_key), None)
        if effect is None:
            raise MigrationConflictError("The company comparison no longer contains this field effect")
        selected = edit.effect_key in keep.keep_effect_keys
        action = effect.action
    if selected == edit.keep or not company_keep_toggle_available(
        row.identity.status, decision.destination_handling, action,
        already_kept=selected, membership=membership,
    ):
        raise MigrationConflictError("Choose an available company KEEP decision")
    if membership:
        return replace(keep, keep_membership=edit.keep)
    keys = set(keep.keep_effect_keys)
    if edit.effect_key is None:
        raise MigrationConflictError("The company field effect is unavailable")
    if edit.keep:
        keys.add(edit.effect_key)
    else:
        keys.remove(edit.effect_key)
    return replace(keep, keep_effect_keys=tuple(sorted(keys)))


def _group_model_handlings(
    identity: CompanyGroupIdentityCandidate,
    matches: Sequence[CompanyContextMatchEvidence],
    order: CompanyGroupOrderCandidate,
) -> dict[str, str]:
    """Preserve one exact model policy and dependency order in every context."""
    plan_hashes = tuple(
        (match.source_context_hash, match.plan.content_hash) for match in matches
    )
    if (
        identity.projection_hash != order.projection_hash
        or identity.mapping_hash != order.mapping_hash
        or identity.context_plan_hashes != plan_hashes
        or plan_hashes
        != tuple(
            (item.source_context_hash, item.destination_match_plan_hash)
            for item in order.contexts
        )
    ):
        raise MigrationFoundationError("Company group review evidence changed")
    if not matches:
        raise MigrationFoundationError("Company group review requires checked contexts")
    expected = tuple(dataset_id for dataset_id, _ in identity.models)
    if tuple(dataset_id for dataset_id, _ in identity.review_models) != expected or len(
        set(expected)
    ) != len(expected):
        raise MigrationFoundationError("Company logical review models changed")
    policies: dict[str, str] | None = None
    for context in matches:
        current = {
            model.dataset_id: model.destination_handling
            for model in context.plan.model_matches
        }
        if set(current) != set(expected) or (
            policies is not None and current != policies
        ):
            raise MigrationFoundationError("Company model review policies changed")
        policies = current
    if policies is None:
        raise MigrationFoundationError("Company model review policies are unavailable")
    return policies


def _choices_by_row(
    choices: Sequence[CompanyGroupReviewChoice],
) -> dict[tuple[str, int], CompanyReviewKeepChoices]:
    selected = {}
    for choice in choices:
        key = (choice.dataset_id, choice.row_ordinal)
        if (
            type(choice.row_ordinal) is not int
            or choice.row_ordinal < 1
            or key in selected
        ):
            raise MigrationFoundationError(
                "Company group review choices are duplicated or invalid"
            )
        selected[key] = choice.keep
    return selected


def build_company_group_review_candidate(
    identity: CompanyGroupIdentityCandidate,
    matches: Sequence[CompanyContextMatchEvidence],
    order: CompanyGroupOrderCandidate,
    *,
    choices: Sequence[CompanyGroupReviewChoice] = (),
    cancellation: CancellationProbe | None = None,
) -> CompanyGroupReviewCandidate:
    """Fold approved-to-review keep choices into the immutable comparison candidate.

    Choices can only omit proposed effects; unverifiable writes remain blocked.
    The row comparison hash rejects stale choices. This function does not store
    choices, generate child runs, or admit a native write.
    """
    require_not_cancelled(cancellation)
    policies = _group_model_handlings(identity, matches, order)
    pending = _choices_by_row(choices)
    counts: Counter[CompanyLogicalReviewStatus] = Counter()
    model_results = []
    hasher = CanonicalJsonObjectHasher()
    hasher.add_value("context_plan_hashes", identity.context_plan_hashes)
    hasher.add_value("contract_version", 1)
    hasher.add_value("mapping_hash", identity.mapping_hash)
    hasher.add_value("order", asdict(order))
    hasher.add_value("projection_hash", identity.projection_hash)
    hasher.start_array("rows")
    for (dataset_id, rows), (_, reviews) in zip(
        identity.models, identity.review_models, strict=True
    ):
        require_not_cancelled(cancellation)
        if len(rows) != len(reviews):
            raise MigrationFoundationError(
                "Company logical review row coverage changed"
            )
        decisions = []
        for ordinal, (row, review) in enumerate(zip(rows, reviews, strict=True), 1):
            require_not_cancelled(cancellation)
            if (
                row != review.identity
                or row.origin.row_ordinal != ordinal
                or row.origin.model.manifest.dataset_id != dataset_id
            ):
                raise MigrationFoundationError(
                    "Company logical review row identity changed"
                )
            decision = review_company_logical_decision(
                review,
                policies[dataset_id],
                choices=pending.pop((dataset_id, ordinal), None),
            )
            counts[decision.status] += 1
            hasher.add_encoded_array_item(
                canonical_json((dataset_id, ordinal, decision.decision_hash))
            )
            decisions.append(decision)
        model_results.append((dataset_id, tuple(decisions)))
    if pending:
        raise MigrationFoundationError(
            "Company group review choice refers to an unavailable row"
        )
    hasher.end_array()
    require_not_cancelled(cancellation)
    return CompanyGroupReviewCandidate(
        identity.projection_hash,
        identity.mapping_hash,
        identity.context_plan_hashes,
        order,
        tuple(model_results),
        CompanyGroupReviewTotals(
            counts[CompanyLogicalReviewStatus.CREATE_CANDIDATE],
            counts[CompanyLogicalReviewStatus.UPDATE_CANDIDATE],
            counts[CompanyLogicalReviewStatus.UNCHANGED],
            counts[CompanyLogicalReviewStatus.REUSE],
            counts[CompanyLogicalReviewStatus.BLOCKED],
        ),
        hasher.finish(),
    )
