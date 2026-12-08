"""Restrict implicit shared matcher relationships to reviewed protected edges."""

from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

from impodo.application.data_version.company_acceptance_receipt import (
    CompanySourceAcceptanceReceipt,
)
from impodo.application.data_version.company_capture_evidence import (
    CompanyVerifiedCaptureModel,
)
from impodo.application.data_version.company_context_matching_source import (
    CompanyContextSourceSchema,
)
from impodo.application.data_version.company_context_relationship_scope import (
    bind_company_matching_relationship_scope,
)
from impodo.application.data_version.company_source_projection import (
    CompanyModelProjectionReceipt,
    CompanySourceProjection,
    CompanySourceProjectionReceipt,
)
from impodo.application.destination_matching_service import (
    destination_match_scope_candidates,
)
from impodo.domain.data_version.models import DataVersion, DataVersionPurpose, DataVersionState
from impodo.domain.odoo.company_capture_schema import CompanyCaptureModelSchema
from impodo.domain.odoo_relationship_scope import (
    OdooRelationshipCaptureAction,
    OdooRelationshipScope,
    OdooRelationshipScopeDecision,
)
from impodo.domain.odoo_source_policy import odoo_source_policy_hash
from impodo.domain.odoo_source_scope import (
    RelatedDataHandling,
    propose_related_odoo_data,
)
from impodo.domain.project.foundation import MigrationFoundationError
from impodo.domain.serialization import content_hash
from impodo.domain.shared.models import FieldMetadata
from impodo.domain.source_binding import OdooSourceBinding
from impodo.domain.workspace.contracts import SourceDataset, SourceSelection
from impodo.domain.workspace.errors import WorkspaceError
from tests.domain.odoo import test_company_source_projection as fixtures

_OWNER = "x.review_item"
_PARENT = "x.review_parent"
_TIMESTAMP = datetime(2026, 10, 1, tzinfo=UTC)


def _field(name, field_type, *, relation=None, inverse=None, **kwargs):
    return FieldMetadata(
        name=name,
        type=field_type,
        label=name,
        relation=relation,
        relation_field=inverse,
        stored=True,
        company_dependent=False,
        exportable=True,
        searchable=True,
        related=False,
        **kwargs,
    )


def _projection(major):
    source = fixtures._scope(major)
    hash_value = content_hash("synthetic receipt")
    acceptance = CompanySourceAcceptanceReceipt(
        project_id=source.project_id,
        data_version_id=source.data_version_id,
        package_revision=1,
        package_hash=hash_value,
        scope_hash=source.content_hash,
        generation_hash=source.generation_hash,
        database_scope_hash=hash_value,
        source_binding_hash=hash_value,
        source_workspace_id=str(uuid4()),
        organization_id="synthetic-org",
        expected_data_version_revision=1,
        operation_id=str(uuid4()),
    )
    records = (
        (
            _OWNER,
            "company_id",
            (
                ("another_parent_id", "many2one", _PARENT, None),
                ("company_id", "many2one", "res.company", None),
                ("parent_id", "many2one", _PARENT, None),
                ("tree_parent_id", "many2one", _OWNER, None),
                ("unselected_id", "many2one", "x.review_external", None),
            ),
            (
                _field("another_parent_id", "many2one", relation=_PARENT),
                _field("company_id", "many2one", relation="res.company"),
                _field("parent_id", "many2one", relation=_PARENT),
                _field("tree_parent_id", "many2one", relation=_OWNER),
                _field("uncaptured_self_id", "many2one", relation=_OWNER),
                _field("unselected_id", "many2one", relation="x.review_external"),
            ),
        ),
        (
            _PARENT,
            None,
            (("child_ids", "one2many", _OWNER, "parent_id"),),
            (_field("child_ids", "one2many", relation=_OWNER, inverse="parent_id"),),
        ),
    )
    models = []
    verified = []
    receipts = []
    for name, membership, relationships, fields in records:
        model = fixtures._binding(
            source, name, (("name", "char", "SHARED"),), relationships, membership, ()
        )
        manifest = replace(model.manifest, dataset_id=name)
        model = replace(
            model,
            manifest=manifest,
            source_package_hash=acceptance.package_hash,
            acceptance_request_hash=acceptance.request_hash,
        )
        schema = CompanyCaptureModelSchema(
            major,
            name,
            "Synthetic model",
            tuple(
                sorted(
                    (
                        *fields,
                        _field("name", "char"),
                        _field("write_date", "datetime", readonly=True),
                    ),
                    key=lambda item: item.name,
                )
            ),
            (),
        )
        binding = OdooSourceBinding(
            manifest.plan_hash,
            name,
            odoo_source_policy_hash(major),
            hash_value,
            schema.content_hash,
            hash_value,
            hash_value,
            manifest.context_hashes[0],
        )
        models.append(model)
        verified.append(CompanyVerifiedCaptureModel(manifest, schema, binding))
        receipts.append(
            CompanyModelProjectionReceipt(
                name,
                manifest.plan_hash,
                manifest.snapshot_hash,
                0,
                tuple((context.context_hash, 0) for context in model.contexts),
            )
        )
    return CompanySourceProjection(
        CompanySourceProjectionReceipt(acceptance, tuple(receipts)),
        DataVersion(
            source.data_version_id, source.project_id, 1, None,
            DataVersionPurpose.AUTHORING, DataVersionState.FROZEN,
            "Synthetic accepted group", "", acceptance.package_hash,
            acceptance.expected_data_version_revision + 1, _TIMESTAMP, _TIMESTAMP,
            _TIMESTAMP,
        ),
        tuple(models),
        tuple(verified),
    )


