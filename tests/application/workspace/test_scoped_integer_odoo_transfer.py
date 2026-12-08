"""Qualify native integer identity within exactly one existing reviewed parent."""

from dataclasses import replace
from itertools import product
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from impodo.application.transfer_execution_service import TransferExecutionService
from impodo.application.workspace.execution.reconciliation import ReconciliationService
from impodo.application.workspace.execution.service import ExecutionService
from impodo.domain.execution.models import ExecutionRunStatus
from impodo.domain.execution.odoo_scope import execution_api_scope
from impodo.domain.execution.planner import MAX_KEYS_PER_RECORD_REQUEST
from impodo.domain.odoo_provenance import ODOO_ORIGIN_BATCH_MAX_ROWS
from impodo.domain.reconciliation import ReconciliationRunStatus
from impodo.domain.shared.access import LOCAL_ACTOR, CapabilityAuthorizationPolicy
from impodo.domain.shared.models import OdooWriteIdentity, TargetRecord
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
from tests.application.workspace.test_scoped_odoo_transfer import ScopedTransferFixture


class _IntegerScope(ScopedTransferFixture):
    """Two identical integers identify different records in different parents."""

    def __init__(self, major=19, mode="LOCAL", number=0):
        super().__init__(major, mode)
        qualified = {
            "stored": True, "computed": False, "related": False, "searchable": True,
            "company_dependent": False, "exportable": True,
        }
        self.child = replace(
            self.child,
            columns=(
                replace(self.child.columns[0], source_name="x_number", candidate_type="INTEGER"),
                self.child.columns[1],
            ),
        )
        self.selection = replace(self.selection, datasets=(self.child, self.parent))
        child, parent = self.schema.models
        self.schema = replace(
            self.schema,
            models=(
                replace(child, fields=(
                    replace(child.fields[0], name="x_number", type="integer", **qualified),
                    child.fields[1],
                    replace(child.fields[2], **qualified),
                )),
                parent,
            ),
        )
        model = self.metadata.models[child.name]
        self.metadata = replace(self.metadata, models={
            **self.metadata.models,
            child.name: replace(model, fields={
                "x_number": replace(model.fields["default_code"], name="x_number", type="integer", **qualified),
                "name": model.fields["name"],
                "parent_id": replace(model.fields["parent_id"], **qualified),
            }),
        })
        self.rows[self.child.dataset_id] = tuple(
            replace(row, values={"x_number": number, "name": row.values["name"]})
            for row in self.rows[self.child.dataset_id]
        )
        self.targets[child.name] = (
            TargetRecord(child.name, 1001, {"x_number": number, "parent_id": 901, "name": "Existing"}),
        )
        self.choices = (replace(self.choices[0], destination_handling="reuse_or_create"), self.choices[1])
        self.raw_reads = 0
        self.parent_key_reads = 0

    def source_condition_rows(self, workspace_id, dataset_id, keys):
        self.raw_reads += 1
        return super().source_key_tuples(workspace_id, dataset_id, keys)

    def source_key_tuples(self, workspace_id, dataset_id, keys):
        if dataset_id == self.child.dataset_id:
            raise AssertionError("An integer must not be read as a normalized text key")
        self.parent_key_reads += 1
        return super().source_key_tuples(workspace_id, dataset_id, keys)

    def source_key_rows(self, workspace_id, dataset_id, key):
        if dataset_id == self.child.dataset_id:
            raise AssertionError("An integer must not be read as a normalized text key")
        return super().source_key_rows(workspace_id, dataset_id, key)

    def match(self, relationship_scope=None, **kwargs):
        kwargs.setdefault("allow_scoped_integer_keys", True)
        return super().match(relationship_scope, **kwargs)


