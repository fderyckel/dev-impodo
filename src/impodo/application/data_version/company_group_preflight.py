"""Read-only group preflight for the qualified all-existing scalar DRAFT subset.

Fresh Odoo reads use the existing company matcher and ordinary transfer
matching/preflight semantics. No ordinary approval, snapshot, target binding,
preflight row or native operation is created by this candidate check.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from typing import Any

from impodo.application.data_version.company_context_matching_source import (
    CompanyContextMatchingInputs,
)
from impodo.application.data_version.company_group_child_plan import (
    company_child_parent_bindings,
    qualified_existing_parent_key_types,
    qualified_existing_parent_scope,
    restore_company_compiled_schedule,
    restore_company_scoped_memberships,
)
from impodo.application.data_version.company_group_compiled_publication import (
    CompanyCompiledDraftPublication,
)
from impodo.application.data_version.company_group_dependency_obligations import (
    CompanyOperationBlocker,
    CompanyOperationBlockerIssue,
)
from impodo.application.data_version.company_group_direct_create import (
    prepared_direct_create_count,
)
from impodo.application.data_version.company_group_draft_payload import (
    company_group_draft_header,
    company_group_draft_rows,
)
from impodo.application.data_version.company_group_draft_service import (
    CompanyGroupDraftService,
    CompanyGroupDraftView,
)
from impodo.application.data_version.company_group_matching_service import (
    CompanyGroupMatchingResult,
    CompanyGroupMatchingService,
)
from impodo.application.data_version.company_group_operation_ownership import (
    build_company_group_operation_ownership,
)
from impodo.application.data_version.company_group_order_review import (
    build_company_group_order_candidate,
)
from impodo.application.data_version.company_group_review_service import (
    CompanyGroupReviewChoice,
    build_company_group_review_candidate,
)
from impodo.application.destination_matching_service import DestinationMatchKeyChoice
from impodo.application.transfer_preflight_service import (
    transfer_preflight_scope_blockers,
)
from impodo.domain.odoo.company_group_review_decisions import CompanyReviewKeepChoices
from impodo.domain.odoo.company_projection_mapping import CompanyProjectionMapping
from impodo.domain.odoo_source_capture import CancellationProbe, require_not_cancelled
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationFoundationError,
    require_hash,
    utc_now,
)
from impodo.domain.serialization import (
    CanonicalJsonObjectHasher,
    canonical_json,
    content_hash,
)
from impodo.domain.shared.access import Actor, ActorIdentity
from impodo.domain.workspace.destination_matching import DestinationMatchPlan


@dataclass(frozen=True, slots=True)
class CompanyGroupDraftPreflight:
    """Value-free candidate verification, never an authorization or approval."""

    draft_hash: str
    compilation_hash: str
    mapping_hash: str
    fresh_context_plan_hashes: tuple[tuple[str, str], ...]
    fresh_review_hash: str | None
    fresh_ownership_hash: str | None
    blockers: tuple[str, ...]
    checked_at: datetime
    checked_by: ActorIdentity

    @property
    def no_drift(self) -> bool:
        return bool(self.fresh_context_plan_hashes) and not self.blockers

    @property
    def content_hash(self) -> str:
        return content_hash(asdict(self))


@dataclass(frozen=True, slots=True)
class _PriorReview:
    decisions: tuple[tuple[str, int, str, str], ...]
    keeps: tuple[CompanyGroupReviewChoice, ...]


class CompanyGroupPreflightService:
    """Check immutable current group DRAFTs without weakening ordinary approvals."""

    def __init__(
        self,
        drafts: CompanyGroupDraftService,
        compiled: CompanyCompiledDraftPublication,
        matching: CompanyGroupMatchingService,
    ) -> None:
        self._drafts = drafts
        self._compiled = compiled
        self._matching = matching

    def check(
        self,
        inputs: CompanyContextMatchingInputs,
        mapping: CompanyProjectionMapping,
        *,
        actor: Actor,
        group_id: str,
        expected_draft_revision: int,
        cancellation: CancellationProbe | None = None,
    ) -> CompanyGroupDraftPreflight:
        require_not_cancelled(cancellation)
        source = inputs.projection.receipt.acceptance
        view, rows = self._drafts.load_review_rows(
            source.project_id, group_id, actor=actor, revision=expected_draft_revision
        )
        draft = view.revision
        if (
            draft.request.acceptance != source
            or draft.request.source_archive_coordinator != inputs.archive_coordinator
            or draft.request.projection_hash != inputs.projection.receipt.content_hash
            or draft.request.mapping_hash != mapping.content_hash
        ):
            raise MigrationConflictError("Company preflight source or mapping changed")
        blockers: set[str] = set()

        def qualify_plan(value: dict[str, object]) -> None:
            require_not_cancelled(cancellation)
            if not _supported_scalar_plan(value):
                blockers.add("GROUP_COMPILED_ROWS_UNQUALIFIED")

        compilation = self._compiled.reopen(
            draft, actor=actor, consume_plan=qualify_plan
        )
        if (
            draft.request.totals.logical_creates
            or draft.request.totals.blocked
            or view.manifest.header["dependency_obligation_count"]
            or view.manifest.header["ownership_blocker_count"]
            != view.manifest.header["prospective_owner_count"]
        ):
            blockers.add("GROUP_LOGICAL_DEPENDENCIES_UNQUALIFIED")
        prior = _prior_contexts(view)
        choices = _prior_match_choices(prior)
        if choices is None:
            blockers.add("GROUP_MATCH_POLICY_UNQUALIFIED")
        if blockers or choices is None:
            return CompanyGroupDraftPreflight(
                draft.content_hash,
                compilation.content_hash,
                mapping.content_hash,
                (),
                None,
                None,
                tuple(sorted(blockers)),
                utc_now(),
                actor.identity,
            )
        expected = _prior_review(rows, cancellation)
        fresh = self._matching.check(
            actor=actor,
            inputs=inputs,
            mapping=mapping,
            choices=choices,
            cancellation=cancellation,
            expected_authority=draft.request.authority,
        )
        blockers.update(_match_drift(view, prior, fresh))
        reviewed_hash = ownership_hash = None
        if _decision_keys(fresh) != tuple(item[:3] for item in expected.decisions):
            blockers.add("GROUP_LOGICAL_COMPARISON_DRIFT")
        else:
            reviewed = build_company_group_review_candidate(
                fresh.candidate,
                fresh.matches,
                fresh.order,
                choices=expected.keeps,
                cancellation=cancellation,
            )
            reviewed_hash = reviewed.content_hash
            fresh_decisions = tuple(
                (
                    dataset,
                    row.origin.row_ordinal,
                    row.comparison_hash,
                    row.decision_hash,
                )
                for dataset, values in reviewed.models
                for row in values
            )
            if (
                fresh_decisions != expected.decisions
                or reviewed.totals != draft.request.totals
            ):
                blockers.add("GROUP_LOGICAL_DECISION_DRIFT")
            ownership = build_company_group_operation_ownership(
                inputs,
                mapping,
                fresh.candidate,
                reviewed,
                fresh.matches,
                cancellation=cancellation,
            )
            ownership_hash = ownership.content_hash
            # The prospective ownership engine always emits one explicit
            # DEPENDENCY_COMPILATION_REQUIRED marker per owner. The durable
            # scalar-only, no-unresolved child compilation resolves exactly
            # these placeholders, not any missing relationship or review issue.
            expected_placeholders = {
                CompanyOperationBlocker(
                    CompanyOperationBlockerIssue.DEPENDENCY_COMPILATION_REQUIRED,
                    owner.owner_key,
                )
                for _, owners in ownership.models
                for owner in owners
            }
            if (
                set(ownership.blockers) != expected_placeholders
                or ownership.obligations
                or ownership.owner_count
                != view.manifest.header["prospective_owner_count"]
            ):
                blockers.add("GROUP_OPERATION_OWNERSHIP_DRIFT")
        # The matcher already fenced the fresh credential and source read. Now
        # re-fence actual group revision + child setup against concurrent local
        # change and authenticate the same protected compiled artifacts again.
        if self._compiled.reopen(draft, actor=actor) != compilation:
            raise MigrationConflictError(
                "Company compiled DRAFT changed during preflight"
            )
        require_not_cancelled(cancellation)
        return CompanyGroupDraftPreflight(
            draft.content_hash,
            compilation.content_hash,
            mapping.content_hash,
            tuple(
                (match.source_context_hash, match.plan.content_hash)
                for match in fresh.matches
            ),
            reviewed_hash,
            ownership_hash,
            tuple(sorted(blockers)),
            utc_now(),
            actor.identity,
        )


def company_draft_preparation_blockers(view: CompanyGroupDraftView) -> tuple[str, ...]:
    """Summarize bounded preparation support from an authenticated header only."""
    return _preparation_policy(view)[2]


_REVIEW_ONLY_BLOCKERS = frozenset({
    "GROUP_REVIEW_BLOCKED", "GROUP_LOGICAL_DEPENDENCIES_UNQUALIFIED",
})


def company_draft_keep_review_available(view: CompanyGroupDraftView) -> bool:
    """Offer review-only KEEP decisions without granting compilation authority."""
    if view.revision.request.source_archive_coordinator is not None:
        return False
    _, choices, blockers = _preparation_policy(view)
    return choices is not None and set(blockers) <= _REVIEW_ONLY_BLOCKERS


def company_direct_create_prepared_count(view: CompanyGroupDraftView) -> int:
    """Return authenticated direct-create preparation coverage, never native readiness."""
    return prepared_direct_create_count(
        view.manifest.header, logical_creates=view.revision.request.totals.logical_creates
    )


def _preparation_policy(
    view: CompanyGroupDraftView,
) -> tuple[
    tuple[tuple[str, DestinationMatchPlan], ...],
    tuple[DestinationMatchKeyChoice, ...] | None,
    tuple[str, ...],
]:
    """Keep the browser's explanation and actual preparation gate identical."""
    blockers = []
    creates = view.revision.request.totals.logical_creates
    prepared_creates = company_direct_create_prepared_count(view)
    if prepared_creates:
        blockers.append("GROUP_DIRECT_CREATE_PREPARED_NATIVE_UNQUALIFIED")
    if creates > prepared_creates:
        blockers.append("GROUP_LOGICAL_CREATES_UNQUALIFIED")
    if view.revision.request.totals.blocked:
        blockers.append("GROUP_REVIEW_BLOCKED")
    if (
        view.manifest.header["dependency_obligation_count"]
        or view.manifest.header["ownership_blocker_count"]
        != view.manifest.header["prospective_owner_count"]
    ):
        blockers.append("GROUP_LOGICAL_DEPENDENCIES_UNQUALIFIED")
    try:
        prior = _prior_contexts(view)
    except MigrationConflictError:
        blockers.append("GROUP_MATCH_SNAPSHOT_EVIDENCE_UNAVAILABLE")
        return (), None, tuple(blockers)
    choices = _prior_match_choices(prior)
    if choices is None:
        blockers.append("GROUP_MATCH_POLICY_UNQUALIFIED")
    return prior, choices, tuple(blockers)


