"""Rejoin context identity tokens from actual shared-matcher plans and origins."""

from __future__ import annotations

import unittest
from dataclasses import replace
from itertools import product
from types import SimpleNamespace
from uuid import uuid4

from impodo.application.data_version.company_context_identity_tokens import (
    derive_company_context_source_tokens,
)
from impodo.application.destination_matching_service import DestinationMatchingService
from impodo.domain.odoo_provenance import OdooRelationshipOriginColumn
from impodo.domain.odoo_relationship_scope import (
    OdooRelationshipCaptureAction,
    OdooRelationshipScope,
    OdooRelationshipScopeDecision,
)
from impodo.domain.odoo_source_scope import RelatedDataHandling
from impodo.domain.preparation.source import SourceRow
from impodo.domain.workspace.errors import WorkspaceError
from tests.application.workspace import test_category_transfer_execution as hierarchy
from tests.application.workspace import test_scoped_odoo_transfer as scoped


def reviewed_scope(fixture, reference_models=()):
    """Reuse the fixtures' exact captured relation descriptors for a reviewed scope."""
    schema_by_model = {model.name: model for model in fixture.schema.models}
    decisions = []
    fields = {}
    for dataset in fixture.selection.datasets:
        batches = fixture.origins[dataset.dataset_id]
        names = (
            tuple(column.field_name for column in batches[0].relationships)
            if batches
            else ()
        )
        fields[dataset.dataset_id] = names
        schema = schema_by_model[dataset.source.model]
        for field in schema.fields:
            if field.name not in names:
                continue
            decisions.append(
                OdooRelationshipScopeDecision(
                    source_model=schema.name,
                    field_name=field.name,
                    relation_model=field.relation,
                    required=field.required,
                    handling=RelatedDataHandling.NEEDS_DECISION,
                    action=(
                        OdooRelationshipCaptureAction.MATCH_EXISTING
                        if field.relation in reference_models
                        else OdooRelationshipCaptureAction.CAPTURE_LINKED
                    ),
                    relationship_type=field.type,
                )
            )
    scope = OdooRelationshipScope.create(
        scope_id=str(uuid4()),
        version=1,
        decisions=tuple(sorted(decisions, key=lambda item: item.identity)),
        recorded_at=fixture.now,
        recorded_by="Data manager",
    )
    allowed = {decision.identity for decision in decisions}
    review = SimpleNamespace(
        allows=lambda model, name: (model, name) in allowed,
        reference_models=frozenset(reference_models),
    )
    return fields, scope, review


def context_view(fixture, *, reference_models=()):
    """Supply the same verified snapshot, readers and reviewed origins to rejoin."""
    fields, scope, review = reviewed_scope(fixture, reference_models)
    value_reader = getattr(fixture, "source_values", fixture)
    value_reader.matching_workspace_id = fixture.workspace.workspace_id
    return SimpleNamespace(
        context_hash=fixture.selection.datasets[0].source.context_hash,
        selection=fixture.selection,
        schema=fixture.schema,
        source_values=value_reader,
        source_origins=fixture.origins,
        source_origin_fields=fields,
        relationship_scope=scope,
        relationship_review=review,
    )


def shared_matching(fixture, view):
    """Exercise the actual matcher and its protected row-evidence sink."""
    evidence = []
    plan = DestinationMatchingService(view.source_values).check(
        fixture.workspace,
        fixture.selection,
        fixture.schema,
        fixture.choices,
        api_key="fixture-key",
        credential_binding_hash=fixture.workspace.destination_verified_credential_binding_hash,
        read_identity=fixture.identity,
        reader=fixture.reader,
        recorded_by="Data manager",
        source_origins=fixture.origins,
        relationship_scope=view.relationship_scope,
        identity_evidence_sink=evidence.append,
    )
    return plan, {
        model.dataset_id: tuple(row.source_token for row in model.rows)
        for model in evidence[0].models
    }


