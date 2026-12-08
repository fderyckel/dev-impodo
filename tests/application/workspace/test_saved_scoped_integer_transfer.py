"""Resume typed scoped integer identities in the same saved restore compiler.

The BOM-shaped fixture exercises native field names and typed quantities, not a
live Odoo server. A custom record demonstrates the same shared identity path.
"""

from dataclasses import replace
from itertools import product
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock
from uuid import uuid4

from impodo.adapters.duckdb.odoo_saved_data_archive_payload import (
    OdooArchiveRestoreChoices,
    validate_profile_identity_scopes,
)
from impodo.application.odoo_saved_restore_identity import (
    resolve_saved_restore_identity,
)
from impodo.application.transfer_execution_service import TransferExecutionService
from impodo.application.workspace.execution.reconciliation import ReconciliationService
from impodo.application.workspace.execution.service import ExecutionService
from impodo.domain.execution.models import ExecutionRunStatus
from impodo.domain.execution.odoo_scope import execution_api_scope
from impodo.domain.mapping.contracts import ValueMapping
from impodo.domain.odoo_relationship_scope import (
    OdooRelationshipCaptureAction,
    OdooRelationshipScope,
    OdooRelationshipScopeDecision,
)
from impodo.domain.odoo_restore import (
    RestoreFieldRule,
    RestoreValuePolicy,
    compile_odoo_restore,
)
from impodo.domain.odoo_source_scope import RelatedDataHandling
from impodo.domain.reconciliation import ReconciliationRunStatus
from impodo.domain.serialization import canonical_json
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
from tests.application.workspace.test_scoped_integer_odoo_transfer import _IntegerScope
from tests.application.workspace.test_scoped_saved_odoo_transfer import _compile, _match


