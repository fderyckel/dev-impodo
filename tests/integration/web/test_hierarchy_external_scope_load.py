"""Replay a populated external hierarchy through ordinary load preparation."""

import asyncio
from itertools import product
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from impodo.adapters.protected_evidence.credential_vault import MemorySecretStore
from impodo.domain.execution.odoo_scope import execution_api_scope
from impodo.domain.shared.access import CapabilityAuthorizationPolicy
from impodo.domain.workspace.workbench import WorkspaceStateService
from impodo.web.routers.transfer_load import build_transfer_load_router
from tests.application.workspace.test_category_transfer_execution import (
    _approved_fixture,
)
from tests.application.workspace.test_destination_matching import BINDING_HASH
from tests.application.workspace.test_hierarchy_update_transfer import (
    _PopulatedHierarchy,
)
from tests.application.workspace.test_transfer_review import _WorkspaceRepository
from tests.integration.web.test_scoped_transfer_load import _ScopedExecution
from tests.integration.web.test_transfer_load_routes import (
    _endpoint,
    _NoExecution,
    _Queries,
    _request,
)
from tests.support.identity import MutableLocalRequestIdentityResolver


class HierarchyExternalScopeLoadTests(TestCase):
    def test_final_prepare_rechecks_populated_hierarchy_scope_without_opening_writer(
        self,
    ):
        for major, mode in product((19, 20), ("LOCAL", "REMOTE")):
            with self.subTest(major=major, mode=mode):
                fixture, _match, _package, report, _records = _approved_fixture(
                    mode,
                    _PopulatedHierarchy(major),
                )
                fixture.requests.clear()
                repository = _WorkspaceRepository(fixture.workspace)
                execution = _ScopedExecution(fixture)
                writer = Mock(
                    side_effect=AssertionError("Preparation must not open a writer")
                )
                context = SimpleNamespace(
                    identity_resolver=MutableLocalRequestIdentityResolver(),
                    queries=_Queries(repository, fixture.selection, fixture.schema),
                    workspace_states=WorkspaceStateService(
                        repository, CapabilityAuthorizationPolicy()
                    ),
                    categorical_coverage=fixture.source_values,
                    secret_store=MemorySecretStore(),
                    read_identity_probe=lambda *_args, current=fixture: (
                        current.identity
                    ),
                    destination_match_reader=fixture.reader,
                    odoo_provenance=SimpleNamespace(
                        read_current_origins=lambda _workspace, *, dataset_id, current=fixture, **_kwargs: (
                            None,
                            current.origins[dataset_id],
                        ),
                        read_current_origins_by_dataset=lambda _workspace, *, dataset_ids, current=fixture, **_kwargs: {
                            dataset_id: current.origins[dataset_id]
                            for dataset_id in dataset_ids
                        },
                    ),
                    execution=_NoExecution(),
                    transfer_execution=execution,
                    write_executor_factory=writer,
                )
                with patch(
                    "impodo.web.routers.transfer_load.get_target_credential",
                    return_value=SimpleNamespace(
                        secret="fixture-key", binding_hash=BINDING_HASH
                    ),
                ):
                    response = asyncio.run(
                        _endpoint(
                            build_transfer_load_router(context), "prepare_transfer_load"
                        )(
                            _request(
                                "/transfer-load/prepare",
                                {
                                    "csrf_token": "csrf",
                                    "revision": str(fixture.workspace.revision),
                                    "preflight_hash": report.content_hash,
                                },
                            ),
                            fixture.workspace.workspace_id,
                        )
                    )
                self.assertEqual(response.status_code, 303)
                self.assertTrue(
                    response.headers["location"].endswith("/transfer-load/confirm")
                )
                self.assertEqual(len(fixture.requests), 1)
                self.assertIsNotNone(execution.staged)
                nodes = tuple(
                    row for row in execution.staged.rows if row.target_model == "x.node"
                )
                self.assertEqual(
                    tuple(
                        row.business_scope[1].key
                        for row in sorted(nodes, key=lambda row: row.source_row)
                    ),
                    (
                        ("North",),
                        ("North",),
                        ("South",),
                        ("South",),
                        ("North",),
                    ),
                )
                self.assertEqual(
                    execution_api_scope(execution.staged).write_fields("x.node"),
                    {"x_notes"},
                )
                self.assertFalse(
                    execution_api_scope(execution.staged).write_fields("x.region")
                )
                writer.assert_not_called()