def reconstruct_checked_draft(
    view: CompanyGroupDraftView,
    rows: Iterator[dict[str, object]],
    inputs: CompanyContextMatchingInputs,
    mapping: CompanyProjectionMapping,
    matching: CompanyGroupMatchingService,
    *,
    actor: Actor,
    cancellation: CancellationProbe | None = None,
) -> CompanyGroupMatchingResult:
    """Reconstruct exact *historical* planning evidence only after a fresh read.

    Preserve recorded timestamps and the full original plan hashes rather than
    silently changing the user's saved review. The fresh matcher independently
    authenticates current source/destination authority and semantic snapshots.
    Any drift in the complete protected header or row stream rejects compilation
    before child roots are created. A later independent preflight is mandatory.
    """
    return _reconstruct_checked_review(
        view, rows, inputs, mapping, matching, actor=actor,
        cancellation=cancellation, preparation=True,
    )


def reconstruct_checked_keep_review(
    view: CompanyGroupDraftView,
    rows: Iterator[dict[str, object]],
    inputs: CompanyContextMatchingInputs,
    mapping: CompanyProjectionMapping,
    matching: CompanyGroupMatchingService,
    *,
    actor: Actor,
    cancellation: CancellationProbe | None = None,
) -> CompanyGroupMatchingResult:
    """Reauthenticate exact existing-record review, including unresolved effects.

    The complete protected comparison must match a fresh destination read.
    This permits choosing KEEP on an existing logical record only; strict
    preparation and later preflight still independently reject blockers.
    """
    if view.revision.request.source_archive_coordinator is not None or inputs.archive_coordinator is not None:
        raise MigrationConflictError("Archive KEEP decisions are not qualified")
    return _reconstruct_checked_review(
        view, rows, inputs, mapping, matching, actor=actor,
        cancellation=cancellation, preparation=False,
    )


