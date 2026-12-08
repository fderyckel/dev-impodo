"""Keep the qualified category transfer path distinct from Odoo 20 hierarchy work."""

import unittest
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

from impodo.application.destination_matching_service import (
    DestinationMatchingService,
    DestinationMatchKeyChoice,
    destination_governed_key_choices,
)
from impodo.application.transfer_execution_service import TransferExecutionService
from impodo.domain.odoo.contracts import MetadataSnapshot, RecordSnapshot
from impodo.domain.odoo_provenance import OdooOriginBatch, OdooRelationshipOriginColumn
from impodo.domain.odoo_relationship_scope import (
    OdooRelationshipCaptureAction,
    OdooRelationshipScope,
    OdooRelationshipScopeDecision,
)
from impodo.domain.odoo_restore import (
    CompiledRestoreField,
    OdooRestorePlan,
    RestoreLinkPolicy,
    RestoreValuePolicy,
)
from impodo.domain.odoo_source_scope import RelatedDataHandling
from impodo.domain.preparation.source import SourceRow
from impodo.domain.shared.models import (
    FieldMetadata,
    ModelMetadata,
    TargetFingerprint,
    TargetRecord,
    canonical_json_bytes,
)
from impodo.domain.workspace.contracts import (
    SchemaField,
    SchemaModel,
    SourceDataset,
    SourceDatasetColumn,
)
from impodo.domain.workspace.destination_matching import DestinationMatchPlan
from impodo.domain.workspace.errors import WorkspaceError
from tests.application.workspace.test_destination_matching import (
    BINDING_HASH,
    _binding,
    _identity,
    _relation,
    _selection,
    _source_schema,
    _SourceValues,
    _workspace,
)


