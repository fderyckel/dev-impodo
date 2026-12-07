"""Qualify creation of missing scoped records through the shared transfer engine."""

from dataclasses import replace
from itertools import product
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from impodo.application.transfer_execution_service import TransferExecutionService
from impodo.application.transfer_preflight_service import TransferPreflightService
from impodo.application.workspace.execution.reconciliation import ReconciliationService
from impodo.application.workspace.execution.service import ExecutionService
from impodo.domain.execution.models import ExecutionRowStatus, ExecutionRunStatus
from impodo.domain.execution.odoo_readback import ExternalIdBinding, ReadbackRecord
from impodo.domain.execution.odoo_scope import execution_api_scope
from impodo.domain.reconciliation import (
    ReconciliationRowStatus,
    ReconciliationRunStatus,
)
from impodo.domain.shared.access import LOCAL_ACTOR, CapabilityAuthorizationPolicy
from impodo.domain.shared.models import (
    FieldMetadata,
    LogicalReference,
    OdooWriteIdentity,
    TargetRecord,
)
from impodo.domain.workspace.errors import WorkspaceError
from tests.application.workspace.execution import (
    test_reconciliation as readback_support,
)
from tests.application.workspace.execution import test_service as execution_support
from tests.application.workspace.test_category_transfer_execution import (
    _approved_fixture,
    _compile,
    _CustomHierarchyFixture,
)
from tests.application.workspace.test_destination_matching import BINDING_HASH


def _native(value):
    if value is False or value is None:
        return None
    if isinstance(value, list):
        return value[0]
    return value


class _Target:
    """One controlled target state; each reader independently inspects its values."""

    def __init__(self, records):
        self.records = {
            (row.model, row.odoo_id): dict(row.values)
            for model_rows in records.records.values()
            for row in model_rows
        }
        self.external_ids = {}

    def find(self, model, domain):
        return tuple(
            identifier
            for (record_model, identifier), values in self.records.items()
            if record_model == model
            and all(
                operator == "=" and _native(values[field]) == _native(value)
                for field, operator, value in domain
            )
        )


class _Writer(execution_support._Executor):
    def __init__(self, snapshot, target, interruption):
        super().__init__(execution_api_scope(snapshot).semantic_hash, lookup_ids=())
        self.target_hash = snapshot.target_hash
        self.target = target
        self.interruption = interruption
        self.next_id = 900

    def find_ids_many(self, model, domains):
        self.bulk_lookups.append((model, tuple(domains)))
        return tuple(self.target.find(model, domain) for domain in domains)

    def load_create_rows(self, model, values, external_ids):
        if self.interruption == "before":
            self.interruption = None
            raise RuntimeError("interrupted root write")
        identifiers = super().load_create_rows(model, values, external_ids)
        for row, identifier, external_id in zip(
            values, identifiers, external_ids, strict=True
        ):
            observed = {}
            for field, value in row.items():
                if field.endswith("/.id"):
                    observed[field.removesuffix("/.id")] = int(value)
                elif field.endswith("/id"):
                    observed[field.removesuffix("/id")] = self.target.external_ids[
                        value
                    ].odoo_id
                elif field == "x_number":
                    observed[field] = int(value)
                else:
                    observed[field] = value or False
            self.target.records[(model, identifier)] = observed
            self.target.external_ids[external_id] = ExternalIdBinding(
                external_id, model, identifier
            )
        if self.interruption == "after":
            self.interruption = None
            raise RuntimeError("interrupted root write")
        return identifiers


class _Reader(readback_support._Reader):
    def __init__(self, snapshot, target):
        super().__init__(execution_api_scope(snapshot).semantic_hash)
        self.target_hash = snapshot.target_hash
        self.records = target.records
        self.external_ids = target.external_ids
        self.target = target

    def find_records(self, model, domain, fields):
        return tuple(
            ReadbackRecord(
                identifier,
                {field: self.records[(model, identifier)][field] for field in fields},
            )
            for identifier in self.target.find(model, domain)
        )