class _SavedIntegerScope(_IntegerScope):
    def __init__(self, major, mode, *, native, number=0):
        super().__init__(major, mode, number)
        self.workspace = replace(self.workspace, saved_restore_generation_id=str(uuid4()))
        child, parent = self.schema.models
        names = {
            "x.scope_record": "mrp.bom.line" if native else child.name,
            "x.scope_parent": "mrp.bom" if native else parent.name,
        }
        child_fields = {
            "x_number": "sequence" if native else "x_number",
            "parent_id": "bom_id" if native else "parent_id",
            "name": "product_qty" if native else "name",
        }
        parent_fields = {"name": "code" if native else "name"}
        maps = (child_fields, parent_fields)
        self.child_model, self.parent_model = names.values()
        self.key = child_fields["x_number"]
        self.scope_field = child_fields["parent_id"]
        self.value_field = child_fields["name"]
        self.parent_key = parent_fields["name"]

        qualified = {
            "stored": True, "computed": False, "related": False,
            "searchable": True, "company_dependent": False, "exportable": True,
        }

        def field_metadata(field, model, fields):
            return replace(
                field, name=fields[field.name],
                type="float" if native and model == child.name and field.name == "name" else field.type,
                relation=names.get(field.relation, field.relation),
                **qualified,
            )

        self.schema = replace(self.schema, models=tuple(
            replace(model, name=names[model.name], fields=tuple(
                field_metadata(field, model.name, fields) for field in model.fields
            ))
            for model, fields in zip((child, parent), maps, strict=True)
        ))
        self.metadata = replace(self.metadata, models={
            names[model]: replace(self.metadata.models[model], model=names[model], fields={
                fields[field.name]: field_metadata(field, model, fields)
                for field in self.metadata.models[model].fields.values()
            })
            for model, fields in zip((child.name, parent.name), maps, strict=True)
        })
        self.child, self.parent = (
            replace(dataset, source=replace(dataset.source, model=names[dataset.source.model]), columns=tuple(
                replace(column, source_name=fields[column.source_name]) for column in dataset.columns
            ))
            for dataset, fields in zip((self.child, self.parent), maps, strict=True)
        )
        self.selection = replace(self.selection, datasets=(self.child, self.parent))

        def values(item, fields, number_value):
            return {
                fields[field]: (
                    number_value if native and fields is child_fields and field == "name" else value
                )
                for field, value in item.items()
            }

        for dataset, fields in zip((self.child, self.parent), maps, strict=True):
            self.rows[dataset.dataset_id] = tuple(
                replace(row, values=values(row.values, fields, 2.5 + row.number))
                for row in self.rows[dataset.dataset_id]
            )
        self.targets = {
            names[model]: tuple(
                replace(row, model=names[model], values=values(row.values, fields, 9.0))
                for row in self.targets[model]
            )
            for model, fields in zip((child.name, parent.name), maps, strict=True)
        }
        self.origins[self.child.dataset_id] = tuple(
            replace(batch, relationships=tuple(
                replace(column, field_name=self.scope_field, relation_model=self.parent_model)
                for column in batch.relationships
            )) for batch in self.origins[self.child.dataset_id]
        )
        self.choices = (
            replace(self.choices[0], destination_handling="transfer", scope_fields=(self.scope_field,)),
            replace(self.choices[1], destination_handling="reference_only"),
        )
        self.identity = replace(self.identity, readable_models=tuple(sorted(names.values())))
        self.scope = self.scope_for(OdooRelationshipCaptureAction.MATCH_EXISTING)

    def scope_for(self, action):
        decision = OdooRelationshipScopeDecision(
            source_model=self.child_model, field_name=self.scope_field,
            relation_model=self.parent_model, required=True,
            handling=RelatedDataHandling.NEEDS_DECISION, action=action,
            relationship_type="many2one",
        )
        return OdooRelationshipScope.create(
            scope_id=str(uuid4()), version=1, decisions=(decision,),
            root_models=(self.child_model,), explicit_actions_by_model=((self.parent_model, action),),
            recorded_by="Fictional operator", recorded_at=self.now,
        )

    def plans(self, rules=()):
        child = self.schema.models[0]
        return {
            child.name: compile_odoo_restore(
                child, child, source_version=self.schema.odoo_version,
                destination_version=self.schema.odoo_version,
                captured_fields=(self.key, self.value_field, self.scope_field),
                identity_fields=(self.key, self.scope_field), rules=rules,
            )
        }

    def profile(self, *, scopes=None, keys=None):
        return OdooArchiveRestoreChoices(
            "Fictional saved profile", self.workspace.destination_odoo_connection_mode.value,
            "https://fictional-destination.example.test", "destination", "Fictional", canonical_json({
                "keys": {self.child_model: list(keys if keys is not None else (self.key,)), self.parent_model: [self.parent_key]},
                "scopes": {self.child_model: list(scopes if scopes is not None else (self.scope_field,))},
                "rules": {}, "defaults": {},
            }), (),
        )


class _SavedIntegerWriter(_Writer):
    def __init__(self, snapshot, target, fixture):
        super().__init__(snapshot, target, None)
        self.fixture = fixture

    def load_create_rows(self, model, values, external_ids):
        identifiers = super().load_create_rows(model, values, external_ids)
        for identifier in identifiers:
            row = self.target.records[(model, identifier)]
            row[self.fixture.key] = int(row[self.fixture.key])
            if self.fixture.value_field == "product_qty":
                row["product_qty"] = float(row["product_qty"])
        return identifiers

    def update_row(self, model, record_id, values):
        super().update_row(model, record_id, values)
        self.target.records[(model, record_id)].update(values)