def _reconstruct_checked_review(
    view: CompanyGroupDraftView,
    rows: Iterator[dict[str, object]],
    inputs: CompanyContextMatchingInputs,
    mapping: CompanyProjectionMapping,
    matching: CompanyGroupMatchingService,
    *,
    actor: Actor,
    cancellation: CancellationProbe | None,
    preparation: bool,
) -> CompanyGroupMatchingResult:
    require_not_cancelled(cancellation)
    request = view.revision.request
    if (
        request.acceptance != inputs.projection.receipt.acceptance
        or request.source_archive_coordinator != inputs.archive_coordinator
        or request.projection_hash != inputs.projection.receipt.content_hash
        or request.mapping_hash != mapping.content_hash
    ):
        raise MigrationConflictError("Company compilation source or mapping changed")
    prior, choices, blockers = _preparation_policy(view)
    if choices is None or (
        blockers and (preparation or not set(blockers) <= _REVIEW_ONLY_BLOCKERS)
    ):
        raise MigrationConflictError(
            "Company DRAFT contains unqualified or unresolved operations"
        )
    for context_hash, plan in prior:
        require_not_cancelled(cancellation)
        fields = {
            model.name: {field.name: field.type for field in model.fields}
            for model in inputs.context_for(context_hash).schema.models
        }
        matches = {item.dataset_id: item for item in plan.model_matches}
        if any(not qualified_existing_parent_key_types(item, matches, fields) for item in plan.model_matches):
            raise MigrationConflictError("Company DRAFT scoped matching key type is unqualified")
    historical_rows = CanonicalJsonObjectHasher()
    historical_rows.start_array("rows")

    def authenticated_rows() -> Iterator[dict[str, object]]:
        for row in rows:
            require_not_cancelled(cancellation)
            historical_rows.add_encoded_array_item(canonical_json(row))
            yield row

    review = _prior_review(authenticated_rows(), cancellation)
    historical_rows.end_array()
    historical_hash = historical_rows.finish()
    fresh = matching.check(
        actor=actor, inputs=inputs, mapping=mapping, choices=choices,
        cancellation=cancellation, expected_authority=request.authority,
    )
    if (
        _match_drift(view, prior, fresh)
        or _decision_keys(fresh) != tuple(item[:3] for item in review.decisions)
    ):
        raise MigrationConflictError("Company DRAFT matching changed; review again")

    # No old value, permission or principal is substituted. Only historical
    # observation timestamps are reinstated; equality of every other identity
    # field is required by the exact protected header check below.
    contexts = view.manifest.header["contexts"]
    if not isinstance(contexts, list):
        raise MigrationFoundationError("Protected company DRAFT contexts changed")
    matches = []
    for match, (_, plan), context in zip(fresh.matches, prior, contexts, strict=True):
        require_not_cancelled(cancellation)
        matches.append(
            replace(
                match,
                plan=plan,
                evidence=replace(match.evidence, plan_hash=plan.content_hash),
                read_identity=replace(
                    match.read_identity, observed_at=context["read_identity"]["observed_at"]
                ),
                final_read_identity=replace(
                    match.final_read_identity,
                    observed_at=context["final_read_identity"]["observed_at"],
                ),
            )
        )
    rebound = tuple(matches)
    identity = replace(fresh.candidate, context_plan_hashes=request.context_plan_hashes)
    order = build_company_group_order_candidate(
        inputs, mapping, identity, rebound, cancellation=cancellation
    )
    reviewed = build_company_group_review_candidate(
        identity, rebound, order, choices=review.keeps, cancellation=cancellation
    )
    ownership = build_company_group_operation_ownership(
        inputs, mapping, identity, reviewed, rebound, cancellation=cancellation
    )
    checked = CompanyGroupMatchingResult(identity, rebound, order, reviewed, ownership)
    if (
        reviewed.totals != request.totals
        or reviewed.content_hash != request.review_hash
        or ownership.content_hash != request.ownership_hash
        or canonical_json(company_group_draft_header(request, mapping, checked, reviewed, ownership))
        != canonical_json(view.manifest.header)
    ):
        raise MigrationConflictError("Company DRAFT comparison or authority changed; review again")
    rebuilt = CanonicalJsonObjectHasher()
    rebuilt.start_array("rows")
    for row in company_group_draft_rows(checked, reviewed, review.keeps):
        require_not_cancelled(cancellation)
        rebuilt.add_encoded_array_item(canonical_json(row))
    rebuilt.end_array()
    if rebuilt.finish() != historical_hash:
        raise MigrationConflictError("Company DRAFT protected rows changed; review again")
    require_not_cancelled(cancellation)
    return checked


