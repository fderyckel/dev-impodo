"""Qualify scoped scalar-only updates of existing arbitrary hierarchy nodes."""

from dataclasses import replace
from itertools import product
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

from impodo.application.transfer_execution_service import TransferExecutionService
from impodo.application.transfer_preflight_service import TransferPreflightService
from impodo.application.workspace.execution.reconciliation import ReconciliationService
from impodo.application.workspace.execution.service import ExecutionService
from impodo.domain.execution.models import ExecutionRowStatus, ExecutionRunStatus
from impodo.domain.execution.odoo_scope import execution_api_scope
from impodo.domain.execution_snapshot import FieldIntent
from impodo.domain.mapping.contracts import ValueMapping
from impodo.domain.odoo_provenance import OdooOriginBatch
from impodo.domain.preparation.source import SourceRow
from impodo.domain.reconciliation import ReconciliationRunStatus
from impodo.domain.shared.access import LOCAL_ACTOR, CapabilityAuthorizationPolicy
from impodo.domain.shared.models import FieldMetadata, OdooWriteIdentity, TargetRecord
from impodo.domain.workspace.contracts import SourceDatasetColumn
from impodo.domain.workspace.destination_matching import DestinationMatchPlan
from impodo.domain.workspace.errors import WorkspaceError
from impodo.domain.workspace.transfer_review import TransferReviewPackage
from tests.application.workspace.execution import (
    test_reconciliation as readback_support,
)
from tests.application.workspace.execution import test_service as execution_support
from tests.application.workspace.test_category_transfer_execution import (
    _approved_fixture,
    _compile,
    _CustomHierarchyFixture,
)
from tests.application.workspace.test_category_transfer_identity import (
    SharedCategoryTransferFixture,
)
from tests.application.workspace.test_destination_matching import BINDING_HASH
from tests.application.workspace.test_hierarchy_create_transfer import (
    _Reader,
    _Target,
    _Writer,
)


class _HierarchyUpdates(_CustomHierarchyFixture):
    """Three compound-key groups include two identically named child records."""

    def __init__(self, major, optional_scope):
        super().__init__(major, optional_scope=optional_scope)
        field = "x_notes"
        self.category = replace(
            self.category,
            columns=(
                *self.category.columns,
                SourceDatasetColumn(3, field, "node-notes", "TEXT"),
            ),
        )
        dataset_id = self.category.dataset_id
        self.selection = replace(
            self.selection,
            datasets=tuple(
                self.category if item.dataset_id == dataset_id else item
                for item in self.selection.datasets
            ),
        )
        self.schema = replace(
            self.schema,
            models=tuple(
                replace(
                    model,
                    fields=(
                        *model.fields,
                        replace(model.fields[0], name=field, label="Notes"),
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
                        field: replace(
                            model.fields["x_label"], name=field, label="Notes"
                        ),
                    },
                ),
            },
        )
        self.rows[dataset_id] = tuple(
            SourceRow(row.number, {**row.values, field: f"Review {row.number}"})
            for row in self.rows[dataset_id]
        )
        self.records = replace(
            self.records,
            records={
                **self.records.records,
                "x.node": tuple(
                    replace(row, values={**row.values, field: "Old"})
                    for row in self.records.records["x.node"]
                ),
            },
        )
        self.choices = tuple(
            replace(choice, destination_handling="update_existing_hierarchy")
            if choice.dataset_id == dataset_id
            else choice
            for choice in self.choices
        )

    def check(self, **kwargs):
        kwargs.setdefault("allow_hierarchy_updates", True)
        return super().check(**kwargs)


class _UpdateWriter(_Writer):
    """Controlled existing writes and independent recovery share one target."""

    def load_create_rows(self, model, values, external_ids):
        interruption = self.interruption
        self.interruption = None
        try:
            return super().load_create_rows(model, values, external_ids)
        finally:
            self.interruption = interruption

    def update_row(self, model, record_id, values):
        if self.interruption == "before":
            self.interruption = None
            raise RuntimeError("interrupted existing update")
        super().update_row(model, record_id, values)
        self.target.records[(model, record_id)].update(values)
        if self.interruption == "after":
            self.interruption = None
            raise RuntimeError("interrupted existing update")