class SavedScopedIntegerTests(TestCase):
    def test_native_bom_and_custom_lines_share_typed_existing_parent_restore(self):
        for major, mode, native, number in product((19, 20), ("LOCAL", "REMOTE"), (False, True), (0, -7, 42)):
            with self.subTest(major=major, mode=mode, native=native, number=number):
                fixture = _SavedIntegerScope(major, mode, native=native, number=number)
                result = _compile(
                    fixture, fixture.plans(), allow_scoped_integer_keys=True,
                    relationship_scope=fixture.scope, parent_model=fixture.parent_model,
                )
                self.assertTrue(result.report.ready)
                self.assertIsNotNone(result.package.restore_policy_hash)
                rows = tuple(row for row in result.snapshot.rows if row.target_model == fixture.child_model)
                self.assertEqual(tuple(row.disposition for row in rows), ("UPDATE", "CREATE"))
                self.assertEqual({row.business_identity for row in rows}, {(number,)})
                self.assertTrue(all(type(row.business_identity[0]) is int for row in rows))
                self.assertNotEqual(rows[0].source_identity, rows[1].source_identity)
                self.assertEqual(tuple(row.business_scope[0].key for row in rows), (("Parent A",), ("Parent B",)))
                self.assertFalse(execution_api_scope(result.snapshot).write_fields(fixture.parent_model))
                self.assertEqual(fixture.raw_reads, 2)
                self.assertEqual(fixture.parent_key_reads, 2)
                self.assertEqual(len(fixture.calls), 4)
                for requests in fixture.calls[1::2]:
                    terms = [term for request in requests for term in request.domain if isinstance(term, tuple) and term[0] == fixture.key]
                    self.assertEqual(len(terms), 2)
                    self.assertTrue(all(type(term[2]) is int and term[2] == number for term in terms))

    def test_journalled_restore_and_readback_keep_scope_and_repeat_without_duplicate(self):
        for major, mode, native in product((19, 20), ("LOCAL", "REMOTE"), (False, True)):
            with self.subTest(major=major, mode=mode, native=native):
                self._journalled_case(major, mode, native=native)

    def _journalled_case(self, major, mode, *, native):
        fixture = _SavedIntegerScope(major, mode, native=native)
        plans = fixture.plans()
        result = _compile(
            fixture, plans, allow_scoped_integer_keys=True,
            relationship_scope=fixture.scope, parent_model=fixture.parent_model,
        )
        snapshot, workspace = result.snapshot, result.workspace
        target = _Target(fixture.captured[0])
        parents_before = {key: dict(row) for key, row in target.records.items() if key[0] == fixture.parent_model}
        writer = _SavedIntegerWriter(snapshot, target, fixture)
        scope = execution_api_scope(snapshot)
        write_identity = OdooWriteIdentity(
            target_hash=snapshot.target_hash, principal_hash=fixture.identity.principal_hash,
            permission_hash=fixture.identity.permission_hash, context_hash=fixture.identity.context_hash,
            readable_models=tuple(item.model for item in scope.models),
            writable_models=(fixture.child_model,), observed_at=fixture.identity.observed_at,
        )
        journal = execution_support._Journal()
        transfer = TransferExecutionService(Mock(), Mock(), Mock(), ExecutionService(
            SimpleNamespace(get=lambda _: workspace), SimpleNamespace(), journal, CapabilityAuthorizationPolicy(),
        ))
        completed = transfer.execute(
            workspace, snapshot, batch_rows=10, executor=writer, actor=LOCAL_ACTOR,
            read_identity=fixture.identity, credential_binding_hash=BINDING_HASH,
            write_identity=write_identity, expected_preflight_hash=result.report.content_hash,
        )
        self.assertEqual(completed.status, ExecutionRunStatus.COMPLETED)
        self.assertEqual(len(writer.loads), 1)
        self.assertEqual(len(writer.updates), 1)
        self.assertEqual({key: row for key, row in target.records.items() if key[0] == fixture.parent_model}, parents_before)
        children = tuple(row for (model, _), row in target.records.items() if model == fixture.child_model)
        self.assertEqual({row[fixture.key] for row in children}, {0})
        self.assertTrue(all(type(row[fixture.key]) is int for row in children))
        self.assertEqual({row[fixture.scope_field] for row in children}, {901, 902})
        service = ReconciliationService(
            SimpleNamespace(execution_snapshot=lambda *args: snapshot),
            readback_support._Execution(completed), readback_support._Results(),
            CapabilityAuthorizationPolicy(), database_admission=lambda *_: None,
        )
        def verify():
            return service.reverify(
                snapshot.workspace_id, expected_execution_run_id=completed.run_id,
                reader=_Reader(snapshot, target), actor=LOCAL_ACTOR,
                write_identity=write_identity, write_credential_binding_hash=BINDING_HASH,
            )
        self.assertEqual(verify().status, ReconciliationRunStatus.VERIFIED)
        fixture.targets = {
            model: tuple(TargetRecord(model, identifier, values) for (name, identifier), values in target.records.items() if name == model)
            for model in fixture.targets
        }
        repeated = _match(fixture, plans, allow_scoped_integer_keys=True, relationship_scope=fixture.scope)
        child = next(item for item in repeated.model_matches if item.model == fixture.child_model)
        self.assertEqual((child.destination_existing_key_count, child.destination_create_key_count), (2, 0))
        target.records[(fixture.child_model, 900)][fixture.scope_field] = 901
        self.assertGreater(verify().fallout_count, 0)


    def test_saved_integer_scope_rejects_coercion_missing_parent_alias_and_identity_policy(self):
        for number in ("0", False, None):
            with self.subTest(number=number):
                fixture = _SavedIntegerScope(20, "LOCAL", native=True, number=number)
                with self.assertRaisesRegex(WorkspaceError, "exact nonblank integer"):
                    _match(fixture, fixture.plans(), allow_scoped_integer_keys=True, relationship_scope=fixture.scope)
                self.assertFalse(fixture.calls)
        for native in (True, False):
            fixture = _SavedIntegerScope(19, "REMOTE", native=native)
            fixture.targets[fixture.parent_model] = fixture.targets[fixture.parent_model][:1]
            with self.assertRaisesRegex(WorkspaceError, "parent must already match exactly one"):
                _match(fixture, fixture.plans(), allow_scoped_integer_keys=True, relationship_scope=fixture.scope)
            self.assertEqual(len(fixture.calls), 1)
            fixture = _SavedIntegerScope(19, "REMOTE", native=native)
            fixture.choices = (fixture.choices[0], replace(fixture.choices[1], identity_aliases=(ValueMapping("Parent A", "Other"),)))
            with self.assertRaisesRegex(WorkspaceError, "without identity aliases"):
                _match(fixture, fixture.plans(), allow_scoped_integer_keys=True, relationship_scope=fixture.scope)
            self.assertFalse(fixture.calls)
            for rule in (
                RestoreFieldRule(fixture.key, excluded=True),
                RestoreFieldRule(fixture.scope_field, policy=RestoreValuePolicy.KEEP_DESTINATION),
            ):
                self.assertFalse(fixture.plans((rule,))[fixture.child_model].ready)

    def test_profile_and_archive_reject_unscoped_or_writable_integer_parent(self):
        for major, native in product((19, 20), (False, True)):
            with self.subTest(major=major, native=native):
                fixture = _SavedIntegerScope(major, "LOCAL", native=native)
                identity = resolve_saved_restore_identity(
                    fixture.schema.models[0], odoo_version=fixture.schema.odoo_version,
                    supplied_keys=(fixture.key,), supplied_scopes=(fixture.scope_field,),
                    scope_candidates={fixture.scope_field: "Parent"},
                )
                self.assertIsNone(identity.problem)
                validate_profile_identity_scopes((fixture.profile(),), fixture.schema, fixture.selection, fixture.scope)
                with self.assertRaisesRegex(WorkspaceError, "scoped integer scope is invalid"):
                    validate_profile_identity_scopes(
                        (fixture.profile(scopes=()),), fixture.schema, fixture.selection, fixture.scope,
                    )
                writable_parent = fixture.scope_for(OdooRelationshipCaptureAction.CAPTURE_LINKED)
                with self.assertRaisesRegex(WorkspaceError, "existing-only parent"):
                    validate_profile_identity_scopes((fixture.profile(),), fixture.schema, fixture.selection, writable_parent)
