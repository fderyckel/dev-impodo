"""Restrict protected company matching to explicitly reviewed captured links.

An effective scope is a transient matcher allowlist, not source review, write
permission or proof that all members of a relationship were observed. Explicit
negative decisions ensure ordinary implicit self-parent and inverse discovery
cannot admit an unreviewed relationship in a protected singleton view.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from uuid import NAMESPACE_URL, uuid5

from impodo.application.data_version.company_source_projection import (
    CompanyGroupSourceProjection,
)
from impodo.domain.odoo_relationship_scope import (
    ODOO_RELATIONSHIP_SCOPE_CONTRACT_VERSION,
    OdooRelationshipCaptureAction,
    OdooRelationshipScope,
    OdooRelationshipScopeDecision,
)
from impodo.domain.odoo_source_capture import is_odoo_capture_relationship_field
from impodo.domain.odoo_source_scope import (
    RelatedDataHandling,
    RelatedDataSuggestion,
    propose_related_odoo_data,
    related_model_can_be_selected,
)
from impodo.domain.project.foundation import (
    MigrationFoundationError,
    require_hash,
    utc_now,
)
from impodo.domain.serialization import content_hash
from impodo.domain.workspace.contracts import SchemaField, SchemaModel
from impodo.domain.workspace.errors import WorkspaceError

_ADMITTED = frozenset(
    {
        OdooRelationshipCaptureAction.CAPTURE_LINKED,
        OdooRelationshipCaptureAction.PRESERVE_LINKED,
        OdooRelationshipCaptureAction.MATCH_EXISTING,
    }
)
_RELATION_TYPES = frozenset({"many2one", "many2many", "one2many"})


@dataclass(frozen=True, slots=True)
class CompanyMatchingRelationshipScope:
    """One effective matcher restriction bound to the accepted capture and review."""

    scope: OdooRelationshipScope = field(repr=False)
    _intent_hash: str = field(repr=False)
    content_hash: str = field(init=False)
    reference_models: frozenset[str] = field(init=False)
    _admitted_edges: frozenset[tuple[str, str]] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        require_hash(self._intent_hash, "company_relationship_intent_hash")
        if self.scope.scope_id != str(uuid5(NAMESPACE_URL, self._intent_hash)):
            raise MigrationFoundationError(
                "Company matching relationship scope binding changed"
            )
        object.__setattr__(
            self,
            "content_hash",
            content_hash(
                {
                    "intent_hash": self._intent_hash,
                    "effective_scope_hash": self.scope.content_hash,
                }
            ),
        )
        object.__setattr__(
            self,
            "reference_models",
            _reference_models(self.scope.decisions, self.scope.root_models),
        )
        object.__setattr__(
            self,
            "_admitted_edges",
            frozenset(
                item.identity
                for item in self.scope.decisions
                if item.action in _ADMITTED
            ),
        )

    def allows(self, source_model: str, field_name: str) -> bool:
        """Return whether this exact direct relationship was reviewed and retained."""
        return (source_model, field_name) in self._admitted_edges


@dataclass(frozen=True, slots=True)
class _CapturedRelationship:
    model: str
    metadata: SchemaField
    captured: bool
    retained: bool
    company_context: bool


def _relationships(
    projection: CompanyGroupSourceProjection,
    retained_relationships: Mapping[str, Sequence[str]],
) -> tuple[dict[tuple[str, str], _CapturedRelationship], tuple[SchemaModel, ...]]:
    """Index exact accepted relation metadata once, including unreviewed edges."""
    models = projection.models
    verified = projection.verified_models
    ids = tuple(model.manifest.dataset_id for model in models)
    if (
        tuple(item.manifest for item in verified)
        != tuple(model.manifest for model in models)
        or ids != tuple(receipt.dataset_id for receipt in projection.receipt.models)
        or set(retained_relationships) - set(ids)
    ):
        raise MigrationFoundationError(
            "Company matching relationship capture evidence changed"
        )
    edges: dict[tuple[str, str], _CapturedRelationship] = {}
    schema_models: list[SchemaModel] = []
    for model, item in zip(models, verified, strict=True):
        manifest = model.manifest
        if (
            item.schema.model != manifest.model
            or item.schema.odoo_major != manifest.odoo_major
        ):
            raise MigrationFoundationError(
                "Company matching relationship schema changed"
            )
        schema = item.schema.to_schema_model()
        schema_models.append(schema)
        rules = {
            name: (kind, related, inverse)
            for name, kind, related, inverse in manifest.relationship_rules
        }
        requested = retained_relationships.get(manifest.dataset_id, ())
        if (
            isinstance(requested, (str, bytes))
            or any(not isinstance(name, str) for name in requested)
            or len(requested) != len(set(requested))
            or not set(requested).issubset(rules)
        ):
            raise WorkspaceError(
                "Choose only relationships retained from the exact accepted capture"
            )
        retained = set(requested)
        fields = {item.name: item for item in schema.fields}
        if any(
            (metadata := fields.get(name)) is None
            or (metadata.type, metadata.relation, metadata.relation_field) != rule
            for name, rule in rules.items()
        ):
            raise MigrationFoundationError(
                "Company captured relationship metadata changed"
            )
        for metadata in schema.fields:
            if metadata.type not in _RELATION_TYPES or not metadata.relation:
                continue
            edge = (manifest.model, metadata.name)
            if edge in edges:
                raise MigrationFoundationError(
                    "Company matching relationship model is duplicated"
                )
            edges[edge] = _CapturedRelationship(
                manifest.model,
                metadata,
                metadata.name in rules,
                metadata.name in retained,
                metadata.name == manifest.membership_field
                or metadata.relation == "res.company"
                or manifest.model == "res.company",
            )
    return edges, tuple(schema_models)


def _require_reviewed_shape(
    decision: OdooRelationshipScopeDecision,
    relationship: _CapturedRelationship,
    suggestion: RelatedDataSuggestion | None,
) -> None:
    """Do not reuse a decision whose metadata or recommendation has changed."""
    field = relationship.metadata
    if (
        decision.relation_model != field.relation
        or decision.relationship_type != field.type
        or decision.required is not field.required
        or (suggestion is not None and not decision.matches_suggestion(suggestion))
    ):
        raise WorkspaceError(
            "Company matching relationship review no longer matches the captured metadata"
        )
    if (
        suggestion is None
        and decision.action in _ADMITTED
        and (
            not (
                field.relation == relationship.model
                and decision.handling is RelatedDataHandling.NEEDS_DECISION
            )
            or decision.recommendation_profile_id is not None
        )
    ):
        raise WorkspaceError("Review a qualified direct company matching relationship")


def _require_admitted_edge(
    edge: _CapturedRelationship,
    selected_models: frozenset[str],
) -> None:
    """Admit only an explicit direct captured, retained and selected relation."""
    if edge.company_context:
        raise WorkspaceError(
            "Company membership and company mapping are not relationship write or matching authority"
        )
    if (
        not edge.captured
        or not edge.retained
        or not is_odoo_capture_relationship_field(
            edge.metadata, selected_models=selected_models
        )
    ):
        raise WorkspaceError(
            "Capture and retain the exact reviewed company matching relationship and related model"
        )


def _deny(
    edge: _CapturedRelationship, suggestion: RelatedDataSuggestion | None
) -> OdooRelationshipScopeDecision:
    """Derive a restriction (never an approval) even for implicit self links."""
    field = edge.metadata
    handling = (
        suggestion.handling
        if suggestion is not None
        else RelatedDataHandling.NEEDS_DECISION
    )
    action = OdooRelationshipCaptureAction.DO_NOT_CAPTURE
    if not related_model_can_be_selected(handling):
        # Preserve existing profile restrictions; these actions are never admitted.
        action = OdooRelationshipCaptureAction(handling.value)
    if field.relation is None:
        raise MigrationFoundationError(
            "Company matching relationship model evidence is unavailable"
        )
    return OdooRelationshipScopeDecision(
        source_model=edge.model,
        field_name=field.name,
        relation_model=field.relation,
        required=field.required,
        handling=handling,
        action=action,
        relationship_type=field.type,
        recommendation_profile_id=suggestion.recommendation_profile_id
        if suggestion
        else None,
        recommendation_profile_version=suggestion.recommendation_profile_version
        if suggestion
        else None,
    )


def _effective_decisions(
    edges: Mapping[tuple[str, str], _CapturedRelationship],
    schema_models: tuple[SchemaModel, ...],
    reviewed_scope: OdooRelationshipScope | None,
) -> tuple[OdooRelationshipScopeDecision, ...]:
    """Validate explicit reviewer intent, otherwise close every direct relation."""
    selected = frozenset(model.name for model in schema_models)
    if reviewed_scope is not None and (
        reviewed_scope.contract_version != ODOO_RELATIONSHIP_SCOPE_CONTRACT_VERSION
        or not set(reviewed_scope.root_models).issubset(selected)
    ):
        raise WorkspaceError(
            "Review current company matching relationships for the accepted models"
        )
    explicit = (
        {decision.identity: decision for decision in reviewed_scope.decisions}
        if reviewed_scope
        else {}
    )
    if set(explicit) - set(edges):
        raise WorkspaceError(
            "Company matching relationship review contains an uncaptured model or field"
        )
    suggestions = {
        item.identity: item
        for item in propose_related_odoo_data(schema_models, include_selected=True)
    }
    decisions: list[OdooRelationshipScopeDecision] = []
    for identity, edge in sorted(edges.items()):
        suggestion = suggestions.get(identity)
        decision = explicit.get(identity)
        if decision is None:
            decisions.append(_deny(edge, suggestion))
            continue
        if decision.action in _ADMITTED:
            _require_admitted_edge(edge, selected)
        _require_reviewed_shape(decision, edge, suggestion)
        decisions.append(decision)
    return tuple(decisions)


def _reference_models(
    decisions: tuple[OdooRelationshipScopeDecision, ...],
    root_models: tuple[str, ...],
) -> frozenset[str]:
    """Reference-only requires an explicit supporting role with no write edge."""
    if not root_models:
        return frozenset()
    actions: dict[str, set[OdooRelationshipCaptureAction]] = {}
    direct: set[str] = set()
    for item in decisions:
        if item.action in _ADMITTED and item.source_model != item.relation_model:
            actions.setdefault(item.relation_model, set()).add(item.action)
            if item.relationship_type in {"many2one", "many2many"}:
                direct.add(item.relation_model)
    roots = frozenset(root_models)
    if any(
        model not in roots
        and OdooRelationshipCaptureAction.MATCH_EXISTING in incoming
        and len(incoming) > 1
        for model, incoming in actions.items()
    ):
        raise WorkspaceError(
            "Resolve conflicting relationship roles before company matching"
        )
    return frozenset(
        model
        for model, incoming in actions.items()
        if incoming == {OdooRelationshipCaptureAction.MATCH_EXISTING}
        and model in direct
        and model not in roots
        and model != "res.company"
    )


def _authored_matching_scope(
    projection: CompanyGroupSourceProjection,
) -> tuple[bool, OdooRelationshipScope | None]:
    """Read the immutable ordinary action policy from exact accepted group evidence."""
    if not projection.models:
        raise MigrationFoundationError("Company matching source evidence is incomplete")
    scope = projection.models[0].scope
    if any(model.scope.content_hash != scope.content_hash for model in projection.models):
        raise MigrationFoundationError("Company matching source scopes changed")
    return ((False, None) if scope.authoring is None
            else (True, scope.authoring.relationship_scope))


def bind_company_matching_relationship_scope(
    projection: CompanyGroupSourceProjection,
    *,
    retained_relationships: Mapping[str, Sequence[str]],
    reviewed_scope: OdooRelationshipScope | None = None,
) -> CompanyMatchingRelationshipScope:
    """Build a deterministic matching-only scope from exact retained provenance.

    The explicit scope is not widened, rewritten as a user review or used for
    ordinary source selection. Unreviewed fields get adapter-owned negative
    decisions to suppress shared matcher self-parent and inverse implications.
    """
    authored, accepted_review = _authored_matching_scope(projection)
    if authored:
        if reviewed_scope is not None and reviewed_scope != accepted_review:
            raise WorkspaceError("The accepted ordinary relationship actions changed; start a fresh reviewed source capture")
        reviewed_scope = accepted_review
    edges, schema_models = _relationships(projection, retained_relationships)
    decisions = _effective_decisions(edges, schema_models, reviewed_scope)
    intent_hash = content_hash(
        {
            "contract_version": 1,
            "kind": "COMPANY_MATCHING_RELATIONSHIP_RESTRICTION",
            "projection_hash": projection.receipt.content_hash,
            "reviewed_scope_hash": reviewed_scope.content_hash
            if reviewed_scope
            else None,
            "retained_relationships": tuple(
                (
                    model.manifest.dataset_id,
                    tuple(
                        sorted(
                            retained_relationships.get(model.manifest.dataset_id, ())
                        )
                    ),
                )
                for model in projection.models
            ),
        }
    )
    # The effective revision records an internal restriction, not fabricated
    # operator approval. The original explicit review hash remains bound above.
    scope = OdooRelationshipScope.create(
        scope_id=str(uuid5(NAMESPACE_URL, intent_hash)),
        version=projection.receipt.acceptance.package_revision,
        decisions=decisions,
        root_models=reviewed_scope.root_models
        if reviewed_scope
        else tuple(model.name for model in schema_models),
        recorded_at=utc_now(),
        recorded_by="Impodo matching restriction (not a user review)",
    )
    return CompanyMatchingRelationshipScope(
        scope=scope,
        _intent_hash=intent_hash,
    )


def revalidate_company_matching_relationship_scope(
    projection: CompanyGroupSourceProjection,
    *,
    retained_relationships: Mapping[str, Sequence[str]],
    checked: CompanyMatchingRelationshipScope,
) -> CompanyMatchingRelationshipScope:
    """Validate exact retained relationship meaning without inventing a new review.

    The caller owns the already authenticated prior projection and checks that
    the same accepted receipt was scanned. Re-evaluate each effective edge
    against current authenticated metadata, retaining the original restriction
    hash and reviewer-intent binding rather than minting another scope.
    """
    authored, _accepted_review = _authored_matching_scope(projection)
    if authored:
        # The effective scope's timestamp is not reviewer intent. Rebuild its
        # exact content/intent digest from immutable authored actions rather
        # than treating the previously supplied synthetic restriction as a
        # new ordinary review with different relationship roles.
        rebound = bind_company_matching_relationship_scope(
            projection, retained_relationships=retained_relationships,
        )
        if rebound.content_hash != checked.content_hash:
            raise MigrationFoundationError("Company matching relationship review changed")
        return checked
    edges, schema_models = _relationships(projection, retained_relationships)
    decisions = _effective_decisions(edges, schema_models, checked.scope)
    if (
        decisions != checked.scope.decisions
        or checked.scope.version != projection.receipt.acceptance.package_revision
        or _reference_models(decisions, checked.scope.root_models) != checked.reference_models
    ):
        raise MigrationFoundationError("Company matching relationship review changed")
    return checked
