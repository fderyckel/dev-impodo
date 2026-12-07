"""Bound the optional protected matching read against real frozen source stores."""

from __future__ import annotations

from dataclasses import replace
from itertools import product
from unittest.mock import patch

from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.adapters.duckdb.unit_of_work import _read_databases
from impodo.application.destination_matching_service import (
    DestinationMatchingService,
    DestinationMatchKeyChoice,
)
from impodo.domain.odoo.contracts import RecordSnapshot
from impodo.domain.odoo_database_binding import OdooDatabaseBindingRole
from impodo.domain.shared.models import TargetRecord
from impodo.domain.workspace.destination_identity_evidence import (
    DestinationIdentityStatus,
)
from impodo.domain.workspace.workbench import (
    OdooConnectionMode,
    transfer_destination_identity_hash,
    transfer_destination_workspace,
)
from impodo.web.composition.database_bindings import review_database_binding
from impodo.web.composition.page_reads import run_local_operation_sync
from impodo.web.target_credentials import TargetCredentialRole, store_target_credential
from tests.support import browser_scenarios
from tests.support.database_probe import count_duckdb_statements
from tests.support.identity import resolve_local_actor


class DestinationIdentityDatabaseBudgetTests(
    browser_scenarios.ProjectSetupBrowserTestCase
):
    def test_protected_match_reuses_one_frozen_key_scan(self):
        for major, mode in product((19, 20), OdooConnectionMode):
            with self.subTest(major=major, mode=mode):
                self._check_budget(major, mode)

    def _check_budget(self, major, mode):
        frozen, schema = self._frozen_odoo_source_workspace(odoo_major=major)
        context = self.app.state.context
        actor = resolve_local_actor(context)
        configured = context.workspace_states.configure_transfer_destination(
            frozen.workspace_id,
            actor=actor,
            expected_revision=frozen.revision,
            odoo_connection_mode=mode,
            odoo_base_url=(
                "http://127.0.0.1:9877"
                if mode is OdooConnectionMode.LOCAL
                else "https://destination.example.test"
            ),
            odoo_database="destination",
        )
        request_identity = context.identity_resolver.resolve({"authenticated": True})
        review_database_binding(
            context,
            configured,
            OdooDatabaseBindingRole.DESTINATION,
            actor=actor,
            scope=request_identity.organization_scope,
            authorization_receipt=request_identity.authorization,
            base_url=configured.destination_odoo_base_url,
            database=configured.destination_odoo_database,
        )
        credential = store_target_credential(
            self.secrets,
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
        selection = context.queries.get_source_selection(frozen.workspace_id)
        self.assertIsNotNone(selection)
        dataset = selection.datasets[0]
        identity = context.read_identity_probe(
            transfer_destination_workspace(verified),
            credential.secret,
            (dataset.source.model,),
        )
        choices = (
            DestinationMatchKeyChoice(
                dataset.dataset_id,
                dataset.columns[0].stable_key,
                destination_handling="reuse_only",
            ),
        )
        requests = []
        local_phases = []
        evidence = []

        def local_operation(operation):
            local_phases.append(1)
            return run_local_operation_sync(operation)

        def reader(destination, _key, metadata_requests, record_requests):
            self.assertIsNone(getattr(_read_databases, "connections", None))
            requests.append((metadata_requests, record_requests))
            metadata = browser_scenarios._browser_schema(destination, odoo_major=major)
            return metadata, RecordSnapshot(
                metadata.fingerprint,
                {
                    item.model: (TargetRecord(item.model, 901, {"name": "Alice"}),)
                    for item in record_requests
                },
                {item.model: item.fields for item in record_requests},
            )

        def match(sink):
            requests.clear()
            local_phases.clear()
            with (
                patch.object(
                    context.categorical_coverage,
                    "_scan_dataset",
                    wraps=context.categorical_coverage._scan_dataset,
                ) as scans,
                collect_duckdb_request_timings() as timings,
                count_duckdb_statements() as sql,
            ):
                plan = DestinationMatchingService(
                    context.categorical_coverage, local_operation=local_operation
                ).check(
                    verified,
                    selection,
                    schema,
                    choices,
                    api_key=credential.secret,
                    credential_binding_hash=credential.binding_hash,
                    read_identity=identity,
                    reader=reader,
                    recorded_by="Data manager",
                    identity_evidence_sink=sink,
                )
                scans.assert_called_once()
            self.assertIsNone(getattr(_read_databases, "connections", None))
            self.assertEqual(timings.lock_retry_count, 0)
            self.assertEqual(
                sum("duckdb_columns()" in statement for statement in sql),
                timings.schema_check_count,
            )
            self.assertLessEqual(timings.connection_count, 4)
            self.assertLessEqual(timings.schema_check_count, 3)
            self.assertLessEqual(len(sql), 42)
            self.assertEqual(len(local_phases), 2)
            self.assertEqual(len(requests), 1)
            return plan, (
                timings.connection_count,
                timings.schema_check_count,
                len(sql),
                tuple(requests),
            )

        def retain_evidence(candidate):
            self.assertIsNone(getattr(_read_databases, "connections", None))
            evidence.append(candidate)

        ordinary, ordinary_work = match(None)
        checked, protected_work = match(retain_evidence)
        self.assertEqual(ordinary_work, protected_work)
        self.assertEqual(replace(checked, recorded_at=ordinary.recorded_at), ordinary)
        self.assertEqual(len(evidence), 1)
        self.assertEqual(evidence[0].plan_hash, checked.content_hash)
        self.assertEqual(
            tuple(
                (row.source_row_number, row.status, row.target_id)
                for row in evidence[0].models[0].rows
            ),
            (
                (1, DestinationIdentityStatus.TARGET_UNIQUE, 901),
                (2, DestinationIdentityStatus.TARGET_MISSING, None),
            ),
        )