class SharedCategoryTransferFixture:
    """Captured native Odoo20 hierarchy and a Product using an existing parent."""

    def __init__(self):
        self.now = datetime.now(UTC)
        self.workspace = replace(
            _workspace(self.now), destination_verified_odoo_version="20.0"
        )
        self.product = replace(_selection(self.now).datasets[0], row_count=1)
        self.category = SourceDataset(
            dataset_id=str(uuid4()),
            name="Categories",
            source=_binding("product.category"),
            row_count=5,
            columns=(SourceDatasetColumn(1, "name", "category-name", "TEXT"),),
        )
        self.company = SourceDataset(
            dataset_id=str(uuid4()),
            name="Companies",
            source=_binding("res.company"),
            row_count=0,
            columns=(SourceDatasetColumn(1, "name", "company-name", "TEXT"),),
        )
        self.selection = replace(
            _selection(self.now), datasets=(self.product, self.category, self.company)
        )
        source_schema = _source_schema(self.workspace, self.now)
        product_fields = (
            *source_schema.models[0].fields,
            _relation("categ_id", "Product Category", "many2one", "product.category"),
        )
        name = replace(
            source_schema.models[0].fields[1],
            stored=True,
            searchable=True,
            exportable=True,
            company_dependent=False,
        )
        parent = replace(
            _relation("parent_id", "Parent Category", "many2one", "product.category"),
            stored=True,
            searchable=True,
        )
        company = replace(
            _relation("company_id", "Company", "many2one", "res.company"),
            stored=True,
            searchable=True,
        )
        self.schema = replace(
            source_schema,
            odoo_version="20.0",
            models=(
                SchemaModel("product.template", "Product", product_fields),
                SchemaModel(
                    "product.category", "Product Category", (name, parent, company)
                ),
                SchemaModel("res.company", "Company", (name,)),
            ),
        )
        names = ("All", "Sale", "Other", "Sale", "All / Sale")
        self.origins = {
            self.category.dataset_id: (
                OdooOriginBatch(
                    first_row_ordinal=1,
                    odoo_ids=(10, 11, 12, 13, 14),
                    write_dates=(self.now,) * 5,
                    relationships=(
                        OdooRelationshipOriginColumn(
                            "company_id", "many2one", "res.company", ((),) * 5
                        ),
                        OdooRelationshipOriginColumn(
                            "parent_id",
                            "many2one",
                            "product.category",
                            ((), (10,), (), (12,), ()),
                        ),
                    ),
                ),
            ),
            self.product.dataset_id: (
                OdooOriginBatch(
                    first_row_ordinal=1,
                    odoo_ids=(101,),
                    write_dates=(self.now,),
                    relationships=(
                        OdooRelationshipOriginColumn(
                            "categ_id", "many2one", "product.category", ((11,),)
                        ),
                    ),
                ),
            ),
            self.company.dataset_id: (),
        }
        self.rows = {
            self.category.dataset_id: tuple(
                SourceRow(number, {"name": value})
                for number, value in enumerate(names, 1)
            ),
            self.product.dataset_id: (
                SourceRow(1, {"default_code": "P001", "name": "Product 1"}),
            ),
            self.company.dataset_id: (),
        }
        self.source_values = _SourceValues(
            {
                (self.product.dataset_id, "product-code"): (
                    {"value": "P001", "count": 1},
                ),
                (self.company.dataset_id, "company-name"): (),
            },
            {
                (self.product.dataset_id, "product-code"): ("P001",),
                (self.category.dataset_id, "category-name"): names,
                (self.category.dataset_id, ("category-name",)): tuple(
                    (value,) for value in names
                ),
                (self.company.dataset_id, "company-name"): (),
                (self.company.dataset_id, ("company-name",)): (),
            },
        )
        self.identity = replace(
            _identity(self.workspace),
            readable_models=("product.category", "product.template", "res.company"),
        )
        self.choices = (
            DestinationMatchKeyChoice(self.product.dataset_id, "product-code"),
            DestinationMatchKeyChoice(
                self.category.dataset_id,
                "category-name",
                destination_handling="reuse_or_create",
            ),
            DestinationMatchKeyChoice(
                self.company.dataset_id,
                "company-name",
                destination_handling="reference_only",
            ),
        )
        fingerprint = TargetFingerprint(
            target_hash=self.workspace.destination_verified_target_hash,
            connection_mode="REMOTE",
            database="destination",
            odoo_version="20.0",
            snapshot_timestamp=self.now.isoformat(),
        )
        self.metadata = MetadataSnapshot(
            fingerprint=fingerprint,
            models={
                model.name: ModelMetadata(
                    model.name,
                    model.label,
                    {
                        field.name: FieldMetadata(
                            field.name,
                            field.type,
                            field.label,
                            field.required,
                            field.readonly,
                            relation=field.relation,
                            stored=field.stored,
                            searchable=field.searchable,
                            company_dependent=field.company_dependent,
                            exportable=field.exportable,
                        )
                        for field in model.fields
                    },
                )
                for model in self.schema.models
            },
        )
        self.records = RecordSnapshot(
            fingerprint=fingerprint,
            records={
                "product.category": tuple(
                    TargetRecord(
                        "product.category",
                        identifier,
                        {
                            "name": category_name,
                            "parent_id": parent_id,
                            "company_id": False,
                        },
                    )
                    for identifier, category_name, parent_id in (
                        (50, "All", False),
                        (51, "Sale", [50, "All"]),
                        (52, "Other", False),
                        (53, "Sale", [52, "Other"]),
                        (54, "All / Sale", False),
                    )
                ),
                "product.template": (),
                "res.company": (),
            },
            requested_fields={
                "product.category": ("name", "parent_id", "company_id"),
                "product.template": ("default_code",),
            },
        )
        self.requests = []

    def reader(self, _destination, _api_key, metadata_requests, record_requests):
        self.requests.append((metadata_requests, record_requests))
        return self.metadata, self.records

    def check(self, **kwargs):
        return DestinationMatchingService(self.source_values).check(
            self.workspace,
            self.selection,
            self.schema,
            kwargs.pop("choices", self.choices),
            api_key="fixture",
            credential_binding_hash=BINDING_HASH,
            read_identity=self.identity,
            reader=kwargs.pop("reader", self.reader),
            recorded_by="Data manager",
            source_origins=kwargs.pop("source_origins", self.origins),
            **kwargs,
        )


class CategoryTransferIdentityTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime.now(UTC)
        self.workspace = _workspace(self.now)
        self.category = SourceDataset(
            dataset_id=str(uuid4()),
            name="Product Categories",
            source=_binding("product.category"),
            row_count=1,
            columns=(
                SourceDatasetColumn(1, "name", "category-name", "TEXT"),
                SourceDatasetColumn(2, "complete_name", "category-path", "TEXT"),
            ),
        )
        self.selection = replace(_selection(self.now), datasets=(self.category,))
        name = SchemaField(
            name="name",
            label="Name",
            type="char",
            required=True,
            readonly=False,
            relation=None,
            relation_field=None,
            selection=(),
            stored=True,
            searchable=True,
        )
        self.complete_name = replace(
            name, name="complete_name", label="Complete Name", readonly=True
        )
        self.parent = _relation(
            "parent_id", "Parent Category", "many2one", "product.category"
        )
        self.company = _relation("company_id", "Company", "many2one", "res.company")
        self.schema = replace(
            _source_schema(self.workspace, self.now),
            models=(
                SchemaModel(
                    "product.category",
                    "Product Category",
                    (name, self.complete_name, self.parent),
                ),
            ),
        )

    def test_odoo20_category_path_cannot_be_qualified_by_metadata_alone(self):
        for stored, captured in ((False, False), (False, True), (True, True)):
            for handling in ("reuse_only", "reference_only", "transfer"):
                with self.subTest(stored=stored, captured=captured, handling=handling):
                    name = self.schema.models[0].fields[0]
                    fields = (
                        name,
                        replace(self.complete_name, stored=stored),
                        self.parent,
                        self.company,
                    )
                    schema = replace(
                        self.schema,
                        odoo_version="20.0",
                        models=(replace(self.schema.models[0], fields=fields),),
                    )
                    selection = (
                        self.selection
                        if captured
                        else replace(
                            self.selection,
                            datasets=(
                                replace(
                                    self.category, columns=(self.category.columns[0],)
                                ),
                            ),
                        )
                    )
                    reader = Mock(
                        side_effect=AssertionError("Do not read unqualified categories")
                    )
                    with self.assertRaisesRegex(
                        WorkspaceError,
                        "Odoo 20 Product Categories need verified Name",
                    ):
                        DestinationMatchingService(_SourceValues({})).check(
                            self.workspace,
                            selection,
                            schema,
                            (
                                DestinationMatchKeyChoice(
                                    self.category.dataset_id,
                                    "category-path" if captured else "category-name",
                                    destination_handling=handling,
                                ),
                            ),
                            api_key="fixture",
                            credential_binding_hash=BINDING_HASH,
                            read_identity=replace(
                                _identity(self.workspace),
                                readable_models=("product.category",),
                            ),
                            reader=reader,
                            recorded_by="Data manager",
                        )
                    reader.assert_not_called()
                    self.assertEqual(
                        destination_governed_key_choices(selection, schema), {}
                    )

    def test_odoo19_destination_company_extension_cannot_use_global_path(self):
        source_values = _SourceValues(
            {
                (self.category.dataset_id, "category-path"): (
                    {"value": "All", "count": 1},
                )
            }
        )
        fingerprint = TargetFingerprint(
            target_hash=self.workspace.destination_verified_target_hash,
            connection_mode="REMOTE",
            database="destination",
            odoo_version="19.0",
            snapshot_timestamp=self.now.isoformat(),
        )
        fields = {
            "name": FieldMetadata("name", "char", "Name", required=True),
            "complete_name": FieldMetadata(
                "complete_name", "char", "Complete Name", readonly=True, stored=True
            ),
            "parent_id": FieldMetadata(
                "parent_id", "many2one", relation="product.category"
            ),
            "company_id": FieldMetadata(
                "company_id", "many2one", relation="res.company"
            ),
        }
        reader = Mock(
            return_value=(
                MetadataSnapshot(
                    fingerprint=fingerprint,
                    models={
                        "product.category": ModelMetadata(
                            "product.category", "Product Category", fields
                        )
                    },
                ),
                RecordSnapshot(
                    fingerprint=fingerprint,
                    records={"product.category": ()},
                    requested_fields={"product.category": ("complete_name",)},
                ),
            )
        )
        with self.assertRaisesRegex(
            WorkspaceError,
            "Product Category matching needs a verified full path and company identity",
        ):
            DestinationMatchingService(source_values).check(
                self.workspace,
                self.selection,
                self.schema,
                (
                    DestinationMatchKeyChoice(
                        self.category.dataset_id,
                        "category-path",
                        destination_handling="reuse_only",
                    ),
                ),
                api_key="fixture",
                credential_binding_hash=BINDING_HASH,
                read_identity=replace(
                    _identity(self.workspace), readable_models=("product.category",)
                ),
                reader=reader,
                recorded_by="Data manager",
            )
        reader.assert_called_once()

    def test_unqualified_old_preview_is_unavailable_until_recovery_owns_it(self):
        schema = replace(self.schema, odoo_version="20.0")
        report = SimpleNamespace(
            content_hash="report", destination_target_hash="destination"
        )
        package = SimpleNamespace(
            export_plan=SimpleNamespace(run_id="preview"),
            destination_match_plan_hash="match",
            transfer_order_plan_hash="order",
            datasets=(
                SimpleNamespace(
                    dataset_id=self.category.dataset_id,
                    dataset_name="categories",
                    model="product.category",
                    key_fields=("complete_name",),
                    scope_fields=(),
                    hierarchical_identity=False,
                ),
            ),
        )
        workspace = Mock(
            workspace_id=self.workspace.workspace_id,
            transfer_preflight_report=report,
            transfer_review_package=package,
        )
        workspace.transfer_preflight_ready.return_value = True
        snapshot = SimpleNamespace(
            preflight_result_hash=report.content_hash,
            mapping_content_hash=package.destination_match_plan_hash,
            compiled_plan_hash=package.transfer_order_plan_hash,
            staging_content_hash=self.selection.content_hash,
            target_hash=report.destination_target_hash,
            target_odoo_version="19.0",
            datasets=(
                SimpleNamespace(
                    dataset="categories",
                    target_model="product.category",
                    identity_fields=("complete_name",),
                    scope_fields=(),
                ),
            ),
        )
        execution = Mock()
        execution.preflight.execution_snapshot.return_value = snapshot
        execution.current_transfer_run.return_value = None
        service = TransferExecutionService(Mock(), Mock(), Mock(), execution)

        self.assertIsNone(service.current_snapshot(workspace, self.selection, schema))
        execution.preflight.execution_snapshot.assert_not_called()
        execution.current_transfer_run.return_value = SimpleNamespace(
            run_id="existing-journal"
        )
        self.assertIs(
            service.current_snapshot(workspace, self.selection, schema), snapshot
        )
        execution.preflight.execution_snapshot.assert_called_once_with(
            workspace.workspace_id, "preview"
        )

        execution.current_transfer_run.reset_mock()
        execution.current_transfer_run.return_value = None
        self.assertIs(
            service.current_snapshot(workspace, self.selection, self.schema), snapshot
        )
        execution.current_transfer_run.assert_not_called()

    def test_direct_execution_cannot_admit_unqualified_old_complete_path(self):
        execution = Mock()
        executor = Mock()
        service = TransferExecutionService(Mock(), Mock(), Mock(), execution)
        snapshot = SimpleNamespace(
            target_odoo_version="20.0",
            datasets=(
                SimpleNamespace(
                    target_model="product.category",
                    identity_fields=("complete_name",),
                    scope_fields=(),
                ),
            ),
        )
        with self.assertRaisesRegex(
            WorkspaceError,
            "The mandatory transfer identity changed",
        ):
            service.execute(
                self.workspace,
                snapshot,
                expected_preflight_hash="reviewed",
                executor=executor,
                actor=Mock(),
                batch_rows=10,
                read_identity=Mock(),
                credential_binding_hash=BINDING_HASH,
                write_identity=Mock(),
            )
        execution.execute_transfer.assert_not_called()
        self.assertEqual(executor.mock_calls, [])

    def test_native20_shared_category_identity_matches_exact_names_at_each_parent(self):
        fixture = SharedCategoryTransferFixture()
        plan = fixture.check()
        self.assertTrue(plan.ready)
        category = next(
            item for item in plan.model_matches if item.model == "product.category"
        )
        self.assertEqual(category.key_fields, ("name",))
        self.assertEqual(category.scope_fields, ("parent_id", "company_id"))
        self.assertEqual(
            category.scope_dataset_ids,
            (fixture.category.dataset_id, fixture.company.dataset_id),
        )
        self.assertEqual(
            (
                category.source_distinct_key_count,
                category.destination_existing_key_count,
            ),
            (5, 5),
        )
        self.assertEqual(category.destination_create_key_count, 0)
        product_link = next(
            item
            for item in plan.relationship_matches
            if item.model == "product.template"
        )
        self.assertEqual(
            (
                product_link.destination_reused_link_count,
                product_link.incoming_link_count,
                product_link.missing_related_record_count,
            ),
            (1, 0, 0),
        )
        self.assertEqual(len(fixture.requests), 1)
        request = next(
            item for item in fixture.requests[0][1] if item.model == "product.category"
        )
        self.assertEqual(request.fields, ("name", "parent_id", "company_id"))
        self.assertEqual(request.limit, 501)
        self.assertIn(("name", "=", "All / Sale"), request.domain)
        self.assertIn(("parent_id.name", "=", "All"), request.domain)
        self.assertIn(("parent_id.name", "=", "Other"), request.domain)
        self.assertIn(("parent_id.company_id", "=", False), request.domain)
        self.assertIn(("parent_id.parent_id", "=", False), request.domain)
        self.assertNotIn("complete_name", str(request.domain))
        self.assertNotIn("All / Sale", plan.to_json())
        self.assertEqual(DestinationMatchPlan.from_json(plan.to_json()), plan)
        fresh_choices = tuple(
            replace(choice, scope_fields=category.scope_fields)
            if choice.dataset_id == fixture.category.dataset_id
            else choice
            for choice in fixture.choices
        )
        rechecked = fixture.check(choices=fresh_choices)
        fresh_category = next(
            item for item in rechecked.model_matches if item.model == "product.category"
        )
        self.assertEqual(
            fresh_category.destination_key_binding_hash,
            category.destination_key_binding_hash,
        )

    def test_missing_category_can_create_only_under_preserve_linked_policy(self):
        for handling in ("reuse_or_create", "reference_only"):
            with self.subTest(handling=handling):
                fixture = SharedCategoryTransferFixture()
                fixture.records = replace(
                    fixture.records,
                    records={
                        **fixture.records.records,
                        "product.category": tuple(
                            row
                            for row in fixture.records.records["product.category"]
                            if row.odoo_id != 53
                        ),
                    },
                )
                choices = tuple(
                    replace(choice, destination_handling=handling)
                    if choice.dataset_id == fixture.category.dataset_id
                    else choice
                    for choice in fixture.choices
                )
                plan = fixture.check(choices=choices)
                category = next(
                    item
                    for item in plan.model_matches
                    if item.model == "product.category"
                )
                self.assertEqual(category.source_row_count, 5)
                self.assertEqual(category.destination_create_key_count, 1)
                if handling == "reference_only":
                    self.assertIn("DESTINATION_REUSE_RECORD_MISSING", category.blocking_reasons)
                    self.assertFalse(plan.ready)
                else:
                    self.assertTrue(plan.ready)
                    self.assertEqual(category.minimum_create_fields, ("name",))
                    self.assertEqual(category.minimum_create_relationship_fields, ("company_id", "parent_id"))
                self.assertFalse(
                    any(
                        item.dataset_id == fixture.category.dataset_id
                        for item in plan.create_field_decisions
                    )
                )

    def test_ambiguous_target_path_cannot_become_a_product_link(self):
        fixture = SharedCategoryTransferFixture()
        fixture.records = replace(
            fixture.records,
            records={
                **fixture.records.records,
                "product.category": (
                    *fixture.records.records["product.category"],
                    TargetRecord(
                        "product.category",
                        55,
                        {"name": "Sale", "parent_id": [50, "All"], "company_id": False},
                    ),
                ),
            },
        )
        plan = fixture.check()
        category = next(
            item for item in plan.model_matches if item.model == "product.category"
        )
        self.assertEqual(category.destination_duplicate_key_count, 1)
        product_link = next(
            item
            for item in plan.relationship_matches
            if item.model == "product.template"
        )
        self.assertEqual(product_link.ambiguous_destination_link_count, 1)
        self.assertFalse(plan.ready)

    def test_source_ownership_or_incomplete_ancestor_evidence_blocks_before_read(self):
        for evidence in (
            "owned",
            "missing_company",
            "missing_parent",
            "uncaptured_ancestor",
        ):
            with self.subTest(evidence=evidence):
                fixture = SharedCategoryTransferFixture()
                batch = fixture.origins[fixture.category.dataset_id][0]
                company, parent = batch.relationships
                if evidence == "owned":
                    relationships = (
                        replace(company, values=((), (7,), (), (), ())),
                        parent,
                    )
                elif evidence == "missing_company":
                    relationships = (parent,)
                elif evidence == "missing_parent":
                    relationships = (company,)
                else:
                    relationships = (
                        company,
                        replace(parent, values=((), (999,), (), (12,), ())),
                    )
                origins = {
                    **fixture.origins,
                    fixture.category.dataset_id: (
                        replace(batch, relationships=relationships),
                    ),
                }
                reader = Mock(
                    side_effect=AssertionError(
                        "Incomplete hierarchy must stop before Odoo reads"
                    )
                )
                with self.assertRaises(WorkspaceError):
                    fixture.check(source_origins=origins, reader=reader)
                reader.assert_not_called()

    def test_target_category_sentinel_rejects_truncated_exact_candidates(self):
        fixture = SharedCategoryTransferFixture()
        duplicates = tuple(
            TargetRecord(
                "product.category",
                identifier,
                {"name": "All", "parent_id": False, "company_id": False},
            )
            for identifier in range(1000, 1496)
        )
        fixture.records = replace(
            fixture.records,
            records={
                **fixture.records.records,
                "product.category": (
                    *fixture.records.records["product.category"],
                    *duplicates,
                ),
            },
        )
        plan = fixture.check()
        category = next(
            item for item in plan.model_matches if item.model == "product.category"
        )
        self.assertTrue(category.destination_limit_reached)
        self.assertFalse(plan.ready)

    def test_invalid_target_category_scope_cannot_prove_a_match(self):
        for values in (
            {"name": "Sale", "parent_id": [50, "All"], "company_id": [7, "Owned"]},
            {"name": "Unreviewed", "parent_id": False, "company_id": False},
            {"name": "Sale", "parent_id": [999, "Missing"], "company_id": False},
        ):
            with self.subTest(values=values):
                fixture = SharedCategoryTransferFixture()
                fixture.records = replace(
                    fixture.records,
                    records={
                        **fixture.records.records,
                        "product.category": (
                            *fixture.records.records["product.category"],
                            TargetRecord("product.category", 55, values),
                        ),
                    },
                )
                with self.assertRaises(WorkspaceError):
                    fixture.check()

    def test_category_matching_uses_untrimmed_source_names(self):
        fixture = SharedCategoryTransferFixture()
        names = (" All ", "Sale", "Other", "Sale", "All / Sale")
        fixture.source_values.rows[
            (fixture.category.dataset_id, ("category-name",))
        ] = tuple((name,) for name in names)
        fixture.records = replace(
            fixture.records,
            records={
                **fixture.records.records,
                "product.category": tuple(
                    replace(row, values={**row.values, "name": " All "})
                    if row.odoo_id == 50
                    else row
                    for row in fixture.records.records["product.category"]
                ),
            },
        )
        plan = fixture.check()
        self.assertTrue(plan.ready)
        request = next(
            item for item in fixture.requests[0][1] if item.model == "product.category"
        )
        self.assertIn(("name", "=", " All "), request.domain)
        self.assertIn(("parent_id.name", "=", " All "), request.domain)

    def test_category_lookup_groups_bound_actual_utf8_domain_size(self):
        fixture = SharedCategoryTransferFixture()
        additional_names = tuple(f"{index:03d}" + "é" * 700 for index in range(80))
        original_names = tuple(
            row.values["name"] for row in fixture.rows[fixture.category.dataset_id]
        )
        names = (*original_names, *additional_names)
        fixture.category = replace(fixture.category, row_count=len(names))
        fixture.selection = replace(
            fixture.selection,
            datasets=(fixture.product, fixture.category, fixture.company),
        )
        batch = fixture.origins[fixture.category.dataset_id][0]
        origins = replace(
            batch,
            odoo_ids=(*batch.odoo_ids, *range(100, 180)),
            write_dates=(fixture.now,) * len(names),
            relationships=tuple(
                replace(column, values=column.values + ((),) * 80)
                for column in batch.relationships
            ),
        )
        fixture.origins[fixture.category.dataset_id] = (origins,)
        fixture.source_values.rows[
            (fixture.category.dataset_id, ("category-name",))
        ] = tuple((name,) for name in names)
        fixture.records = replace(
            fixture.records,
            records={
                **fixture.records.records,
                "product.category": (
                    *fixture.records.records["product.category"],
                    *(
                        TargetRecord(
                            "product.category",
                            identifier,
                            {"name": name, "parent_id": False, "company_id": False},
                        )
                        for identifier, name in enumerate(additional_names, 1000)
                    ),
                ),
            },
        )
        plan = fixture.check()
        category = next(
            item for item in plan.model_matches if item.model == "product.category"
        )
        requests = tuple(
            request
            for request in fixture.requests[0][1]
            if request.model == "product.category"
        )
        self.assertGreater(len(requests), 1)
        self.assertTrue(
            all(
                len(canonical_json_bytes(request.domain)) < 64 * 1024
                for request in requests
            )
        )
        self.assertTrue(all(request.limit == 501 for request in requests))
        self.assertEqual(category.destination_existing_key_count, len(names))
        self.assertFalse(category.destination_limit_reached)
        self.assertTrue(plan.ready)

    def test_individual_oversized_category_path_stops_before_reader(self):
        fixture = SharedCategoryTransferFixture()
        names = ("é" * 33000, "Sale", "Other", "Sale", "All / Sale")
        fixture.source_values.rows[
            (fixture.category.dataset_id, ("category-name",))
        ] = tuple((name,) for name in names)
        reader = Mock(
            side_effect=AssertionError("Oversized path must stop before Odoo reads")
        )
        with self.assertRaisesRegex(
            WorkspaceError,
            "hierarchy identity exceeds the safe Odoo lookup request size",
        ):
            fixture.check(reader=reader)
        reader.assert_not_called()

    def test_saved_restore_hierarchy_rejects_creation_policy(
        self,
    ):
        fixture = SharedCategoryTransferFixture()
        fixture.workspace = replace(
            fixture.workspace, saved_restore_generation_id=str(uuid4())
        )
        reader = Mock(
            side_effect=AssertionError(
                "Unsupported saved hierarchy must stop before Odoo reads"
            )
        )
        with self.assertRaisesRegex(
            WorkspaceError,
            "Saved restore hierarchy records must use the reviewed existing-only policy",
        ):
            fixture.check(reader=reader, restore_plans={
                model.name: OdooRestorePlan(
                    model.name, fixture.schema.odoo_version, fixture.schema.odoo_version,
                    tuple(CompiledRestoreField(
                        field, field, RestoreValuePolicy.USE_SAVED, RestoreLinkPolicy.REPLACE,
                    ) for field in model.fields),
                    model.fields, (), (), (), (),
                )
                for model in fixture.schema.models if model.name != "res.company"
            })
        reader.assert_not_called()

    def test_category_update_policy_cannot_prepare_new_category_writes(self):
        fixture = SharedCategoryTransferFixture()
        choices = tuple(
            replace(choice, destination_handling="transfer")
            if choice.dataset_id == fixture.category.dataset_id
            else choice
            for choice in fixture.choices
        )
        reader = Mock(
            side_effect=AssertionError(
                "Unsupported Category update policy must stop before Odoo reads"
            )
        )
        with self.assertRaisesRegex(
            WorkspaceError, "Existing hierarchy records must stay unchanged"
        ):
            fixture.check(choices=choices, reader=reader)
        reader.assert_not_called()

    def test_mandatory_hierarchy_cannot_override_explicit_source_exclusion(self):
        fixture = SharedCategoryTransferFixture()
        scope = OdooRelationshipScope.create(
            scope_id=str(uuid4()),
            version=1,
            recorded_at=fixture.now,
            recorded_by="Data manager",
            decisions=(
                OdooRelationshipScopeDecision(
                    source_model="product.category",
                    field_name="company_id",
                    relation_model="res.company",
                    required=False,
                    handling=RelatedDataHandling.REUSE_DESTINATION,
                    action=OdooRelationshipCaptureAction.DO_NOT_CAPTURE,
                    relationship_type="many2one",
                ),
            ),
        )
        reader = Mock(
            side_effect=AssertionError(
                "An excluded identity relationship cannot authorize reads"
            )
        )
        with self.assertRaisesRegex(
            WorkspaceError, "Review the required hierarchy relationship Company"
        ):
            fixture.check(reader=reader, relationship_scope=scope)
        reader.assert_not_called()

    def test_custom_compound_hierarchy_on_both_majors_with_optional_blank_scope(self):
        from tests.application.workspace.test_category_transfer_execution import (
            _CustomHierarchyFixture,
        )

        for major in (19, 20):
            for external in (False, True):
                with self.subTest(major=major, external=external):
                    fixture = _CustomHierarchyFixture(major, optional_scope=external)
                    decisions = (
                        OdooRelationshipScopeDecision(
                            source_model="x.document",
                            field_name="x_node",
                            relation_model="x.node",
                            required=False,
                            handling=RelatedDataHandling.REUSE_DESTINATION,
                            action=OdooRelationshipCaptureAction.MATCH_EXISTING,
                            relationship_type="many2one",
                        ),
                    )
                    if external:
                        decisions = (
                            *decisions,
                            OdooRelationshipScopeDecision(
                                source_model="x.node",
                                field_name="x_boundary",
                                relation_model="x.region",
                                required=False,
                                handling=RelatedDataHandling.REUSE_DESTINATION,
                                action=OdooRelationshipCaptureAction.MATCH_EXISTING,
                                relationship_type="many2one",
                            ),
                        )
                    scope = OdooRelationshipScope.create(
                        scope_id=str(uuid4()),
                        version=1,
                        recorded_at=fixture.now,
                        recorded_by="Data manager",
                        decisions=decisions,
                    )
                    plan = fixture.check(relationship_scope=scope)
                    model = next(
                        item for item in plan.model_matches if item.model == "x.node"
                    )
                    self.assertTrue(model.hierarchical_identity)
                    self.assertEqual(model.key_fields, ("x_label", "x_number"))
                    self.assertEqual(
                        model.scope_fields,
                        ("x_parent", "x_boundary") if external else ("x_parent",),
                    )
                    self.assertEqual(model.destination_existing_key_count, 5)
                    self.assertTrue(plan.ready)
                    record_request = next(
                        item
                        for item in fixture.requests[0][1]
                        if item.model == "x.node"
                    )
                    self.assertEqual(
                        record_request.fields, (*model.key_fields, *model.scope_fields)
                    )
                    self.assertIn(
                        ("x_parent.x_label", "=", "All"), record_request.domain
                    )
                    self.assertIn(("x_number", "=", 2), record_request.domain)
                    if external:
                        self.assertIn(
                            ("x_parent.x_boundary", "=", False), record_request.domain
                        )
                    self.assertEqual(
                        DestinationMatchPlan.from_json(plan.to_json()), plan
                    )

    def test_custom_hierarchy_destination_relationship_and_key_type_drift_blocks(self):
        from tests.application.workspace.test_category_transfer_execution import (
            _CustomHierarchyFixture,
        )

        for drift in ("parent", "external", "integer"):
            with self.subTest(drift=drift):
                fixture = _CustomHierarchyFixture(20, optional_scope=True)
                target = fixture.metadata.models["x.node"]
                fields = dict(target.fields)
                if drift == "parent":
                    fields["x_parent"] = replace(
                        fields["x_parent"], relation="x.region"
                    )
                elif drift == "external":
                    fields["x_boundary"] = replace(fields["x_boundary"], required=True)
                else:
                    fields["x_number"] = replace(fields["x_number"], type="char")
                fixture.metadata = replace(
                    fixture.metadata,
                    models={
                        **fixture.metadata.models,
                        "x.node": replace(target, fields=fields),
                    },
                )
                with self.assertRaises(WorkspaceError):
                    fixture.check()

    def test_custom_hierarchy_external_scope_must_be_explicitly_blank(self):
        from tests.application.workspace.test_category_transfer_execution import (
            _CustomHierarchyFixture,
        )

        fixture = _CustomHierarchyFixture(19, optional_scope=True)
        batch = fixture.origins[fixture.category.dataset_id][0]
        external, parent = batch.relationships
        origins = {
            **fixture.origins,
            fixture.category.dataset_id: (
                replace(
                    batch,
                    relationships=(
                        replace(external, values=((), (77,), (), (), ())),
                        parent,
                    ),
                ),
            ),
        }
        reader = Mock(
            side_effect=AssertionError(
                "A nonempty hierarchy scope must stop before reads"
            )
        )
        with self.assertRaises(WorkspaceError):
            fixture.check(source_origins=origins, reader=reader)
        reader.assert_not_called()
