"""Match only the relationship graph actually admitted by reviewed capture roles."""

from __future__ import annotations

import unittest
from dataclasses import fields, replace
from datetime import UTC, datetime
from uuid import uuid4

from impodo.application.destination_matching_service import (
    DestinationMatchingService,
    DestinationMatchKeyChoice,
    destination_match_scope_candidates,
)
from impodo.domain.odoo.contracts import MetadataSnapshot, RecordSnapshot
from impodo.domain.odoo_capture import (
    OdooCaptureFilterPolicy,
    OdooCaptureRole,
    OdooCaptureSelection,
)
from impodo.domain.odoo_provenance import (
    OdooOriginBatch,
    OdooRelationshipOriginColumn,
)
from impodo.domain.odoo_relationship_scope import (
    OdooRelationshipCaptureAction,
    OdooRelationshipScope,
    OdooRelationshipScopeDecision,
)
from impodo.domain.odoo_source_capture import plan_odoo_source_capture
from impodo.domain.odoo_source_policy import odoo_source_policy_hash
from impodo.domain.odoo_source_scope import RelatedDataHandling
from impodo.domain.shared.models import (
    FieldMetadata,
    ModelMetadata,
    TargetFingerprint,
    TargetRecord,
)
from impodo.domain.workspace.contracts import (
    SchemaField,
    SchemaModel,
    SourceDataset,
    SourceDatasetColumn,
)
from tests.application.workspace import test_destination_matching as fixtures

ROOT = "x.document"
LEAF = "x.reference"
LINK = "x_reference_id"
SELF = "x_optional_predecessor_id"


def _field(
    name: str, *, kind: str = "char", related: str | None = None, required: bool = False
) -> SchemaField:
    return SchemaField(
        name,
        name,
        kind,
        required,
        name == "write_date",
        related,
        None,
        (),
        stored=True,
        related=False,
        company_dependent=False,
        searchable=True,
        exportable=True,
    )


def _scope(
    *,
    root_leaf=False,
    direct=None,
    role=OdooRelationshipCaptureAction.MATCH_EXISTING,
    rootless=False,
):
    decisions = [
        OdooRelationshipScopeDecision(
            ROOT,
            LINK,
            LEAF,
            False,
            RelatedDataHandling.NEEDS_DECISION,
            role,
            "many2one",
        ),
    ]
    if direct is not None:
        decisions.append(
            OdooRelationshipScopeDecision(
                LEAF,
                SELF,
                LEAF,
                False,
                RelatedDataHandling.NEEDS_DECISION,
                direct,
                "many2one",
            )
        )
    return OdooRelationshipScope.create(
        scope_id=str(uuid4()),
        version=1,
        decisions=tuple(decisions),
        root_models=() if rootless else ((ROOT, LEAF) if root_leaf else (ROOT,)),
        recorded_at=datetime.now(UTC),
        recorded_by="Fixture",
    )