class _PopulatedHierarchy(_HierarchyUpdates):
    """Two regions have identical roots and child keys but different ancestry."""

    def __init__(self, major):
        super().__init__(major, optional_scope=True)
        region = self.company.dataset_id
        self.company = replace(self.company, row_count=2)
        self.selection = replace(
            self.selection, datasets=(self.product, self.category, self.company),
        )
        self.rows[region] = (
            SourceRow(1, {"x_title": "North"}), SourceRow(2, {"x_title": "South"}),
        )
        self.source_values.rows[region, ("region-title",)] = (("North",), ("South",))
        self.source_values.values[region, "region-title"] = (
            {"value": "North", "count": 1}, {"value": "South", "count": 1},
        )
        self.origins[region] = (
            OdooOriginBatch(
                first_row_ordinal=1, odoo_ids=(8, 9), write_dates=(self.now,) * 2,
            ),
        )
        node = self.category.dataset_id
        batch = self.origins[node][0]
        self.origins[node] = (
            replace(batch, relationships=tuple(
                replace(column, values=((8,), (8,), (9,), (9,), (8,)))
                if column.field_name == "x_boundary" else column
                for column in batch.relationships
            )),
        )
        self.rows[node] = tuple(
            replace(row, values={**row.values, "x_label": "All"})
            if row.number == 3 else row for row in self.rows[node]
        )
        self.source_values.rows[node, ("node-label", "node-number")] = tuple(
            (row.values["x_label"], row.values["x_number"]) for row in self.rows[node]
        )
        self.records = replace(
            self.records, records={
                **self.records.records,
                "x.region": (
                    TargetRecord("x.region", 801, {"x_title": "North"}),
                    TargetRecord("x.region", 802, {"x_title": "South"}),
                ),
                "x.node": tuple(
                    replace(row, values={
                        **row.values, "x_boundary": boundary,
                        **({"x_label": "All"} if row.odoo_id == 52 else {}),
                    })
                    for row, boundary in zip(
                        self.records.records["x.node"], (801, 801, 802, 802, 801), strict=True,
                    )
                ),
            },
            requested_fields={**self.records.requested_fields, "x.region": ("x_title",)},
        )

    def check(self, **kwargs):
        kwargs.setdefault("allow_populated_hierarchy_scope", True)
        return super().check(**kwargs)