def _scope(*decisions, roots=(_OWNER, _PARENT)):
    return OdooRelationshipScope.create(
        scope_id=str(uuid4()),
        version=1,
        decisions=tuple(sorted(decisions, key=lambda item: item.identity)),
        root_models=roots,
        recorded_at=_TIMESTAMP,
        recorded_by="Test reviewer",
    )


def _decision(
    projection,
    source_model,
    field_name,
    action=OdooRelationshipCaptureAction.CAPTURE_LINKED,
):
    models = tuple(item.schema.to_schema_model() for item in projection.verified_models)
    suggestions = {
        item.identity: item
        for item in propose_related_odoo_data(models, include_selected=True)
    }
    field = next(
        field
        for model in models
        if model.name == source_model
        for field in model.fields
        if field.name == field_name
    )
    suggestion = suggestions.get((source_model, field_name))
    return OdooRelationshipScopeDecision(
        source_model=source_model,
        field_name=field_name,
        relation_model=field.relation,
        required=field.required,
        handling=suggestion.handling
        if suggestion
        else RelatedDataHandling.NEEDS_DECISION,
        action=action,
        relationship_type=field.type,
        recommendation_profile_id=suggestion.recommendation_profile_id
        if suggestion
        else None,
        recommendation_profile_version=suggestion.recommendation_profile_version
        if suggestion
        else None,
    )


def _candidates(projection, review):
    models = tuple(item.schema.to_schema_model() for item in projection.verified_models)
    schema = CompanyContextSourceSchema(
        models,
        f"{projection.models[0].manifest.odoo_major}.0",
        content_hash("test schema"),
    )
    selection = SourceSelection(
        str(uuid4()),
        1,
        projection.receipt.acceptance.data_version_id,
        _TIMESTAMP,
        "Test reviewer",
        tuple(
            SourceDataset(
                model.manifest.dataset_id,
                model.manifest.model,
                verified.source_binding,
                0,
                model.columns,
            )
            for model, verified in zip(
                projection.models, projection.verified_models, strict=True
            )
        ),
        content_hash("test selection"),
    )
    return destination_match_scope_candidates(selection, schema, review.scope)


