from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
import json
import unittest
from uuid import uuid4

from impodo.application.destination_matching_service import (
    DestinationMatchKeyChoice,
    DestinationMatchingService,
    destination_governed_key_choices,
)
from impodo.domain.mapping.contracts import ResolverOrigin
from impodo.domain.odoo.contracts import MetadataSnapshot, RecordSnapshot
from impodo.domain.odoo_provenance import (
    OdooOriginBatch,
    OdooRelationshipOriginColumn,
)
from impodo.domain.shared.models import (
    FieldMetadata,
    ModelMetadata,
    OdooReadIdentity,
    TargetFingerprint,
    TargetRecord,
    target_identity_hash,
)
from impodo.domain.source_binding import OdooSourceBinding
from impodo.domain.workspace.contracts import (
    OdooSchemaCatalog,
    SchemaField,
    SchemaModel,
    SchemaOrigin,
    SourceDataset,
    SourceDatasetColumn,
    SourceSelection,
)
from impodo.domain.workspace.destination_matching import (
    DestinationCreateFieldEvidence,
    DestinationCreateFieldEvidenceValue,
    DestinationMatchPlan,
    RetiredDestinationMatchPlanError,
    carry_destination_create_field_reviews,
    choose_destination_create_field_provider,
    confirm_destination_create_field_defaults,
    resolver_origin_for_destination_handling,
    set_destination_field_exclusion,
)
from impodo.domain.workspace.errors import WorkspaceError
from impodo.domain.workspace.workbench import (
    OdooConnectionMode,
    SourceMode,
    WorkspaceState,
    WorkspaceStatus,
)
from tests.support.odoo_database_bindings import reviewed_destination


HASH = "sha256:" + "a" * 64
BINDING_HASH = "sha256:" + "b" * 64
PRINCIPAL_HASH = "sha256:" + "c" * 64
PERMISSION_HASH = "sha256:" + "d" * 64
CONTEXT_HASH = "sha256:" + "e" * 64


class _SourceValues:
    def __init__(self, values, rows=None):
        self.values = values
        self.rows = rows or {}

    def source_value_choices(self, _workspace_id, dataset_id, source_column_key):
        return self.values[(dataset_id, source_column_key)]

    def source_identity_counts(
        self,
        _workspace_id,
        dataset_id,
        source_column_key,
        *,
        maximum_distinct_values,
    ):
        choices = self.values[(dataset_id, source_column_key)]
        if len(choices) > maximum_distinct_values:
            raise WorkspaceError("identity limit exceeded")
        return tuple((item["value"], item["count"]) for item in choices)

    def source_key_rows(self, _workspace_id, dataset_id, source_column_key):
        return self.rows[(dataset_id, source_column_key)]

    def source_key_tuples(self, _workspace_id, dataset_id, source_column_keys):
        return self.rows[(dataset_id, tuple(source_column_keys))]

    def source_condition_rows(self, workspace_id, dataset_id, source_column_keys):
        return self.source_key_tuples(workspace_id, dataset_id, source_column_keys)


