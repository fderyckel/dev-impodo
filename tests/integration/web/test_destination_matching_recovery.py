"""Keep matching choices through a failed read without changing saved evidence."""

from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import UTC, datetime
from functools import partial
from unittest.mock import patch
from uuid import uuid4

from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.adapters.duckdb.unit_of_work import _read_databases
from impodo.application.destination_matching_service import DestinationMatchKeyChoice
from impodo.domain.odoo.contracts import ConnectorTransportError, RecordSnapshot
from impodo.domain.odoo_database_binding import OdooDatabaseBindingRole
from impodo.domain.shared.models import TargetRecord
from impodo.domain.workspace.destination_matching import DestinationMatchPlan
from impodo.domain.workspace.workbench import (
    OdooConnectionMode,
    transfer_destination_identity_hash,
)
from impodo.web.composition.database_bindings import review_database_binding
from impodo.web.routers.destination_matching import _matching_rows
from impodo.web.target_credentials import TargetCredentialRole, store_target_credential
from tests.application.workspace import test_destination_matching as domain_fixtures
from tests.integration.web import test_aliased_saved_restore_flow as linked_fixture
from tests.integration.web import test_transfer_page_reads as fixtures
from tests.support import browser_scenarios
from tests.support.database_probe import count_duckdb_statements
from tests.support.hierarchy_correction import MappingForm
from tests.support.identity import resolve_local_actor


