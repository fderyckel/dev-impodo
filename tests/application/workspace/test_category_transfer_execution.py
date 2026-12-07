"""Exercise the shared writer and independent read-back for existing categories."""

from dataclasses import replace
from itertools import product
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock
from uuid import uuid4

from impodo.application.transfer_execution_service import (
    TransferExecutionService,
    compile_transfer_execution_snapshot,
)
from impodo.application.transfer_order_service import TransferOrderService
from impodo.application.transfer_preflight_service import TransferPreflightService
from impodo.application.transfer_review_service import TransferReviewService
from impodo.application.workspace.execution.reconciliation import ReconciliationService
from impodo.application.workspace.execution.service import ExecutionService
from impodo.domain.execution.models import ExecutionRowStatus, ExecutionRunStatus
from impodo.domain.execution.odoo_readback import ExternalIdBinding, ReadbackRecord
from impodo.domain.execution.odoo_scope import execution_api_scope
from impodo.domain.execution.recovery import classify_recovery
from impodo.domain.odoo_provenance import OdooOriginBatch, OdooRelationshipOriginColumn
from impodo.domain.preparation.source import SourceRow
from impodo.domain.reconciliation import (
    ReconciliationRowStatus,
    ReconciliationRunStatus,
)
from impodo.domain.shared.access import LOCAL_ACTOR, CapabilityAuthorizationPolicy
from impodo.domain.shared.models import (
    BusinessReference,
    FieldMetadata,
    ModelMetadata,
    OdooWriteIdentity,
    TargetRecord,
    target_identity_hash,
    target_record_binding_hash,
)
from impodo.domain.workspace.contracts import SchemaModel, SourceDatasetColumn
from impodo.domain.workspace.errors import WorkspaceError
from impodo.domain.workspace.transfer_review import TransferReviewApproval
from impodo.domain.workspace.workbench import OdooConnectionMode
from tests.application.workspace.execution import (
    test_reconciliation as readback_support,
)
from tests.application.workspace.execution import test_service as execution_support
from tests.application.workspace.test_category_transfer_identity import (
    SharedCategoryTransferFixture,
)
from tests.application.workspace.test_destination_matching import (
    BINDING_HASH,
    HASH,
    _binding,
    _SourceValues,
)
from tests.support.odoo_database_bindings import reviewed_destination

_ROOT_LOOKUP = (("name", "=", "All"), ("parent_id", "=", None), ("company_id", "=", None))
_LEAF_LOOKUP = (("name", "=", "Sale"), ("company_id", "=", None), ("parent_id", "=", 50))


