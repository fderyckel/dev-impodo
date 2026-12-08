"""Qualify a mixed hierarchy through the shared scalar/update/create engine."""

from dataclasses import replace
from itertools import product
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from impodo.application.transfer_execution_service import TransferExecutionService
from impodo.application.transfer_order_service import TransferOrderService
from impodo.application.transfer_preflight_service import TransferPreflightService
from impodo.application.transfer_review_service import TransferReviewService
from impodo.application.workspace.execution.reconciliation import ReconciliationService
from impodo.application.workspace.execution.service import ExecutionService
from impodo.domain.execution.models import ExecutionRowStatus, ExecutionRunStatus
from impodo.domain.execution.odoo_scope import execution_api_scope
from impodo.domain.execution_snapshot import FieldIntent
from impodo.domain.odoo_provenance import OdooRelationshipOriginColumn
from impodo.domain.reconciliation import ReconciliationRunStatus
from impodo.domain.shared.access import LOCAL_ACTOR, CapabilityAuthorizationPolicy
from impodo.domain.shared.models import (
    BusinessReference,
    FieldMetadata,
    LogicalReference,
    OdooWriteIdentity,
    TargetRecord,
)
from impodo.domain.workspace.destination_matching import (
    DESTINATION_HIERARCHY_UPSERT_HANDLING,
    DestinationMatchPlan,
)
from impodo.domain.workspace.errors import WorkspaceError
from impodo.domain.workspace.transfer_review import (
    TRANSFER_HIERARCHY_UPSERT_POLICY,
    TransferReviewPackage,
)
from tests.application.workspace.execution import (
    test_reconciliation as readback_support,
)
from tests.application.workspace.execution import test_service as execution_support
from tests.application.workspace.test_category_transfer_execution import (
    _approved_fixture,
    _compile,
)
from tests.application.workspace.test_destination_matching import BINDING_HASH
from tests.application.workspace.test_hierarchy_create_transfer import (
    _Reader,
    _Target,
    _Writer,
)
from tests.application.workspace.test_hierarchy_update_transfer import (
    _HierarchyUpdates,
    _PopulatedHierarchy,
)


class _MixedHierarchy(_HierarchyUpdates):
    """An existing root owns a missing child, and another missing root owns a child."""

    def __init__(self, major, optional_scope):
        super().__init__(major, optional_scope=optional_scope)
        self.choices = tuple(
            replace(choice, destination_handling=DESTINATION_HIERARCHY_UPSERT_HANDLING)
            if choice.dataset_id == self.category.dataset_id
            else choice
            for choice in self.choices
        )
        # An optional, intentionally different link on an existing record is
        # captured as evidence but must not be changed by this policy.
        self.schema = replace(
            self.schema,
            models=tuple(
                replace(
                    model,
                    fields=(
                        *model.fields,
                        replace(
                            model.fields[2],
                            name="x_tag",
                            label="Tag",
                        ),
                    ),
                )
                if model.name == "x.node"
                else model
                for model in self.schema.models
            ),
        )
        model = self.metadata.models["x.node"]
        self.metadata = replace(
            self.metadata,
            models={
                **self.metadata.models,
                "x.node": replace(
                    model,
                    fields={
                        **model.fields,
                        "x_tag": replace(
                            model.fields["x_parent"], name="x_tag", label="Tag"
                        ),
                    },
                ),
            },
        )
        dataset = self.category.dataset_id
        batch = self.origins[dataset][0]
        self.origins[dataset] = (
            replace(
                batch,
                relationships=(
                    *batch.relationships,
                    OdooRelationshipOriginColumn(
                        "x_tag", "many2one", "x.node", ((), (), (11,), (), ())
                    ),
                ),
            ),
        )
        self.records = replace(
            self.records,
            records={
                **self.records.records,
                "x.node": tuple(
                    replace(
                        row,
                        values={
                            **row.values,
                            "x_tag": 54 if row.odoo_id == 52 else False,
                        },
                    )
                    for row in self.records.records["x.node"]
                    if row.odoo_id not in {50, 51, 53}
                ),
            },
        )


