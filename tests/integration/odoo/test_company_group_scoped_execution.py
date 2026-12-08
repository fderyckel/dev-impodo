"""Exercise exact scoped native updates, late parent drift and read-only recovery."""

from __future__ import annotations

import json
import unittest
from itertools import product
from uuid import uuid4

from impodo.adapters.duckdb.company_group_execution_journal import (
    DuckDbCompanyGroupExecutionJournal,
)
from impodo.adapters.duckdb.company_group_execution_repository import (
    DuckDbCompanyGroupExecutionRepository,
)
from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.adapters.duckdb.unit_of_work import _read_databases
from impodo.adapters.odoo.company_group_native_probe import (
    Json2CompanyNativeProbeGateway,
)
from impodo.application.data_version.company_group_execution_contracts import (
    CompanyGroupExecutionRequest,
)
from impodo.application.data_version.company_group_execution_service import (
    CompanyGroupExecutionService,
)
from impodo.application.data_version.company_group_native_dispatch import (
    CompanyGroupNativeDispatcher,
)
from impodo.domain.project.foundation import MigrationConflictError
from impodo.domain.workspace.errors import WorkspaceError
from impodo.web.composition.page_reads import run_local_operation_sync
from tests.integration.odoo import test_company_group_scoped_existing as scoped_fixtures
from tests.integration.odoo.test_company_context_relationship_matching import (
    CHILD,
    PARENT,
)
from tests.support.database_probe import count_duckdb_statements