class DestinationMatchingTests(unittest.TestCase):
    def test_current_saved_matching_requires_its_complete_field_shape(self) -> None:
        plan = DestinationMatchingService(self.source_values).check(
            self.workspace, self.selection, self.schema,
            (DestinationMatchKeyChoice(self.product.dataset_id, "product-code"), DestinationMatchKeyChoice(self.uom.dataset_id, "uom-name")),
            api_key="destination-secret", credential_binding_hash=BINDING_HASH,
            read_identity=_identity(self.workspace), reader=_destination_reader(self.workspace), recorded_by="Data manager",
        )
        for name in ("destination_key_binding_hash", "source_column_keys", "key_fields", "destination_handling", "scope_fields", "row_inclusion"):
            with self.subTest(name=name):
                payload = json.loads(plan.to_json())
                del payload["model_matches"][0][name]
                with self.assertRaisesRegex(ValueError, "Stored destination matching plan is invalid"):
                    DestinationMatchPlan.from_json(json.dumps(payload))

    def test_current_create_provider_evidence_requires_explicit_provider_metadata(self) -> None:
        evidence = DestinationCreateFieldEvidence(
            evidence_id=str(uuid4()), workspace_id=self.workspace.workspace_id,
            source_selection_hash=self.selection.content_hash, source_schema_hash=self.schema.content_hash,
            destination_target_hash=self.workspace.destination_verified_target_hash,
            destination_read_principal_hash=PRINCIPAL_HASH, destination_read_context_hash=CONTEXT_HASH,
            destination_schema_snapshot_hash=HASH, recorded_at=self.now,
            values=(DestinationCreateFieldEvidenceValue(
                dataset_id=self.product.dataset_id, model="product.template", field_name="active", field_type="boolean",
                value=True, display_value="Yes", field_label="Active", provider_kind="fixed_value",
                field_contract_hash=HASH, value_hash=HASH,
            ),),
        )
        self.assertEqual(DestinationCreateFieldEvidence.from_json(evidence.to_json()), evidence)
        for name in ("provider_kind", "field_label", "source_candidates", "incoming_reference_candidates"):
            with self.subTest(name=name):
                payload = json.loads(evidence.to_json())
                del payload["values"][0][name]
                with self.assertRaisesRegex(ValueError, "Stored destination create-field evidence is invalid"):
                    DestinationCreateFieldEvidence.from_json(json.dumps(payload))

    def test_destination_handling_uses_canonical_relationship_origins(self) -> None:
        self.assertIs(
            resolver_origin_for_destination_handling("transfer"),
            ResolverOrigin.TARGET_THEN_DATASET,
        )
        for handling in ("reuse_only", "reference_only"):
            with self.subTest(handling=handling):
                self.assertIs(
                    resolver_origin_for_destination_handling(handling),
                    ResolverOrigin.TARGET_CATALOG,
                )
        with self.assertRaisesRegex(ValueError, "Destination handling is invalid"):
            resolver_origin_for_destination_handling("invented")

    def test_different_or_unknown_source_major_blocks_matching(self) -> None:
        for source_version in ("20.0", "unknown", "19.garbage"):
            with self.subTest(source_version=source_version):
                with self.assertRaisesRegex(WorkspaceError, "same major version"):
                    DestinationMatchingService(self.source_values).check(
                        self.workspace,
                        self.selection,
                        replace(self.schema, odoo_version=source_version),
                        (
                            DestinationMatchKeyChoice(self.product.dataset_id, "product-code"),
                            DestinationMatchKeyChoice(self.uom.dataset_id, "uom-name"),
                        ),
                        api_key="destination-secret",
                        credential_binding_hash=BINDING_HASH,
                        read_identity=_identity(self.workspace),
                        reader=_destination_reader(self.workspace),
                        recorded_by="Data manager",
                    )

    def setUp(self) -> None:
        self.now = datetime.now(UTC)
        self.workspace = _workspace(self.now)
        self.selection = _selection(self.now)
        self.schema = _source_schema(self.workspace, self.now)
        self.product = self.selection.datasets[0]
        self.uom = self.selection.datasets[1]
        self.source_values = _SourceValues(
            {
                (self.product.dataset_id, "product-code"): (
                    {"value": "P001", "count": 1},
                    {"value": "P002", "count": 1},
                ),
                (self.uom.dataset_id, "uom-name"): (
                    {"value": "Kilogram", "count": 1},
                    {"value": "Unit", "count": 1},
                ),
            }
        )

    def test_product_and_uom_matches_are_bounded_and_portable(self) -> None:
        service = DestinationMatchingService(self.source_values)

        plan = service.check(
            self.workspace,
            self.selection,
            self.schema,
            (
                DestinationMatchKeyChoice(self.product.dataset_id, "product-code"),
                DestinationMatchKeyChoice(self.uom.dataset_id, "uom-name"),
            ),
            api_key="destination-secret",
            credential_binding_hash=BINDING_HASH,
            read_identity=_identity(self.workspace),
            reader=_destination_reader(self.workspace),
            recorded_by="Data manager",
        )

        self.assertTrue(plan.ready)
        by_model = {item.model: item for item in plan.model_matches}
        self.assertEqual(by_model["product.template"].destination_existing_key_count, 1)
        self.assertEqual(by_model["product.template"].destination_create_key_count, 1)
        self.assertEqual(by_model["uom.uom"].destination_existing_key_count, 1)
        self.assertEqual(by_model["uom.uom"].destination_create_key_count, 1)
        self.assertEqual(by_model["product.template"].compatible_fields, ("default_code", "name"))
        self.assertEqual(DestinationMatchPlan.from_json(plan.to_json()), plan)
        self.assertNotIn("P001", plan.to_json())
        self.assertNotIn("Kilogram", plan.to_json())
        matched_workspace = replace(self.workspace, destination_match_plan=plan)
        self.assertTrue(
            matched_workspace.destination_match_ready(
                source_selection_hash=self.selection.content_hash,
                source_schema_hash=self.schema.content_hash,
            )
        )
        self.assertFalse(
            replace(
                matched_workspace,
                destination_verified_credential_binding_hash=(
                    "sha256:" + "f" * 64
                ),
            ).destination_match_current(
                source_selection_hash=self.selection.content_hash,
                source_schema_hash=self.schema.content_hash,
            )
        )
        for retired_version in range(1, 18):
            with self.subTest(retired_version=retired_version):
                with self.assertRaisesRegex(RetiredDestinationMatchPlanError, "Check the destination again"):
                    replace(plan, contract_version=retired_version)
                with self.assertRaisesRegex(RetiredDestinationMatchPlanError, "frozen source data is unchanged"):
                    DestinationMatchPlan.from_json(json.dumps({"contract_version": retired_version}))
        for invalid_version in (0, -1, 19, True, "18", None):
            with self.subTest(invalid_version=invalid_version):
                with self.assertRaises(ValueError) as caught:
                    DestinationMatchPlan.from_json(json.dumps({"contract_version": invalid_version}))
                self.assertNotIsInstance(caught.exception, RetiredDestinationMatchPlanError)


    def test_reuse_only_blocks_missing_records_without_create_decisions(self) -> None:
        plan = DestinationMatchingService(self.source_values).check(
            self.workspace,
            self.selection,
            self.schema,
            (
                DestinationMatchKeyChoice(self.product.dataset_id, "product-code"),
                DestinationMatchKeyChoice(
                    self.uom.dataset_id,
                    "uom-name",
                    destination_handling="reuse_only",
                ),
            ),
            api_key="destination-secret",
            credential_binding_hash=BINDING_HASH,
            read_identity=_identity(self.workspace),
            reader=_destination_reader(self.workspace),
            recorded_by="Data manager",
        )

        uom = next(item for item in plan.model_matches if item.model == "uom.uom")
        self.assertEqual(uom.destination_handling, "reuse_only")
        self.assertEqual(uom.destination_create_key_count, 1)
        self.assertIn("DESTINATION_REUSE_RECORD_MISSING", uom.blocking_reasons)
        self.assertFalse(plan.ready)
        self.assertFalse(
            any(item.dataset_id == self.uom.dataset_id for item in plan.create_field_decisions)
        )
        self.assertEqual(DestinationMatchPlan.from_json(plan.to_json()), plan)

    def test_missing_source_field_can_be_explicitly_put_aside_and_restored(self) -> None:
        plan = DestinationMatchingService(self.source_values).check(
            self.workspace,
            self.selection,
            self.schema,
            (
                DestinationMatchKeyChoice(self.product.dataset_id, "product-code"),
                DestinationMatchKeyChoice(self.uom.dataset_id, "uom-name"),
            ),
            api_key="destination-secret",
            credential_binding_hash=BINDING_HASH,
            read_identity=_identity(self.workspace),
            reader=_destination_reader(self.workspace),
            recorded_by="Data manager",
        )
        models = tuple(
            replace(item, missing_fields=("version",))
            if item.model == "product.template"
            else item
            for item in plan.model_matches
        )
        plan = replace(plan, model_matches=models)

        excluded = set_destination_field_exclusion(
            plan,
            model="product.template",
            field_name="version",
            excluded=True,
        )
        product = next(
            item for item in excluded.model_matches
            if item.model == "product.template"
        )
        self.assertEqual(product.missing_fields, ())
        self.assertEqual(product.excluded_fields, ("version",))
        self.assertEqual(DestinationMatchPlan.from_json(excluded.to_json()), excluded)

        fresh = carry_destination_create_field_reviews(plan, excluded)
        fresh_product = next(
            item for item in fresh.model_matches
            if item.model == "product.template"
        )
        self.assertEqual(fresh_product.excluded_fields, ("version",))
        self.assertEqual(fresh_product.missing_fields, ())

        restored = set_destination_field_exclusion(
            excluded,
            model="product.template",
            field_name="version",
            excluded=False,
        )
        restored_product = next(
            item for item in restored.model_matches
            if item.model == "product.template"
        )
        self.assertEqual(restored_product.excluded_fields, ())
        self.assertEqual(restored_product.missing_fields, ("version",))
        with self.assertRaisesRegex(ValueError, "matching field"):
            set_destination_field_exclusion(
                plan,
                model="product.template",
                field_name="default_code",
                excluded=True,
            )
        relation_plan = replace(
            plan,
            relationship_matches=(
                replace(
                    plan.relationship_matches[0],
                    model="product.template",
                    field_name="uom_id",
                ),
            ) if plan.relationship_matches else (),
        )
        if relation_plan.relationship_matches:
            with self.assertRaisesRegex(ValueError, "related-record field"):
                set_destination_field_exclusion(
                    relation_plan,
                    model="product.template",
                    field_name="uom_id",
                    excluded=True,
                )

    def test_identity_issue_record_can_be_put_aside_without_hiding_source_evidence(
        self,
    ) -> None:
        selection = replace(
            self.selection,
            datasets=(replace(self.product, row_count=3), self.uom),
            content_hash="sha256:" + "6" * 64,
        )
        source_values = _SourceValues(
            {
                (self.product.dataset_id, "product-code"): (
                    {"value": "P001", "count": 1},
                    {"value": "P002", "count": 1},
                ),
                (self.uom.dataset_id, "uom-name"): (
                    {"value": "Kilogram", "count": 1},
                    {"value": "Unit", "count": 1},
                ),
            },
            {
                (self.product.dataset_id, ("product-code",)): (
                    (None,),
                    ("P001",),
                    ("P002",),
                ),
                (self.uom.dataset_id, ("uom-name",)): (
                    ("Kilogram",),
                    ("Unit",),
                ),
            },
        )
        arguments = dict(
            api_key="destination-secret",
            credential_binding_hash=BINDING_HASH,
            read_identity=_identity(self.workspace),
            reader=_destination_reader(self.workspace),
            recorded_by="Data manager",
        )
        choices = (
            DestinationMatchKeyChoice(self.product.dataset_id, "product-code"),
            DestinationMatchKeyChoice(self.uom.dataset_id, "uom-name"),
        )
        blocked = DestinationMatchingService(source_values).check(
            self.workspace,
            selection,
            self.schema,
            choices,
            **arguments,
        )
        blocked_product = next(
            item for item in blocked.model_matches
            if item.model == "product.template"
        )
        self.assertEqual(blocked_product.source_blank_row_count, 1)
        self.assertEqual(blocked_product.source_row_count, 3)

        excluded = DestinationMatchingService(source_values).check(
            self.workspace,
            selection,
            self.schema,
            choices,
            excluded_source_rows={self.product.dataset_id: (1,)},
            **arguments,
        )
        product = next(
            item for item in excluded.model_matches
            if item.model == "product.template"
        )
        self.assertEqual(product.source_blank_row_count, 0)
        self.assertEqual(product.source_row_count, 2)
        self.assertEqual(product.frozen_source_row_count, 3)
        self.assertEqual(product.excluded_source_row_numbers, (1,))
        self.assertEqual(DestinationMatchPlan.from_json(excluded.to_json()), excluded)
        with self.assertRaisesRegex(WorkspaceError, "Only current identity issues"):
            DestinationMatchingService(source_values).check(
                self.workspace,
                selection,
                self.schema,
                choices,
                excluded_source_rows={self.product.dataset_id: (2,)},
                **arguments,
            )

    def test_destination_reads_more_than_quick_match_limit_in_bounded_chunks(
        self,
    ) -> None:
        product_count = 1_205
        selection = replace(
            self.selection,
            datasets=(
                replace(self.product, row_count=product_count),
                self.uom,
            ),
            content_hash="sha256:" + "6" * 64,
        )
        source_values = _SourceValues(
            {
                (self.product.dataset_id, "product-code"): tuple(
                    {"value": f"P{index:04d}", "count": 1}
                    for index in range(product_count)
                ),
                (self.uom.dataset_id, "uom-name"): (
                    {"value": "Kilogram", "count": 1},
                    {"value": "Unit", "count": 1},
                ),
            }
        )
        base_reader = _destination_reader(self.workspace)

        def reader(*args):
            product_requests = tuple(
                item for item in args[3] if item.model == "product.template"
            )
            self.assertEqual(len(product_requests), 3)
            self.assertEqual(
                tuple(len(item.domain[0][2]) for item in product_requests),
                (500, 500, 205),
            )
            self.assertTrue(all(item.limit == 501 for item in product_requests))
            metadata, records = base_reader(*args)
            return metadata, replace(
                records,
                records={
                    **records.records,
                    "product.template": tuple(
                        TargetRecord(
                            "product.template",
                            1_000 + index,
                            {"default_code": f"P{index:04d}"},
                        )
                        for index in range(product_count)
                    ),
                },
            )

        plan = DestinationMatchingService(source_values).check(
            self.workspace,
            selection,
            self.schema,
            (
                DestinationMatchKeyChoice(self.product.dataset_id, "product-code"),
                DestinationMatchKeyChoice(self.uom.dataset_id, "uom-name"),
            ),
            api_key="destination-secret",
            credential_binding_hash=BINDING_HASH,
            read_identity=_identity(self.workspace),
            reader=reader,
            recorded_by="Data manager",
        )

        product = next(
            item for item in plan.model_matches
            if item.model == "product.template"
        )
        self.assertFalse(product.destination_limit_reached)
        self.assertEqual(product.source_distinct_key_count, product_count)
        self.assertEqual(product.destination_existing_key_count, product_count)
        self.assertEqual(product.destination_create_key_count, 0)

    def test_product_category_identity_is_name_within_parent_via_complete_path(
        self,
    ) -> None:
        parent = SchemaField(
            name="parent_id",
            label="Parent Category",
            type="many2one",
            required=False,
            readonly=False,
            relation="product.category",
            relation_field=None,
            selection=(),
            stored=True,
            computed=False,
            related=False,
            company_dependent=False,
            exportable=True,
        )
        category = SourceDataset(
            dataset_id=str(uuid4()),
            name="Product Categories",
            source=_binding("product.category"),
            row_count=2,
            columns=(
                SourceDatasetColumn(1, "name", "category-name", "TEXT"),
                SourceDatasetColumn(
                    2, "complete_name", "category-path", "TEXT"
                ),
                SourceDatasetColumn(
                    3, "parent_path", "category-parent-path", "TEXT"
                ),
            ),
        )
        selection = replace(
            self.selection,
            datasets=(category,),
            content_hash="sha256:" + "7" * 64,
        )
        text = lambda name, label: SchemaField(
            name=name,
            label=label,
            type="char",
            required=False,
            readonly=name == "complete_name",
            relation=None,
            relation_field=None,
            selection=(),
        )
        schema = replace(
            self.schema,
            models=(
                SchemaModel(
                    "product.category",
                    "Product Category",
                    (
                        text("name", "Name"),
                        text("complete_name", "Complete Name"),
                        text("parent_path", "Parent Path"),
                        parent,
                    ),
                ),
            ),
            content_hash="sha256:" + "8" * 64,
        )

        governed = destination_governed_key_choices(selection, schema)[
            category.dataset_id
        ]

        self.assertEqual(governed.title, "Category name within its full parent path")
        self.assertEqual(governed.source_column_keys, ("category-path",))
        self.assertEqual(governed.key_fields, ("complete_name",))
        self.assertEqual(
            tuple((item.field_name, item.scope) for item in governed.components),
            (("name", False), ("parent_id", True)),
        )
        self.assertTrue(governed.relationship_scoped)

        source_values = _SourceValues(
            {
                (category.dataset_id, "category-path"): (
                    {"value": "All", "count": 1},
                    {"value": "All / Sale", "count": 1},
                ),
            },
            {
                (category.dataset_id, "category-path"): (
                    "All",
                    "All / Sale",
                ),
            },
        )
        fingerprint = TargetFingerprint(
            target_hash=self.workspace.destination_verified_target_hash,
            connection_mode="REMOTE",
            database="destination",
            odoo_version="19.0",
            snapshot_timestamp=self.now.isoformat(),
        )

        def reader(_destination, _api_key, metadata_requests, record_requests):
            self.assertEqual(
                tuple(item.model for item in metadata_requests),
                ("product.category",),
            )
            self.assertEqual(len(record_requests), 1)
            self.assertEqual(record_requests[0].fields, ("complete_name",))
            self.assertEqual(
                record_requests[0].domain,
                (("complete_name", "in", ("All", "All / Sale")),),
            )
            target_fields = {
                "name": FieldMetadata("name", "char", "Name"),
                "complete_name": FieldMetadata(
                    "complete_name",
                    "char",
                    "Complete Name",
                    readonly=True,
                ),
                "parent_id": FieldMetadata(
                    "parent_id",
                    "many2one",
                    "Parent Category",
                    relation="product.category",
                ),
                "parent_path": FieldMetadata(
                    "parent_path",
                    "char",
                    "Parent Path",
                ),
            }
            return (
                MetadataSnapshot(
                    fingerprint=fingerprint,
                    models={
                        "product.category": ModelMetadata(
                            "product.category",
                            "Product Category",
                            target_fields,
                        ),
                    },
                ),
                RecordSnapshot(
                    fingerprint=fingerprint,
                    records={
                        "product.category": (
                            TargetRecord(
                                "product.category",
                                50,
                                {"complete_name": "All"},
                            ),
                        ),
                    },
                    requested_fields={
                        "product.category": ("complete_name",),
                    },
                ),
            )

        plan = DestinationMatchingService(source_values).check(
            self.workspace,
            selection,
            schema,
            (
                DestinationMatchKeyChoice(
                    category.dataset_id,
                    "category-path",
                    destination_handling="reuse_or_create",
                ),
            ),
            api_key="destination-secret",
            credential_binding_hash=BINDING_HASH,
            read_identity=replace(
                _identity(self.workspace),
                readable_models=("product.category",),
            ),
            reader=reader,
            recorded_by="Data manager",
            source_origins={
                category.dataset_id: (
                    OdooOriginBatch(
                        first_row_ordinal=1,
                        odoo_ids=(10, 11),
                        write_dates=(self.now, self.now),
                        relationships=(
                            OdooRelationshipOriginColumn(
                                field_name="parent_id",
                                kind="many2one",
                                relation_model="product.category",
                                values=((), (10,)),
                            ),
                        ),
                    ),
                ),
            },
        )

        category_match = plan.model_matches[0]
        self.assertTrue(plan.ready)
        self.assertEqual(category_match.key_fields, ("complete_name",))
        self.assertEqual(category_match.compatible_fields, ("name", "parent_id"))
        self.assertEqual(
            category_match.destination_managed_fields,
            ("parent_path",),
        )
        self.assertEqual(category_match.incompatible_fields, ())
        self.assertNotIn("parent_path", category_match.missing_fields)
        self.assertEqual(category_match.minimum_create_fields, ("name",))
        self.assertEqual(
            category_match.minimum_create_relationship_fields,
            ("parent_id",),
        )
        self.assertEqual(DestinationMatchPlan.from_json(plan.to_json()), plan)

        missing_path_selection = replace(
            selection,
            datasets=(
                replace(category, columns=(category.columns[0],)),
            ),
            content_hash="sha256:" + "9" * 64,
        )
        with self.assertRaisesRegex(
            WorkspaceError,
            "Capture Name, Complete Name and the protected identity relationships",
        ):
            DestinationMatchingService(source_values).check(
                self.workspace,
                missing_path_selection,
                schema,
                (
                    DestinationMatchKeyChoice(
                        category.dataset_id,
                        "category-name",
                    ),
                ),
                api_key="destination-secret",
                credential_binding_hash=BINDING_HASH,
                read_identity=replace(
                    _identity(self.workspace),
                    readable_models=("product.category",),
                ),
                reader=lambda *_args: self.fail(
                    "unsafe category matching must fail before a destination read"
                ),
                recorded_by="Data manager",
            )

        missing_name_selection = replace(
            selection,
            datasets=(
                replace(category, columns=category.columns[1:]),
            ),
            content_hash="sha256:" + "6" * 64,
        )
        with self.assertRaisesRegex(
            WorkspaceError,
            "Capture Name, Complete Name and the protected identity relationships",
        ):
            DestinationMatchingService(source_values).check(
                self.workspace,
                missing_name_selection,
                schema,
                (
                    DestinationMatchKeyChoice(
                        category.dataset_id,
                        "category-path",
                        destination_handling="reuse_or_create",
                    ),
                ),
                api_key="destination-secret",
                credential_binding_hash=BINDING_HASH,
                read_identity=replace(
                    _identity(self.workspace),
                    readable_models=("product.category",),
                ),
                reader=lambda *_args: self.fail(
                    "category creation without Name must fail before a destination read"
                ),
                recorded_by="Data manager",
            )

    def test_minimum_create_keeps_captured_create_hook_input(self) -> None:
        code = SchemaField(
            name="code",
            label="Code",
            type="char",
            required=False,
            readonly=False,
            relation=None,
            relation_field=None,
            selection=(),
            stored=True,
            computed=False,
            related=False,
            company_dependent=False,
            exportable=True,
        )
        name = replace(code, name="name", label="Work Center")
        resource = replace(
            code,
            name="resource_id",
            label="Resource",
            type="many2one",
            required=True,
            relation="resource.resource",
        )
        dataset = SourceDataset(
            dataset_id=str(uuid4()),
            name="Work Centers",
            source=_binding("mrp.workcenter"),
            row_count=1,
            columns=(
                SourceDatasetColumn(1, "code", "workcenter-code", "TEXT"),
                SourceDatasetColumn(2, "name", "workcenter-name", "TEXT"),
            ),
        )
        selection = replace(
            self.selection,
            datasets=(dataset,),
            content_hash="sha256:" + "4" * 64,
        )
        schema = replace(
            self.schema,
            models=(
                SchemaModel(
                    "mrp.workcenter",
                    "Work Center",
                    (code, name, resource),
                ),
            ),
            content_hash="sha256:" + "5" * 64,
        )
        source_values = _SourceValues(
            {
                (dataset.dataset_id, "workcenter-code"): (
                    {"value": "CUT", "count": 1},
                ),
            }
        )
        fingerprint = TargetFingerprint(
            target_hash=self.workspace.destination_verified_target_hash,
            connection_mode="REMOTE",
            database="destination",
            odoo_version="19.0",
            snapshot_timestamp=self.now.isoformat(),
        )

        def reader(_destination, _api_key, _metadata_requests, record_requests):
            self.assertEqual(record_requests[0].fields, ("code",))
            return (
                MetadataSnapshot(
                    fingerprint=fingerprint,
                    models={
                        "mrp.workcenter": ModelMetadata(
                            "mrp.workcenter",
                            "Work Center",
                            {
                                "code": FieldMetadata("code", "char", "Code"),
                                "name": FieldMetadata(
                                    "name", "char", "Work Center"
                                ),
                                "resource_id": FieldMetadata(
                                    "resource_id",
                                    "many2one",
                                    "Resource",
                                    required=True,
                                    relation="resource.resource",
                                ),
                            },
                        ),
                    },
                ),
                RecordSnapshot(
                    fingerprint=fingerprint,
                    records={"mrp.workcenter": ()},
                    requested_fields={"mrp.workcenter": ("code",)},
                ),
            )

        plan = DestinationMatchingService(source_values).check(
            self.workspace,
            selection,
            schema,
            (
                DestinationMatchKeyChoice(
                    dataset.dataset_id,
                    "workcenter-code",
                    destination_handling="reuse_or_create",
                ),
            ),
            api_key="destination-secret",
            credential_binding_hash=BINDING_HASH,
            read_identity=replace(
                _identity(self.workspace),
                readable_models=("mrp.workcenter",),
            ),
            reader=reader,
            recorded_by="Data manager",
        )

        workcenter = plan.model_matches[0]
        self.assertEqual(workcenter.minimum_create_fields, ("code", "name"))
        self.assertFalse(workcenter.unresolved_create_fields)

    def test_scoped_recommendation_without_governed_matcher_fails_closed(
        self,
    ) -> None:
        product_model, uom_model = self.schema.models
        category = _relation(
            "category_id",
            "Unit Category",
            "many2one",
            "uom.category",
            required=True,
        )
        schema = replace(
            self.schema,
            models=(
                product_model,
                replace(uom_model, fields=uom_model.fields + (category,)),
            ),
        )

        with self.assertRaisesRegex(
            WorkspaceError,
            "requires a relationship-scoped destination identity using category_id",
        ):
            DestinationMatchingService(self.source_values).check(
                self.workspace,
                self.selection,
                schema,
                (
                    DestinationMatchKeyChoice(
                        self.product.dataset_id,
                        "product-code",
                    ),
                    DestinationMatchKeyChoice(self.uom.dataset_id, "uom-name"),
                ),
                api_key="destination-secret",
                credential_binding_hash=BINDING_HASH,
                read_identity=_identity(self.workspace),
                reader=lambda *_args: self.fail(
                    "unsupported scoped matching must fail before reading Odoo"
                ),
                recorded_by="Data manager",
            )

    def test_scoped_recommendation_allows_deliberate_scalar_override(self) -> None:
        product_model, uom_model = self.schema.models
        external_code = replace(
            uom_model.fields[0],
            name="x_external_code",
            label="External Code",
        )
        category = _relation(
            "category_id",
            "Unit Category",
            "many2one",
            "uom.category",
            required=True,
        )
        schema = replace(
            self.schema,
            models=(
                product_model,
                replace(
                    uom_model,
                    fields=uom_model.fields + (external_code, category),
                ),
            ),
            content_hash="sha256:" + "7" * 64,
        )
        uom = replace(
            self.uom,
            columns=self.uom.columns
            + (
                SourceDatasetColumn(
                    2,
                    "x_external_code",
                    "uom-external-code",
                    "TEXT",
                ),
            ),
        )
        selection = replace(
            self.selection,
            datasets=(self.product, uom),
            content_hash="sha256:" + "8" * 64,
        )
        source_values = _SourceValues(
            {
                **self.source_values.values,
                (uom.dataset_id, "uom-external-code"): (
                    {"value": "KGM", "count": 1},
                    {"value": "UNIT", "count": 1},
                ),
            }
        )
        base_reader = _destination_reader(self.workspace)

        def reader(*args):
            metadata, records = base_reader(*args)
            uom_metadata = metadata.models["uom.uom"]
            return (
                replace(
                    metadata,
                    models={
                        **metadata.models,
                        "uom.uom": replace(
                            uom_metadata,
                            fields={
                                **uom_metadata.fields,
                                "x_external_code": FieldMetadata(
                                    "x_external_code",
                                    "char",
                                    "External Code",
                                ),
                            },
                        ),
                    },
                ),
                replace(
                    records,
                    records={
                        **records.records,
                        "uom.uom": (
                            TargetRecord(
                                "uom.uom",
                                7,
                                {"x_external_code": "UNIT"},
                            ),
                        ),
                    },
                ),
            )

        plan = DestinationMatchingService(source_values).check(
            self.workspace,
            selection,
            schema,
            (
                DestinationMatchKeyChoice(
                    self.product.dataset_id,
                    "product-code",
                ),
                DestinationMatchKeyChoice(
                    uom.dataset_id,
                    "uom-external-code",
                ),
            ),
            api_key="destination-secret",
            credential_binding_hash=BINDING_HASH,
            read_identity=_identity(self.workspace),
            reader=reader,
            recorded_by="Data manager",
        )

        uom_match = next(item for item in plan.model_matches if item.model == "uom.uom")
        self.assertEqual(uom_match.key_fields, ("x_external_code",))
        self.assertEqual(uom_match.destination_existing_key_count, 1)
        self.assertEqual(uom_match.destination_create_key_count, 1)

    def test_missing_record_with_unwritable_identity_fails_closed(self) -> None:
        base_reader = _destination_reader(self.workspace)

        def reader(*args):
            metadata, records = base_reader(*args)
            product = metadata.models["product.template"]
            fields = dict(product.fields)
            fields["default_code"] = replace(
                fields["default_code"],
                readonly=True,
            )
            return (
                replace(
                    metadata,
                    models={
                        **metadata.models,
                        "product.template": replace(product, fields=fields),
                    },
                ),
                records,
            )

        with self.assertRaisesRegex(
            WorkspaceError,
            r"identity field\(s\) are not writable and compatible: default_code",
        ):
            DestinationMatchingService(self.source_values).check(
                self.workspace,
                self.selection,
                self.schema,
                (
                    DestinationMatchKeyChoice(
                        self.product.dataset_id,
                        "product-code",
                        destination_handling="reuse_or_create",
                    ),
                    DestinationMatchKeyChoice(self.uom.dataset_id, "uom-name"),
                ),
                api_key="destination-secret",
                credential_binding_hash=BINDING_HASH,
                read_identity=_identity(self.workspace),
                reader=reader,
                recorded_by="Data manager",
            )

    def test_required_destination_create_fields_are_checked_from_full_metadata(self) -> None:
        base_reader = _destination_reader(self.workspace)

        def reader(*args):
            self.assertTrue(all(request.all_fields for request in args[2]))
            metadata, records = base_reader(*args)
            product = metadata.models["product.template"]
            fields = {
                **product.fields,
                "company_id": FieldMetadata(
                    "company_id", "many2one", "Company", required=True,
                    relation="res.company", company_dependent=False,
                ),
                "x_low_risk": FieldMetadata(
                    "x_low_risk", "char", "Note", required=True,
                    company_dependent=False,
                ),
                "state": FieldMetadata(
                    "state", "selection", "State", required=True,
                    company_dependent=False,
                    selection=(("draft", "Draft"),),
                ),
                "x_enabled": FieldMetadata(
                    "x_enabled", "boolean", "Enabled", required=True,
                    company_dependent=False,
                ),
                "x_required": FieldMetadata(
                    "x_required", "char", "Required text", required=True,
                    company_dependent=False,
                ),
                "x_required_2": FieldMetadata(
                    "x_required_2", "char", "Other required text", required=True,
                    company_dependent=False,
                ),
                "x_default_uom_id": FieldMetadata(
                    "x_default_uom_id", "many2one", "Default Unit", required=True,
                    relation="uom.uom", company_dependent=False,
                ),
                "x_existing_uom_id": FieldMetadata(
                    "x_existing_uom_id", "many2one", "Existing Unit", required=True,
                    relation="uom.uom", company_dependent=False,
                ),
                "x_incoming_uom_id": FieldMetadata(
                    "x_incoming_uom_id", "many2one", "Selected Source Unit",
                    required=True, relation="uom.uom", company_dependent=False,
                ),
                "product_variant_ids": FieldMetadata(
                    "product_variant_ids",
                    "one2many",
                    "Product Variants",
                    required=True,
                    relation="product.product",
                    company_dependent=False,
                ),
            }
            return replace(
                metadata,
                models={
                    **metadata.models,
                    "product.template": replace(product, fields=fields),
                },
                create_defaults={
                    "product.template": {
                        "company_id": 3,
                        "x_low_risk": "standard",
                        "state": "draft",
                        "x_enabled": False,
                        "x_default_uom_id": 7,
                    },
                },
            ), records

        plan = DestinationMatchingService(self.source_values).check(
            self.workspace,
            self.selection,
            self.schema,
            (
                DestinationMatchKeyChoice(self.product.dataset_id, "product-code"),
                DestinationMatchKeyChoice(self.uom.dataset_id, "uom-name"),
            ),
            api_key="destination-secret",
            credential_binding_hash=BINDING_HASH,
            read_identity=_identity(self.workspace),
            reader=reader,
            recorded_by="Data manager",
        )
        product = next(item for item in plan.model_matches if item.model == "product.template")
        self.assertTrue(plan.ready)
        self.assertEqual(
            product.unresolved_create_fields,
            (
                "company_id", "state", "x_default_uom_id", "x_existing_uom_id",
                "x_incoming_uom_id", "x_required", "x_required_2",
            ),
        )
        self.assertTrue(product.requires_workflow_handler)
        self.assertIn("DESTINATION_CREATE_FIELDS_UNRESOLVED", product.write_blocking_reasons)
        self.assertIn("DESTINATION_WORKFLOW_HANDLER_REQUIRED", product.write_blocking_reasons)
        self.assertNotIn("product_variant_ids", product.unresolved_create_fields)
        self.assertEqual(DestinationMatchPlan.from_json(plan.to_json()), plan)
        self.assertEqual(
            type(plan.create_field_evidence).from_json(
                plan.create_field_evidence.to_json()
            ),
            plan.create_field_evidence,
        )
        self.assertNotIn("standard", plan.to_json())
        self.assertNotIn("draft", plan.to_json())
        decisions = {
            item.field_name: item for item in plan.create_field_decisions
            if item.model == "product.template"
        }
        self.assertTrue(decisions["x_low_risk"].reviewed)
        self.assertTrue(decisions["x_enabled"].reviewed)
        self.assertFalse(decisions["state"].reviewed)
        self.assertFalse(decisions["company_id"].reviewed)
        self.assertEqual(decisions["company_id"].related_model, "res.company")
        self.assertEqual(decisions["company_id"].related_identity_fields, ())
        self.assertFalse(decisions["x_default_uom_id"].reviewed)
        self.assertEqual(decisions["x_default_uom_id"].related_model, "uom.uom")
        self.assertEqual(
            {
                item.field_name: item.value
                for item in plan.create_field_evidence.values
                if item.model == "product.template"
            }["x_enabled"],
            False,
        )
        state_evidence = next(
            item for item in plan.create_field_evidence.values
            if item.key == ("product.template", "state")
        )
        self.assertEqual(state_evidence.display_value, "Draft (draft)")
        default_uom_evidence = next(
            item for item in plan.create_field_evidence.values
            if item.key == ("product.template", "x_default_uom_id")
        )
        self.assertEqual(default_uom_evidence.display_value, "Unit")
        company_evidence = next(
            item for item in plan.create_field_evidence.values
            if item.key == ("product.template", "company_id")
        )
        self.assertEqual(company_evidence.display_value, "Current destination default")
        existing_uom_evidence = next(
            item for item in plan.create_field_evidence.values
            if item.key == ("product.template", "x_existing_uom_id")
        )
        self.assertEqual(len(existing_uom_evidence.reference_candidates), 1)
        incoming_uom_evidence = next(
            item for item in plan.create_field_evidence.values
            if item.key == ("product.template", "x_incoming_uom_id")
        )
        self.assertEqual(len(incoming_uom_evidence.incoming_reference_candidates), 2)
        incoming_choice = next(
            item for item in incoming_uom_evidence.incoming_reference_candidates
            if item.display_value == "Kilogram"
        )
        existing_incoming_choice = next(
            item for item in incoming_uom_evidence.incoming_reference_candidates
            if item.display_value == "Unit"
        )
        self.assertTrue(incoming_choice.requires_create)
        self.assertFalse(existing_incoming_choice.requires_create)
        self.assertTrue(
            existing_incoming_choice.target_binding_hash.startswith("sha256:")
        )

        stored = replace(
            plan,
            protected_create_field_artifact_hash=HASH,
            create_field_evidence=None,
        )
        confirmed = confirm_destination_create_field_defaults(
            stored,
            plan.create_field_evidence,
            {
                ("product.template", "company_id"),
                ("product.template", "state"),
                ("product.template", "x_default_uom_id"),
            },
        )
        confirmed_product = next(
            item for item in confirmed.model_matches
            if item.model == "product.template"
        )
        self.assertEqual(
            confirmed_product.unresolved_create_fields,
            (
                "x_existing_uom_id", "x_incoming_uom_id",
                "x_required", "x_required_2",
            ),
        )

        reference_choice = choose_destination_create_field_provider(
            confirmed,
            plan.create_field_evidence,
            model="product.template",
            field_name="x_existing_uom_id",
            provider_kind="existing_reference",
            reference_choice_hash=(
                existing_uom_evidence.reference_candidates[0].choice_hash
            ),
        )

        incoming_choice_plan = choose_destination_create_field_provider(
            replace(
                reference_choice,
                protected_create_field_artifact_hash=HASH,
                create_field_evidence=None,
            ),
            reference_choice.create_field_evidence,
            model="product.template",
            field_name="x_incoming_uom_id",
            provider_kind="incoming_reference",
            incoming_reference_choice_hash=incoming_choice.choice_hash,
        )

        source_choice = choose_destination_create_field_provider(
            replace(
                incoming_choice_plan,
                protected_create_field_artifact_hash=HASH,
                create_field_evidence=None,
            ),
            incoming_choice_plan.create_field_evidence,
            model="product.template",
            field_name="x_required",
            provider_kind="source_field",
            source_field_name="name",
        )
        fixed_choice = choose_destination_create_field_provider(
            replace(
                source_choice,
                protected_create_field_artifact_hash=HASH,
                create_field_evidence=None,
            ),
            source_choice.create_field_evidence,
            model="product.template",
            field_name="x_required_2",
            provider_kind="fixed_value",
            fixed_value="New records only",
        )
        chosen_product = next(
            item for item in fixed_choice.model_matches
            if item.model == "product.template"
        )
        self.assertEqual(chosen_product.unresolved_create_fields, ())
        self.assertNotIn("New records only", fixed_choice.to_json())
        self.assertNotIn("Kilogram", fixed_choice.to_json())
        chosen = replace(
            fixed_choice,
            protected_create_field_artifact_hash=HASH,
            create_field_evidence=None,
        )
        self.assertEqual(DestinationMatchPlan.from_json(chosen.to_json()), chosen)

        fresh = DestinationMatchingService(self.source_values).check(
            self.workspace,
            self.selection,
            self.schema,
            (
                DestinationMatchKeyChoice(self.product.dataset_id, "product-code"),
                DestinationMatchKeyChoice(self.uom.dataset_id, "uom-name"),
            ),
            api_key="destination-secret",
            credential_binding_hash=BINDING_HASH,
            read_identity=_identity(self.workspace),
            reader=reader,
            recorded_by="Data manager",
        )
        carried = carry_destination_create_field_reviews(
            fresh,
            chosen,
            fixed_choice.create_field_evidence,
        )
        carried_state = next(
            item for item in carried.create_field_decisions
            if item.key == ("product.template", "state")
        )
        self.assertTrue(carried_state.reviewed)
        carried_providers = {
            item.field_name: item.provider_kind
            for item in carried.create_field_decisions
        }
        self.assertEqual(carried_providers["x_required"], "source_field")
        self.assertEqual(carried_providers["x_required_2"], "fixed_value")
        self.assertEqual(
            carried_providers["x_existing_uom_id"], "existing_reference"
        )
        self.assertEqual(
            carried_providers["x_incoming_uom_id"], "incoming_reference"
        )
        carried_incoming = next(
            item for item in carried.create_field_decisions
            if item.field_name == "x_incoming_uom_id"
        )
        self.assertEqual(carried_incoming.source_dataset_id, self.uom.dataset_id)

        def incoming_target_changed_reader(*args):
            metadata, records = reader(*args)
            return metadata, replace(
                records,
                records={
                    **records.records,
                    "uom.uom": (
                        *records.records["uom.uom"],
                        TargetRecord("uom.uom", 8, {"name": "Kilogram"}),
                    ),
                },
            )

        incoming_target_changed = DestinationMatchingService(
            self.source_values
        ).check(
            self.workspace,
            self.selection,
            self.schema,
            (
                DestinationMatchKeyChoice(self.product.dataset_id, "product-code"),
                DestinationMatchKeyChoice(self.uom.dataset_id, "uom-name"),
            ),
            api_key="destination-secret",
            credential_binding_hash=BINDING_HASH,
            read_identity=_identity(self.workspace),
            reader=incoming_target_changed_reader,
            recorded_by="Data manager",
        )
        incoming_target_drift = carry_destination_create_field_reviews(
            incoming_target_changed,
            chosen,
            fixed_choice.create_field_evidence,
        )
        drifted_product = next(
            item for item in incoming_target_drift.model_matches
            if item.model == "product.template"
        )
        self.assertIn(
            "x_incoming_uom_id",
            drifted_product.unresolved_create_fields,
        )
        self.assertNotIn(
            "x_incoming_uom_id",
            {
                item.field_name
                for item in incoming_target_drift.create_field_decisions
                if item.provider_kind == "incoming_reference"
            },
        )

        def changed_reader(*args):
            metadata, records = reader(*args)
            return replace(
                metadata,
                create_defaults={
                    **metadata.create_defaults,
                    "product.template": {
                        **metadata.create_defaults["product.template"],
                        "state": "confirmed",
                    },
                },
            ), records

        changed = DestinationMatchingService(self.source_values).check(
            self.workspace,
            self.selection,
            self.schema,
            (
                DestinationMatchKeyChoice(self.product.dataset_id, "product-code"),
                DestinationMatchKeyChoice(self.uom.dataset_id, "uom-name"),
            ),
            api_key="destination-secret",
            credential_binding_hash=BINDING_HASH,
            read_identity=_identity(self.workspace),
            reader=changed_reader,
            recorded_by="Data manager",
        )
        drifted = carry_destination_create_field_reviews(changed, confirmed)
        drifted_state = next(
            item for item in drifted.create_field_decisions
            if item.key == ("product.template", "state")
        )
        self.assertFalse(drifted_state.reviewed)
        drifted_product = next(
            item for item in drifted.model_matches
            if item.model == "product.template"
        )
        self.assertIn("state", drifted_product.unresolved_create_fields)

    def test_duplicate_source_keys_block_the_plan(self) -> None:
        self.source_values.values[(self.product.dataset_id, "product-code")] = (
            {"value": "P001", "count": 2},
        )
        service = DestinationMatchingService(self.source_values)

        plan = service.check(
            self.workspace,
            self.selection,
            self.schema,
            (
                DestinationMatchKeyChoice(self.product.dataset_id, "product-code"),
                DestinationMatchKeyChoice(self.uom.dataset_id, "uom-name"),
            ),
            api_key="destination-secret",
            credential_binding_hash=BINDING_HASH,
            read_identity=_identity(self.workspace),
            reader=_destination_reader(self.workspace),
            recorded_by="Data manager",
        )

        product = next(
            item for item in plan.model_matches if item.model == "product.template"
        )
        self.assertFalse(plan.ready)
        self.assertEqual(product.source_duplicate_key_count, 1)
        self.assertEqual(product.source_blank_row_count, 0)
        self.assertIn("SOURCE_KEY_DUPLICATE", product.blocking_reasons)

    def test_composite_scalar_identity_uses_exact_tuple_and_keeps_values_private(self) -> None:
        self.source_values.rows[(
            self.product.dataset_id, ("product-code", "product-name")
        )] = (("P001", "Blue"), ("P001", "Red"))
        base_reader = _destination_reader(self.workspace)

        def reader(*args):
            metadata, records = base_reader(*args)
            requests = args[3]
            product_request = next(item for item in requests if item.model == "product.template")
            self.assertEqual(product_request.fields, ("default_code", "name"))
            self.assertEqual(
                product_request.domain,
                (
                    "|",
                    "&",
                    ("default_code", "=", "P001"),
                    ("name", "=", "Blue"),
                    "&",
                    ("default_code", "=", "P001"),
                    ("name", "=", "Red"),
                ),
            )
            return metadata, replace(
                records,
                records={
                    **records.records,
                    "product.template": (
                        TargetRecord(
                            "product.template",
                            41,
                            {"default_code": "P001", "name": "Blue"},
                        ),
                        TargetRecord(
                            "product.template",
                            42,
                            {"default_code": "P001", "name": "Other"},
                        ),
                    ),
                },
            )

        plan = DestinationMatchingService(self.source_values).check(
            self.workspace,
            self.selection,
            self.schema,
            (
                DestinationMatchKeyChoice(
                    self.product.dataset_id, "product-code", ("product-name",)
                ),
                DestinationMatchKeyChoice(self.uom.dataset_id, "uom-name"),
            ),
            api_key="destination-secret",
            credential_binding_hash=BINDING_HASH,
            read_identity=_identity(self.workspace),
            reader=reader,
            recorded_by="Data manager",
        )
        product = next(item for item in plan.model_matches if item.model == "product.template")
        self.assertTrue(plan.ready)
        self.assertEqual(product.key_fields, ("default_code", "name"))
        self.assertEqual(product.destination_existing_key_count, 1)
        self.assertEqual(product.destination_create_key_count, 1)
        self.assertEqual(DestinationMatchPlan.from_json(plan.to_json()), plan)
        self.assertNotIn("Blue", plan.to_json())

    def test_equal_counts_still_bind_each_key_to_its_exact_destination_record(self) -> None:
        service = DestinationMatchingService(self.source_values)
        choices = (
            DestinationMatchKeyChoice(self.product.dataset_id, "product-code"),
            DestinationMatchKeyChoice(self.uom.dataset_id, "uom-name"),
        )
        base_reader = _destination_reader(self.workspace)
        first = service.check(
            self.workspace,
            self.selection,
            self.schema,
            choices,
            api_key="destination-secret",
            credential_binding_hash=BINDING_HASH,
            read_identity=_identity(self.workspace),
            reader=base_reader,
            recorded_by="Data manager",
        )

        def swapped_reader(*args):
            metadata, records = base_reader(*args)
            return metadata, replace(
                records,
                records={
                    **records.records,
                    "product.template": (
                        TargetRecord(
                            "product.template",
                            52,
                            {"default_code": "P002"},
                        ),
                    ),
                },
            )

        second = service.check(
            self.workspace,
            self.selection,
            self.schema,
            choices,
            api_key="destination-secret",
            credential_binding_hash=BINDING_HASH,
            read_identity=_identity(self.workspace),
            reader=swapped_reader,
            recorded_by="Data manager",
        )

        first_product = next(
            item for item in first.model_matches if item.model == "product.template"
        )
        second_product = next(
            item for item in second.model_matches if item.model == "product.template"
        )
        self.assertEqual(
            (
                first_product.destination_existing_key_count,
                first_product.destination_create_key_count,
            ),
            (
                second_product.destination_existing_key_count,
                second_product.destination_create_key_count,
            ),
        )
        self.assertNotEqual(
            first_product.destination_key_binding_hash,
            second_product.destination_key_binding_hash,
        )

    def test_relations_resolve_generically_and_one2many_uses_its_inverse(self) -> None:
        product_model, uom_model = self.schema.models
        many2one = _relation(
            "uom_id",
            "Unit of Measure",
            "many2one",
            "uom.uom",
            required=True,
        )
        many2many = _relation(
            "alternate_uom_ids",
            "Alternate Units",
            "many2many",
            "uom.uom",
        )
        inverse_one2many = _relation(
            "product_ids",
            "Products",
            "one2many",
            "product.template",
            relation_field="uom_id",
        )
        writable_related_many2one = replace(
            _relation(
                "working_time_uom_id",
                "Working Time Unit",
                "many2one",
                "uom.uom",
            ),
            computed=True,
            has_inverse=False,
            related=True,
            stored=True,
        )
        managed_relationships = (
            replace(
                _relation(
                    "commercial_uom_id",
                    "Commercial Unit",
                    "many2one",
                    "uom.uom",
                ),
                computed=True,
                has_inverse=False,
                readonly=True,
            ),
            replace(
                _relation(
                    "self_uom_id",
                    "Self Unit",
                    "many2one",
                    "uom.uom",
                ),
                computed=False,
                has_inverse=False,
                readonly=True,
            ),
            replace(
                _relation(
                    "derived_uom_ids",
                    "Derived Units",
                    "many2many",
                    "uom.uom",
                ),
                stored=False,
            ),
            replace(
                _relation(
                    "next_activity_uom_id",
                    "Next Activity Unit",
                    "many2one",
                    "uom.uom",
                ),
                computed=True,
                has_inverse=False,
                related=True,
                stored=False,
            ),
            replace(
                _relation(
                    "readonly_related_uom_id",
                    "Readonly Related Unit",
                    "many2one",
                    "uom.uom",
                ),
                computed=True,
                has_inverse=False,
                related=True,
                readonly=True,
                stored=True,
            ),
        )
        schema = replace(
            self.schema,
            models=(
                replace(
                    product_model,
                    fields=(
                        product_model.fields
                        + (
                            many2many,
                            many2one,
                            writable_related_many2one,
                        )
                        + managed_relationships
                    ),
                ),
                replace(
                    uom_model,
                    fields=uom_model.fields + (inverse_one2many,),
                ),
            ),
        )
        source_values = _SourceValues(
            self.source_values.values,
            {
                (self.product.dataset_id, "product-code"): ("P001", "P002"),
                (self.uom.dataset_id, "uom-name"): ("Unit", "Kilogram"),
            },
        )
        origins = {
            self.product.dataset_id: (
                OdooOriginBatch(
                    first_row_ordinal=1,
                    odoo_ids=(101, 102),
                    write_dates=(self.now, self.now),
                    relationships=(
                        OdooRelationshipOriginColumn(
                            field_name="alternate_uom_ids",
                            kind="many2many",
                            relation_model="uom.uom",
                            values=((7, 8), (8,)),
                        ),
                        OdooRelationshipOriginColumn(
                            field_name="uom_id",
                            kind="many2one",
                            relation_model="uom.uom",
                            values=((7,), (8,)),
                        ),
                        OdooRelationshipOriginColumn(
                            field_name="working_time_uom_id",
                            kind="many2one",
                            relation_model="uom.uom",
                            values=((8,), (7,)),
                        ),
                    ),
                ),
            ),
            self.uom.dataset_id: (
                OdooOriginBatch(
                    first_row_ordinal=1,
                    odoo_ids=(7, 8),
                    write_dates=(self.now, self.now),
                ),
            ),
        }

        plan = DestinationMatchingService(source_values).check(
            self.workspace,
            self.selection,
            schema,
            (
                DestinationMatchKeyChoice(self.product.dataset_id, "product-code"),
                DestinationMatchKeyChoice(self.uom.dataset_id, "uom-name"),
            ),
            api_key="destination-secret",
            credential_binding_hash=BINDING_HASH,
            read_identity=_identity(self.workspace),
            reader=_destination_reader(self.workspace, with_relationships=True),
            recorded_by="Data manager",
            source_origins=origins,
        )

        self.assertTrue(plan.ready)
        by_field = {item.field_name: item for item in plan.relationship_matches}
        self.assertEqual(
            set(by_field),
            {"alternate_uom_ids", "uom_id", "working_time_uom_id"},
        )
        self.assertEqual(
            next(
                item
                for item in plan.model_matches
                if item.model == "product.template"
            ).incompatible_fields,
            (),
        )
        self.assertEqual(by_field["uom_id"].kind, "many2one")
        self.assertEqual(by_field["uom_id"].operation, "set")
        self.assertEqual(by_field["uom_id"].inverse_field, "product_ids")
        self.assertEqual(by_field["uom_id"].destination_reused_link_count, 1)
        self.assertEqual(by_field["uom_id"].incoming_link_count, 1)
        self.assertEqual(
            by_field["working_time_uom_id"].kind,
            "many2one",
        )
        self.assertEqual(
            by_field["working_time_uom_id"].source_link_count,
            2,
        )
        self.assertEqual(by_field["alternate_uom_ids"].kind, "many2many")
        self.assertEqual(by_field["alternate_uom_ids"].operation, "replace")
        self.assertEqual(by_field["alternate_uom_ids"].source_link_count, 3)
        self.assertNotIn("odoo_ids", plan.to_json())
        self.assertNotIn("Kilogram", plan.to_json())
        self.assertEqual(DestinationMatchPlan.from_json(plan.to_json()), plan)

        minimum = DestinationMatchingService(source_values).check(
            self.workspace,
            self.selection,
            schema,
            (
                DestinationMatchKeyChoice(
                    self.product.dataset_id,
                    "product-code",
                    destination_handling="reuse_or_create",
                ),
                DestinationMatchKeyChoice(self.uom.dataset_id, "uom-name"),
            ),
            api_key="destination-secret",
            credential_binding_hash=BINDING_HASH,
            read_identity=_identity(self.workspace),
            reader=_destination_reader(self.workspace, with_relationships=True),
            recorded_by="Data manager",
            source_origins=origins,
        )
        minimum_product = next(
            item
            for item in minimum.model_matches
            if item.model == "product.template"
        )
        self.assertEqual(
            minimum_product.minimum_create_fields,
            ("default_code", "name"),
        )
        self.assertEqual(
            minimum_product.minimum_create_relationship_fields,
            ("uom_id",),
        )

        reuse_only = DestinationMatchingService(source_values).check(
            self.workspace,
            self.selection,
            schema,
            (
                DestinationMatchKeyChoice(self.product.dataset_id, "product-code"),
                DestinationMatchKeyChoice(
                    self.uom.dataset_id,
                    "uom-name",
                    destination_handling="reuse_only",
                ),
            ),
            api_key="destination-secret",
            credential_binding_hash=BINDING_HASH,
            read_identity=_identity(self.workspace),
            reader=_destination_reader(self.workspace, with_relationships=True),
            recorded_by="Data manager",
            source_origins=origins,
        )
        reuse_relations = {
            item.field_name: item for item in reuse_only.relationship_matches
        }
        self.assertEqual(reuse_relations["uom_id"].incoming_link_count, 0)
        self.assertEqual(reuse_relations["uom_id"].missing_related_record_count, 1)
        self.assertEqual(
            reuse_relations["alternate_uom_ids"].missing_related_record_count,
            2,
        )

        source_with_invalid_product = _SourceValues(
            {
                (self.product.dataset_id, "product-code"): (
                    {"value": "P001", "count": 1},
                ),
                (self.uom.dataset_id, "uom-name"): (
                    {"value": "Kilogram", "count": 1},
                    {"value": "Unit", "count": 1},
                ),
            },
            {
                (self.product.dataset_id, "product-code"): ("P001", None),
                (self.product.dataset_id, ("product-code",)): (
                    ("P001",),
                    (None,),
                ),
                (self.uom.dataset_id, "uom-name"): ("Unit", "Kilogram"),
            },
        )
        scoped = DestinationMatchingService(source_with_invalid_product).check(
            self.workspace,
            self.selection,
            schema,
            (
                DestinationMatchKeyChoice(self.product.dataset_id, "product-code"),
                DestinationMatchKeyChoice(self.uom.dataset_id, "uom-name"),
            ),
            api_key="destination-secret",
            credential_binding_hash=BINDING_HASH,
            read_identity=_identity(self.workspace),
            reader=_destination_reader(self.workspace, with_relationships=True),
            recorded_by="Data manager",
            source_origins=origins,
            excluded_source_rows={self.product.dataset_id: (2,)},
        )

        self.assertTrue(scoped.ready)
        scoped_by_field = {
            item.field_name: item for item in scoped.relationship_matches
        }
        self.assertEqual(scoped_by_field["uom_id"].source_owner_count, 1)
        self.assertEqual(scoped_by_field["uom_id"].source_link_count, 1)
        self.assertEqual(
            scoped_by_field["alternate_uom_ids"].source_link_count,
            2,
        )

    def test_reference_only_uses_only_rows_reached_by_transfer_relationships(
        self,
    ) -> None:
        product_model, uom_model = self.schema.models
        uom_relation = _relation(
            "uom_id",
            "Unit of Measure",
            "many2one",
            "uom.uom",
            required=True,
        )
        inverse_products = _relation(
            "product_ids",
            "Products",
            "one2many",
            "product.template",
            relation_field="uom_id",
        )
        schema = replace(
            self.schema,
            models=(
                replace(
                    product_model,
                    fields=product_model.fields + (uom_relation,),
                ),
                replace(
                    uom_model,
                    fields=uom_model.fields + (inverse_products,),
                ),
            ),
        )
        selection = replace(
            self.selection,
            datasets=(
                self.product,
                replace(self.uom, row_count=3),
            ),
        )
        source_values = _SourceValues(
            {
                (self.product.dataset_id, "product-code"): (
                    {"value": "P001", "count": 1},
                    {"value": "P002", "count": 1},
                ),
                (self.uom.dataset_id, "uom-name"): (
                    {"value": "Gram", "count": 1},
                    {"value": "Kilogram", "count": 1},
                    {"value": "Unit", "count": 1},
                ),
            },
            {
                (self.product.dataset_id, "product-code"): ("P001", "P002"),
                (self.product.dataset_id, ("product-code",)): (
                    ("P001",),
                    ("P002",),
                ),
                (self.uom.dataset_id, "uom-name"): (
                    "Unit",
                    "Kilogram",
                    "Gram",
                ),
                (self.uom.dataset_id, ("uom-name",)): (
                    ("Unit",),
                    ("Kilogram",),
                    ("Gram",),
                ),
            },
        )
        origins = {
            self.product.dataset_id: (
                OdooOriginBatch(
                    first_row_ordinal=1,
                    odoo_ids=(101, 102),
                    write_dates=(self.now, self.now),
                    relationships=(
                        OdooRelationshipOriginColumn(
                            field_name="uom_id",
                            kind="many2one",
                            relation_model="uom.uom",
                            values=((7,), (7,)),
                        ),
                    ),
                ),
            ),
            self.uom.dataset_id: (
                OdooOriginBatch(
                    first_row_ordinal=1,
                    odoo_ids=(7, 8, 9),
                    write_dates=(self.now, self.now, self.now),
                ),
            ),
        }

        plan = DestinationMatchingService(source_values).check(
            self.workspace,
            selection,
            schema,
            (
                DestinationMatchKeyChoice(
                    self.product.dataset_id,
                    "product-code",
                ),
                DestinationMatchKeyChoice(
                    self.uom.dataset_id,
                    "uom-name",
                    destination_handling="reference_only",
                ),
            ),
            api_key="destination-secret",
            credential_binding_hash=BINDING_HASH,
            read_identity=_identity(self.workspace),
            reader=_destination_reader(self.workspace, with_relationships=True),
            recorded_by="Data manager",
            source_origins=origins,
        )

        self.assertTrue(plan.ready)
        uom = next(item for item in plan.model_matches if item.model == "uom.uom")
        self.assertEqual(uom.destination_handling, "reference_only")
        self.assertEqual(uom.source_row_count, 1)
        self.assertEqual(uom.destination_existing_key_count, 1)
        self.assertEqual(uom.destination_create_key_count, 0)
        self.assertEqual(uom.unreferenced_source_row_numbers, (2, 3))
        relation = next(
            item for item in plan.relationship_matches if item.field_name == "uom_id"
        )
        self.assertEqual(relation.destination_reused_link_count, 2)
        self.assertEqual(relation.incoming_link_count, 0)
        self.assertEqual(DestinationMatchPlan.from_json(plan.to_json()), plan)


