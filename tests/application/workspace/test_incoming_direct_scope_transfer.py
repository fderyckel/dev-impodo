"""Qualify missing direct scope parents through the ordinary shared engine."""

from dataclasses import replace
from itertools import product
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from impodo.application.transfer_execution_service import TransferExecutionService
from impodo.application.workspace.execution.reconciliation import ReconciliationService
from impodo.application.workspace.execution.service import ExecutionService
from impodo.domain.execution.models import ExecutionRowStatus, ExecutionRunStatus
from impodo.domain.execution.odoo_scope import execution_api_scope
from impodo.domain.reconciliation import ReconciliationRunStatus
from impodo.domain.shared.access import LOCAL_ACTOR, CapabilityAuthorizationPolicy
from impodo.domain.shared.models import (
    BusinessReference,
    LogicalReference,
    OdooWriteIdentity,
    TargetRecord,
)
from impodo.domain.workspace.errors import WorkspaceError
from tests.application.workspace.execution import (
    test_reconciliation as readback_support,
)
from tests.application.workspace.execution import test_service as execution_support
from tests.application.workspace.test_destination_matching import BINDING_HASH
from tests.application.workspace.test_hierarchy_create_transfer import (
    _Reader,
    _Target,
    _Writer,
)
from tests.application.workspace.test_scoped_integer_odoo_transfer import _IntegerScope
from tests.application.workspace.test_scoped_odoo_transfer import ScopedTransferFixture


class _IncomingScope(_IntegerScope):
    def __init__(self, major=19, mode="LOCAL", *, all_missing=False, integer=True, nullable=False):
        super().__init__(major, mode, number=0)
        self.integer = integer
        self.all_missing = all_missing
        qualified = {
            "stored": True, "computed": False, "related": False, "searchable": True,
            "company_dependent": False, "exportable": True,
        }
        child, parent = self.schema.models
        key = child.fields[0].name if integer else "x_code"
        child_field = child.fields[0] if integer else replace(child.fields[0], name=key, type="char")
        self.schema = replace(self.schema, models=(
            replace(child, fields=(child_field, child.fields[1], replace(child.fields[2], required=not nullable))),
            replace(parent, fields=(replace(parent.fields[0], **qualified),)),
        ))
        child_meta = self.metadata.models[child.name]
        parent_meta = self.metadata.models[parent.name]
        self.metadata = replace(self.metadata, models={
            child.name: replace(child_meta, fields={
                key: replace(child_meta.fields["x_number"], name=key, type="integer" if integer else "char"),
                "name": child_meta.fields["name"],
                "parent_id": replace(child_meta.fields["parent_id"], required=not nullable),
            }),
            parent.name: replace(parent_meta, fields={"name": replace(parent_meta.fields["name"], **qualified)}),
        })
        self.child = replace(self.child, columns=(replace(self.child.columns[0], source_name=key, candidate_type="INTEGER" if integer else "TEXT"), self.child.columns[1]))
        self.selection = replace(self.selection, datasets=(self.child, self.parent))
        value = 0 if integer else "SAME"
        self.rows[self.child.dataset_id] = tuple(
            replace(row, values={key: value, "name": row.values["name"]})
            for row in self.rows[self.child.dataset_id]
        )
        self.targets[child.name] = () if all_missing else (
            TargetRecord(child.name, 1001, {key: value, "parent_id": 901, "name": "Existing"}),
        )
        self.targets[parent.name] = () if all_missing else self.targets[parent.name][:1]
        self.choices = (self.choices[0], replace(self.choices[1], destination_handling="reuse_or_create"))

    def source_key_tuples(self, workspace_id, dataset_id, keys):
        if not self.integer and dataset_id == self.child.dataset_id:
            return ScopedTransferFixture.source_key_tuples(self, workspace_id, dataset_id, keys)
        return super().source_key_tuples(workspace_id, dataset_id, keys)

    def source_key_rows(self, workspace_id, dataset_id, key):
        if not self.integer and dataset_id == self.child.dataset_id:
            return ScopedTransferFixture.source_key_rows(self, workspace_id, dataset_id, key)
        return super().source_key_rows(workspace_id, dataset_id, key)

    def match(self, relationship_scope=None, **kwargs):
        kwargs.setdefault("allow_incoming_direct_scope", True)
        return super().match(relationship_scope, **kwargs)

    def approve(self):
        return super().approve(model_policies={})


class _ScopedWriter(_Writer):
    def __init__(self, snapshot, target, cut):
        super().__init__(snapshot, target, None)
        self.next_id = 2000
        self.cut = cut

    def load_create_rows(self, model, values, external_ids):
        if self.cut is not None and model == self.cut[0]:
            self.interruption = self.cut[1]
            self.cut = None
        return super().load_create_rows(model, values, external_ids)