class CompanyGroupScopedExecutionTests(unittest.TestCase):
    def test_existing_scoped_updates_and_read_only_recovery_both_majors_modes(self):
        for major, mode in product(("19.0", "20.0"), ("LOCAL", "REMOTE")):
            with self.subTest(major=major, mode=mode):
                self._native_case(major, mode, drift=None)

    def test_late_parent_replacement_blocks_unsent_and_unverified_updates(self):
        for drift in ("before_write", "after_write"):
            with self.subTest(drift=drift):
                self._native_case("20.0", "LOCAL", drift=drift)

    def test_direct_owner_drift_before_and_after_packet_never_redispatches(self):
        for drift in ("member_before", "member_after"):
            with self.subTest(drift=drift):
                self._native_case("20.0", "LOCAL", drift=drift)

    def _native_case(self, major, mode, *, drift):
        fixture, runtime, _compiled, args, source_calls = (
            scoped_fixtures.CompanyGroupScopedExistingTests._prepared(self, major, mode)
        )
        params = (fixture.inputs, fixture.mapping)
        preflight = runtime.approvals.check_and_record(
            *params, **args, operation_id=str(uuid4())
        )
        self.assertTrue(preflight.report.no_drift, preflight.report.blockers)
        confirmation = {
            **args,
            "preflight_operation_id": preflight.request.operation_id,
            "expected_preflight_hash": preflight.content_hash,
        }
        approval = runtime.approvals.approve(*params, **confirmation)
        project_id = preflight.request.owner.project_id
        writes = []
        originals = []
        membership_reads = []

        def replace_parent_ids(company):
            # The same portable keys now name different physical records.
            # A child-only key lookup would still look successful here.
            replacements = {}
            for row in fixture.transport.rows[company][PARENT]:
                previous = row["id"]
                originals.append((row, "id", previous))
                replacements[previous] = previous + 10000
                row["id"] = replacements[previous]
            for row in fixture.transport.rows[company][CHILD]:
                previous = row["parent_id"]
                originals.append((row, "parent_id", previous))
                row["parent_id"] = [replacements[previous[0]], previous[1]]

        def replace_member(company, ids=None, *, shared=False):
            # Keep the row accessible in the same fake context even after its
            # actual direct membership changes. Visibility is not ownership.
            for row in fixture.transport.rows[company][CHILD]:
                if ids is None or row["id"] in ids:
                    originals.append((row, "company_id", row["company_id"]))
                    row["company_id"] = False if shared else [999, "Other company"]

        def transport(url, headers, body, timeout, method):
            self.assertIsNone(getattr(_read_databases, "connections", None))
            payload = json.loads(body) if body else {}
            if url.endswith("/has_access") and payload.get("operation") == "write":
                return 200, True
            if url.endswith(f"/{CHILD}/search_read") and set(
                payload.get("fields", [])
            ) == {"id", "company_id"}:
                self.assertEqual(len(payload["domain"]), 1)
                field, operator, identifiers = payload["domain"][0]
                self.assertEqual((field, operator), ("id", "in"))
                self.assertLessEqual(len(identifiers), 500)
                membership_reads.append(tuple(identifiers))
            if url.endswith("/write"):
                company = payload["context"]["allowed_company_ids"][0]
                self.assertTrue(url.endswith(f"/{CHILD}/write"))
                self.assertEqual(set(payload["vals"]), {"x_setting"})
                self.assertEqual(len(payload["ids"]), 1)
                for row in fixture.transport.rows[company][CHILD]:
                    if row["id"] in payload["ids"]:
                        row.update(payload["vals"])
                writes.append((company, payload["ids"][0]))
                if drift == "after_write" and not originals:
                    replace_parent_ids(company)
                elif drift == "member_after" and not originals:
                    replace_member(company, payload["ids"], shared=True)
                return 200, True
            return fixture.transport(url, headers, body, timeout, method)

        class Gateway(Json2CompanyNativeProbeGateway):
            def writer(self, workspace, secret, scope):
                if drift == "before_write" and not originals:
                    company = workspace.odoo_operation_context["allowed_company_ids"][0]
                    replace_parent_ids(company)
                elif drift == "member_before" and not originals:
                    company = workspace.odoo_operation_context["allowed_company_ids"][0]
                    replace_member(company)
                return super().writer(workspace, secret, scope)

        repository = DuckDbCompanyGroupExecutionRepository(
            runtime.approvals._repository
        )
        gateway = Gateway(transport=transport)
        service = CompanyGroupExecutionService(
            fixture.access,
            fixture.admission_service,
            runtime.drafts,
            runtime.approvals._compiled,
            runtime.preflight,
            runtime.approvals,
            repository,
            gateway,
            local_operation=run_local_operation_sync,
        )
        journal = DuckDbCompanyGroupExecutionJournal(repository, fixture.state_reader)
        dispatch = CompanyGroupNativeDispatcher(
            service,
            repository,
            journal,
            fixture.admission_service,
            gateway,
            local_operation=run_local_operation_sync,
        )
        if drift is None:
            with (
                collect_duckdb_request_timings() as timing,
                count_duckdb_statements() as sql,
            ):
                result = dispatch.execute(
                    *params,
                    **confirmation,
                    expected_approval_hash=approval.content_hash,
                )
            self.assertEqual(timing.lock_retry_count, 0)
            self.assertLessEqual(timing.connection_count, 159)
            self.assertLessEqual(timing.schema_check_count, 143)
            self.assertLessEqual(len(sql), 1613)
            print(
                "direct-owner scoped dispatch",
                major,
                mode,
                timing.connection_count,
                timing.schema_check_count,
                len(sql),
            )
            self.assertTrue(result.complete)
            self.assertEqual(
                sorted(writes), [(4, 1101), (4, 1102), (8, 1103), (10, 1104)]
            )
            for company in (4, 8, 10):
                for row in fixture.transport.rows[company][CHILD]:
                    self.assertEqual(row["x_setting"], f"Setting {row['id'] - 1000}")
            status = dispatch.current_status(project_id, **args)
            self.assertEqual(status.stage, "GROUP_NATIVE_DISPATCH_VERIFIED")
            self.assertEqual(status.verified_children, 3)
            # Three initial grouped reads + two per packet + three
            # independent grouped child verifications (4 writes, 3 children).
            self.assertEqual(len(membership_reads), 14)
            self.assertEqual(sum(len(ids) == 2 for ids in membership_reads), 2)
        else:
            with self.assertRaises((MigrationConflictError, WorkspaceError)):
                dispatch.execute(
                    *params,
                    **confirmation,
                    expected_approval_hash=approval.content_hash,
                )
            self.assertEqual(
                len(writes), 0 if drift in {"before_write", "member_before"} else 1
            )
            status = dispatch.current_status(project_id, **args)
            self.assertEqual(status.stage, "GROUP_NATIVE_DISPATCH_STARTED")
            self.assertEqual(status.verified_children, 0)
            original = fixture.foundation.get_operation_intent(
                CompanyGroupExecutionRequest.operation_id_for(approval)
            )
            request = CompanyGroupExecutionRequest.from_dict(
                original.detail["execution_request"]
            )
            first_claim = next(
                child for child in request.children if child.update_count
            )
            run = journal.get_run(first_claim)
            self.assertIsNotNone(run)
            if drift in {"before_write", "member_before"}:
                self.assertNotIn("COMMITTED", {row.status.value for row in run.rows})
            elif drift == "member_after":
                self.assertIn("OUTCOME_UNKNOWN", {row.status.value for row in run.rows})
            # Reappearance of the original parent IDs is not consent to send
            # an uncertain or blocked child again.
            for row, field, value in originals:
                row[field] = value
        original_writes = tuple(writes)
        read_count = len(membership_reads)
        with (
            collect_duckdb_request_timings() as timing,
            count_duckdb_statements() as sql,
        ):
            recovered = dispatch.recover(
                *params,
                **args,
                expected_approval_hash=approval.content_hash,
            )
        self.assertEqual(timing.lock_retry_count, 0)
        if drift is None:
            self.assertTrue(recovered.complete)
            self.assertEqual(len(membership_reads) - read_count, 6)
            self.assertLessEqual(timing.connection_count, 41)
            self.assertLessEqual(timing.schema_check_count, 41)
            self.assertLessEqual(len(sql), 426)
            print(
                "direct-owner scoped recovery",
                major,
                mode,
                timing.connection_count,
                timing.schema_check_count,
                len(sql),
            )
        self.assertEqual(tuple(writes), original_writes)
        self.assertEqual(
            tuple(tuple(fake.calls) for fake in fixture.source_fakes), source_calls
        )