class _CustomHierarchyFixture(SharedCategoryTransferFixture):
    """An independent compound-key hierarchy and consumer with no native model labels."""

    def __init__(self, major, *, optional_scope):
        super().__init__()
        from impodo.application.destination_matching_service import (
            DestinationMatchKeyChoice,
        )

        hierarchy_model, consumer_model, scope_model = "x.node", "x.document", "x.region"
        version = f"{major}.0"
        self.workspace = replace(self.workspace, destination_verified_odoo_version=version)
        self.product = replace(
            self.product, name="Documents", source=_binding(consumer_model), columns=(
                SourceDatasetColumn(1, "x_code", "document-code", "TEXT"),
                SourceDatasetColumn(2, "x_title", "document-title", "TEXT"),
            ),
        )
        self.category = replace(
            self.category, name="Nodes", source=_binding(hierarchy_model), columns=(
                SourceDatasetColumn(1, "x_label", "node-label", "TEXT"),
                SourceDatasetColumn(2, "x_number", "node-number", "INTEGER"),
            ),
        )
        self.company = replace(
            self.company, name="Regions", source=_binding(scope_model), columns=(
                SourceDatasetColumn(1, "x_title", "region-title", "TEXT"),
            ),
        )
        self.selection = replace(self.selection, datasets=(
            self.product, self.category, *((self.company,) if optional_scope else ()),
        ))
        product, category, company = self.schema.models
        key, parent, boundary = category.fields
        self.schema = replace(self.schema, odoo_version=version, models=(
            SchemaModel(consumer_model, "Document", (
                replace(product.fields[0], name="x_code"),
                replace(product.fields[1], name="x_title"),
                replace(product.fields[2], name="x_node", relation=hierarchy_model),
            )),
            SchemaModel(hierarchy_model, "Node", (
                replace(key, name="x_label"),
                replace(key, name="x_number", type="integer"),
                replace(parent, name="x_parent", relation=hierarchy_model),
                *((replace(boundary, name="x_boundary", relation=scope_model),) if optional_scope else ()),
            )),
            *((SchemaModel(scope_model, "Region", (replace(company.fields[0], name="x_title"),)),) if optional_scope else ()),
        ))
        self.origins = {
            self.category.dataset_id: (OdooOriginBatch(
                first_row_ordinal=1, odoo_ids=(10, 11, 12, 13, 14), write_dates=(self.now,) * 5,
                relationships=(
                    *((OdooRelationshipOriginColumn("x_boundary", "many2one", scope_model, ((),) * 5),) if optional_scope else ()),
                    OdooRelationshipOriginColumn("x_parent", "many2one", hierarchy_model, ((), (10,), (), (12,), ())),
                ),
            ),),
            self.product.dataset_id: (OdooOriginBatch(
                first_row_ordinal=1, odoo_ids=(101,), write_dates=(self.now,),
                relationships=(OdooRelationshipOriginColumn("x_node", "many2one", hierarchy_model, ((11,),)),),
            ),),
            **({self.company.dataset_id: ()} if optional_scope else {}),
        }
        keys = (("All", 1), ("Sale", 2), ("Other", 1), ("Sale", 2), (" All / Sale ", 2))
        self.rows = {
            self.category.dataset_id: tuple(SourceRow(index, {"x_label": name, "x_number": value}) for index, (name, value) in enumerate(keys, 1)),
            self.product.dataset_id: (SourceRow(1, {"x_code": "P001", "x_title": "Document 1"}),),
            **({self.company.dataset_id: ()} if optional_scope else {}),
        }
        self.source_values = _SourceValues({
            (self.product.dataset_id, "document-code"): ({"value": "P001", "count": 1},),
            (self.company.dataset_id, "region-title"): (),
        }, {
            (self.product.dataset_id, "document-code"): ("P001",),
            (self.category.dataset_id, ("node-label", "node-number")): keys,
            (self.company.dataset_id, "region-title"): (),
            (self.company.dataset_id, ("region-title",)): (),
        })
        self.identity = replace(self.identity, readable_models=tuple(sorted(item.name for item in self.schema.models)))
        scope_fields = ("x_parent", *(("x_boundary",) if optional_scope else ()))
        self.choices = (
            DestinationMatchKeyChoice(self.product.dataset_id, "document-code"),
            DestinationMatchKeyChoice(
                self.category.dataset_id, "node-label", additional_source_column_keys=("node-number",),
                destination_handling="reference_only", scope_fields=scope_fields,
            ),
            *((DestinationMatchKeyChoice(self.company.dataset_id, "region-title", destination_handling="reference_only"),) if optional_scope else ()),
        )
        fingerprint = replace(self.records.fingerprint, odoo_version=version)
        self.metadata = replace(self.metadata, fingerprint=fingerprint, models={
            model.name: ModelMetadata(model.name, model.label, {
                field.name: FieldMetadata(
                    field.name, field.type, field.label, field.required, field.readonly,
                    relation=field.relation, stored=field.stored, searchable=field.searchable,
                    company_dependent=field.company_dependent, exportable=field.exportable,
                    related=field.related,
                ) for field in model.fields
            }) for model in self.schema.models
        })
        self.records = replace(self.records, fingerprint=fingerprint, records={
            hierarchy_model: tuple(TargetRecord(hierarchy_model, identifier, {
                "x_label": label, "x_number": number, "x_parent": parent_id,
                **({"x_boundary": False} if optional_scope else {}),
            }) for identifier, (label, number), parent_id in zip(
                range(50, 55), keys, (False, [50, "All"], False, [52, "Other"], False), strict=True,
            )),
            consumer_model: (),
            **({scope_model: ()} if optional_scope else {}),
        }, requested_fields={hierarchy_model: ("x_label", "x_number", *scope_fields), consumer_model: ("x_code",)})