def _workspace(now: datetime) -> WorkspaceState:
    destination_hash = target_identity_hash(
        connection_mode="REMOTE",
        base_url="https://destination.example.test",
        database="destination",
    )
    return reviewed_destination(WorkspaceState(
        workspace_id=str(uuid4()),
        name="Product and UoM transfer",
        source_system="Odoo",
        source_mode=SourceMode.ODOO,
        status=WorkspaceStatus.REGISTERED,
        odoo_connection_mode=OdooConnectionMode.REMOTE,
        odoo_base_url="https://source.example.test",
        odoo_database="source",
        destination_odoo_connection_mode=OdooConnectionMode.REMOTE,
        destination_odoo_base_url="https://destination.example.test",
        destination_odoo_database="destination",
        destination_verified_target_hash=destination_hash,
        destination_verified_credential_binding_hash=BINDING_HASH,
        destination_verified_read_principal_hash=PRINCIPAL_HASH,
        destination_verified_odoo_version="19.0",
        destination_verified_at=now,
    ))


def _selection(now: datetime) -> SourceSelection:
    product = SourceDataset(
        dataset_id=str(uuid4()),
        name="Products",
        source=_binding("product.template"),
        row_count=2,
        columns=(
            SourceDatasetColumn(1, "default_code", "product-code", "TEXT"),
            SourceDatasetColumn(2, "name", "product-name", "TEXT"),
        ),
    )
    uom = SourceDataset(
        dataset_id=str(uuid4()),
        name="Units of Measure",
        source=_binding("uom.uom"),
        row_count=2,
        columns=(SourceDatasetColumn(1, "name", "uom-name", "TEXT"),),
    )
    return SourceSelection(
        selection_id=str(uuid4()),
        version=1,
        data_version_id=str(uuid4()),
        created_at=now,
        created_by="Data manager",
        datasets=(product, uom),
        content_hash="sha256:" + "1" * 64,
    )