class CompanyContextRelationshipScopeTests(unittest.TestCase):
    def test_unreviewed_direct_and_inverse_links_are_closed(self):
        for major in (19, 20):
            with self.subTest(major=major):
                projection = _projection(major)
                retained = {
                    _OWNER: ("parent_id", "tree_parent_id", "company_id"),
                    _PARENT: ("child_ids",),
                }
                implicit = bind_company_matching_relationship_scope(
                    projection, retained_relationships=retained
                )
                self.assertEqual(implicit.reference_models, frozenset())
                self.assertEqual(
                    _candidates(projection, implicit), {_OWNER: (), _PARENT: ()}
                )
                self.assertFalse(
                    any(
                        implicit.allows(item.source_model, item.field_name)
                        for item in implicit.scope.decisions
                    )
                )
                # Even a reviewed inverse collection is not an approval of its
                # direct child Many2one. Omitted direct edges get explicit denial.
                review = _scope(_decision(projection, _PARENT, "child_ids"))
                inverse = bind_company_matching_relationship_scope(
                    projection, retained_relationships=retained, reviewed_scope=review
                )
                self.assertFalse(inverse.allows(_OWNER, "parent_id"))
                self.assertFalse(inverse.allows(_OWNER, "uncaptured_self_id"))
                self.assertEqual(
                    _candidates(projection, inverse), {_OWNER: (), _PARENT: ()}
                )
                self.assertNotEqual(inverse.content_hash, implicit.content_hash)

    def test_explicit_captured_direct_and_self_edges_are_admitted_and_bound(self):
        for major in (19, 20):
            with self.subTest(major=major):
                projection = _projection(major)
                direct = _decision(projection, _OWNER, "parent_id")
                hierarchy = _decision(projection, _OWNER, "tree_parent_id")
                review = _scope(direct, hierarchy)
                admitted = bind_company_matching_relationship_scope(
                    projection,
                    retained_relationships={_OWNER: ("tree_parent_id", "parent_id")},
                    reviewed_scope=review,
                )
                self.assertTrue(admitted.allows(_OWNER, "parent_id"))
                self.assertTrue(admitted.allows(_OWNER, "tree_parent_id"))
                self.assertFalse(admitted.allows(_OWNER, "uncaptured_self_id"))
                self.assertEqual(
                    _candidates(projection, admitted)[_OWNER],
                    (("parent_id", "parent_id"), ("tree_parent_id", "tree_parent_id")),
                )
                repeated = bind_company_matching_relationship_scope(
                    projection,
                    retained_relationships={
                        _PARENT: (),
                        _OWNER: ("parent_id", "tree_parent_id"),
                    },
                    reviewed_scope=review,
                )
                self.assertEqual(
                    repeated.scope.content_hash, admitted.scope.content_hash
                )
                self.assertEqual(repeated.content_hash, admitted.content_hash)
                self.assertIn("not a user review", admitted.scope.recorded_by)
                # Keeping more provenance without review cannot widen matching.
                extra = bind_company_matching_relationship_scope(
                    projection,
                    retained_relationships={
                        _OWNER: ("parent_id", "tree_parent_id", "company_id")
                    },
                    reviewed_scope=review,
                )
                self.assertFalse(extra.allows(_OWNER, "company_id"))
                self.assertNotEqual(extra.content_hash, admitted.content_hash)

    def test_stale_unretained_uncaptured_and_company_membership_reviews_fail_closed(
        self,
    ):
        for major in (19, 20):
            with self.subTest(major=major):
                projection = _projection(major)
                direct = _decision(projection, _OWNER, "parent_id")
                for candidate, fields in (
                    (direct, ()),
                    (replace(direct, required=True), ("parent_id",)),
                    (replace(direct, relationship_type="many2many"), ("parent_id",)),
                    (replace(direct, relation_model=_OWNER), ("parent_id",)),
                    (
                        _decision(projection, _OWNER, "uncaptured_self_id"),
                        ("parent_id",),
                    ),
                    (
                        _decision(projection, _OWNER, "unselected_id"),
                        ("unselected_id",),
                    ),
                ):
                    with (
                        self.subTest(
                            decision=candidate.field_name,
                            required=candidate.required,
                            relationship=candidate.relationship_type,
                        ),
                        self.assertRaises(WorkspaceError),
                    ):
                        bind_company_matching_relationship_scope(
                            projection,
                            retained_relationships={_OWNER: fields},
                            reviewed_scope=_scope(candidate),
                        )
                membership = OdooRelationshipScopeDecision(
                    _OWNER,
                    "company_id",
                    "res.company",
                    False,
                    RelatedDataHandling.NEEDS_DECISION,
                    OdooRelationshipCaptureAction.CAPTURE_LINKED,
                    "many2one",
                )
                with self.assertRaises(WorkspaceError):
                    bind_company_matching_relationship_scope(
                        projection,
                        retained_relationships={_OWNER: ("company_id",)},
                        reviewed_scope=_scope(membership),
                    )
                with self.assertRaisesRegex(WorkspaceError, "exact accepted capture"):
                    bind_company_matching_relationship_scope(
                        projection,
                        retained_relationships={_OWNER: ("uncaptured_self_id",)},
                    )
                with self.assertRaises(MigrationFoundationError):
                    bind_company_matching_relationship_scope(
                        projection,
                        retained_relationships={"unknown-dataset": ("parent_id",)},
                    )

    def test_reference_only_requires_an_explicit_non_root_supporting_role(self):
        for major in (19, 20):
            with self.subTest(major=major):
                projection = _projection(major)
                action = OdooRelationshipCaptureAction.MATCH_EXISTING
                decision = _decision(projection, _OWNER, "parent_id", action)
                for roots, expected in (
                    ((_OWNER,), frozenset({_PARENT})),
                    ((_OWNER, _PARENT), frozenset()),
                    ((), frozenset()),
                ):
                    review = bind_company_matching_relationship_scope(
                        projection,
                        retained_relationships={_OWNER: ("parent_id",)},
                        reviewed_scope=_scope(decision, roots=roots),
                    )
                    self.assertEqual(review.reference_models, expected)
                transferable = bind_company_matching_relationship_scope(
                    projection,
                    retained_relationships={_OWNER: ("parent_id",)},
                    reviewed_scope=_scope(
                        replace(
                            decision,
                            action=OdooRelationshipCaptureAction.CAPTURE_LINKED,
                        ),
                        roots=(_OWNER,),
                    ),
                )
                self.assertEqual(transferable.reference_models, frozenset())
                inverse_only = bind_company_matching_relationship_scope(
                    projection,
                    retained_relationships={_PARENT: ("child_ids",)},
                    reviewed_scope=_scope(
                        _decision(projection, _PARENT, "child_ids", action),
                        roots=(_PARENT,),
                    ),
                )
                self.assertEqual(inverse_only.reference_models, frozenset())
                with self.assertRaisesRegex(
                    WorkspaceError, "conflicting relationship roles"
                ):
                    bind_company_matching_relationship_scope(
                        projection,
                        retained_relationships={
                            _OWNER: ("parent_id", "another_parent_id")
                        },
                        reviewed_scope=_scope(
                            decision,
                            _decision(projection, _OWNER, "another_parent_id"),
                            roots=(_OWNER,),
                        ),
                    )


if __name__ == "__main__":
    unittest.main()