class _MixedWriter(_Writer):
    """Interrupt exactly either a native create or a native update once."""

    def __init__(self, snapshot, target, interruption):
        super().__init__(snapshot, target, None)
        self.cut = interruption

    def load_create_rows(self, model, values, external_ids):
        if model == "x.node" and self.cut in {"create-before", "create-after"}:
            self.interruption = self.cut.removeprefix("create-")
            self.cut = None
        return super().load_create_rows(model, values, external_ids)

    def update_row(self, model, record_id, values):
        if self.cut == "update-before":
            self.cut = None
            raise RuntimeError("interrupted mixed update")
        super().update_row(model, record_id, values)
        self.target.records[(model, record_id)].update(values)
        if self.cut == "update-after":
            self.cut = None
            raise RuntimeError("interrupted mixed update")


class MixedHierarchyTransferTests(TestCase):
    def _candidate(self, major, mode, optional_scope):
        fixture, match, package, report, records = _approved_fixture(
            mode, _MixedHierarchy(major, optional_scope)
        )
        return (
            fixture,
            match,
            package,
            report,
            records,
            _compile(fixture, match, package, report, records),
        )

    def test_creates_and_updates_preserve_identity_and_recover_both_majors(self):
        for major, mode, optional_scope, interruption in product(
            (19, 20),
            ("LOCAL", "REMOTE"),
            (False, True),
            (None, "create-before", "create-after", "update-before", "update-after"),
        ):
            with self.subTest(
                major=major,
                mode=mode,
                optional_scope=optional_scope,
                interruption=interruption,
            ):
                self._round_trip(major, mode, optional_scope, interruption)

    def _round_trip(self, major, mode, optional_scope, interruption):
        fixture, match, package, report, records, snapshot = self._candidate(
            major, mode, optional_scope
        )
        reviewed = next(item for item in package.datasets if item.model == "x.node")
        self.assertTrue(reviewed.hierarchy_update_or_create)
        self.assertEqual(reviewed.model_policy, TRANSFER_HIERARCHY_UPSERT_POLICY)
        self.assertEqual(reviewed.destination_existing_record_count, 2)
        self.assertEqual(reviewed.destination_create_record_count, 3)
        self.assertEqual(reviewed.hierarchy_update_scalar_fields, ("x_notes",))
        self.assertEqual(DestinationMatchPlan.from_json(match.to_json()), match)
        self.assertEqual(TransferReviewPackage.from_json(package.to_json()), package)
        nodes = {
            row.source_row: row for row in snapshot.rows if row.target_model == "x.node"
        }
        self.assertEqual(
            {number for number, row in nodes.items() if row.disposition == "UPDATE"},
            {3, 5},
        )
        for number in (3, 5):
            self.assertEqual(
                nodes[number].fields,
                (FieldIntent("x_notes", "SET_VALUE", f"Review {number}"),),
            )
        for number in (1, 2, 4):
            self.assertEqual(nodes[number].disposition, "CREATE")
            expected = {"x_label", "x_number", "x_notes", "x_parent"}
            if optional_scope:
                expected.add("x_boundary")
            self.assertEqual(
                {intent.field for intent in nodes[number].fields}, expected
            )
        missing_parent = next(
            item for item in nodes[2].fields if item.field == "x_parent"
        )
        existing_parent = next(
            item for item in nodes[4].fields if item.field == "x_parent"
        )
        self.assertEqual(
            missing_parent.value,
            LogicalReference(
                origin="incoming",
                key=nodes[1].source_identity,
                dataset=nodes[1].dataset,
            ),
        )
        self.assertLess(nodes[1].schedule_component, nodes[2].schedule_component)
        self.assertEqual(missing_parent.dependency_row_ids, (nodes[1].row_id,))
        self.assertIsInstance(existing_parent.value, BusinessReference)
        self.assertEqual(
            existing_parent.target_binding_hashes, (nodes[3].target_binding_hash,)
        )
        self.assertFalse(existing_parent.dependency_row_ids)
        target = _Target(records)
        before = {key: dict(value) for key, value in target.records.items()}
        writer = _MixedWriter(snapshot, target, interruption)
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
            service = ReconciliationService(
                SimpleNamespace(execution_snapshot=lambda *args: snapshot),
                readback_support._Execution(run),
                readback_support._Results(),
                CapabilityAuthorizationPolicy(),
                database_admission=lambda *_: None,
            )
            method = service.assess_recovery if recovery else service.reverify
            return method(
                snapshot.workspace_id,
                expected_execution_run_id=run.run_id,
                reader=_Reader(snapshot, target),
                actor=LOCAL_ACTOR,
                write_identity=write_identity,
                write_credential_binding_hash=BINDING_HASH,
            )

        if interruption:
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                load()
            original = journal.run
            self.assertTrue(
                any(row.status is ExecutionRowStatus.IN_FLIGHT for row in original.rows)
            )
            completed = transfer.resume(
                fixture.workspace,
                snapshot,
                verify(original, recovery=True),
                expected_execution_run_id=original.run_id,
                **authority,
            )
            self.assertEqual(completed.run_id, original.run_id)
        else:
            completed = load()
        self.assertEqual(completed.status, ExecutionRunStatus.COMPLETED)
        self.assertEqual(len(target.external_ids), 4)
        for number, identifier in ((3, 52), (5, 54)):
            self.assertEqual(
                target.records[("x.node", identifier)],
                {**before[("x.node", identifier)], "x_notes": f"Review {number}"},
            )
        for model, _identifier, values in writer.updates:
            if model == "x.node":
                self.assertEqual(set(values), {"x_notes"})
        created_ids = {
            row.source_row: row.odoo_id
            for row in completed.rows
            if row.target_model == "x.node" and row.operation == "CREATE"
        }
        self.assertEqual(set(created_ids), {1, 2, 4})
        self.assertEqual(
            target.records[("x.node", created_ids[2])]["x_parent"], created_ids[1]
        )
        self.assertEqual(target.records[("x.node", created_ids[4])]["x_parent"], 52)
        self.assertEqual(verify(completed).status, ReconciliationRunStatus.VERIFIED)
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
        repeat = fixture.check()
        self.assertTrue(repeat.ready)
        self.assertEqual(
            sum(item.destination_create_key_count for item in repeat.model_matches), 0
        )
        review = next(item for item in repeat.model_matches if item.model == "x.node")
        self.assertEqual(review.compatible_fields, ("x_notes",))
        self.assertTrue(review.hierarchy_update_or_create)
        # Rebuild and stage the repeat policy: no create and no existing identity/link writes.
        fixture, repeat, package, report, records = _approved_fixture(mode, fixture)
        repeated_snapshot = _compile(fixture, repeat, package, report, records)
        self.assertFalse(
            any(row.disposition == "CREATE" for row in repeated_snapshot.rows)
        )
        self.assertTrue(
            all(
                tuple(intent.field for intent in row.fields) == ("x_notes",)
                for row in repeated_snapshot.rows
                if row.target_model == "x.node"
            )
        )

    def test_populated_scope_or_unqualified_policy_stays_blocked(self):
        for major in (19, 20):
            fixture = _MixedHierarchy(major, optional_scope=True)
            with (
                self.subTest(major=major),
                self.assertRaisesRegex(WorkspaceError, "ordinary transfer"),
            ):
                fixture.check(
                    allow_hierarchy_updates=False,
                    reader=Mock(side_effect=AssertionError("Unexpected Odoo read")),
                )
            populated = _PopulatedHierarchy(major)
            populated.choices = tuple(
                replace(
                    choice, destination_handling=DESTINATION_HIERARCHY_UPSERT_HANDLING
                )
                if choice.dataset_id == populated.category.dataset_id
                else choice
                for choice in populated.choices
            )
            with (
                self.subTest(major=major),
                self.assertRaisesRegex(WorkspaceError, "already exist"),
            ):
                populated.check(
                    reader=Mock(side_effect=AssertionError("Unexpected Odoo read"))
                )

    def test_matching_has_no_added_source_or_remote_reads(self):
        for major in (19, 20):
            fixture = _MixedHierarchy(major, optional_scope=True)
            reused = tuple(
                replace(choice, destination_handling="reuse_or_create")
                if choice.dataset_id == fixture.category.dataset_id
                else choice
                for choice in fixture.choices
            )

            def check(fixture, choices):
                fixture.requests.clear()
                with (
                    patch.object(
                        fixture.source_values,
                        "source_condition_rows",
                        wraps=fixture.source_values.source_condition_rows,
                    ) as conditions,
                    patch.object(
                        fixture.source_values,
                        "source_identity_counts",
                        wraps=fixture.source_values.source_identity_counts,
                    ) as counts,
                    patch.object(
                        fixture.source_values,
                        "source_key_rows",
                        wraps=fixture.source_values.source_key_rows,
                    ) as rows,
                    patch.object(
                        fixture.source_values,
                        "source_key_tuples",
                        wraps=fixture.source_values.source_key_tuples,
                    ) as tuples,
                ):
                    self.assertTrue(fixture.check(choices=choices).ready)
                    return tuple(fixture.requests), tuple(
                        method.call_args_list
                        for method in (conditions, counts, rows, tuples)
                    )

            with self.subTest(major=major):
                self.assertEqual(
                    check(fixture, reused), check(fixture, fixture.choices)
                )

    def test_tampered_mixed_update_cannot_write_identity_or_relationship(self):
        fixture, _match, _package, report, _records, snapshot = self._candidate(
            20, "LOCAL", True
        )
        for field in ("x_label", "x_number", "x_parent", "x_boundary", "x_tag"):
            changed = replace(
                snapshot,
                rows=tuple(
                    replace(row, fields=(*row.fields, FieldIntent(field, "SET_NULL")))
                    if row.target_model == "x.node" and row.disposition == "UPDATE"
                    else row
                    for row in snapshot.rows
                ),
            )
            execution, executor = Mock(), Mock()
            with (
                self.subTest(field=field),
                self.assertRaisesRegex(WorkspaceError, "exact reviewed scalar changes"),
            ):
                TransferExecutionService(Mock(), Mock(), Mock(), execution).execute(
                    fixture.workspace,
                    changed,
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

    def test_explicit_review_policy_cannot_be_switched_without_fresh_matching(self):
        fixture = _MixedHierarchy(20, optional_scope=True)
        checked = fixture.check()
        matched = replace(fixture.workspace, destination_match_plan=checked)
        order = TransferOrderService().build(
            matched, checked, recorded_by="Data manager"
        )
        ordered = replace(matched, transfer_order_plan=order)
        with self.assertRaisesRegex(WorkspaceError, "explicitly checked"):
            TransferReviewService().build(
                ordered,
                checked,
                order,
                run_id="test",
                data_version_id=fixture.selection.data_version_id,
                built_by=LOCAL_ACTOR.identity,
                model_policies={"x.node": "upsert"},
            )

    def test_changed_create_population_blocks_fresh_preflight(self):
        fixture, match, package, _report, _records, _snapshot = self._candidate(
            19, "REMOTE", False
        )
        fixture.records = replace(
            fixture.records,
            records={
                **fixture.records.records,
                "x.node": (
                    *fixture.records.records["x.node"],
                    TargetRecord(
                        "x.node",
                        500,
                        {
                            "x_label": "All",
                            "x_number": 1,
                            "x_parent": False,
                            "x_notes": "Old",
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
            match,
            fresh,
            recorded_by=LOCAL_ACTOR.identity,
        )
        self.assertFalse(report.ready)

    def test_required_destination_default_is_create_only(self):
        for major in (19, 20):
            with self.subTest(major=major):
                fixture = _MixedHierarchy(major, optional_scope=True)
                model = fixture.metadata.models["x.node"]
                fixture.metadata = replace(
                    fixture.metadata,
                    models={
                        **fixture.metadata.models,
                        "x.node": replace(
                            model,
                            fields={
                                **model.fields,
                                "x_enabled": FieldMetadata(
                                    "x_enabled",
                                    "boolean",
                                    "Enabled",
                                    required=True,
                                    company_dependent=False,
                                ),
                            },
                        ),
                    },
                    create_defaults={"x.node": {"x_enabled": False}},
                )
                fixture, match, package, report, records = _approved_fixture(
                    "LOCAL", fixture
                )
                reviewed = next(
                    item for item in package.datasets if item.model == "x.node"
                )
                self.assertEqual(
                    reviewed.create_field_providers, (("x_enabled", "odoo_default"),)
                )
                snapshot = _compile(fixture, match, package, report, records)
                for row in snapshot.rows:
                    if row.target_model == "x.node" and row.disposition == "CREATE":
                        expectation = next(
                            intent
                            for intent in row.fields
                            if intent.field == "x_enabled"
                        )
                        self.assertEqual(expectation.action, "EXPECT_PROTECTED")
                        self.assertTrue(expectation.protected_value_hash)
                    elif row.target_model == "x.node" and row.disposition == "UPDATE":
                        self.assertEqual(
                            tuple(intent.field for intent in row.fields), ("x_notes",)
                        )