def _mapping(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise MigrationFoundationError("Protected company preflight shape changed")
    return value


def _supported_scalar_plan(value: dict[str, object]) -> bool:
    graph = _mapping(value["relationship_plan"])
    rows = value["rows"]
    if not isinstance(rows, list):
        raise MigrationFoundationError(
            "Protected company preflight row coverage changed"
        )
    if (
        value["uncompiled"]
        or graph["edge_count"]
        or graph["completion_count"]
        or graph["blocker_count"]
    ):
        return False
    if not all(
        row["disposition"] in {"UPDATE", "UNCHANGED"}
        and row["target_match_count"] == 1
        and bool(row["target_binding_hash"])
        and not row["proposed_external_id"]
        and all(
            field["kind"] == "scalar" and field["action"] in {"SET_VALUE", "SET_NULL"}
            for field in row["fields"]
        )
        for row in rows
    ):
        return False
    datasets = value["datasets"]
    if not isinstance(datasets, list):
        raise MigrationFoundationError("Protected company preflight dataset coverage changed")
    if any(item["scope_fields"] for item in datasets) or any(row["business_scope"] for row in rows):
        try:
            schedule = restore_company_compiled_schedule(value)
            restore_company_scoped_memberships(value, schedule)
            company_child_parent_bindings(schedule.datasets, schedule.rows)
        except (KeyError, TypeError, ValueError, MigrationFoundationError):
            return False
    return True


def _prior_contexts(
    view: CompanyGroupDraftView,
) -> tuple[tuple[str, DestinationMatchPlan], ...]:
    contexts = view.manifest.header["contexts"]
    if not isinstance(contexts, list):
        raise MigrationFoundationError("Protected company preflight contexts changed")
    for context in contexts:
        hashes = context.get("semantic_snapshot_hashes")
        if not isinstance(hashes, list) or len(hashes) != 2:
            raise MigrationConflictError(
                "Refresh the company group review to retain exact snapshot evidence"
            )
        for value in hashes:
            require_hash(value, "company_match_semantic_snapshot_hash")
    results = tuple(
        (
            context["source_context_hash"],
            DestinationMatchPlan.from_json(canonical_json(context["plan"])),
        )
        for context in contexts
    )
    if (
        tuple((context, plan.content_hash) for context, plan in results)
        != view.revision.request.context_plan_hashes
    ):
        raise MigrationFoundationError(
            "Protected company preflight match binding changed"
        )
    return results


def _prior_match_choices(
    prior: Sequence[tuple[str, DestinationMatchPlan]],
) -> tuple[DestinationMatchKeyChoice, ...] | None:
    choices = None
    for _, plan in prior:
        matches = {item.dataset_id: item for item in plan.model_matches}
        if (
            plan.identity_alias_bindings
            or plan.create_field_decisions
            or any(
                item.destination_create_key_count
                or not qualified_existing_parent_scope(item, matches)
                or item.row_inclusion.mode.value != "all_rows"
                for item in plan.model_matches
            )
        ):
            return None
        current = tuple(
            DestinationMatchKeyChoice(
                item.dataset_id,
                item.source_column_keys[0],
                item.source_column_keys[1:],
                item.destination_handling,
                item.row_inclusion,
                item.scope_fields,
            )
            for item in plan.model_matches
        )
        if choices is not None and choices != current:
            raise MigrationFoundationError(
                "Protected company preflight matching policy changed"
            )
        choices = current
    return choices


def _prior_review(
    rows: Iterator[dict[str, object]], cancellation: CancellationProbe | None
) -> _PriorReview:
    decisions = []
    keeps = []
    for row in rows:
        require_not_cancelled(cancellation)
        decision = _mapping(row["decision"])
        dataset, ordinal = row["dataset_id"], row["row_ordinal"]
        if not isinstance(dataset, str) or type(ordinal) is not int:
            raise MigrationFoundationError(
                "Protected company preflight review row changed"
            )
        decisions.append(
            (dataset, ordinal, decision["comparison_hash"], decision["decision_hash"])
        )
        keep = _mapping(decision["keep"])
        choices = CompanyReviewKeepChoices(
            keep["comparison_hash"],
            tuple(keep["keep_effect_keys"]),
            keep["keep_membership"],
        )
        if choices.keep_effect_keys or choices.keep_membership:
            keeps.append(CompanyGroupReviewChoice(dataset, ordinal, choices))
    return _PriorReview(tuple(decisions), tuple(keeps))


def _decision_keys(
    fresh: CompanyGroupMatchingResult,
) -> tuple[tuple[str, int, str], ...]:
    return tuple(
        (dataset, row.origin.row_ordinal, row.comparison_hash)
        for dataset, rows in fresh.review.models
        for row in rows
    )


def _order_meaning(value: Mapping[str, Any]) -> dict[str, object]:
    contexts = []
    for context in value["contexts"]:
        context = dict(context)
        del context["destination_match_plan_hash"]
        if context["order"] is not None:
            order = dict(context["order"])
            del order["destination_match_plan_hash"]
            context["order"] = order
        contexts.append(context)
    return {
        "projection_hash": value["projection_hash"],
        "mapping_hash": value["mapping_hash"],
        "contexts": contexts,
    }


def _match_drift(
    view: CompanyGroupDraftView,
    prior: Sequence[tuple[str, DestinationMatchPlan]],
    fresh: CompanyGroupMatchingResult,
) -> set[str]:
    blockers: set[str] = set()
    if tuple(context for context, _ in prior) != tuple(
        match.source_context_hash for match in fresh.matches
    ):
        return {"GROUP_MATCH_CONTEXT_DRIFT"}
    context_rows = view.manifest.header["contexts"]
    if not isinstance(context_rows, list):
        raise MigrationFoundationError("Protected company preflight contexts changed")
    for (_, previous), match, context in zip(
        prior, fresh.matches, context_rows, strict=True
    ):
        if tuple(context["semantic_snapshot_hashes"]) != match.semantic_snapshot_hashes:
            blockers.add("GROUP_DESTINATION_SNAPSHOT_DRIFT")
        blockers.update(transfer_preflight_scope_blockers(previous, match.plan))
        if (
            replace(
                match.plan,
                recorded_at=previous.recorded_at,
                destination_schema_snapshot_hash=previous.destination_schema_snapshot_hash,
                destination_record_snapshot_hash=previous.destination_record_snapshot_hash,
            ).content_hash
            != previous.content_hash
        ):
            blockers.add("GROUP_MATCH_EVIDENCE_DRIFT")
    expected = _mapping(view.manifest.header["order"])
    if canonical_json(_order_meaning(expected)) != canonical_json(
        _order_meaning(asdict(fresh.order))
    ):
        blockers.add("GROUP_DEPENDENCY_ORDER_DRIFT")
    return blockers
