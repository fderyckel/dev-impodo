"""Exercise group destination mapping composition on accepted real-store evidence."""

from __future__ import annotations

import unittest
from dataclasses import replace
from itertools import product
from unittest.mock import patch
from uuid import uuid4

from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.adapters.duckdb.unit_of_work import _read_databases
from impodo.adapters.odoo.company_destination_matching import (
    Json2CompanyDestinationMatchingGateway,
)
from impodo.adapters.odoo.connectors import Json2ReadConnector
from impodo.domain.odoo.company_mapping import OdooCompanyMappingPair
from impodo.domain.odoo.company_transfer import OdooCompanyTransferScopeError
from impodo.domain.odoo.contracts import ConnectorError
from impodo.domain.odoo_database_binding import (
    OdooDatabaseGeneration,
    OdooDatabaseGenerationConflict,
)
from impodo.domain.odoo_source_capture import OdooSourceCaptureCancelled
from impodo.domain.project.foundation import MigrationConflictError, utc_now
from impodo.domain.shared.access import (
    LOCAL_ACTOR,
    Actor,
    AuthorizationError,
    Capability,
)
from impodo.domain.workspace.errors import WorkspaceError
from impodo.web.composition.company_group_matching import (
    build_company_transfer_group_runtime,
)
from impodo.web.target_credentials import (
    TargetCredentialRole,
    destination_transfer_credential_id,
    store_target_credential,
)
from tests.integration.odoo import test_company_destination_admission as fixtures
from tests.support.database_probe import count_duckdb_statements

_PAIRS = tuple(
    OdooCompanyMappingPair(source, target)
    for source, target in ((3, 4), (7, 8), (9, 10))
)