class ScopedIntegerTests(TestCase):
    def test_native_integer_reaches_exact_scoped_load_recovery_and_repeat_without_extra_reads(self):
        for major, mode, number, cut in product(
            (19, 20), ("LOCAL", "REMOTE"), (0, -7, 42), (None, "before", "after"),
        ):
            with self.subTest(major=major, mode=mode, number=number, cut=cut):
                self._roundtrip(major, mode, number, cut)

    def _roundtrip(self, major, mode, number, cut):
        fixture = _IntegerScope(major, mode, number)
        snapshot = fixture.compile()
        match = next(item for item in fixture.match_plan.model_matches if item.scope_fields)
        self.assertEqual((match.destination_existing_key_count, match.destination_create_key_count), (1, 1))
        self.assertEqual(fixture.raw_reads, 1)
        self.assertEqual(fixture.parent_key_reads, 1)
        self.assertEqual(len(fixture.calls), 2)
        self.assertEqual(len(fixture.calls[1]), 1)
        book = fixture.calls[1][0].domain
        self.assertEqual(sum(isinstance(term, tuple) and term[0] == "x_number" and term[2] == number and type(term[2]) is int for term in book), 2)
        child_rows = tuple(sorted((row for row in snapshot.rows if row.target_model == "x.scope_record"), key=lambda row: row.source_row))
        self.assertEqual(tuple(row.disposition for row in child_rows), ("UNCHANGED", "CREATE"))
        for row in child_rows:
            self.assertEqual(row.business_identity, (number,))
            self.assertIs(type(row.business_identity[0]), int)
        self.assertNotEqual(child_rows[0].source_identity, child_rows[1].source_identity)

        target = _Target(fixture.records)
        before = {key: dict(value) for key, value in target.records.items()}
        writer = _Writer(snapshot, target, cut)
        scope = execution_api_scope(snapshot)
        write_identity = OdooWriteIdentity(
            target_hash=snapshot.target_hash, principal_hash=fixture.identity.principal_hash,
            permission_hash=fixture.identity.permission_hash,
            context_hash=fixture.identity.context_hash,
            readable_models=tuple(item.model for item in scope.models),
            writable_models=("x.scope_record",), observed_at=fixture.identity.observed_at,
        )
        journal = execution_support._Journal()
        transfer = TransferExecutionService(Mock(), Mock(), Mock(), ExecutionService(
            SimpleNamespace(get=lambda _: fixture.workspace),
            SimpleNamespace(), journal, CapabilityAuthorizationPolicy(),
        ))
        authority = {
            "executor": writer, "actor": LOCAL_ACTOR, "read_identity": fixture.identity,
            "credential_binding_hash": BINDING_HASH, "write_identity": write_identity,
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
                write_identity=write_identity, write_credential_binding_hash=BINDING_HASH,
            )

        if cut:
            with self.assertRaisesRegex(RuntimeError, "interrupted root write"):
                transfer.execute(fixture.workspace, snapshot, batch_rows=10, **authority)
            original = journal.run
            recovered = verify(original, recovery=True)
            completed = transfer.resume(
                fixture.workspace, snapshot, recovered,
                expected_execution_run_id=original.run_id, **authority,
            )
        else:
            completed = transfer.execute(fixture.workspace, snapshot, batch_rows=10, **authority)
        self.assertEqual(completed.status, ExecutionRunStatus.COMPLETED)
        self.assertEqual(len(writer.loads), 1)
        self.assertFalse(writer.updates)
        for key, values in before.items():
            self.assertEqual(target.records[key], values)
        child = target.records[("x.scope_record", 900)]
        self.assertEqual(child["x_number"], number)
        self.assertIs(type(child["x_number"]), int)
        self.assertEqual(child["parent_id"], 902)
        self.assertEqual(verify(completed).status, ReconciliationRunStatus.VERIFIED)
        for model, domains in writer.bulk_lookups:
            if model == "x.scope_record":
                for domain in domains:
                    for field, _, value in domain:
                        if field == "x_number":
                            self.assertIs(type(value), int)

        fixture.targets = {
            model: tuple(TargetRecord(model, identifier, values) for (name, identifier), values in target.records.items() if name == model)
            for model in fixture.targets
        }
        repeat = fixture.match()
        match = next(item for item in repeat.model_matches if item.scope_fields)
        self.assertEqual((match.destination_existing_key_count, match.destination_create_key_count), (2, 0))
        self.assertEqual(fixture.raw_reads, 2)
        self.assertEqual(fixture.parent_key_reads, 2)
        self.assertEqual(len(fixture.calls), 4)

    def test_invalid_native_values_and_unreviewed_scope_fail_before_any_destination_read(self):
        for value in (None, True, False, "0", 0.0, ""):
            with self.subTest(value=value):
                fixture = _IntegerScope(number=value)
                with self.assertRaisesRegex(WorkspaceError, "nonblank integer"):
                    fixture.match()
                self.assertFalse(fixture.calls)
        fixture = _IntegerScope()
        fixture.choices = (replace(fixture.choices[0], scope_fields=()), fixture.choices[1])
        with self.assertRaisesRegex(WorkspaceError, "integer within an existing direct parent"):
            fixture.match()
        self.assertFalse(fixture.calls)
        fixture = _IntegerScope()
        with self.assertRaisesRegex(WorkspaceError, "integer within an existing direct parent"):
            fixture.match(allow_scoped_integer_keys=False)
        self.assertFalse(fixture.calls)

    def test_unqualified_metadata_has_no_integer_child_read(self):
        for side, key, property_name, value in product(
            ("source", "destination"), ("x_number", "parent_id"),
            ("stored", "searchable", "company_dependent"), (None,),
        ):
            with self.subTest(side=side, key=key, field=property_name):
                fixture = _IntegerScope()
                if side == "source":
                    child, parent = fixture.schema.models
                    child = replace(child, fields=tuple(replace(field, **{property_name: value}) if field.name == key else field for field in child.fields))
                    fixture.schema = replace(fixture.schema, models=(child, parent))
                else:
                    child = fixture.metadata.models["x.scope_record"]
                    child = replace(child, fields={**child.fields, key: replace(child.fields[key], **{property_name: value})})
                    fixture.metadata = replace(fixture.metadata, models={**fixture.metadata.models, child.model: child})
                with self.assertRaisesRegex(WorkspaceError, "verified stored, searchable"):
                    fixture.match()
                self.assertEqual(len(fixture.calls), int(side == "destination"))

    def test_parent_missing_and_child_ambiguity_fail_closed(self):
        fixture = _IntegerScope()
        fixture.targets["x.scope_parent"] = fixture.targets["x.scope_parent"][:1]
        with self.assertRaisesRegex(WorkspaceError, "parent must already match exactly one"):
            fixture.match()
        self.assertEqual(len(fixture.calls), 1)
        fixture = _IntegerScope()
        row = fixture.targets["x.scope_record"][0]
        fixture.targets["x.scope_record"] += (replace(row, odoo_id=1002),)
        self.assertFalse(fixture.match().ready)
        fixture = _IntegerScope()
        row = fixture.targets["x.scope_record"][0]
        fixture.targets["x.scope_record"] = (replace(row, values={**row.values, "x_number": "0"}),)
        with self.assertRaisesRegex(WorkspaceError, "nonblank integer"):
            fixture.match()
        fixture = _IntegerScope()
        batch = fixture.origins[fixture.child.dataset_id][0]
        fixture.origins[fixture.child.dataset_id] = (
            replace(batch, relationships=(replace(batch.relationships[0], values=((7,), (7,))),)),
        )
        self.assertFalse(fixture.match().ready)

    def test_many_integer_keys_share_one_source_projection_per_dataset_and_bounded_requests(self):
        fixture = _IntegerScope(20, "REMOTE")
        count = 2 * MAX_KEYS_PER_RECORD_REQUEST + 3
        fixture.child = replace(fixture.child, row_count=count)
        fixture.selection = replace(fixture.selection, datasets=(fixture.child, fixture.parent))
        row = fixture.rows[fixture.child.dataset_id][0]
        fixture.rows[fixture.child.dataset_id] = tuple(
            replace(row, number=index + 1, values={"x_number": index, "name": "Fictional"})
            for index in range(count)
        )
        batch = fixture.origins[fixture.child.dataset_id][0]
        fixture.origins[fixture.child.dataset_id] = (
            tuple([
                replace(
                    batch, first_row_ordinal=start + 1,
                    odoo_ids=tuple(range(101 + start, 101 + stop)),
                    write_dates=(fixture.now,) * (stop - start),
                    relationships=(replace(batch.relationships[0], values=tuple((7 + index % 2,) for index in range(start, stop))),),
                )
                for start in range(0, count, ODOO_ORIGIN_BATCH_MAX_ROWS)
                for stop in (min(count, start + ODOO_ORIGIN_BATCH_MAX_ROWS),)
            ])
        )
        fixture.choices = (fixture.choices[0], replace(fixture.choices[1], destination_handling="reference_only"))
        match = fixture.match()
        self.assertTrue(match.ready)
        self.assertEqual(fixture.raw_reads, 1)
        self.assertEqual(fixture.parent_key_reads, 1)
        self.assertEqual(len(fixture.calls), 2)
        self.assertEqual(len(fixture.calls[1]), 3)
        observed = [
            term[2] for request in fixture.calls[1] for term in request.domain
            if isinstance(term, tuple) and term[0] == "x_number"
        ]
        self.assertEqual(sorted(observed), list(range(count)))
        self.assertTrue(all(type(value) is int for value in observed))
