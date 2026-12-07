"""Exercise Category ancestor discovery and an explicitly empty Company dataset."""

from __future__ import annotations

import unittest
from datetime import UTC, datetime
from uuid import uuid4

from impodo.application.odoo_dependency_capture import (
    discover_dependency_closure,
    require_capture_matches_discovery,
)
from impodo.domain.odoo_capture import (
    OdooCaptureFilterPolicy,
    OdooCaptureRole,
    OdooCaptureSelection,
)
from impodo.domain.odoo_provenance import OdooOriginBatch, OdooRelationshipOriginColumn
from impodo.domain.odoo_source_capture import (
    OdooSourceCaptureConsistencyError,
    plan_odoo_source_capture,
)
from impodo.domain.odoo_source_policy import odoo_source_policy_hash
from impodo.domain.shared.models import UniqueConstraintMetadata
from impodo.domain.workspace.contracts import (
    OdooSchemaCatalog,
    SchemaField,
    SchemaModel,
    SchemaOrigin,
)

PRODUCT, CATEGORY, COMPANY = "product.template", "product.category", "res.company"
HASH = "sha256:" + "b" * 64


def _field(name, field_type, relation=None, required=False):
    return SchemaField(
        name=name,
        label=name,
        type=field_type,
        required=required,
        readonly=False,
        relation=relation,
        relation_field=None,
        selection=(),
        stored=True,
        related=False,
        company_dependent=False,
        searchable=True,
        exportable=True,
    )


def _plans(major, *, custom=False):
    shared = (_field("name", "char", required=True), _field("write_date", "datetime"))
    category_fields = (*shared, _field("parent_id", "many2one", CATEGORY))
    if major == 20:
        category_fields = (*category_fields, _field("company_id", "many2one", COMPANY))
    models = (
        SchemaModel(
            PRODUCT, "Products", (*shared, _field("categ_id", "many2one", CATEGORY))
        ),
        SchemaModel(CATEGORY, "Categories", category_fields),
        SchemaModel(COMPANY, "Companies", shared),
    )
    root_relation = "categ_id"
    if custom:
        root_relation = "x_node_id"
        models = (
            SchemaModel(
                "x.item",
                "Items",
                (*shared, _field(root_relation, "many2one", "x.node")),
            ),
            SchemaModel(
                "x.node",
                "Nodes",
                (
                    _field("x_title", "char", required=True),
                    _field("x_order", "integer", required=True),
                    _field("write_date", "datetime"),
                    _field("x_ancestor_id", "many2one", "x.node"),
                    _field("x_region_id", "many2one", "x.region"),
                ),
                unique_constraints=(
                    UniqueConstraintMetadata(
                        "node_identity",
                        "unique(x_title, x_order, x_ancestor_id, x_region_id)",
                    ),
                ),
            ),
            SchemaModel("x.region", "Regions", shared),
        )
    now = datetime.now(UTC)
    policy_hash = odoo_source_policy_hash(major)
    schema = OdooSchemaCatalog(
        workspace_id=str(uuid4()),
        policy_hash=policy_hash,
        captured_at=now,
        captured_by="fixture",
        connection_mode="LOCAL",
        database="fictional",
        odoo_version=f"{major}.0",
        models=models,
        content_hash=HASH,
        origin=SchemaOrigin.LIVE_API,
        read_credential_binding_hash=HASH,
        read_principal_hash=HASH,
        read_permission_hash=HASH,
        read_context_hash=HASH,
        connection_target_hash=HASH,
    )
    data_version = str(uuid4())
    selections = tuple(
        OdooCaptureSelection.create(
            selection_id=str(uuid4()),
            version=1,
            data_version_id=data_version,
            dataset_name=model.name.replace(".", "_"),
            model=model.name,
            field_names=("x_order", "x_title")
            if custom and model.name == "x.node"
            else ("name",),
            capture_role=(
                OdooCaptureRole.ROOT
                if model.name == models[0].name
                else OdooCaptureRole.LINKED_ONLY
            ),
            filter_policy=OdooCaptureFilterPolicy.ALL_MATCHING_RECORDS,
            max_rows=10_000,
            policy_hash=policy_hash,
            connection_target_hash=HASH,
            schema_scope_hash=HASH,
            read_principal_hash=HASH,
            read_permission_hash=HASH,
            context_hash=HASH,
            created_at=now,
            created_by="fixture",
        )
        for model in models
    )
    linked = frozenset(model.name for model in models[1:])
    return tuple(
        plan_odoo_source_capture(
            selection,
            schema,
            linked_models=linked,
            reference_models=linked,
            leaf_models=linked,
            allowed_relationships=frozenset({(models[0].name, root_relation)}),
        )
        for selection in selections
    )