def _approved_fixture(mode="REMOTE", fixture=None):
    fixture = fixture if fixture is not None else SharedCategoryTransferFixture()
    if mode == "LOCAL":
        url = "http://127.0.0.1:8069"
        target_hash = target_identity_hash(
            connection_mode=mode, base_url=url, database=fixture.workspace.destination_odoo_database,
        )
        fixture.workspace = reviewed_destination(replace(
            fixture.workspace,
            destination_odoo_connection_mode=OdooConnectionMode.LOCAL,
            destination_odoo_base_url=url,
            destination_verified_target_hash=target_hash,
        ))
        fingerprint = replace(fixture.records.fingerprint, target_hash=target_hash, connection_mode=mode)
        fixture.records = replace(fixture.records, fingerprint=fingerprint)
        fixture.metadata = replace(fixture.metadata, fingerprint=fingerprint)
        fixture.identity = replace(fixture.identity, target_hash=target_hash)
    snapshots = []
    match = fixture.check(record_snapshot_sink=snapshots.append)
    matched = replace(fixture.workspace, destination_match_plan=match)
    order = TransferOrderService().build(matched, match, recorded_by="Data manager")
    ordered = replace(matched, transfer_order_plan=order)
    package = TransferReviewService().build(
        ordered, match, order, run_id=str(uuid4()),
        data_version_id=fixture.selection.data_version_id, built_by=LOCAL_ACTOR.identity,
    )
    approval = TransferReviewApproval.approve(
        package, approval_id=str(uuid4()), actor=LOCAL_ACTOR, approved_at=fixture.now,
    )
    approved = replace(ordered, transfer_review_package=package, transfer_review_approval=approval)
    report = TransferPreflightService().build(
        approved, package, approval, match, match, recorded_by=LOCAL_ACTOR.identity,
    )
    if not report.ready:
        raise AssertionError(f"The controlled transfer preflight is blocked: {report.blocker_codes}")
    fixture.workspace = replace(approved, transfer_preflight_report=report)
    return fixture, match, package, report, snapshots[0]


def _compile(fixture, match, package, report, records):
    return compile_transfer_execution_snapshot(
        fixture.workspace, fixture.selection, fixture.schema, package, report, match, records,
        source_rows=fixture.rows,
        source_origins=fixture.origins,
        source_snapshots={
            item.dataset_id: SimpleNamespace(content_hash=HASH) for item in fixture.selection.datasets
        },
        source_manifest_hashes={item.dataset_id: HASH for item in fixture.selection.datasets},
    )


class _HierarchyReader(readback_support._Reader):
    def __init__(
        self, snapshot, owner, *, hierarchy_model="product.category", root_lookup=_ROOT_LOOKUP,
        leaf_lookup=_LEAF_LOOKUP, owner_model="product.template", owner_key="default_code",
        owner_name="name", link_field="categ_id", owner_title="Product 1",
        observed_category=51, resolved_category=51,
    ):
        super().__init__(execution_api_scope(snapshot).semantic_hash)
        self.target_hash = snapshot.target_hash
        self.resolved_category = resolved_category
        self.hierarchy_model = hierarchy_model
        self.root_lookup = root_lookup
        self.leaf_lookup = leaf_lookup
        self.owner_model = owner_model
        self.owner_key = owner_key
        self.records = {
            (owner_model, 901): {
                owner_key: "P001", owner_name: owner_title, link_field: [observed_category, "Sale"],
            },
        }
        self.external_ids = {
            owner.proposed_external_id: ExternalIdBinding(owner.proposed_external_id, owner.target_model, 901),
        }

    def find_records(self, model, domain, fields):
        if model == self.hierarchy_model:
            if domain == self.root_lookup:
                return (ReadbackRecord(50, {}),)
            if domain == self.leaf_lookup:
                return (ReadbackRecord(self.resolved_category, {}),)
        if model == self.owner_model and domain == ((self.owner_key, "=", "P001"),):
            return self.read_ids(model, (901,), fields)
        raise AssertionError(f"Unexpected lookup on {model}: {domain}")


