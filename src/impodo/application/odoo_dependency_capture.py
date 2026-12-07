"""Discover a bounded protected relationship closure for Odoo source capture."""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime

from ..domain.odoo_capture import OdooCaptureRole, OdooDiscoveryLink
from ..domain.odoo_provenance import OdooOriginBatch
from ..domain.odoo_source_capture import (
    OdooSourceCaptureConsistencyError,
    OdooSourceCaptureLimitError,
    OdooSourceCaptureLinkedRecordsUnavailable,
    OdooSourceCaptureRequest,
    OdooSourceCaptureRowLimitExceeded,
)

MAX_DEPENDENCY_DEPTH = 4
MAX_DEPENDENCY_TOTAL_ROWS = 50_000
MAX_DEPENDENCY_EDGES = 250_000

OriginFact = tuple[datetime | None, tuple[tuple[str, tuple[int, ...]], ...]]


@dataclass(slots=True)
class ProtectedDependencyClosure:
    """Instance-specific membership and facts; never persist or log this object."""

    ids_by_model: dict[str, tuple[int, ...]]
    facts_by_model: dict[str, dict[int, OriginFact]]
    discovery_facts_by_model: dict[str, dict[int, OriginFact]]


def _attribute_unavailable_links(
    error: OdooSourceCaptureLinkedRecordsUnavailable,
    requests: dict[str, OdooSourceCaptureRequest],
    discovery_facts: dict[str, dict[int, OriginFact]],
) -> OdooSourceCaptureLinkedRecordsUnavailable:
    """Identify the reviewed source fields referencing unreadable members."""
    missing = frozenset(error.missing_members)
    references: dict[tuple[str, str], int] = defaultdict(int)
    links: set[OdooDiscoveryLink] = set()
    for source_model, facts in discovery_facts.items():
        request = requests[source_model]
        related_fields = {
            projection.name
            for projection in (*request.relationship_projection, *request.discovery_relationship_projection)
            if projection.relation_model == error.model
        }
        if not related_fields:
            continue
        for source_id, (_, relations) in facts.items():
            for field, members in relations:
                if field in related_fields and not missing.isdisjoint(members):
                    references[(source_model, field)] += 1
                    links.update(
                        OdooDiscoveryLink(source_model, source_id, field, error.model, member)
                        for member in missing.intersection(members)
                    )
    return OdooSourceCaptureLinkedRecordsUnavailable(
        model=error.model,
        missing_members=error.missing_members,
        references=tuple(sorted((model, field, rows) for (model, field), rows in references.items())),
        links=tuple(sorted(links)),
    )