class CompanyContextSourceTokenTests(unittest.TestCase):
    def test_same_keys_under_distinct_parents_and_reference_only_omissions(self):
        for major, mode in product((19, 20), ("LOCAL", "REMOTE")):
            with self.subTest(major=major, mode=mode):
                fixture = scoped.ScopedTransferFixture(major, mode)
                parent = replace(fixture.parent, row_count=3)
                fixture.selection = replace(
                    fixture.selection, datasets=(fixture.child, parent)
                )
                fixture.rows[parent.dataset_id] += (
                    SourceRow(3, {"name": "Unreferenced"}),
                )
                origin = fixture.origins[parent.dataset_id][0]
                fixture.origins[parent.dataset_id] = (
                    replace(
                        origin,
                        odoo_ids=(*origin.odoo_ids, 9),
                        write_dates=(*origin.write_dates, fixture.now),
                    ),
                )
                fixture.choices = (
                    fixture.choices[0],
                    replace(fixture.choices[1], destination_handling="reference_only"),
                )
                view = context_view(fixture, reference_models=("x.scope_parent",))
                plan, shared = shared_matching(fixture, view)
                before = tuple(fixture.calls)
                derived = derive_company_context_source_tokens(view, plan)
                self.assertEqual(derived, shared)
                self.assertEqual(tuple(fixture.calls), before)
                child_tokens = derived[fixture.child.dataset_id]
                self.assertEqual(len(set(child_tokens)), 2)
                self.assertEqual(
                    derived[parent.dataset_id], ("Parent A", "Parent B", "")
                )
                with self.assertRaisesRegex(WorkspaceError, "dataset changed"):
                    derive_company_context_source_tokens(
                        SimpleNamespace(
                            **{
                                **vars(view),
                                "relationship_review": SimpleNamespace(
                                    allows=view.relationship_review.allows,
                                    reference_models=frozenset(),
                                ),
                            }
                        ),
                        plan,
                    )
                with self.assertRaisesRegex(WorkspaceError, "unreviewed"):
                    derive_company_context_source_tokens(
                        SimpleNamespace(
                            **{
                                **vars(view),
                                "relationship_review": SimpleNamespace(
                                    allows=lambda *_args: False,
                                    reference_models=view.relationship_review.reference_models,
                                ),
                            }
                        ),
                        plan,
                    )
                with self.assertRaisesRegex(WorkspaceError, "another source context"):
                    derive_company_context_source_tokens(
                        view, replace(plan, source_selection_hash="sha256:" + "f" * 64)
                    )
                with self.assertRaisesRegex(WorkspaceError, "dataset changed"):
                    derive_company_context_source_tokens(
                        SimpleNamespace(
                            **{
                                **vars(view),
                                "relationship_review": SimpleNamespace(
                                    allows=view.relationship_review.allows,
                                    reference_models=frozenset(
                                        {"x.scope_record", "x.scope_parent"}
                                    ),
                                ),
                            }
                        ),
                        plan,
                    )
                relationship = plan.relationship_matches[0]
                with self.assertRaisesRegex(
                    WorkspaceError, "relationship evidence is unreviewed or changed"
                ):
                    derive_company_context_source_tokens(
                        view,
                        replace(
                            plan,
                            relationship_matches=(
                                replace(
                                    relationship,
                                    related_key_field="x_wrong",
                                    related_key_fields=("x_wrong",),
                                ),
                            ),
                        ),
                    )
                missing = {**view.source_origins, parent.dataset_id: ()}
                with self.assertRaisesRegex(WorkspaceError, "origin coverage"):
                    derive_company_context_source_tokens(
                        SimpleNamespace(**{**vars(view), "source_origins": missing}),
                        plan,
                    )
                child_origin = fixture.origins[fixture.child.dataset_id][0]
                forged = replace(
                    child_origin,
                    relationships=(
                        OdooRelationshipOriginColumn(
                            "parent_id", "many2one", "x.scope_parent", ((7,), (9,))
                        ),
                    ),
                )
                with self.assertRaisesRegex(
                    WorkspaceError, "parent identity is missing"
                ):
                    derive_company_context_source_tokens(
                        SimpleNamespace(
                            **{
                                **vars(view),
                                "source_origins": {
                                    **view.source_origins,
                                    fixture.child.dataset_id: (forged,),
                                },
                            }
                        ),
                        plan,
                    )

    def test_compound_hierarchy_preserves_exact_typed_keys_and_blank_external_scope(
        self,
    ):
        for major in (19, 20):
            with self.subTest(major=major):
                fixture = hierarchy._CustomHierarchyFixture(major, optional_scope=True)
                fixture.source_values.rows[
                    (fixture.product.dataset_id, ("document-code",))
                ] = (("P001",),)
                view = context_view(fixture, reference_models=("x.node", "x.region"))
                plan, shared = shared_matching(fixture, view)
                before = tuple(fixture.requests)
                self.assertEqual(
                    derive_company_context_source_tokens(view, plan), shared
                )
                self.assertEqual(tuple(fixture.requests), before)
                self.assertEqual(len(set(shared[fixture.category.dataset_id])), 5)
                self.assertEqual(shared[fixture.company.dataset_id], ())
                node_origin = fixture.origins[fixture.category.dataset_id][0]
                boundary, parent = node_origin.relationships
                forged = replace(
                    node_origin,
                    relationships=(
                        replace(boundary, values=((99,), *boundary.values[1:])),
                        parent,
                    ),
                )
                with self.assertRaisesRegex(WorkspaceError, "required to be blank"):
                    derive_company_context_source_tokens(
                        SimpleNamespace(
                            **{
                                **vars(view),
                                "source_origins": {
                                    **view.source_origins,
                                    fixture.category.dataset_id: (forged,),
                                },
                            }
                        ),
                        plan,
                    )
                fixture.source_values.rows[
                    (fixture.category.dataset_id, ("node-label", "node-number"))
                ] = (
                    ("All", "1"),
                    ("Sale", "2"),
                    ("Other", "1"),
                    ("Sale", "2"),
                    (" All / Sale ", "2"),
                )
                # The shared hierarchy contract preserves the actual scalar type.
                changed = derive_company_context_source_tokens(view, plan)
                self.assertNotEqual(
                    changed[fixture.category.dataset_id],
                    shared[fixture.category.dataset_id],
                )


if __name__ == "__main__":
    unittest.main()