def _binding(model: str) -> OdooSourceBinding:
    return OdooSourceBinding(
        capture_selection_hash=HASH,
        model=model,
        policy_hash=HASH,
        connection_target_hash=HASH,
        schema_scope_hash=HASH,
        read_principal_hash=HASH,
        read_permission_hash=HASH,
        context_hash=HASH,
    )


def _source_schema(workspace: WorkspaceState, now: datetime) -> OdooSchemaCatalog:
    text = lambda name, label: SchemaField(
        name=name,
        label=label,
        type="char",
        required=False,
        readonly=False,
        relation=None,
        relation_field=None,
        selection=(),
    )
    return OdooSchemaCatalog(
        workspace_id=workspace.workspace_id,
        policy_hash=HASH,
        captured_at=now,
        captured_by="Data manager",
        connection_mode="REMOTE",
        database="source",
        odoo_version="19.0",
        models=(
            SchemaModel(
                "product.template",
                "Product",
                (text("default_code", "Internal Reference"), text("name", "Name")),
            ),
            SchemaModel("uom.uom", "Unit of Measure", (text("name", "Name"),)),
        ),
        content_hash="sha256:" + "2" * 64,
        origin=SchemaOrigin.LIVE_API,
        read_credential_binding_hash=HASH,
        read_principal_hash=HASH,
        read_permission_hash=HASH,
        read_context_hash=HASH,
        connection_target_hash=HASH,
    )