class HierarchyUpdateTransferTests(TestCase):
    def test_all_unique_existing_hierarchy_values_are_updated_without_identity_writes(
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

    def test_populated_external_scopes_keep_identical_paths_separate_and_update_values(self):
        for major, mode, interruption in product(
            (19, 20), ("LOCAL", "REMOTE"), (None, "before", "after"),
        ):
            with self.subTest(major=major, mode=mode, interruption=interruption):
                fixture = _PopulatedHierarchy(major)
                self._round_trip(major, mode, True, interruption, fixture=fixture)

    def test_populated_external_scope_reference_rows_remain_unchanged(self):
        for major, mode in product((19, 20), ("LOCAL", "REMOTE")):
            with self.subTest(major=major, mode=mode):
                fixture = _PopulatedHierarchy(major)
                fixture.choices = tuple(
                    replace(choice, destination_handling="reuse_only")
                    if choice.dataset_id == fixture.category.dataset_id else choice
                    for choice in fixture.choices
                )
                with patch.object(
                    fixture.source_values, "source_key_tuples",
                    wraps=fixture.source_values.source_key_tuples,
                ) as reads:
                    fixture, match, package, report, records = _approved_fixture(mode, fixture)
                self.assertEqual(sum(
                    call.args[1] == fixture.company.dataset_id for call in reads.call_args_list
                ), 1)
                self.assertEqual(len(fixture.requests), 1)
                _, requests = fixture.requests[0]
                hierarchy_requests = [request for request in requests if request.model == "x.node"]
                self.assertEqual(len(hierarchy_requests), 1)
                domain = hierarchy_requests[0].domain
                self.assertIn(("x_boundary.x_title", "=", "North"), domain)
                self.assertIn(("x_boundary.x_title", "=", "South"), domain)
                self.assertIn(("x_parent.x_boundary.x_title", "=", "North"), domain)
                self.assertIn(("x_parent.x_boundary.x_title", "=", "South"), domain)
                snapshot = _compile(fixture, match, package, report, records)
                nodes = tuple(row for row in snapshot.rows if row.target_model == "x.node")
                self.assertEqual(len({row.source_identity for row in nodes}), len(nodes))
                self.assertTrue(all(row.disposition == "UNCHANGED" and not row.fields for row in nodes))
                self.assertFalse(execution_api_scope(snapshot).write_fields("x.node"))
                self.assertFalse(execution_api_scope(snapshot).write_fields("x.region"))
                self.assertEqual(nodes[0].business_scope[1].key, ("North",))
                self.assertEqual(nodes[2].business_scope[1].key, ("South",))

    def test_populated_external_scope_rejects_unqualified_policies_before_odoo(self):
        for major in (19, 20):
            for problem in ("opt-in", "create", "mixed", "alias"):
                with self.subTest(major=major, problem=problem):
                    fixture = _PopulatedHierarchy(major)
                    kwargs = {"reader": Mock(side_effect=AssertionError("Unexpected Odoo read"))}
                    if problem == "opt-in":
                        kwargs["allow_populated_hierarchy_scope"] = False
                        expected = "required to be blank"
                    elif problem == "create":
                        fixture.choices = tuple(
                            replace(choice, destination_handling="reuse_or_create")
                            if choice.dataset_id == fixture.category.dataset_id else choice
                            for choice in fixture.choices
                        )
                        expected = "already exist"
                    elif problem == "mixed":
                        batch = fixture.origins[fixture.category.dataset_id][0]
                        fixture.origins[fixture.category.dataset_id] = (
                            replace(batch, relationships=tuple(
                                replace(column, values=((), *column.values[1:]))
                                if column.field_name == "x_boundary" else column
                                for column in batch.relationships
                            )),
                        )
                        expected = "scope is blank"
                    else:
                        fixture.choices = tuple(
                            replace(choice, identity_aliases=(ValueMapping("North", "Other"),))
                            if choice.dataset_id == fixture.company.dataset_id else choice
                            for choice in fixture.choices
                        )
                        expected = "without identity aliases"
                    with self.assertRaisesRegex(WorkspaceError, expected):
                        fixture.check(**kwargs)

    def test_saved_populated_reference_scope_reuses_provider_projection_and_grouped_reads(self):
        for major in (19, 20):
            with self.subTest(major=major):
                fixture = _PopulatedHierarchy(major)
                fixture.workspace = replace(fixture.workspace, saved_restore_generation_id=str(uuid4()))
                fixture.source_values.rows[fixture.product.dataset_id, ("document-code",)] = (("P001",),)
                choices = tuple(replace(choice, destination_handling="reference_only") for choice in fixture.choices)
                with patch.object(
                    fixture.source_values, "source_key_tuples",
                    wraps=fixture.source_values.source_key_tuples,
                ) as reads:
                    match = fixture.check(choices=choices, restore_plans={})
                self.assertTrue(match.ready)
                self.assertEqual(sum(
                    call.args[1] == fixture.company.dataset_id for call in reads.call_args_list
                ), 1)
                self.assertEqual(len(fixture.requests), 1)
                nodes = next(item for item in match.model_matches if item.dataset_id == fixture.category.dataset_id)
                self.assertEqual(nodes.destination_existing_key_count, fixture.category.row_count)
                self.assertEqual(nodes.destination_create_key_count, 0)

    def test_saved_populated_external_scope_requires_reference_only_authority(self):
        for major, problem in product((19, 20), ("opt-in", "owner-policy", "provider-policy", "alias", "mixed")):
            with self.subTest(major=major, problem=problem):
                fixture = _PopulatedHierarchy(major)
                fixture.workspace = replace(fixture.workspace, saved_restore_generation_id=str(uuid4()))
                fixture.source_values.rows[fixture.product.dataset_id, ("document-code",)] = (("P001",),)
                fixture.choices = tuple(
                    replace(choice, destination_handling="reference_only")
                    for choice in fixture.choices
                )
                kwargs = {
                    "reader": Mock(side_effect=AssertionError("Unexpected Odoo read")),
                    "restore_plans": {},
                }
                expected = "required to be blank"
                if problem == "opt-in":
                    kwargs["allow_populated_hierarchy_scope"] = False
                elif problem in {"owner-policy", "provider-policy"}:
                    dataset_id = fixture.category.dataset_id if problem == "owner-policy" else fixture.company.dataset_id
                    fixture.choices = tuple(
                        replace(choice, destination_handling="reuse_only")
                        if choice.dataset_id == dataset_id else choice
                        for choice in fixture.choices
                    )
                elif problem == "alias":
                    fixture.choices = tuple(
                        replace(choice, identity_aliases=(ValueMapping("North", "Other"),))
                        if choice.dataset_id == fixture.company.dataset_id else choice
                        for choice in fixture.choices
                    )
                    expected = "without identity aliases"
                else:
                    batch = fixture.origins[fixture.category.dataset_id][0]
                    fixture.origins[fixture.category.dataset_id] = (
                        replace(batch, relationships=tuple(
                            replace(column, values=((), *column.values[1:]))
                            if column.field_name == "x_boundary" else column
                            for column in batch.relationships
                        )),
                    )
                    expected = "scope is blank"
                with self.assertRaisesRegex(WorkspaceError, expected):
                    fixture.check(**kwargs)

    def test_saved_governed_blank_scope_cannot_be_widened(self):
        fixture = SharedCategoryTransferFixture()
        fixture.workspace = replace(fixture.workspace, saved_restore_generation_id=str(uuid4()))
        fixture.source_values.rows[fixture.product.dataset_id, ("product-code",)] = (("P001",),)
        fixture.choices = tuple(
            replace(choice, destination_handling="reference_only")
            for choice in fixture.choices
        )
        batch = fixture.origins[fixture.category.dataset_id][0]
        fixture.origins[fixture.category.dataset_id] = (
            replace(batch, relationships=tuple(
                replace(column, values=((8,),) * 5)
                if column.field_name == "company_id" else column
                for column in batch.relationships
            )),
        )
        with self.assertRaisesRegex(WorkspaceError, "required to be blank"):
            fixture.check(
                restore_plans={}, allow_populated_hierarchy_scope=True,
                reader=Mock(side_effect=AssertionError("Native blank scope must fail before Odoo")),
            )

    def test_populated_external_scope_requires_unique_provider_and_exact_destination_scope(self):
        for major in (19, 20):
            for problem in ("missing", "ambiguous", "wrong-scope", "scope-capability"):
                with self.subTest(major=major, problem=problem):
                    fixture = _PopulatedHierarchy(major)
                    regions = fixture.records.records["x.region"]
                    nodes = fixture.records.records["x.node"]
                    expected = "exactly one existing"
                    if problem == "missing":
                        regions = regions[1:]
                    elif problem == "ambiguous":
                        regions = (*regions, replace(regions[0], odoo_id=899))
                    elif problem == "wrong-scope":
                        nodes = (replace(nodes[0], values={**nodes[0].values, "x_boundary": 802}), *nodes[1:])
                        expected = "outside the reviewed hierarchy"
                    else:
                        model = fixture.metadata.models["x.region"]
                        fixture.metadata = replace(fixture.metadata, models={
                            **fixture.metadata.models, "x.region": replace(model, fields={
                                "x_title": replace(model.fields["x_title"], searchable=False),
                            }),
                        })
                        expected = "scope key capability changed"
                    fixture.records = replace(fixture.records, records={
                        **fixture.records.records, "x.region": regions, "x.node": nodes,
                    })
                    with self.assertRaisesRegex(WorkspaceError, expected):
                        fixture.check()

    def test_native_governed_blank_scope_cannot_be_widened_by_ordinary_authority(self):
        fixture = SharedCategoryTransferFixture()
        batch = fixture.origins[fixture.category.dataset_id][0]
        fixture.origins[fixture.category.dataset_id] = (
            replace(batch, relationships=tuple(
                replace(column, values=((8,),) * 5)
                if column.field_name == "company_id" else column
                for column in batch.relationships
            )),
        )
        with self.assertRaisesRegex(WorkspaceError, "required to be blank"):
            fixture.check(allow_populated_hierarchy_scope=True, reader=Mock(
                side_effect=AssertionError("Native blank scope must fail before Odoo"),
            ))

    def test_replaced_external_provider_target_binding_blocks_fresh_preflight(self):
        for major in (19, 20):
            with self.subTest(major=major):
                fixture, approved, package, _report, records = _approved_fixture(
                    fixture=_PopulatedHierarchy(major),
                )
                fixture.records = replace(records, records={
                    **records.records,
                    "x.region": tuple(
                        replace(row, odoo_id=899) if row.odoo_id == 801 else row
                        for row in records.records["x.region"]
                    ),
                    "x.node": tuple(
                        replace(row, values={**row.values, "x_boundary": 899})
                        if row.values["x_boundary"] == 801 else row
                        for row in records.records["x.node"]
                    ),
                })
                fresh = fixture.check()
                self.assertTrue(fresh.ready)
                report = TransferPreflightService().build(
                    fixture.workspace, package, fixture.workspace.transfer_review_approval,
                    approved, fresh, recorded_by=LOCAL_ACTOR.identity,
                )
                self.assertFalse(report.ready)

    def _round_trip(self, major, mode, optional_scope, interruption, *, fixture=None):
        fixture = fixture if fixture is not None else _HierarchyUpdates(major, optional_scope)
        fixture, match, package, report, records = _approved_fixture(
            mode, fixture
        )
        reviewed = next(item for item in package.datasets if item.model == "x.node")
        self.assertTrue(reviewed.hierarchy_update_only)
        self.assertEqual(DestinationMatchPlan.from_json(match.to_json()), match)
        self.assertEqual(TransferReviewPackage.from_json(package.to_json()), package)
        self.assertEqual(reviewed.scalar_write_fields, ("x_notes",))
        self.assertFalse(reviewed.relationship_write_fields)
        self.assertEqual(reviewed.destination_existing_record_count, 5)
        self.assertEqual(reviewed.destination_create_record_count, 0)
        snapshot = _compile(fixture, match, package, report, records)
        nodes = tuple(row for row in snapshot.rows if row.target_model == "x.node")
        self.assertEqual(len(nodes), 5)
        for row in nodes:
            self.assertEqual(row.disposition, "UPDATE")
            self.assertEqual(
                row.fields,
                (FieldIntent("x_notes", "SET_VALUE", f"Review {row.source_row}"),),
            )
        self.assertEqual(
            execution_api_scope(snapshot).write_fields("x.node"), frozenset({"x_notes"})
        )
        self.assertEqual(snapshot.target_odoo_version, f"{major}.0")

        target = _Target(records)
        before = {key: dict(value) for key, value in target.records.items()}
        writer = _UpdateWriter(snapshot, target, interruption)
        # Simulate interruption on a hierarchy update rather than on the
        # unrelated document creation.
        write_identity = OdooWriteIdentity(
            target_hash=snapshot.target_hash,
            principal_hash=fixture.identity.principal_hash,
            permission_hash=fixture.identity.permission_hash,
            context_hash=fixture.identity.context_hash,
            readable_models=tuple(
                item.model for item in execution_api_scope(snapshot).models
            ),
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
            with self.assertRaisesRegex(RuntimeError, "interrupted existing update"):
                load()
            original = journal.run
            self.assertTrue(
                any(row.status is ExecutionRowStatus.IN_FLIGHT for row in original.rows)
            )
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
        self.assertFalse(
            any(model == "x.node" for model, _values, _ids in writer.loads)
        )
        self.assertFalse(any(model == "x.node" for model, _values in writer.creates))
        self.assertTrue(
            all(
                set(values) == {"x_notes"}
                for model, _id, values in writer.updates
                if model == "x.node"
            )
        )
        for index, identifier in enumerate(range(50, 55), 1):
            self.assertEqual(
                target.records[("x.node", identifier)],
                {
                    **before[("x.node", identifier)],
                    "x_notes": f"Review {index}",
                },
            )
        self.assertEqual(verify(completed).status, ReconciliationRunStatus.VERIFIED)
        if isinstance(fixture, _PopulatedHierarchy):
            target.records[("x.node", 51)]["x_boundary"] = 802
            self.assertNotEqual(verify(completed).status, ReconciliationRunStatus.VERIFIED)
            target.records[("x.node", 51)]["x_boundary"] = 801
        if interruption is None:
            fixture.records = replace(
                records,
                records={
                    model: tuple(
                        TargetRecord(model, identifier, values)
                        for (record_model, identifier), values in target.records.items()
                        if record_model == model
                    )
                    for model in records.records
                },
            )
            fixture, match, package, report, records = _approved_fixture(mode, fixture)
            repeat = _compile(fixture, match, package, report, records)
            self.assertFalse(any(row.disposition == "CREATE" for row in repeat.rows))
            self.assertEqual(
                tuple((row.source_identity, row.target_binding_hash) for row in nodes),
                tuple(
                    (row.source_identity, row.target_binding_hash)
                    for row in repeat.rows
                    if row.target_model == "x.node"
                ),
            )

    def test_missing_hierarchy_nodes_cannot_be_created_as_part_of_update(self):
        for major in (19, 20):
            fixture = _HierarchyUpdates(major, optional_scope=True)
            fixture.records = replace(
                fixture.records,
                records={
                    **fixture.records.records,
                    "x.node": tuple(
                        row
                        for row in fixture.records.records["x.node"]
                        if row.odoo_id != 54
                    ),
                },
            )
            with (
                self.subTest(major=major),
                self.assertRaisesRegex(WorkspaceError, "must already exist"),
            ):
                fixture.check()

    def test_existing_update_requires_ordinary_transfer_authority(self):
        fixture = _HierarchyUpdates(20, optional_scope=False)
        reader = Mock(
            side_effect=AssertionError("Should be rejected before Odoo reads")
        )
        with self.assertRaisesRegex(
            WorkspaceError, "Hierarchy updates require an ordinary transfer"
        ):
            fixture.check(allow_hierarchy_updates=False, reader=reader)
        reader.assert_not_called()

    def test_hierarchy_update_policy_must_be_explicit(self):
        fixture = _HierarchyUpdates(19, optional_scope=True)
        ordinary = tuple(
            replace(choice, destination_handling="transfer")
            if choice.dataset_id == fixture.category.dataset_id
            else choice
            for choice in fixture.choices
        )
        with self.assertRaisesRegex(
            WorkspaceError, "Choose the hierarchy policy explicitly"
        ):
            fixture.check(choices=ordinary)
        wrong = tuple(
            replace(choice, destination_handling="update_existing_hierarchy")
            if choice.dataset_id == fixture.product.dataset_id
            else choice
            for choice in ordinary
        )
        with self.assertRaisesRegex(
            WorkspaceError, "Choose a reviewed hierarchy identity"
        ):
            fixture.check(choices=wrong)

    def test_hierarchy_update_matching_does_not_add_source_or_remote_reads(self):
        for major in (19, 20):
            with self.subTest(major=major):
                fixture = _HierarchyUpdates(major, optional_scope=True)
                reused = tuple(
                    replace(choice, destination_handling="reuse_only")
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
                        matched = fixture.check(choices=choices)
                    self.assertTrue(matched.ready)
                    return tuple(fixture.requests), tuple(
                        (method.call_count, method.call_args_list)
                        for method in (conditions, counts, rows, tuples)
                    )

                self.assertEqual(
                    check(fixture, reused), check(fixture, fixture.choices)
                )

    def test_absent_frozen_scalar_does_not_become_a_null_write(self):
        fixture, match, package, report, records = _approved_fixture(
            "LOCAL", _HierarchyUpdates(20, optional_scope=False)
        )
        dataset_id = fixture.category.dataset_id
        fixture.rows[dataset_id] = (
            SourceRow(1, {"x_label": "All", "x_number": 1}),
            *fixture.rows[dataset_id][1:],
        )
        with self.assertRaisesRegex(WorkspaceError, "update values are incomplete"):
            _compile(fixture, match, package, report, records)

    def test_duplicate_destination_identity_cannot_authorize_update(self):
        for major in (19, 20):
            fixture = _HierarchyUpdates(major, optional_scope=True)
            nodes = fixture.records.records["x.node"]
            fixture.records = replace(
                fixture.records,
                records={
                    **fixture.records.records,
                    "x.node": (*nodes, replace(nodes[-1], odoo_id=98)),
                },
            )
            with self.subTest(major=major):
                match = fixture.check()
                node = next(
                    item for item in match.model_matches if item.model == "x.node"
                )
                self.assertIn("DESTINATION_KEY_DUPLICATE", node.blocking_reasons)
                self.assertFalse(match.ready)

    def test_protected_preview_cannot_rewrite_the_identity_or_hierarchy_scope(self):
        fixture, match, package, report, records = _approved_fixture(
            "LOCAL", _HierarchyUpdates(20, optional_scope=True)
        )
        snapshot = _compile(fixture, match, package, report, records)
        for unauthorized in ("x_label", "x_number", "x_parent", "x_boundary"):
            changed = replace(
                snapshot,
                rows=tuple(
                    replace(
                        row, fields=(*row.fields, FieldIntent(unauthorized, "SET_NULL"))
                    )
                    if row.target_model == "x.node"
                    else row
                    for row in snapshot.rows
                ),
            )
            execution = Mock()
            executor = Mock()
            service = TransferExecutionService(Mock(), Mock(), Mock(), execution)
            with (
                self.subTest(unauthorized=unauthorized),
                self.assertRaisesRegex(WorkspaceError, "exact reviewed scalar changes"),
            ):
                service.execute(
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

    def test_incompatible_non_identity_field_blocks_review(self):
        fixture = _HierarchyUpdates(19, optional_scope=True)
        model = fixture.metadata.models["x.node"]
        fixture.metadata = replace(
            fixture.metadata,
            models={
                **fixture.metadata.models,
                "x.node": replace(
                    model,
                    fields={
                        **model.fields,
                        "x_notes": FieldMetadata(
                            "x_notes",
                            "many2one",
                            "Notes",
                            False,
                            False,
                            relation="x.document",
                        ),
                    },
                ),
            },
        )
        match = fixture.check()
        node = next(item for item in match.model_matches if item.model == "x.node")
        self.assertEqual(node.incompatible_fields, ("x_notes",))
        self.assertIn("DESTINATION_FIELDS_INCOMPATIBLE", node.write_blocking_reasons)