class HierarchyCreateTransferTests(TestCase):
    def _candidate(self, major, mode, optional_scope):
        fixture = _CustomHierarchyFixture(major, optional_scope=optional_scope)
        fixture.choices = tuple(
            replace(choice, destination_handling="reuse_or_create")
            if choice.dataset_id == fixture.category.dataset_id
            else choice
            for choice in fixture.choices
        )
        fixture.records = replace(
            fixture.records,
            records={
                **fixture.records.records,
                "x.node": tuple(
                    row
                    for row in fixture.records.records["x.node"]
                    if row.odoo_id not in {50, 51}
                ),
            },
        )
        fixture, match, package, report, records = _approved_fixture(mode, fixture)
        snapshot = _compile(fixture, match, package, report, records)
        return fixture, match, package, report, records, snapshot

    def test_missing_parent_child_and_unrelated_consumer_are_created_in_order_both_majors(
        self,
    ):
        for major, mode, optional_scope, interruption in product(
            (19, 20), ("LOCAL", "REMOTE"), (False, True), (None, "before", "after")
        ):
            with self.subTest(
                major=major,
                mode=mode,
                optional_scope=optional_scope,
                interruption=interruption,
            ):
                self._round_trip(major, mode, optional_scope, interruption)

    def _round_trip(self, major, mode, optional_scope, interruption):
        fixture, _match, _package, report, records, snapshot = self._candidate(
            major, mode, optional_scope
        )
        nodes = tuple(row for row in snapshot.rows if row.target_model == "x.node")
        self.assertEqual(sum(row.disposition == "UNCHANGED" for row in nodes), 3)
        root, child = (row for row in nodes if row.disposition == "CREATE")
        consumer = next(
            row for row in snapshot.rows if row.target_model == "x.document"
        )
        self.assertLess(root.schedule_component, child.schedule_component)
        self.assertLess(child.schedule_component, consumer.schedule_component)
        relation = next(item for item in child.fields if item.field == "x_parent")
        self.assertEqual(
            relation.value,
            LogicalReference(
                origin="incoming", key=root.source_identity, dataset=root.dataset
            ),
        )
        self.assertEqual(relation.dependency_strength, "hard")
        self.assertFalse(relation.defer_on_create)
        self.assertEqual(relation.dependency_row_ids, (root.row_id,))
        self.assertEqual(snapshot.target_odoo_version, f"{major}.0")

        target = _Target(records)
        before = dict(target.records)
        writer = _Writer(snapshot, target, interruption)
        scope = execution_api_scope(snapshot)
        write_identity = OdooWriteIdentity(
            target_hash=snapshot.target_hash,
            principal_hash=fixture.identity.principal_hash,
            permission_hash=fixture.identity.permission_hash,
            context_hash=fixture.identity.context_hash,
            readable_models=tuple(item.model for item in scope.models),
            writable_models=("x.document", "x.node"),
            observed_at=fixture.identity.observed_at,
        )
        journal = execution_support._Journal()
        execution = ExecutionService(
            SimpleNamespace(get=lambda _: fixture.workspace),
            SimpleNamespace(),
            journal,
            CapabilityAuthorizationPolicy(),
        )
        transfer = TransferExecutionService(Mock(), Mock(), Mock(), execution)
        authority = {
            "executor": writer,
            "actor": LOCAL_ACTOR,
            "read_identity": fixture.identity,
            "credential_binding_hash": BINDING_HASH,
            "write_identity": write_identity,
            "expected_preflight_hash": report.content_hash,
        }

        def load():
            return transfer.execute(
                fixture.workspace, snapshot, batch_rows=10, **authority
            )

        def verify(run, *, recovery=False):
            reconciliation = ReconciliationService(
                SimpleNamespace(execution_snapshot=lambda *args: snapshot),
                readback_support._Execution(run),
                readback_support._Results(),
                CapabilityAuthorizationPolicy(),
                database_admission=lambda *_: None,
            )
            method = (
                reconciliation.assess_recovery if recovery else reconciliation.reverify
            )
            return method(
                snapshot.workspace_id,
                expected_execution_run_id=run.run_id,
                reader=_Reader(snapshot, target),
                actor=LOCAL_ACTOR,
                write_identity=write_identity,
                write_credential_binding_hash=BINDING_HASH,
            )

        if interruption:
            with self.assertRaisesRegex(RuntimeError, "interrupted root write"):
                load()
            original = journal.run
            self.assertEqual(original.rows[0].status, ExecutionRowStatus.IN_FLIGHT)
            recovered = verify(original, recovery=True)
            completed = transfer.resume(
                fixture.workspace,
                snapshot,
                recovered,
                expected_execution_run_id=original.run_id,
                **authority,
            )
            self.assertEqual(completed.run_id, original.run_id)
        else:
            completed = load()
        self.assertEqual(completed.status, ExecutionRunStatus.COMPLETED)
        self.assertEqual(
            [item[0] for item in writer.loads], ["x.node", "x.node", "x.document"]
        )
        self.assertEqual(len(target.external_ids), 3)
        self.assertFalse(writer.updates)
        self.assertEqual(target.records[("x.node", 901)]["x_parent"], 900)
        self.assertEqual(target.records[("x.document", 902)]["x_node"], 901)
        for key, values in before.items():
            self.assertEqual(target.records[key], values)
        verified = verify(completed)
        self.assertEqual(verified.status, ReconciliationRunStatus.VERIFIED)
        self.assertTrue(
            all(
                item.status is ReconciliationRowStatus.VERIFIED
                for item in verified.rows
            )
        )
        fixture.records = replace(
            records,
            records={
                model: tuple(
                    TargetRecord(model, identifier, values)
                    for (record_model, identifier), values in target.records.items()
                    if model == record_model
                )
                for model in records.records
            },
        )
        repeated = fixture.check()
        self.assertTrue(repeated.ready)
        self.assertEqual(
            sum(item.destination_create_key_count for item in repeated.model_matches), 0
        )

    def test_tampered_create_identity_has_no_writer_authority(self):
        fixture, _match, _package, report, _records, snapshot = self._candidate(
            20, "REMOTE", True
        )
        child = next(
            row
            for row in snapshot.rows
            if row.target_model == "x.node"
            and row.business_scope[0] is not None
            and row.disposition == "CREATE"
        )
        changed = replace(
            child,
            fields=tuple(
                replace(intent, action="SET_NULL", value=None)
                if intent.field == "x_parent"
                else intent
                for intent in child.fields
            ),
        )
        tampered = replace(
            snapshot,
            rows=tuple(
                changed if row.row_id == child.row_id else row for row in snapshot.rows
            ),
        )
        execution, executor = Mock(), Mock()
        with self.assertRaisesRegex(WorkspaceError, "create fields no longer match"):
            TransferExecutionService(Mock(), Mock(), Mock(), execution).execute(
                fixture.workspace,
                tampered,
                expected_preflight_hash=report.content_hash,
                executor=executor,
                actor=LOCAL_ACTOR,
                batch_rows=10,
                read_identity=fixture.identity,
                credential_binding_hash=BINDING_HASH,
                write_identity=Mock(),
            )
        execution.execute_transfer.assert_not_called()
        self.assertEqual(executor.mock_calls, [])

    def test_missing_hierarchy_create_requires_reviewed_required_values_and_complete_population(
        self,
    ):
        for major in (19, 20):
            with self.subTest(major=major):
                fixture, _match, _package, _report, _records, _snapshot = (
                    self._candidate(major, "REMOTE", True)
                )
                target = fixture.metadata.models["x.node"]
                target = replace(
                    target,
                    fields={
                        **target.fields,
                        "x_required": FieldMetadata(
                            "x_required", "char", "Required", required=True
                        ),
                    },
                )
                fixture.metadata = replace(
                    fixture.metadata,
                    models={**fixture.metadata.models, "x.node": target},
                )
                match = fixture.check()
                nodes = next(
                    item for item in match.model_matches if item.model == "x.node"
                )
                self.assertEqual(nodes.unresolved_create_fields, ("x_required",))
                self.assertIn(
                    "DESTINATION_CREATE_FIELDS_UNRESOLVED", nodes.write_blocking_reasons
                )
                with self.assertRaisesRegex(
                    WorkspaceError, "Putting scoped matching issues aside"
                ):
                    fixture.check(
                        excluded_source_rows={fixture.category.dataset_id: (1,)}
                    )

    def test_freshly_created_ancestor_invalidates_the_approved_create_population(self):
        for major in (19, 20):
            with self.subTest(major=major):
                fixture, approved, package, _report, records, _snapshot = (
                    self._candidate(major, "REMOTE", True)
                )
                fixture.records = replace(
                    records,
                    records={
                        **records.records,
                        "x.node": (
                            *records.records["x.node"],
                            TargetRecord(
                                "x.node",
                                863,
                                {
                                    "x_label": "All",
                                    "x_number": 1,
                                    "x_parent": False,
                                    "x_boundary": False,
                                },
                            ),
                        ),
                    },
                )
                fresh = fixture.check()
                report = TransferPreflightService().build(
                    fixture.workspace,
                    package,
                    fixture.workspace.transfer_review_approval,
                    approved,
                    fresh,
                    recorded_by=LOCAL_ACTOR.identity,
                )
                self.assertFalse(report.ready)
                node_result = next(
                    item for item in report.datasets if item.model == "x.node"
                )
                self.assertIn(
                    "DESTINATION_RECORD_CLASSIFICATION_DRIFT", node_result.blocker_codes
                )