def _relation(
    name: str,
    label: str,
    kind: str,
    relation: str,
    *,
    relation_field: str | None = None,
    required: bool = False,
) -> SchemaField:
    return SchemaField(
        name=name,
        label=label,
        type=kind,
        required=required,
        readonly=False,
        relation=relation,
        relation_field=relation_field,
        selection=(),
        related=False,
        company_dependent=False,
        exportable=True,
    )


def _identity(workspace: WorkspaceState) -> OdooReadIdentity:
    return OdooReadIdentity(
        target_hash=workspace.destination_verified_target_hash,
        principal_hash=PRINCIPAL_HASH,
        permission_hash=PERMISSION_HASH,
        context_hash=CONTEXT_HASH,
        readable_models=("product.template", "uom.uom"),
        observed_at=datetime.now(UTC).isoformat(),
    )


def _destination_reader(workspace: WorkspaceState, *, with_relationships=False):
    fingerprint = TargetFingerprint(
        target_hash=workspace.destination_verified_target_hash,
        connection_mode="REMOTE",
        database="destination",
        odoo_version="19.0",
        snapshot_timestamp=datetime.now(UTC).isoformat(),
    )

    def reader(_destination, _api_key, metadata_requests, record_requests):
        self_fields = {
            "default_code": FieldMetadata("default_code", "char", "Internal Reference"),
            "name": FieldMetadata("name", "char", "Name"),
        }
        if with_relationships:
            self_fields.update(
                {
                    "alternate_uom_ids": FieldMetadata(
                        "alternate_uom_ids",
                        "many2many",
                        "Alternate Units",
                        relation="uom.uom",
                    ),
                    "uom_id": FieldMetadata(
                        "uom_id",
                        "many2one",
                        "Unit of Measure",
                        required=True,
                        relation="uom.uom",
                    ),
                }
            )
        metadata = MetadataSnapshot(
            fingerprint=fingerprint,
            models={
                "product.template": ModelMetadata(
                    "product.template",
                    "Product",
                    self_fields,
                ),
                "uom.uom": ModelMetadata(
                    "uom.uom",
                    "Unit of Measure",
                    {"name": self_fields["name"]},
                ),
            },
        )
        records = RecordSnapshot(
            fingerprint=fingerprint,
            records={
                "product.template": (
                    TargetRecord("product.template", 41, {"default_code": "P001"}),
                ),
                "uom.uom": (TargetRecord("uom.uom", 7, {"name": "Unit"}),),
            },
            requested_fields={item.model: item.fields for item in record_requests},
        )
        self_models = tuple(item.model for item in metadata_requests)
        if self_models != ("product.template", "uom.uom"):
            raise AssertionError(self_models)
        return metadata, records

    return reader


if __name__ == "__main__":
    unittest.main()