class CompanyDestinationMappingServiceTests(unittest.TestCase):
    def _runtime(self, fixture, mutate=None):
        def transport(url, headers, body, timeout, method):
            self.assertIsNone(getattr(_read_databases, "connections", None))
            self.assertEqual(
                headers["Authorization"], "bearer fictional-destination-reader"
            )
            if mutate is not None:
                mutate()
            return fixture.transport(url, headers, body, timeout, method)

        def reader(config):
            self.assertEqual(
                config.base_url, fixture.workspace.destination_odoo_base_url
            )
            self.assertEqual(
                config.database, fixture.workspace.destination_odoo_database
            )
            self.assertEqual(
                config.connection_mode,
                fixture.workspace.destination_odoo_connection_mode.value,
            )
            self.assertEqual(
                config.context, {"active_test": False, "lang": "en_US", "tz": "UTC"}
            )
            return Json2ReadConnector(config, transport=transport)

        self.enterContext(
            patch(
                "impodo.web.composition.target_readers.Json2ReadConnector",
                side_effect=reader,
            )
        )
        return build_company_transfer_group_runtime(
            access=fixture.access,
            bindings=fixture.bindings,
            destination_workspaces=fixture.state_reader,
            secret_store=fixture.secret_store,
            foundation=fixture.foundation,
            artifacts=fixture.artifacts,
            project_evidence=fixture.project_evidence,
            gateway_factory=lambda state, secret, cancellation: (
                Json2CompanyDestinationMatchingGateway(
                    state, secret, transport=transport, cancellation=cancellation
                )
            ),
        )

    @staticmethod
    def _discover(runtime, fixture):
        return runtime.mapping.discover(
            fixture.source_binding.workspace_id,
            fixture.destination_binding,
            actor=LOCAL_ACTOR,
        )

    def test_mapping_exact_destination_both_majors_modes_and_bounded_io(self):
        for version, mode in product(("19.0", "20.0"), ("LOCAL", "REMOTE")):
            with self.subTest(version=version, mode=mode):
                fixture = fixtures.company_destination_fixture(self, version, mode)
                runtime = self._runtime(fixture)
                source_calls = tuple(fixture.source_fake.calls)
                destination_call_count = len(fixture.transport.calls)
                with (
                    collect_duckdb_request_timings() as timings,
                    count_duckdb_statements() as sql,
                ):
                    discovered = self._discover(runtime, fixture)
                    mapped = runtime.mapping.verify_mapping(
                        discovered, _PAIRS, actor=LOCAL_ACTOR
                    )
                self.assertEqual(mapped.content_hash, fixture.mapping.content_hash)
                self.assertEqual(
                    discovered.access.context.allowed_company_ids, (8, 4, 10)
                )
                self.assertEqual(
                    mapped.destination_binding, fixture.destination_binding
                )
                self.assertEqual(
                    mapped.source_package_hash, fixture.mapping.source_package_hash
                )
                self.assertNotIn("fictional-destination-reader", repr(discovered))
                self.assertEqual(tuple(fixture.source_fake.calls), source_calls)
                calls = fixture.transport.calls[destination_call_count:]
                self.assertEqual(
                    sum(
                        url.endswith("/res.company/search_read")
                        and payload.get("fields") != ["id"]
                        for url, payload, _ in calls
                    ),
                    3,
                )
                self.assertTrue(
                    all(
                        url.endswith(
                            (
                                "/web/version",
                                "/res.company/search_read",
                                "/res.company/has_access",
                                "/res.users/context_get",
                                "/res.users/search_read",
                            )
                        )
                        for url, _, _ in calls
                    )
                )
                self.assertLessEqual(timings.connection_count, 20)
                self.assertLessEqual(timings.schema_check_count, 20)
                self.assertLessEqual(len(sql), 280)
                self.assertEqual(timings.lock_retry_count, 0)
                self.assertIsNone(getattr(_read_databases, "connections", None))

    def test_mapping_feeds_actual_matching_and_protected_draft(self):
        fixture = fixtures.company_destination_fixture(self, "20.0", "LOCAL")
        runtime = self._runtime(fixture)
        mapped = runtime.mapping.verify_mapping(
            self._discover(runtime, fixture), _PAIRS, actor=LOCAL_ACTOR
        )
        checked = runtime.matching.check(
            actor=LOCAL_ACTOR,
            inputs=fixture.inputs,
            mapping=mapped,
            choices=fixture.choices,
        )
        remote = tuple(fixture.transport.calls)
        draft = runtime.drafts.save_checked(
            fixture.inputs,
            mapped,
            checked,
            actor=LOCAL_ACTOR,
            group_id=str(uuid4()),
            operation_id=str(uuid4()),
            expected_revision=None,
        )
        self.assertEqual(draft.revision.request.mapping_hash, mapped.content_hash)
        self.assertEqual(draft.revision.to_dict()["state"], "DRAFT")
        self.assertEqual(tuple(fixture.transport.calls), remote)

    def test_actor_binding_key_and_invalid_mapping_fail_before_rpc(self):
        fixture = fixtures.company_destination_fixture(self, "19.0", "REMOTE")
        runtime = self._runtime(fixture)
        discovered = self._discover(runtime, fixture)
        before = tuple(fixture.transport.calls)
        actor = Actor(
            replace(LOCAL_ACTOR.identity, subject_id="other"), LOCAL_ACTOR.capabilities
        )
        denied = Actor(LOCAL_ACTOR.identity, frozenset({Capability.PROJECT_VIEW}))
        with self.assertRaises(MigrationConflictError):
            runtime.mapping.verify_mapping(discovered, _PAIRS, actor=actor)
        with self.assertRaises(AuthorizationError):
            runtime.mapping.discover(
                fixture.source_binding.workspace_id,
                fixture.destination_binding,
                actor=denied,
            )
        with self.assertRaises(MigrationConflictError):
            runtime.mapping.discover(
                fixture.source_binding.workspace_id,
                fixture.source_binding,
                actor=LOCAL_ACTOR,
            )
        for bad in (
            _PAIRS[:2],
            (_PAIRS[0], _PAIRS[0], _PAIRS[2]),
            (OdooCompanyMappingPair(3, 99), *_PAIRS[1:]),
        ):
            with self.assertRaises(
                (MigrationConflictError, OdooCompanyTransferScopeError)
            ):
                runtime.mapping.verify_mapping(discovered, bad, actor=LOCAL_ACTOR)
        with self.assertRaises(OdooSourceCaptureCancelled):
            runtime.mapping.verify_mapping(
                discovered, _PAIRS, actor=LOCAL_ACTOR, cancellation=lambda: True
            )
        self.assertEqual(tuple(fixture.transport.calls), before)
        # Other vault roles cannot substitute for the normal destination transfer key.
        fixture.secret_store.delete(
            destination_transfer_credential_id(fixture.workspace)
        )
        store_target_credential(
            fixture.secret_store,
            fixture.workspace,
            TargetCredentialRole.READ,
            "not-destination",
            persistent=False,
        )
        store_target_credential(
            fixture.secret_store,
            fixture.workspace,
            TargetCredentialRole.WRITE,
            "not-destination-write",
            persistent=False,
        )
        with self.assertRaisesRegex(WorkspaceError, "current destination transfer key"):
            runtime.mapping.verify_mapping(discovered, _PAIRS, actor=LOCAL_ACTOR)
        self.assertEqual(tuple(fixture.transport.calls), before)

    def test_hierarchy_key_and_generation_changes_stop_at_bounds(self):
        fixture = fixtures.company_destination_fixture(self, "20.0", "REMOTE")
        runtime = self._runtime(fixture)
        discovered = self._discover(runtime, fixture)
        original_companies = fixture.transport.companies
        fixture.transport.companies = tuple(
            {**row, "name": "Changed company"} for row in original_companies
        )
        with self.assertRaises(ConnectorError):
            runtime.mapping.verify_mapping(discovered, _PAIRS, actor=LOCAL_ACTOR)
        fixture.transport.companies = original_companies
        # Compatible live company readings are insufficient if local key authority
        # changes during a remote phase. The final local fence rejects publication.
        rotated = False

        def rotate_once():
            nonlocal rotated
            if not rotated:
                rotated = True
                store_target_credential(
                    fixture.secret_store,
                    fixture.workspace,
                    TargetCredentialRole.DESTINATION_TRANSFER,
                    "replacement",
                    persistent=False,
                )

        runtime = self._runtime(fixture, rotate_once)
        with self.assertRaisesRegex(WorkspaceError, "current destination transfer key"):
            self._discover(runtime, fixture)
        self.assertTrue(rotated)
        binding = fixture.destination_binding
        fixture.ledger.declare(
            OdooDatabaseGeneration(
                binding.organization_id,
                binding.scope_hash,
                1,
                previous_generation_hash=binding.generation_hash,
                operation_id=str(uuid4()),
                actor=LOCAL_ACTOR.identity,
                declared_at=utc_now(),
                reason="Fictional reset",
            ),
            expected_generation_hash=binding.generation_hash,
        )
        before = tuple(fixture.transport.calls)
        with self.assertRaises(OdooDatabaseGenerationConflict):
            runtime.mapping.verify_mapping(discovered, _PAIRS, actor=LOCAL_ACTOR)
        self.assertEqual(tuple(fixture.transport.calls), before)