class CategoryTransferExecutionTests(TestCase):
    def test_compiled_product_uses_exact_existing_shared_category_identity(self):
        fixture, match, package, report, records = _approved_fixture()
        snapshot = _compile(fixture, match, package, report, records)
        categories = tuple(row for row in snapshot.rows if row.target_model == "product.category")
        self.assertEqual(len(categories), 5)
        self.assertTrue(all(row.disposition == "UNCHANGED" and not row.fields for row in categories))
        self.assertEqual(len({row.source_identity for row in categories}), 5)
        category_dataset = next(item for item in snapshot.datasets if item.target_model == "product.category")
        self.assertEqual(category_dataset.identity_fields, ("name",))
        self.assertEqual(category_dataset.scope_fields, ("parent_id", "company_id"))
        product = next(row for row in snapshot.rows if row.target_model == "product.template")
        intent = next(intent for intent in product.fields if intent.field == "categ_id")
        root = BusinessReference(
            "product.category", ("All",), (None, None),
            target_fields=("name",), target_scope_fields=("parent_id", "company_id"),
        )
        self.assertEqual(intent.value, BusinessReference(
            "product.category", ("Sale",), (root, None),
            target_fields=("name",), target_scope_fields=("parent_id", "company_id"),
        ))
        self.assertEqual(intent.related_scope_fields, ("parent_id", "company_id"))
        self.assertEqual(intent.target_binding_hashes, (target_record_binding_hash("product.category", 51),))
        scope = execution_api_scope(snapshot)
        self.assertEqual(scope.write_fields("product.category"), frozenset())
        self.assertEqual(scope.lookup_fields("product.category"), frozenset({"name", "parent_id", "company_id"}))

        changed = replace(records, records={
            **records.records,
            "product.category": tuple(
                replace(record, odoo_id=151) if record.odoo_id == 51 else record
                for record in records.records["product.category"]
            ),
        })
        with self.assertRaisesRegex(WorkspaceError, "identities changed"):
            _compile(fixture, match, package, report, changed)

    def test_direct_transfer_admission_cannot_turn_categories_into_writes(self):
        fixture, match, package, report, records = _approved_fixture()
        snapshot = _compile(fixture, match, package, report, records)
        changed = replace(snapshot, rows=tuple(
            replace(row, disposition="UPDATE") if row.target_model == "product.category" else row
            for row in snapshot.rows
        ))
        execution = Mock()
        executor = Mock()
        service = TransferExecutionService(Mock(), Mock(), Mock(), execution)
        with self.assertRaisesRegex(WorkspaceError, "require existing unchanged records"):
            service.execute(
                fixture.workspace, changed, expected_preflight_hash=report.content_hash,
                executor=executor, actor=LOCAL_ACTOR, batch_rows=10,
                read_identity=fixture.identity, credential_binding_hash=BINDING_HASH,
                write_identity=Mock(),
            )
        execution.execute_transfer.assert_not_called()
        self.assertEqual(executor.mock_calls, [])

    def test_dependent_product_load_and_recovery_verify_the_reviewed_category_binding(self):
        for mode, outcome in product(("LOCAL", "REMOTE"), ("completed", "lost_reply", "interrupted")):
            with self.subTest(mode=mode, outcome=outcome):
                self._load_and_read_back(mode, outcome)

    def test_arbitrary_hierarchy_load_and_recovery_on_both_majors_and_connection_modes(self):
        for major, mode, optional_scope, outcome in product((19, 20), ("LOCAL", "REMOTE"), (False, True), ("completed", "lost_reply", "interrupted")):
            with self.subTest(major=major, mode=mode, optional_scope=optional_scope, outcome=outcome):
                self._load_and_read_back(mode, outcome, major=major, optional_scope=optional_scope)

    def test_custom_compiler_rechecks_metadata_and_exact_destination_evidence(self):
        for major in (19, 20):
            with self.subTest(major=major):
                fixture, match, package, report, records = _approved_fixture(
                    fixture=_CustomHierarchyFixture(major, optional_scope=True),
                )
                original_schema = fixture.schema
                fixture.schema = replace(original_schema, models=tuple(
                    replace(model, fields=tuple(
                        replace(field, relation="x.region") if field.name == "x_parent" else field for field in model.fields
                    )) if model.name == "x.node" else model for model in original_schema.models
                ))
                with self.assertRaisesRegex(WorkspaceError, "scope field x_parent needs a verified nullable"):
                    _compile(fixture, match, package, report, records)
                fixture.schema = original_schema
                for changed_fields, identifier, message in (
                    ({"x_boundary": [80, "Region"]}, 51, "scope required to be blank is populated"),
                    ({}, 151, "identities changed"),
                ):
                    changed = replace(records, records={
                        **records.records,
                        "x.node": tuple(
                            replace(row, odoo_id=identifier, values={**row.values, **changed_fields}) if row.odoo_id == 51 else row
                            for row in records.records["x.node"]
                        ),
                    })
                    with self.assertRaisesRegex(WorkspaceError, message):
                        _compile(fixture, match, package, report, changed)

    def _load_and_read_back(self, mode, outcome, *, major=None, optional_scope=False):
        custom = major is not None
        fixture, match, package, report, records = _approved_fixture(
            mode, _CustomHierarchyFixture(major, optional_scope=optional_scope) if custom else None,
        )
        if custom:
            hierarchy_model, owner_model, owner_key, owner_name, link_field, title = "x.node", "x.document", "x_code", "x_title", "x_node", "Document 1"
            scope_terms = (("x_boundary", "=", None),) if optional_scope else ()
            root_lookup = (("x_label", "=", "All"), ("x_number", "=", 1), ("x_parent", "=", None), *scope_terms)
            leaf_lookup = (("x_label", "=", "Sale"), ("x_number", "=", 2), *scope_terms, ("x_parent", "=", 50))
        else:
            hierarchy_model, owner_model, owner_key, owner_name, link_field, title = "product.category", "product.template", "default_code", "name", "categ_id", "Product 1"
            root_lookup, leaf_lookup = _ROOT_LOOKUP, _LEAF_LOOKUP
        snapshot = _compile(fixture, match, package, report, records)
        scope = execution_api_scope(snapshot)
        if custom:
            hierarchy_rows = tuple(row for row in snapshot.rows if row.target_model == hierarchy_model)
            self.assertEqual(len(hierarchy_rows), 5)
            self.assertEqual(len({row.source_identity for row in hierarchy_rows}), 5)
            self.assertEqual(next(row.business_identity for row in hierarchy_rows if row.source_row == 5), (" All / Sale ", 2))
            self.assertTrue(all(row.disposition == "UNCHANGED" and not row.fields for row in hierarchy_rows))
            self.assertEqual(scope.write_fields(hierarchy_model), frozenset())
            owner = next(row for row in snapshot.rows if row.target_model == owner_model)
            reference = next(item.value for item in owner.fields if item.field == link_field)
            scope_tail = (None,) if optional_scope else ()
            scope_fields = ("x_parent", *(("x_boundary",) if optional_scope else ()))
            key_fields = ("x_label", "x_number")
            root = BusinessReference(hierarchy_model, ("All", 1), (None, *scope_tail), target_fields=key_fields, target_scope_fields=scope_fields)
            self.assertEqual(reference, BusinessReference(hierarchy_model, ("Sale", 2), (root, *scope_tail), target_fields=key_fields, target_scope_fields=scope_fields))
            self.assertEqual(scope.lookup_fields(hierarchy_model), frozenset((*key_fields, *scope_fields)))
            # The generic transfer admission itself independently denies a
            # modified hierarchy write, even for names outside native profiles.
            denied = replace(snapshot, rows=tuple(replace(row, disposition="UPDATE") if row.target_model == hierarchy_model else row for row in snapshot.rows))
            execution, denied_executor = Mock(), Mock()
            with self.assertRaisesRegex(WorkspaceError, "require existing unchanged records"):
                TransferExecutionService(Mock(), Mock(), Mock(), execution).execute(
                    fixture.workspace, denied, expected_preflight_hash=report.content_hash,
                    executor=denied_executor, actor=LOCAL_ACTOR, batch_rows=10,
                    read_identity=fixture.identity, credential_binding_hash=BINDING_HASH, write_identity=Mock(),
                )
            execution.execute_transfer.assert_not_called()
            self.assertEqual(denied_executor.mock_calls, [])
        journal = execution_support._Journal()
        service = ExecutionService(
            SimpleNamespace(get=lambda _workspace_id: fixture.workspace), SimpleNamespace(),
            journal, CapabilityAuthorizationPolicy(),
        )
        executor_type = (
            execution_support._CrashTransferAfterCheckpoint
            if outcome == "interrupted" else execution_support._Executor
        )
        executor = executor_type(
            scope.semantic_hash, lookup_ids=(), unknown=outcome == "lost_reply",
            lookup_results={
                (hierarchy_model, root_lookup): (50,),
                (hierarchy_model, leaf_lookup): (51,),
            },
        )
        executor.target_hash = snapshot.target_hash
        executor.next_id = 901
        write_identity = OdooWriteIdentity(
            target_hash=snapshot.target_hash,
            principal_hash=fixture.identity.principal_hash,
            permission_hash=fixture.identity.permission_hash,
            context_hash=fixture.identity.context_hash,
            readable_models=tuple(item.model for item in scope.models),
            writable_models=(owner_model,),
            observed_at=fixture.identity.observed_at,
        )
        def load():
            return service.execute_transfer(
                snapshot.workspace_id, expected_snapshot_hash=snapshot.semantic_hash,
                expected_preflight_hash=report.content_hash, snapshot=snapshot, executor=executor,
                actor=LOCAL_ACTOR, read_identity=fixture.identity,
                credential_binding_hash=BINDING_HASH, write_identity=write_identity,
            )

        executor.lookup_results[(hierarchy_model, leaf_lookup)] = (151,)
        with self.assertRaisesRegex(WorkspaceError, "different record"):
            load()
        self.assertIsNone(journal.run)
        self.assertEqual(executor.loads, [])
        executor.lookup_results[(hierarchy_model, leaf_lookup)] = (51,)
        if outcome == "interrupted":
            with self.assertRaisesRegex(RuntimeError, "simulated transfer interruption"):
                load()
            run = journal.run
            self.assertEqual(run.status, ExecutionRunStatus.RUNNING)
            self.assertEqual(run.rows[0].status, ExecutionRowStatus.IN_FLIGHT)
        else:
            run = load()
            expected = ExecutionRunStatus.OUTCOME_UNKNOWN if outcome == "lost_reply" else ExecutionRunStatus.COMPLETED
            self.assertEqual(run.status, expected)
        self.assertEqual(len(run.rows), 1)
        self.assertEqual(run.rows[0].target_model, owner_model)
        self.assertIn((hierarchy_model, root_lookup), executor.lookups)
        self.assertIn((hierarchy_model, leaf_lookup), executor.lookups)
        if outcome == "completed":
            self.assertEqual(len(executor.loads), 1)
            self.assertEqual(executor.loads[0][1][0][f"{link_field}/.id"], "51")
        self.assertEqual(executor.creates, [])
        self.assertEqual(executor.updates, [])

        dependent = next(row for row in snapshot.rows if row.target_model == owner_model)
        reconciliation = ReconciliationService(
            SimpleNamespace(execution_snapshot=lambda *args: snapshot),
            readback_support._Execution(run), readback_support._Results(),
            CapabilityAuthorizationPolicy(), database_admission=lambda *_args: None,
        )

        def verify(reader):
            verify_method = reconciliation.assess_recovery if outcome == "interrupted" else reconciliation.reverify
            return verify_method(
                snapshot.workspace_id, expected_execution_run_id=run.run_id, reader=reader,
                actor=LOCAL_ACTOR, write_identity=write_identity,
                write_credential_binding_hash=BINDING_HASH,
            )

        def reader(**kwargs):
            return _HierarchyReader(snapshot, dependent, hierarchy_model=hierarchy_model, root_lookup=root_lookup,
                                    leaf_lookup=leaf_lookup, owner_model=owner_model, owner_key=owner_key,
                                    owner_name=owner_name, link_field=link_field, owner_title=title, **kwargs)

        verified = verify(reader())
        self.assertEqual(verified.status, ReconciliationRunStatus.VERIFIED)
        self.assertEqual(verified.rows[0].odoo_id, 901)
        if outcome == "lost_reply":
            with self.assertRaisesRegex(WorkspaceError, "stopped load cannot resume"):
                classify_recovery(snapshot, run, verified)
        else:
            recovered = classify_recovery(snapshot, run, verified)
            self.assertEqual(recovered[0].status, ExecutionRowStatus.COMMITTED)
            self.assertEqual(recovered[0].odoo_id, 901)
        self.assertEqual(verified.retry_safe_count, 0)
        wrong_parent = verify(reader(observed_category=53))
        self.assertEqual(wrong_parent.rows[0].status, ReconciliationRowStatus.DIFFERENT)
        self.assertEqual(wrong_parent.rows[0].differing_fields, (link_field,))
        retargeted = verify(reader(observed_category=151, resolved_category=151))
        self.assertEqual(retargeted.rows[0].status, ReconciliationRowStatus.OUTCOME_UNKNOWN)
        self.assertIn("different record", retargeted.rows[0].message)
        if outcome == "interrupted":
            resumed = service.resume_transfer(
                snapshot.workspace_id, expected_execution_run_id=run.run_id,
                expected_snapshot_hash=snapshot.semantic_hash, expected_preflight_hash=report.content_hash,
                snapshot=snapshot, recovery=verified, executor=executor, actor=LOCAL_ACTOR,
                read_identity=fixture.identity, credential_binding_hash=BINDING_HASH,
                write_identity=write_identity,
            )
            self.assertEqual(resumed.status, ExecutionRunStatus.COMPLETED)
            self.assertEqual(resumed.rows[0].odoo_id, 901)
            self.assertEqual(executor.loads, [])