class IncomingScopeTests(TestCase):
    def test_shared_roundtrip_parent_created_before_child_and_lost_reply_is_not_duplicated(self):
        for major, mode, all_missing, cut in product(
            (19, 20), ("LOCAL", "REMOTE"), (False, True),
            (None, ("x.scope_parent", "before"), ("x.scope_parent", "after"),
             ("x.scope_record", "before"), ("x.scope_record", "after")),
        ):
            with self.subTest(major=major, mode=mode, all_missing=all_missing, cut=cut):
                self._roundtrip(major, mode, all_missing, cut, integer=True, nullable=True)

    def test_native_text_key_uses_same_shared_compiler(self):
        for major, mode in product((19, 20), ("LOCAL", "REMOTE")):
            with self.subTest(major=major, mode=mode):
                self._roundtrip(major, mode, True, ("x.scope_record", "after"), integer=False, nullable=False)

    def _roundtrip(self, major, mode, all_missing, cut, *, integer, nullable):
        fixture = _IncomingScope(major, mode, all_missing=all_missing, integer=integer, nullable=nullable)
        snapshot = fixture.compile()
        creates = [row for row in snapshot.rows if row.disposition == "CREATE"]
        expected = 2 if all_missing else 1
        self.assertEqual(len(creates), 2 * expected)
        self.assertEqual(len(fixture.calls), 1 if all_missing else 2)
        if integer:
            self.assertEqual(fixture.raw_reads, 1)
            self.assertEqual(fixture.parent_key_reads, 1)
        for row in creates:
            if row.target_model != "x.scope_record":
                continue
            reference = row.business_scope[0]
            self.assertIsInstance(reference, BusinessReference)
            parent = next(item for item in creates if item.target_model == "x.scope_parent" and item.business_identity == reference.key)
            intent = next(item for item in row.fields if item.field == "parent_id")
            self.assertEqual(intent.value, LogicalReference(origin="incoming", key=parent.source_identity, dataset=parent.dataset))
            self.assertEqual(intent.dependency_strength, "hard")
            self.assertEqual(intent.dependency_row_ids, (parent.row_id,))
            self.assertFalse(intent.defer_on_create)
            self.assertLess(parent.schedule_component, row.schedule_component)
            self.assertIs(type(row.business_identity[0]), int if integer else str)

        target = _Target(fixture.records)
        before = {key: dict(value) for key, value in target.records.items()}
        writer = _ScopedWriter(snapshot, target, cut)
        scope = execution_api_scope(snapshot)
        identity = OdooWriteIdentity(
            target_hash=snapshot.target_hash, principal_hash=fixture.identity.principal_hash,
            permission_hash=fixture.identity.permission_hash, context_hash=fixture.identity.context_hash,
            readable_models=tuple(item.model for item in scope.models),
            writable_models=("x.scope_parent", "x.scope_record"), observed_at=fixture.identity.observed_at,
        )
        journal = execution_support._Journal()
        transfer = TransferExecutionService(Mock(), Mock(), Mock(), ExecutionService(
            SimpleNamespace(get=lambda _: fixture.workspace), SimpleNamespace(),
            journal, CapabilityAuthorizationPolicy(),
        ))
        authority = {
            "executor": writer, "actor": LOCAL_ACTOR, "read_identity": fixture.identity,
            "credential_binding_hash": BINDING_HASH, "write_identity": identity,
            "expected_preflight_hash": fixture.report.content_hash,
        }

        def verify(run, *, recovery=False):
            service = ReconciliationService(
                SimpleNamespace(execution_snapshot=lambda *args: snapshot),
                readback_support._Execution(run), readback_support._Results(),
                CapabilityAuthorizationPolicy(), database_admission=lambda *_: None,
            )
            method = service.assess_recovery if recovery else service.reverify
            return method(
                snapshot.workspace_id, expected_execution_run_id=run.run_id,
                reader=_Reader(snapshot, target), actor=LOCAL_ACTOR,
                write_identity=identity, write_credential_binding_hash=BINDING_HASH,
            )

        if cut:
            with self.assertRaisesRegex(RuntimeError, "interrupted root write"):
                transfer.execute(fixture.workspace, snapshot, batch_rows=10, **authority)
            original = journal.run
            report = verify(original, recovery=True)
            run = transfer.resume(
                fixture.workspace, snapshot, report,
                expected_execution_run_id=original.run_id, **authority,
            )
            self.assertEqual(run.run_id, original.run_id)
        else:
            run = transfer.execute(fixture.workspace, snapshot, batch_rows=10, **authority)
        self.assertEqual(run.status, ExecutionRunStatus.COMPLETED)
        self.assertEqual(verify(run).status, ReconciliationRunStatus.VERIFIED)
        self.assertEqual(len(target.external_ids), 2 * expected)
        self.assertFalse(writer.updates)
        self.assertEqual([load[0] for load in writer.loads], ["x.scope_parent", "x.scope_record"])
        for key, values in before.items():
            self.assertEqual(target.records[key], values)
        created = {(model, identifier): values for (model, identifier), values in target.records.items() if (model, identifier) not in before}
        parent_ids = {identifier for (model, identifier) in created if model == "x.scope_parent"}
        key = "x_number" if integer else "x_code"
        for (model, _identifier), values in created.items():
            if model == "x.scope_record":
                self.assertIn(values["parent_id"], parent_ids)
                self.assertEqual(values[key], 0 if integer else "SAME")
        fixture.targets = {
            model: tuple(TargetRecord(model, identifier, values) for (name, identifier), values in target.records.items() if name == model)
            for model in fixture.targets
        }
        repeat = fixture.match()
        self.assertTrue(repeat.ready)
        self.assertFalse(any(row.destination_create_key_count for row in repeat.model_matches))

    def test_no_write_parent_or_duplicate_or_unqualified_metadata_cannot_admit_absent_scope(self):
        for handling in ("reuse_only", "reference_only"):
            fixture = _IncomingScope()
            fixture.choices = (fixture.choices[0], replace(fixture.choices[1], destination_handling=handling))
            with self.assertRaisesRegex(WorkspaceError, "parent must already match exactly one"):
                fixture.match()
            self.assertEqual(len(fixture.calls), 1)
        fixture = _IncomingScope()
        with self.assertRaisesRegex(WorkspaceError, "parent must already match exactly one"):
            fixture.match(allow_incoming_direct_scope=False)
        fixture = _IncomingScope()
        row = fixture.targets["x.scope_parent"][0]
        fixture.targets["x.scope_parent"] += (replace(row, odoo_id=999),)
        with self.assertRaisesRegex(WorkspaceError, "parent must already match exactly one"):
            fixture.match()
        fixture = _IncomingScope()
        child, parent = fixture.schema.models
        fixture.schema = replace(fixture.schema, models=(child, replace(parent, fields=(replace(parent.fields[0], searchable=None),))))
        with self.assertRaisesRegex(WorkspaceError, "verified writable, stored, searchable scalar"):
            fixture.match()
        fixture = _IncomingScope(all_missing=True)
        batch = fixture.origins[fixture.child.dataset_id][0]
        fixture.origins[fixture.child.dataset_id] = (
            replace(batch, relationships=(replace(batch.relationships[0], values=((7,), (7,))),)),
        )
        self.assertFalse(fixture.match().ready)

    def test_noncanonical_incoming_key_blocks_before_writer(self):
        fixture = _IncomingScope()
        rows = fixture.rows[fixture.parent.dataset_id]
        fixture.rows[fixture.parent.dataset_id] = (rows[0], replace(rows[1], values={"name": " Parent B "}))
        with self.assertRaisesRegex(WorkspaceError, "exact native text key"):
            fixture.compile()

    def test_late_generated_child_blocks_duplicate_import_after_parent_commit(self):
        fixture = _IncomingScope(20, "LOCAL")
        snapshot = fixture.compile()
        target = _Target(fixture.records)

        class GeneratedChildWriter(_ScopedWriter):
            def load_create_rows(self, model, values, external_ids):
                identifiers = super().load_create_rows(model, values, external_ids)
                if model == "x.scope_parent":
                    for identifier in identifiers:
                        target.records[("x.scope_record", 9999)] = {
                            "x_number": 0, "parent_id": identifier, "name": "Generated by Odoo",
                        }
                return identifiers

        writer = GeneratedChildWriter(snapshot, target, None)
        scope = execution_api_scope(snapshot)
        identity = OdooWriteIdentity(
            target_hash=snapshot.target_hash, principal_hash=fixture.identity.principal_hash,
            permission_hash=fixture.identity.permission_hash, context_hash=fixture.identity.context_hash,
            readable_models=tuple(item.model for item in scope.models),
            writable_models=("x.scope_parent", "x.scope_record"), observed_at=fixture.identity.observed_at,
        )
        journal = execution_support._Journal()
        transfer = TransferExecutionService(Mock(), Mock(), Mock(), ExecutionService(
            SimpleNamespace(get=lambda _: fixture.workspace), SimpleNamespace(),
            journal, CapabilityAuthorizationPolicy(),
        ))
        run = transfer.execute(
            fixture.workspace, snapshot, batch_rows=10, executor=writer, actor=LOCAL_ACTOR,
            read_identity=fixture.identity, credential_binding_hash=BINDING_HASH,
            write_identity=identity, expected_preflight_hash=fixture.report.content_hash,
        )
        self.assertEqual(run.status, ExecutionRunStatus.COMPLETED_WITH_ERRORS)
        self.assertEqual([load[0] for load in writer.loads], ["x.scope_parent"])
        child_attempt = next(item for item in run.rows if item.target_model == "x.scope_record")
        self.assertEqual(child_attempt.status, ExecutionRowStatus.BLOCKED)
        self.assertEqual(len(target.external_ids), 1)
