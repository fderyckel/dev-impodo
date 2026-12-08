"""The company source candidate preserves the ordinary capture projection."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from itertools import product
from unittest import TestCase
from uuid import uuid4

from impodo.application.data_version.company_capture_authoring import (
    derive_reviewed_company_selection_set,
)
from impodo.application.odoo_source_capture_service import PreparedOdooCaptureAssessment
from impodo.domain.odoo_capture import (
    OdooCaptureFilterClause,
    OdooCaptureFilterOperator,
    OdooCaptureFilterPolicy,
    OdooCaptureRole,
    OdooCaptureSelection,
    OdooDiscoveryLink,
    odoo_capture_selection_set_hash,
)
from impodo.domain.odoo_source_capture import (
    OdooCaptureRelationshipProjection,
    plan_odoo_source_capture,
)
from impodo.domain.odoo_source_policy import odoo_source_policy_hash
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationFoundationError,
)
from impodo.domain.workspace.contracts import (
    OdooSchemaCatalog,
    SchemaField,
    SchemaModel,
    SchemaOrigin,
)

HASH = "sha256:" + "1" * 64


def _field(name, kind="char", relation=None):
    return SchemaField(
        name, name, kind, False, False, relation, None, (),
        stored=True, company_dependent=False, searchable=True, exportable=True,
    )


def _prepared(major, mode, *, linked=False, protected=False, page_size=500, active_only=False):
    schema = OdooSchemaCatalog(
        workspace_id=str(uuid4()), policy_hash=odoo_source_policy_hash(major),
        captured_at=datetime.now(UTC), captured_by="Fictional reviewer", connection_mode=mode,
        database="fictional", odoo_version=f"{major}.0", content_hash=HASH, origin=SchemaOrigin.LIVE_API,
        read_credential_binding_hash=HASH, read_principal_hash=HASH, read_permission_hash=HASH,
        read_context_hash=HASH, connection_target_hash=HASH,
        models=(
            SchemaModel("x.node", "Nodes", (
                _field("name"), _field("write_date", "datetime"), _field("active", "boolean"),
                _field("region_id", "many2one", "x.region"),
                _field("unreviewed_region_id", "many2one", "x.region"),
                _field("company_id", "many2one", "res.company"),
            )),
            SchemaModel("x.region", "Regions", (_field("name"), _field("write_date", "datetime"))),
        ),
    )
    version_id = str(uuid4())
    contexts = []
    for model in schema.models:
        filtering = protected and model.name == "x.node"
        selection = OdooCaptureSelection.create(
            selection_id=str(uuid4()), version=1, data_version_id=version_id,
            dataset_name=model.name.replace(".", "_"), model=model.name, field_names=("name",),
            capture_role=OdooCaptureRole.LINKED_ONLY if linked and model.name == "x.region" else OdooCaptureRole.ROOT,
            filter_policy=(OdooCaptureFilterPolicy.ACTIVE_RECORDS if active_only and model.name == "x.node" else OdooCaptureFilterPolicy.ALL_MATCHING_RECORDS),
            protected_filter_artifact_hash=HASH if filtering else None,
            max_rows=10_000, page_size=page_size, policy_hash=schema.policy_hash,
            connection_target_hash=HASH, schema_scope_hash=HASH, read_principal_hash=HASH,
            read_permission_hash=HASH, context_hash=HASH,
            created_at=datetime.now(UTC), created_by="Fictional reviewer",
        )
        request = plan_odoo_source_capture(
            selection, schema,
            protected_filter_clauses=(OdooCaptureFilterClause("name", OdooCaptureFilterOperator.EQUALS, ("Fictional record",)),) if filtering else None,
            allowed_relationships=frozenset({("x.node", "region_id")}),
        )
        contexts.append((request, schema, selection))
    return PreparedOdooCaptureAssessment(schema.workspace_id, tuple(contexts))


def _derive(prepared, **changes):
    args = {
        "expected_selection_set_hash": odoo_capture_selection_set_hash(prepared.selections),
        "expected_data_version_id": prepared.selections[0].data_version_id,
        "expected_credential_binding_hash": HASH,
    }
    args.update(changes)
    return derive_reviewed_company_selection_set(prepared, **args)


class CompanyCaptureAuthoringContractTests(TestCase):
    def test_ordinary_reviewed_links_only_and_membership_derived_by_qualified_engine(self):
        for major, mode in product((19, 20), ("LOCAL", "REMOTE")):
            with self.subTest(major=major, mode=mode):
                reviewed = _derive(_prepared(major, mode))
                self.assertEqual(tuple(item.model for item in reviewed.selections), ("x.node", "x.region"))
                node = reviewed.selections[0]
                self.assertEqual(node.field_names, ("name",))
                self.assertEqual(node.relationship_names, ("region_id",))
                self.assertEqual(node.company_scoped_fields, ())
                self.assertIsNone(node.membership_field)
                self.assertFalse(node.no_direct_membership)

    def test_unsupported_exact_population_requests_rejected_locally(self):
        for major, mode in product((19, 20), ("LOCAL", "REMOTE")):
            for kwargs in ({"linked": True}, {"protected": True}, {"page_size": 10}, {"active_only": True}):
                with (
                    self.subTest(major=major, mode=mode, kwargs=kwargs),
                    self.assertRaisesRegex(MigrationFoundationError, "complete unfiltered"),
                ):
                    _derive(_prepared(major, mode, **kwargs))
            with self.subTest(major=major, mode=mode, case="omission"):
                prepared = _prepared(major, mode)
                request, schema, selection = prepared.contexts[0]
                # The group cannot broaden a request that already carries a
                # protected reviewed omission even if the page is unfiltered.
                request = replace(
                    request,
                    discovery_relationship_projection=(OdooCaptureRelationshipProjection(
                        "region_ids", "one2many", "x.region", "node_id",
                    ),),
                    approved_discovery_omissions=(OdooDiscoveryLink(
                        "x.node", 101, "region_ids", "x.region", 201,
                    ),),
                )
                with self.assertRaisesRegex(MigrationFoundationError, "complete unfiltered"):
                    _derive(replace(prepared, contexts=((request, schema, selection), *prepared.contexts[1:])))
            with self.subTest(major=major, mode=mode, case="stale"), self.assertRaises(MigrationConflictError):
                _derive(prepared, expected_credential_binding_hash="different")