def discover_dependency_closure(
    requests: tuple[OdooSourceCaptureRequest, ...],
    scan: Callable[[OdooSourceCaptureRequest], tuple[OdooOriginBatch, ...]],
) -> ProtectedDependencyClosure:
    """Follow selected links with bounded depth, rows, edges, and ID sets."""

    by_model = {request.model: request for request in requests}
    if len(by_model) != len(requests):
        raise OdooSourceCaptureConsistencyError("Odoo dependency model scope is invalid")
    roots = tuple(
        request for request in requests
        if request.capture_role is OdooCaptureRole.ROOT
    )
    if not roots:
        raise OdooSourceCaptureConsistencyError(
            "Choose at least one root Odoo record type before checking linked records"
        )
    facts: dict[str, dict[int, OriginFact]] = {
        model: {} for model in by_model
    }
    discovery_facts: dict[str, dict[int, OriginFact]] = {
        model: {} for model in by_model
    }
    pending: deque[tuple[int, str]] = deque()
    pending_members: dict[tuple[int, str], list[int]] = {}
    enqueued: dict[str, set[int]] = defaultdict(set)
    root_references: dict[str, set[int]] = defaultdict(set)
    approved = frozenset(link for request in requests for link in request.approved_discovery_omissions)
    unavailable: dict[str, set[int]] = defaultdict(set)
    total_rows = 0
    total_edges = 0

    def accept_unavailable(error: OdooSourceCaptureLinkedRecordsUnavailable) -> None:
        attributed = _attribute_unavailable_links(error, by_model, discovery_facts)
        if (
            not attributed.links
            or {link.member_id for link in attributed.links} != set(error.missing_members)
            or not set(attributed.links).issubset(approved)
        ):
            raise attributed from error
        unavailable[error.model].update(error.missing_members)

    def record(
        request: OdooSourceCaptureRequest,
        batches: tuple[OdooOriginBatch, ...],
        depth: int,
    ) -> tuple[int, ...]:
        nonlocal total_rows, total_edges
        model_facts = facts[request.model]
        projections = tuple(sorted(
            (*request.relationship_projection, *request.discovery_relationship_projection),
            key=lambda item: item.name,
        ))
        expected_fields = tuple(item.name for item in projections)
        projection_by_name = {item.name: item for item in projections}
        captured_fields = {item.name for item in request.relationship_projection}
        found: list[int] = []
        for batch in batches:
            if tuple(item.field_name for item in batch.relationships) != expected_fields:
                raise OdooSourceCaptureConsistencyError(
                    "Odoo dependency relationship evidence is incomplete"
                )
            for offset, identifier in enumerate(batch.odoo_ids):
                if identifier in model_facts:
                    raise OdooSourceCaptureConsistencyError(
                        "Odoo dependency scan returned duplicate records"
                    )
                relations = tuple(
                    (column.field_name, column.values[offset])
                    for column in batch.relationships
                )
                model_facts[identifier] = (
                    batch.write_dates[offset],
                    tuple(item for item in relations if item[0] in captured_fields),
                )
                discovery_facts[request.model][identifier] = (
                    batch.write_dates[offset], relations,
                )
                found.append(identifier)
                total_rows += 1
                if len(model_facts) > request.maximum_rows:
                    raise OdooSourceCaptureRowLimitExceeded(
                        model=request.model,
                        maximum_rows=request.maximum_rows,
                    )
                if total_rows > MAX_DEPENDENCY_TOTAL_ROWS:
                    raise OdooSourceCaptureLimitError(
                        "Odoo linked-record closure exceeds the row limit"
                    )
                for field_name, members in relations:
                    projection = projection_by_name[field_name]
                    target = by_model[projection.relation_model]
                    if (
                        projection.kind == "one2many"
                        and target.capture_role is OdooCaptureRole.ROOT
                    ):
                        continue
                    previously_unavailable = unavailable[target.model].intersection(members)
                    if previously_unavailable and any(
                        OdooDiscoveryLink(request.model, identifier, field_name, target.model, member) not in approved
                        for member in previously_unavailable
                    ):
                        failure = OdooSourceCaptureLinkedRecordsUnavailable(
                            model=target.model, missing_members=tuple(sorted(previously_unavailable)),
                        )
                        raise _attribute_unavailable_links(failure, by_model, discovery_facts)
                    total_edges += len(members)
                    if total_edges > MAX_DEPENDENCY_EDGES:
                        raise OdooSourceCaptureLimitError(
                            "Odoo linked-record closure exceeds the relationship limit"
                        )
                    if target.capture_role is OdooCaptureRole.ROOT:
                        root_references[target.model].update(members)
                        continue
                    new_members = tuple(
                        member for member in members
                        if member not in enqueued[target.model]
                    )
                    if not new_members:
                        continue
                    if depth >= MAX_DEPENDENCY_DEPTH:
                        raise OdooSourceCaptureLimitError(
                            "Odoo linked-record closure exceeds the depth limit"
                        )
                    enqueued[target.model].update(new_members)
                    if len(enqueued[target.model]) > target.maximum_rows:
                        raise OdooSourceCaptureRowLimitExceeded(
                            model=target.model,
                            maximum_rows=target.maximum_rows,
                        )
                    # Combine links discovered at the same depth and model;
                    # otherwise many2one links cause one Odoo call per owner.
                    key = (depth + 1, target.model)
                    if key not in pending_members:
                        pending.append(key)
                        pending_members[key] = []
                    pending_members[key].extend(new_members)
        return tuple(found)

    for request in roots:
        record(request, scan(request), 0)
    for model, members in root_references.items():
        if not members.issubset(facts[model]):
            raise OdooSourceCaptureConsistencyError(
                f"A selected link points outside the root {model} records. "
                "Expand its root filter or review the relationship scope."
            )

    while pending:
        key = pending.popleft()
        depth, model = key
        members = tuple(sorted(pending_members.pop(key)))
        request = by_model[model]
        for start in range(0, len(members), 100):
            chunk = members[start:start + 100]
            segment = replace(request, member_ids=chunk)
            while segment.member_ids:
                try:
                    batches = scan(segment)
                except OdooSourceCaptureLinkedRecordsUnavailable as error:
                    if error.model != model or not set(error.missing_members).issubset(segment.member_ids) or not error.missing_members:
                        raise OdooSourceCaptureConsistencyError("Odoo returned invalid missing linked membership") from error
                    accept_unavailable(error)
                    segment = replace(segment, member_ids=tuple(
                        member for member in segment.member_ids if member not in unavailable[model]
                    ))
                    continue
                found = {identifier for batch in batches for identifier in batch.odoo_ids}
                if found - set(segment.member_ids):
                    raise OdooSourceCaptureConsistencyError(
                        f"Odoo returned records outside the selected linked {model} records"
                    )
                missing = tuple(sorted(set(segment.member_ids) - found))
                if missing:
                    accept_unavailable(OdooSourceCaptureLinkedRecordsUnavailable(
                        model=model, missing_members=missing,
                    ))
                record(segment, batches, depth)
                break
    for model, members in root_references.items():
        if not members.issubset(facts[model]):
            raise OdooSourceCaptureConsistencyError(
                f"A selected link points outside the root {model} records"
            )
    return ProtectedDependencyClosure(
        ids_by_model={model: tuple(sorted(rows)) for model, rows in facts.items()},
        facts_by_model=facts,
        discovery_facts_by_model=discovery_facts,
    )


def require_capture_matches_discovery(
    request: OdooSourceCaptureRequest,
    batches: tuple[OdooOriginBatch, ...],
    closure: ProtectedDependencyClosure,
) -> None:
    """Block publication if source membership or links changed after discovery."""

    actual: dict[int, OriginFact] = {}
    for batch in batches:
        for offset, identifier in enumerate(batch.odoo_ids):
            if identifier in actual:
                raise OdooSourceCaptureConsistencyError(
                    "Odoo capture returned a duplicate linked record"
                )
            actual[identifier] = (
                batch.write_dates[offset],
                tuple(
                    (column.field_name, column.values[offset])
                    for column in batch.relationships
                ),
            )
    if actual != closure.facts_by_model[request.model]:
        raise OdooSourceCaptureConsistencyError(
            f"Odoo {request.model} membership or relationships changed during capture. "
            "Check the source and freeze again."
        )