class DestinationMatchingRecoveryTests(unittest.TestCase):
    def test_frozen_linked_scope_matching_and_recovery_share_local_database_owners(self):
        for major in (19, 20):
            for mode in OdooConnectionMode:
                with self.subTest(major=major, mode=mode):
                    fixture = linked_fixture.AliasedSavedRestoreFlowTests("runTest")
                    fixture.setUp()
                    try:
                        self._exercise_linked_matching(fixture, major, mode)
                    finally:
                        fixture.tearDown()

    def _exercise_linked_matching(self, fixture, major, mode):
        definition, _, schema = fixture._capture(major, mode, unreviewed_leaf=True, duplicate_root=True)
        ws = definition.source_workspace_id
        context = fixture.app.state.context
        actor = resolve_local_actor(context)
        state = context.queries.get(ws)
        configured = context.workspace_states.configure_transfer_destination(
            ws, actor=actor, expected_revision=state.revision, odoo_connection_mode=mode,
            odoo_base_url="http://127.0.0.1:9877" if mode is OdooConnectionMode.LOCAL else "https://destination.example.test",
            odoo_database="destination",
        )
        identity = context.identity_resolver.resolve({"authenticated": True})
        review_database_binding(context, configured, OdooDatabaseBindingRole.DESTINATION,
            actor=actor, scope=identity.organization_scope, authorization_receipt=identity.authorization,
            base_url=configured.destination_odoo_base_url, database=configured.destination_odoo_database)
        credential = store_target_credential(fixture.secrets, configured, TargetCredentialRole.DESTINATION_TRANSFER,
            "fixture-destination-key", persistent=False)
        verified = context.workspace_states.verify_transfer_destination(ws, actor=actor,
            expected_revision=configured.revision, target_hash=transfer_destination_identity_hash(configured),
            credential_binding_hash=credential.binding_hash, read_principal_hash="sha256:" + "1" * 64,
            odoo_version=f"{major}.0")
        selection = context.queries.get_source_selection(ws)
        scope = context.queries.get_current_odoo_relationship_scope(ws)
        self.assertFalse(any(
            item.field_name in {"x_optional_contact_id", "x_optional_predecessor_id"}
            for item in scope.decisions
        ))
        leaf = next(item for item in selection.datasets if item.source.model == linked_fixture.REFERENCE)
        origin = context.odoo_provenance.read_current_origins(ws, actor=actor, dataset_id=leaf.dataset_id)
        self.assertIsNotNone(origin)
        self.assertEqual(origin[1][0].relationships, ())
        self.assertEqual(len(selection.datasets), 2)
        original_probe = context.read_identity_probe
        def identity_probe(*args):
            self.assertIsNone(getattr(_read_databases, "connections", None))
            return original_probe(*args)
        failed = False
        def reader(destination, _key, metadata_requests, record_requests):
            self.assertIsNone(getattr(_read_databases, "connections", None))
            if failed:
                raise ConnectorTransportError("Controlled unavailable destination")
            metadata = linked_fixture._metadata(destination, schema)
            requested = {request.model: request.fields for request in record_requests}
            self.assertTrue(
                {"x_optional_contact_id", "x_optional_predecessor_id"}.isdisjoint(
                    next(item.fields for item in metadata_requests if item.model == linked_fixture.REFERENCE)
                )
            )
            records = {model: (TargetRecord(model, 901, {"name": linked_fixture.SOURCE_REFERENCE}),) if model == linked_fixture.REFERENCE else () for model in requested}
            return metadata, RecordSnapshot(metadata.fingerprint, records, requested)
        data = {"csrf_token": fixture.csrf, "revision": str(verified.revision),
            "match_key": [f"{item.dataset_id}::{item.columns[0].stable_key}" for item in selection.datasets],
            "destination_handling": [f"{item.dataset_id}::{'reference_only' if item.source.model == linked_fixture.REFERENCE else 'transfer'}" for item in selection.datasets]}
        path = f"/workspaces/{ws}/destination-matching"
        with patch.object(context, "read_identity_probe", identity_probe), patch.object(context, "destination_match_reader", reader):
            with count_duckdb_statements() as statements, collect_duckdb_request_timings() as timings:
                response = fixture._post(path, data)
            self.assertEqual(response.status_code, 303, response.text[-3000:])
            checked = context.queries.get(ws)
            plan = checked.destination_match_plan
            self.assertIsNotNone(plan)
            self.assertEqual(tuple((item.model, item.field_name) for item in plan.relationship_matches), (("res.partner", linked_fixture.RELATION),))
            self.assertFalse(plan.ready)
            self.assertEqual(next(item for item in plan.model_matches if item.model == "res.partner").source_duplicate_key_count, 1)
            self.assertEqual(context.queries.get(ws).destination_match_plan, plan)
            # Admission, origins, local plan, local relationships and save each
            # retain at most one owner per distinct database path/configuration.
            self.assertLessEqual(timings.connection_count, 25)
            self.assertLessEqual(timings.schema_check_count, 21)
            self.assertLessEqual(len(statements), 305)
            self.assertEqual(sum("duckdb_columns()" in sql for sql in statements), timings.schema_check_count)
            self.assertEqual(timings.lock_retry_count, 0)
            reopened = fixture.client.get(path, follow_redirects=False)
            self.assertEqual(reopened.status_code, 200)
            failed = True
            data["revision"] = str(checked.revision)
            with count_duckdb_statements() as statements, collect_duckdb_request_timings() as timings:
                rejected = fixture._post(path, data)
            self.assertEqual(rejected.status_code, 422, rejected.text[-3000:])
            self.assertIn("Controlled unavailable destination", rejected.text)
            self.assertEqual(context.queries.get(ws), checked)
            self.assertLessEqual(timings.connection_count, 21)
            self.assertLessEqual(timings.schema_check_count, 18)
            self.assertLessEqual(len(statements), 243)
            self.assertEqual(sum("duckdb_columns()" in sql for sql in statements), timings.schema_check_count)
            self.assertEqual(timings.lock_retry_count, 0)
            failed = False
            retried = fixture._post(path, data)
            self.assertEqual(retried.status_code, 303, retried.text[-3000:])
            self.assertEqual(context.queries.get(ws).destination_match_plan.relationship_matches, plan.relationship_matches)
            current = context.queries.get(ws)
            root = next(item for item in current.destination_match_plan.model_matches if item.model == "res.partner")
            for action in ("exclude", "restore"):
                changed = fixture._post(f"{path}/record-scope", {
                    "csrf_token": fixture.csrf, "revision": str(current.revision),
                    "match_plan_hash": current.destination_match_plan.content_hash,
                    "dataset_id": root.dataset_id, "row_number": "1", "record_action": action,
                })
                self.assertEqual(changed.status_code, 303, changed.text[-3000:])
                current = context.queries.get(ws)
                root = next(item for item in current.destination_match_plan.model_matches if item.model == "res.partner")
                self.assertEqual(root.excluded_source_row_numbers, (1,) if action == "exclude" else ())
                self.assertEqual(tuple(item.field_name for item in current.destination_match_plan.relationship_matches), (linked_fixture.RELATION,))
                self.assertEqual(current.destination_match_plan.ready, action == "exclude")
                if action == "exclude":
                    ordered = fixture._post(f"/workspaces/{ws}/transfer-order", {"csrf_token": fixture.csrf, "revision": str(current.revision)})
                    self.assertEqual(ordered.status_code, 303, ordered.text[-3000:])
                    current = context.queries.get(ws)
                    self.assertTrue(current.transfer_order_plan.ready)
            self.assertIsNone(current.transfer_order_plan)

    def test_pending_identifiers_are_limited_to_captured_fields(self):
        now = datetime.now(UTC)
        workspace = domain_fixtures._workspace(now)
        selection = domain_fixtures._selection(now)
        product = selection.datasets[0]
        for major in (19, 20):
            schema = replace(
                domain_fixtures._source_schema(workspace, now),
                odoo_version=f"{major}.0",
            )
            for primary, expected in (
                ("product-name", ("product-name", "product-code")),
                ("uncaptured-field", ("product-code",)),
            ):
                with self.subTest(major=major, primary=primary):
                    rows = _matching_rows(
                        workspace,
                        selection,
                        schema,
                        submitted_choices=(
                            DestinationMatchKeyChoice(
                                dataset_id=product.dataset_id,
                                source_column_key=primary,
                                additional_source_column_keys=("product-code",),
                                destination_handling="reuse_only",
                            ),
                        ),
                    )
                    self.assertEqual(rows[0]["selected_keys"], expected)
                    self.assertEqual(rows[0]["destination_handling"], "reuse_only")
                    self.assertIsNone(rows[0]["result"])

    def test_failed_check_keeps_choices_and_retry_saves_the_same_rule(self):
        for major in (19, 20):
            # The readiness reader uses the fixture's default version for the
            # destination. Explicit source requests keep their major.
            with (
                self.subTest(major=major),
                patch.object(
                    browser_scenarios, "_browser_schema",
                    partial(browser_scenarios._browser_schema, odoo_major=major),
                ),
            ):
                fixture = fixtures.TransferPageReadTests("runTest")
                fixture.setUp()
                try:
                    self._exercise_recovery(fixture, major)
                finally:
                    fixture.tearDown()

    def _exercise_recovery(self, fixture, major):
        context = fixture.app.state.context
        frozen, _schema = fixture._frozen_odoo_source_workspace(odoo_major=major)
        actor = resolve_local_actor(context)
        configured = context.workspace_states.configure_transfer_destination(
            frozen.workspace_id,
            actor=actor,
            expected_revision=frozen.revision,
            odoo_connection_mode=OdooConnectionMode.REMOTE,
            odoo_base_url="https://destination.example.test",
            odoo_database="destination",
        )
        identity = context.identity_resolver.resolve({"authenticated": True})
        review_database_binding(
            context, configured, OdooDatabaseBindingRole.DESTINATION,
            actor=actor, scope=identity.organization_scope,
            authorization_receipt=identity.authorization,
            base_url=configured.destination_odoo_base_url,
            database=configured.destination_odoo_database,
        )
        credential = store_target_credential(
            fixture.secrets,
            configured,
            TargetCredentialRole.DESTINATION_TRANSFER,
            "fictional-destination-key",
            persistent=False,
        )
        verified = context.workspace_states.verify_transfer_destination(
            frozen.workspace_id,
            actor=actor,
            expected_revision=configured.revision,
            target_hash=transfer_destination_identity_hash(configured),
            credential_binding_hash=credential.binding_hash,
            read_principal_hash="sha256:" + "1" * 64,
            odoo_version=f"{major}.0",
        )
        workspace_id = verified.workspace_id
        dataset = context.queries.get_source_selection(workspace_id).datasets[0]
        column_key = dataset.columns[0].stable_key
        path = f"/workspaces/{workspace_id}/destination-matching"
        data = {
            "csrf_token": fixture.csrf,
            "revision": str(verified.revision),
            "match_key": f"{dataset.dataset_id}::{column_key}",
            "destination_handling": f"{dataset.dataset_id}::reuse_only",
            "row_inclusion_mode_0": "matching_rows",
            "row_inclusion_join_0": "all",
            "row_inclusion_condition_id_0_0": str(uuid4()),
            "row_inclusion_source_0_0": column_key,
            "row_inclusion_operator_0_0": "equals",
            "row_inclusion_value_0_0": "Alice",
            "row_inclusion_type_0_0": "string",
        }
        with (
            patch.object(
                context,
                "read_identity_probe",
                side_effect=ConnectorTransportError(
                    "Odoo JSON-2 has_access read for res.partner "
                    "was unavailable with HTTP 404 after 1 attempt"
                ),
            ),
            count_duckdb_statements() as statements,
            collect_duckdb_request_timings() as timings,
        ):
            response = fixture._post(path, data)
        self.assertEqual(response.status_code, 422, response.text)
        form = MappingForm(response.text, form_attribute="data-matching-builder")
        entries = dict(form.entries)
        for name in (
            "match_key",
            "destination_handling",
            "row_inclusion_mode_0",
            "row_inclusion_join_0",
            "row_inclusion_source_0_0",
            "row_inclusion_operator_0_0",
            "row_inclusion_value_0_0",
            "row_inclusion_type_0_0",
        ):
            self.assertEqual(entries[name], data[name], name)
        self.assertIn("Your choices are kept on this page", response.text)
        self.assertIn("HTTP 404", response.text)
        self.assertNotIn("fictional-destination-key", response.text)
        self.assertEqual(context.queries.get(workspace_id), verified)
        self.assertIsNone(context.queries.get(workspace_id).destination_match_plan)
        # The full failed command keeps its admission and preparation phases;
        # failure projection has one retained scope rather than repeated opens.
        self.assertLessEqual(timings.connection_count, 21)
        self.assertLessEqual(timings.schema_check_count, 12)
        self.assertLessEqual(len(statements), 111)
        self.assertEqual(
            sum("duckdb_columns()" in statement for statement in statements),
            timings.schema_check_count,
        )
        self.assertEqual(timings.lock_retry_count, 0)

        recovered = fixture._post(path, data)
        self.assertEqual(recovered.status_code, 303, recovered.text)
        plan = context.queries.get(workspace_id).destination_match_plan
        self.assertEqual(plan.model_matches[0].destination_handling, "reuse_only")
        self.assertEqual(plan.model_matches[0].source_column_keys, (column_key,))
        self.assertEqual(
            plan.model_matches[0].row_inclusion.conditions[0].comparison_value, "Alice"
        )
        self.assertEqual(plan.model_matches[0].rule_excluded_source_row_numbers, (2,))

        with patch.object(DestinationMatchPlan, "from_json", side_effect=AssertionError("full matching read on Overview")):
            overview = fixture.client.get(f"/workspaces/{workspace_id}/overview", follow_redirects=False)
        self.assertEqual(overview.status_code, 200, overview.text)
        self.assertFalse(plan.ready)
        self.assertIn("Destination matching required", overview.text)

        # A later failed edit keeps the exact saved plan and revision, while
        # rendering only the new, unchecked choices on the failed response.
        before_failure = context.queries.get(workspace_id)
        edited = {
            **data,
            "revision": str(before_failure.revision),
            "destination_handling": f"{dataset.dataset_id}::transfer",
            "row_inclusion_value_0_0": "Bob",
        }
        with patch.object(
            context,
            "read_identity_probe",
            side_effect=ConnectorTransportError("Odoo read failed with HTTP 404"),
        ):
            failed_edit = fixture._post(path, edited)
        self.assertEqual(failed_edit.status_code, 422)
        edited_form = MappingForm(
            failed_edit.text, form_attribute="data-matching-builder"
        )
        edited_entries = dict(edited_form.entries)
        self.assertEqual(
            edited_entries["destination_handling"],
            f"{dataset.dataset_id}::transfer",
        )
        self.assertEqual(edited_entries["row_inclusion_value_0_0"], "Bob")
        self.assertNotIn('id="matching-results"', failed_edit.text)
        self.assertEqual(context.queries.get(workspace_id), before_failure)
        retried_edit = fixture._post(path, edited)
        self.assertEqual(retried_edit.status_code, 303, retried_edit.text)
        updated_plan = context.queries.get(workspace_id).destination_match_plan
        self.assertEqual(updated_plan.model_matches[0].destination_handling, "transfer")
        self.assertEqual(
            updated_plan.model_matches[0].row_inclusion.conditions[0].comparison_value,
            "Bob",
        )
        self.assertEqual(
            updated_plan.model_matches[0].rule_excluded_source_row_numbers, (1,)
        )


if __name__ == "__main__":
    unittest.main()