class SharedCategoryCaptureClosureTests(unittest.TestCase):
    def test_custom_model_constraint_preserves_identity_scopes_in_capture_on_both_majors(
        self,
    ):
        for major in (19, 20):
            with self.subTest(major=major):
                root, node, region = _plans(major, custom=True)
                self.assertEqual(
                    tuple(item.name for item in node.relationship_projection),
                    ("x_ancestor_id", "x_region_id"),
                )
                self.assertEqual(node.discovery_relationship_projection, ())
                calls = []

                def node_batch(ids):
                    return OdooOriginBatch(
                        1,
                        ids,
                        (None,) * len(ids),
                        (
                            OdooRelationshipOriginColumn(
                                "x_ancestor_id",
                                "many2one",
                                "x.node",
                                tuple((21,) if item != 21 else () for item in ids),
                            ),
                            OdooRelationshipOriginColumn(
                                "x_region_id", "many2one", "x.region", ((),) * len(ids)
                            ),
                        ),
                    )

                def scan(request, *, observations=calls, build_batch=node_batch):
                    observations.append((request.model, request.member_ids))
                    if request.model == "x.item":
                        return (
                            OdooOriginBatch(
                                1,
                                (1,),
                                (None,),
                                (
                                    OdooRelationshipOriginColumn(
                                        "x_node_id", "many2one", "x.node", ((11,),)
                                    ),
                                ),
                            ),
                        )
                    self.assertEqual(request.model, "x.node")
                    return (build_batch(request.member_ids),)

                closure = discover_dependency_closure((root, node, region), scan)
                self.assertEqual(
                    calls, [("x.item", ()), ("x.node", (11,)), ("x.node", (21,))]
                )
                self.assertEqual(closure.ids_by_model["x.node"], (11, 21))
                self.assertEqual(closure.ids_by_model["x.region"], ())
                self.assertEqual(
                    closure.facts_by_model["x.node"][11][1],
                    (("x_ancestor_id", (21,)), ("x_region_id", ())),
                )
                require_capture_matches_discovery(
                    node, (node_batch((11, 21)),), closure
                )
                require_capture_matches_discovery(region, (), closure)

    def test_linked_parent_closure_keeps_shared_company_evidence_without_fetching_company_rows(
        self,
    ):
        for major in (19, 20):
            with self.subTest(major=major):
                root, category, company = _plans(major)
                calls = []

                def category_batch(ids, *, owned=False, major_version=major):
                    related = (
                        OdooRelationshipOriginColumn(
                            "parent_id",
                            "many2one",
                            CATEGORY,
                            tuple(
                                (21,) if identifier != 21 else () for identifier in ids
                            ),
                        ),
                    )
                    if major_version == 20:
                        related = (
                            OdooRelationshipOriginColumn(
                                "company_id",
                                "many2one",
                                COMPANY,
                                ((91,),) * len(ids) if owned else ((),) * len(ids),
                            ),
                            *related,
                        )
                    return OdooOriginBatch(1, ids, (None,) * len(ids), related)

                def scan(request, *, observations=calls, build_batch=category_batch):
                    observations.append((request.model, request.member_ids))
                    if request.model == PRODUCT:
                        return (
                            OdooOriginBatch(
                                1,
                                (1, 2),
                                (None, None),
                                (
                                    OdooRelationshipOriginColumn(
                                        "categ_id", "many2one", CATEGORY, ((11,), (12,))
                                    ),
                                ),
                            ),
                        )
                    self.assertEqual(request.model, CATEGORY)
                    return (build_batch(request.member_ids),)

                closure = discover_dependency_closure((root, category, company), scan)
                self.assertEqual(
                    calls, [(PRODUCT, ()), (CATEGORY, (11, 12)), (CATEGORY, (21,))]
                )
                self.assertEqual(closure.ids_by_model[CATEGORY], (11, 12, 21))
                self.assertEqual(closure.ids_by_model[COMPANY], ())
                require_capture_matches_discovery(
                    category, (category_batch((11, 12, 21)),), closure
                )
                require_capture_matches_discovery(company, (), closure)
                if major == 20:
                    self.assertEqual(
                        closure.facts_by_model[CATEGORY][11][1],
                        (
                            ("company_id", ()),
                            ("parent_id", (21,)),
                        ),
                    )
                    with self.assertRaisesRegex(
                        OdooSourceCaptureConsistencyError, "changed"
                    ):
                        require_capture_matches_discovery(
                            category,
                            (category_batch((11, 12, 21), owned=True),),
                            closure,
                        )
