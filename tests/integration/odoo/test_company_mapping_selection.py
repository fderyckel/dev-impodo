"""Retain collective mapping decisions in the real group ledger before a draft."""

from __future__ import annotations

import unittest
from unittest.mock import patch
from uuid import uuid4

from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.adapters.duckdb.unit_of_work import _read_databases
from impodo.adapters.odoo.company_destination_matching import (
    Json2CompanyDestinationMatchingGateway,
)
from impodo.adapters.odoo.connectors import Json2ReadConnector
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationOperationReplayError,
)
from impodo.domain.shared.access import LOCAL_ACTOR
from impodo.web.composition.company_group_matching import (
    build_company_transfer_group_runtime,
)
from tests.integration.odoo import test_company_destination_admission as fixtures
from tests.support.database_probe import count_duckdb_statements


class CompanyMappingSelectionTests(unittest.TestCase):
    def test_commit_reply_lost_replay_revision_and_group_draft_lock(self):
        fixture = fixtures.company_destination_fixture(self, "20.0", "REMOTE")
        workspace_id = fixture.source_binding.workspace_id
        source_calls = tuple(fixture.source_fake.calls)

        def transport(url, headers, body, timeout, method):
            self.assertIsNone(getattr(_read_databases, "connections", None))
            return fixture.transport(url, headers, body, timeout, method)

        def make_runtime():
            return build_company_transfer_group_runtime(
                access=fixture.access,
                bindings=fixture.bindings,
                destination_workspaces=fixture.state_reader,
                secret_store=fixture.secret_store,
                foundation=fixture.foundation,
                artifacts=fixture.artifacts,
                project_evidence=fixture.project_evidence,
                gateway_factory=lambda state, secret, cancellation: Json2CompanyDestinationMatchingGateway(
                    state, secret, transport=transport, cancellation=cancellation,
                ),
            )

        actor = LOCAL_ACTOR
        with patch("impodo.web.composition.target_readers.Json2ReadConnector", side_effect=lambda config: Json2ReadConnector(config, transport=transport)):
            runtime = make_runtime()
            discovery = runtime.mapping.discover(workspace_id, fixture.destination_binding, actor=actor)
            pairs = fixture.mapping.reviewed_mapping.pairs
            op1 = str(uuid4())
            selection = runtime.mapping_selection
            commit = selection._repository.commit

            def lose_reply(*args, **kwargs):
                commit(*args, **kwargs)
                raise RuntimeError("Lost local commit reply")

            with patch.object(selection._repository, "commit", side_effect=lose_reply), self.assertRaisesRegex(RuntimeError, "Lost local commit reply"):
                selection.confirm(discovery, pairs, actor=actor, expected_revision=None, operation_id=op1)
            called = tuple(fixture.transport.calls)
            # A genuine fresh runtime authenticates the winning protected bytes.
            reopened = make_runtime()
            with collect_duckdb_request_timings() as timing, count_duckdb_statements() as sql:
                first = reopened.mapping_selection.current(workspace_id, actor=actor)
            self.assertIsNotNone(first)
            assert first is not None
            self.assertEqual(first.receipt.revision, 1)
            self.assertEqual(timing.lock_retry_count, 0)
            self.assertLessEqual(timing.connection_count, 11)
            self.assertLessEqual(timing.schema_check_count, 11)
            self.assertLessEqual(len(sql), 120)
            replay = reopened.mapping_selection.confirm(discovery, pairs, actor=actor, expected_revision=None, operation_id=op1)
            self.assertEqual(replay.receipt, first.receipt)
            self.assertEqual(tuple(fixture.transport.calls), called)
            with self.assertRaises(MigrationConflictError):
                reopened.mapping_selection.confirm(discovery, pairs, actor=actor, expected_revision=None, operation_id=str(uuid4()))
            self.assertEqual(tuple(fixture.transport.calls), called)
            second = reopened.mapping_selection.confirm(discovery, pairs, actor=actor, expected_revision=1, operation_id=str(uuid4()))
            self.assertEqual(second.receipt.revision, 2)
            called = tuple(fixture.transport.calls)
            with self.assertRaises(MigrationOperationReplayError):
                reopened.mapping_selection.confirm(discovery, pairs, actor=actor, expected_revision=None, operation_id=op1)
            self.assertEqual(tuple(fixture.transport.calls), called)
            checked = reopened.matching.check(actor=actor, inputs=fixture.inputs, mapping=second.mapping, choices=fixture.choices)
            with self.assertRaisesRegex(MigrationConflictError, "current company mapping selection"):
                reopened.drafts.save_checked(
                    fixture.inputs, second.mapping, checked, actor=actor,
                    group_id=str(uuid4()), operation_id=str(uuid4()), expected_revision=None,
                    mapping_selection_receipt_hash=second.receipt.content_hash,
                )
            # The exact previous receipt must not authorize publication even
            # when rechecking the same mapping pairs leaves its semantic hash unchanged.
            with self.assertRaisesRegex(MigrationConflictError, "current company mapping selection"):
                reopened.drafts.save_checked(
                    fixture.inputs, second.mapping, checked, actor=actor,
                    group_id=second.receipt.request.owner.group_id, operation_id=str(uuid4()), expected_revision=None,
                    mapping_selection_receipt_hash=first.receipt.content_hash,
                )
            draft = reopened.drafts.save_checked(
                fixture.inputs, second.mapping, checked, actor=actor,
                group_id=second.receipt.request.owner.group_id, operation_id=str(uuid4()), expected_revision=None,
                mapping_selection_receipt_hash=second.receipt.content_hash,
            )
            self.assertEqual(draft.revision.request.mapping_hash, second.mapping.content_hash)
            called = tuple(fixture.transport.calls)
            with self.assertRaisesRegex(MigrationConflictError, "already uses these company matches"):
                reopened.mapping_selection.confirm(discovery, pairs, actor=actor, expected_revision=2, operation_id=str(uuid4()))
            self.assertEqual(tuple(fixture.transport.calls), called)
            self.assertEqual(reopened.mapping_selection.current(workspace_id, actor=actor).receipt, second.receipt)
        self.assertEqual(tuple(fixture.source_fake.calls), source_calls)


if __name__ == "__main__":
    unittest.main()