class ReferenceLeafRelationshipTests(unittest.TestCase):
    def _setup(self, major):
        now = datetime.now(UTC)
        self.workspace = replace(
            fixtures._workspace(now), destination_verified_odoo_version=f"{major}.0"
        )
        shared = (_field("name"), _field("write_date", kind="datetime"))
        self.models = (
            SchemaModel(
                ROOT, "Document", (*shared, _field(LINK, kind="many2one", related=LEAF))
            ),
            SchemaModel(
                LEAF,
                "Reference",
                (*shared, _field(SELF, kind="many2one", related=LEAF)),
            ),
        )
        self.schema = replace(
            fixtures._source_schema(self.workspace, now),
            models=self.models,
            odoo_version=f"{major}.0",
            policy_hash=odoo_source_policy_hash(major),
        )
        self.datasets = tuple(
            SourceDataset(
                dataset_id=str(uuid4()),
                name=model.label,
                source=fixtures._binding(model.name),
                row_count=1,
                columns=(SourceDatasetColumn(1, "name", "name", "TEXT"),),
            )
            for model in self.models
        )
        self.selection = replace(fixtures._selection(now), datasets=self.datasets)
        self.origins = {
            self.datasets[0].dataset_id: (
                OdooOriginBatch(
                    1,
                    (10,),
                    (now,),
                    (OdooRelationshipOriginColumn(LINK, "many2one", LEAF, ((7,),)),),
                ),
            ),
            self.datasets[1].dataset_id: (OdooOriginBatch(1, (7,), (now,)),),
        }
        self.values = fixtures._SourceValues(
            {
                (item.dataset_id, "name"): ({"value": item.name, "count": 1},)
                for item in self.datasets
            },
            {
                (item.dataset_id, key): (item.name,)
                if isinstance(key, str)
                else ((item.name,),)
                for item in self.datasets
                for key in ("name", ("name",))
            },
        )
        self.identity = replace(
            fixtures._identity(self.workspace), readable_models=(ROOT, LEAF)
        )

    def _capture_request(self, scope):
        capture = OdooCaptureSelection.create(
            selection_id=str(uuid4()),
            version=1,
            data_version_id=self.selection.data_version_id,
            dataset_name="reference",
            model=LEAF,
            field_names=("name",),
            capture_role=OdooCaptureRole.ROOT
            if LEAF in scope.root_models
            else OdooCaptureRole.LINKED_ONLY,
            filter_policy=OdooCaptureFilterPolicy.ALL_MATCHING_RECORDS,
            max_rows=100,
            policy_hash=self.schema.policy_hash,
            connection_target_hash=self.schema.connection_target_hash,
            schema_scope_hash=self.schema.content_hash,
            read_principal_hash=self.schema.read_principal_hash,
            read_permission_hash=self.schema.read_permission_hash,
            context_hash=self.schema.read_context_hash,
            created_at=datetime.now(UTC),
            created_by="Fixture",
        )
        return plan_odoo_source_capture(
            capture,
            self.schema,
            linked_models=frozenset({LEAF}) - frozenset(scope.root_models),
            allowed_relationships=frozenset(
                item.identity
                for item in scope.decisions
                if item.action is not OdooRelationshipCaptureAction.DO_NOT_CAPTURE
            ),
            reference_models=scope.reference_models,
            leaf_models=scope.leaf_models,
            create_if_missing_models=scope.create_if_missing_models,
        )

    def _reader(self, _destination, _api_key, metadata_requests, record_requests):
        fingerprint = TargetFingerprint(
            target_hash=self.workspace.destination_verified_target_hash,
            connection_mode="REMOTE",
            database="destination",
            odoo_version=self.schema.odoo_version,
            snapshot_timestamp=datetime.now(UTC).isoformat(),
        )
        metadata_names = {field.name for field in fields(FieldMetadata)}
        models = {
            model.name: ModelMetadata(
                model.name,
                model.label,
                {
                    field.name: FieldMetadata(
                        **{
                            name: getattr(field, name)
                            for name in metadata_names
                            if hasattr(field, name)
                        }
                    )
                    for field in model.fields
                },
            )
            for model in self.models
        }
        requested = {item.model: item.fields for item in record_requests}
        self.assertEqual(tuple(item.model for item in metadata_requests), (ROOT, LEAF))
        return MetadataSnapshot(fingerprint, models), RecordSnapshot(
            fingerprint,
            {ROOT: (), LEAF: (TargetRecord(LEAF, 901, {"name": "Reference"}),)},
            requested,
        )

    def _check(self, scope):
        return DestinationMatchingService(self.values).check(
            self.workspace,
            self.selection,
            self.schema,
            (
                DestinationMatchKeyChoice(self.datasets[0].dataset_id, "name"),
                DestinationMatchKeyChoice(
                    self.datasets[1].dataset_id,
                    "name",
                    destination_handling=(
                        "reuse_or_create"
                        if scope and LEAF in scope.create_if_missing_models
                        else "reference_only"
                    ),
                ),
            ),
            api_key="fictional",
            credential_binding_hash=fixtures.BINDING_HASH,
            read_identity=self.identity,
            reader=self._reader,
            recorded_by="Fixture",
            source_origins=self.origins,
            relationship_scope=scope,
        )

    def test_capture_and_matching_agree_on_implicit_leaf_and_main_record_scope(self):
        for major in (19, 20):
            self._setup(major)
            for role in (
                OdooRelationshipCaptureAction.MATCH_EXISTING,
                OdooRelationshipCaptureAction.PRESERVE_LINKED,
            ):
                with self.subTest(major=major, role=role):
                    leaf = _scope(role=role)
                    self.assertEqual(
                        self._capture_request(leaf).relationship_projection, ()
                    )
                    candidates = destination_match_scope_candidates(
                        self.selection, self.schema, leaf
                    )
                    self.assertEqual(candidates[self.datasets[1].dataset_id], ())
                    plan = self._check(leaf)
                    self.assertTrue(plan.ready)
                    self.assertEqual(
                        tuple(item.field_name for item in plan.relationship_matches),
                        (LINK,),
                    )
            root = _scope(root_leaf=True)
            self.assertEqual(
                tuple(
                    item.name
                    for item in self._capture_request(root).relationship_projection
                ),
                (SELF,),
            )
            candidates = destination_match_scope_candidates(
                self.selection, self.schema, root
            )
            self.assertEqual(candidates[self.datasets[1].dataset_id], ((SELF, SELF),))
            for scope in (
                root,
                _scope(rootless=True),
                _scope(direct=OdooRelationshipCaptureAction.MATCH_EXISTING),
            ):
                with self.subTest(major=major, scope=scope.root_models):
                    plan = self._check(scope)
                    self.assertFalse(plan.ready)
                    relation = next(
                        item
                        for item in plan.relationship_matches
                        if item.field_name == SELF
                    )
                    self.assertEqual(
                        relation.blocking_reasons, ("SOURCE_RELATION_EVIDENCE_MISSING",)
                    )
            excluded = self._check(
                _scope(
                    root_leaf=True, direct=OdooRelationshipCaptureAction.DO_NOT_CAPTURE
                )
            )
            self.assertTrue(excluded.ready)
            self.assertEqual(
                tuple(item.field_name for item in excluded.relationship_matches),
                (LINK,),
            )
