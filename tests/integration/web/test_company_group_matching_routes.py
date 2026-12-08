"""Authored company source -> durable mapping -> shared group matching in browser."""
from __future__ import annotations

import json
import unittest
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.adapters.duckdb.unit_of_work import _read_databases
from impodo.adapters.odoo.company_destination_matching import (
    Json2CompanyDestinationMatchingGateway,
)
from impodo.adapters.odoo.company_group_native_probe import Json2CompanyNativeProbeGateway
from impodo.adapters.odoo.company_scoped_capture import Json2CompanyScopedCapture
from impodo.adapters.odoo.connectors import Json2ReadConnector
from impodo.domain.project.foundation import MigrationFoundationError
from impodo.web.presenters.company_destination import (
    company_destination_href,
    company_review_record,
    company_review_record_position,
)
from tests.integration.odoo.test_company_destination_matching import (
    CompanyDestinationTransport,
)
from tests.integration.web import test_company_source_routes as fixtures
from tests.integration.web.test_company_destination_routes import _hidden
from tests.support.browser_scenarios import (
    POST_HEADERS,
    ProjectSetupBrowserTestCase,
    _csrf,
)
from tests.support.database_probe import count_duckdb_statements


class CompanyReviewPaginationTests(unittest.TestCase):
    def test_one_record_field_page_and_membership_labels(self):
        """Pure browser projection bounds DOM rows and omits raw private IDs."""
        def company(identifier, name):
            return SimpleNamespace(company=SimpleNamespace(company_id=identifier, name=name))

        source_access = SimpleNamespace(companies=(company(3, "North"),))
        dest_access = SimpleNamespace(companies=(company(4, "New North"),))
        projection = SimpleNamespace(
            source_scope=SimpleNamespace(choice=SimpleNamespace(selected=source_access, discovery=source_access)),
            destination_choice=SimpleNamespace(discovery=dest_access),
            contexts=(SimpleNamespace(
                source=SimpleNamespace(context_hash="fictional-context", company_id=3),
                destination_company=dest_access.companies[0].company,
            ),),
        )
        description = SimpleNamespace(
            datasets=(SimpleNamespace(dataset_id="fictional", name="x.custom"),),
            models=(SimpleNamespace(name="x.custom", label="Fictional values", fields=()),),
        )
        comparisons = tuple({
            "effect": {"field_name": f"field_{ordinal}", "value_scope": "COMPANY"},
            "comparisons": [{
                "source_context_hashes": ["fictional-context"], "status": "DIFFERENT",
                "source_value": {"kind": 1, "text": f"Captured {ordinal}"},
                "destination_value": {"kind": 2, "text": "False"},
            }],
        } for ordinal in range(21))
        row = {
            "dataset_id": "fictional", "row_ordinal": 1,
            "identity": {"decisions": [{"context_hash": "fictional-context", "status": "MATCHED", "destination_record_id": 987654}]},
            "comparisons": comparisons,
            "decision": {
                "status": "UPDATE_CANDIDATE", "issues": [],
                "effects": [{"action": "UPDATE_CANDIDATE", "issues": []} for _ in comparisons],
                "membership": {"action": "KEEP_DESTINATION"},
            },
            "source_membership": {
                "field_name": "company_ids", "observed_source_company_ids": [3, 123456],
                "mapped_memberships": [{"destination_company_id": 4}],
            },
            "impact": {"direct": {"observed_selected_company_ids": [4], "observed_outside_company_ids": [654321]}},
        }
        args = dict(record_number=1, record_count=1, revision=1, draft_hash="fictional")
        first = company_review_record(row, description, projection, field_page=1, **args)
        last = company_review_record(row, description, projection, field_page=2, **args)
        self.assertEqual((first.field_pages, len(first.fields), len(last.fields)), (2, 20, 1))
        self.assertEqual(last.fields[0].source, "Captured 20")
        self.assertEqual(last.fields[0].destination, "False (boolean)")
        self.assertEqual(last.fields[0].companies, ("North → New North",))
        self.assertEqual(first.membership[0][1], "North, 1 company names unavailable")
        self.assertEqual(first.membership[2][1], "New North, 1 company names unavailable")
        self.assertNotIn("987654", str(first.matches))
        with self.assertRaises(MigrationFoundationError):
            company_review_record(row, description, projection, field_page=3, **args)
        manifest = SimpleNamespace(row_count=3, pages=(
            SimpleNamespace(page_number=1, row_count=2),
            SimpleNamespace(page_number=2, row_count=1),
        ))
        self.assertEqual(company_review_record_position(manifest, 2), (1, 1))
        self.assertEqual(company_review_record_position(manifest, 3), (2, 0))
        with self.assertRaises(MigrationFoundationError):
            company_review_record_position(manifest, 4)


class CompanyGroupMatchingRouteTests(ProjectSetupBrowserTestCase):
    def test_authored_group_check_and_reopen(self):
        # All versions and connection modes are exercised using the same
        # genuine source/destination adapters with controlled transports.
        for version, mode in (("19.0", "LOCAL"), ("19.0", "REMOTE"), ("20.0", "LOCAL"), ("20.0", "REMOTE")):
            with self.subTest(version=version, mode=mode):
                self._scenario(version, mode)

    def _scenario(self, version, mode):
        context, actor, source, owner, source_runtime, selection_hash, read, raw = fixtures.CompanySourceRouteTests._reviewed(self, version, mode)
        with (
            patch.object(source_runtime, "_reader_factory", lambda config: Json2ReadConnector(config, transport=read)),
            patch.object(source_runtime, "_gateway_factory", lambda config: Json2CompanyScopedCapture(config, read_transport=read, capture_transport=raw)),
        ):
            discovery = source_runtime.discover(owner.workspace_id, actor=actor)
            selected = source_runtime.save_reviewed_choice(discovery, (3, 7, 9), expected_selection_set_hash=selection_hash, actor=actor)
            plans = source_runtime.prepare_reviewed(owner.workspace_id, expected_package_revision=selected.revision, expected_selection_set_hash=selection_hash, actor=actor)
            published = source_runtime.publish_reviewed(owner.workspace_id, plans, expected_selection_set_hash=selection_hash, actor=actor)
            data = context.data_versions.get(owner.data_version_id, actor=actor)
            source_runtime.accept(owner.workspace_id, expected_data_version_revision=data.optimistic_revision, expected_package_revision=published.revision, operation_id=str(uuid4()), actor=actor)
        source_calls = tuple(source.calls)
        keep_case = (version, mode) in {("19.0", "LOCAL"), ("20.0", "REMOTE")}
        destination = CompanyDestinationTransport(version, fields={source.model: source.fields}, rows={
            i: {source.model: ({"id": 999, "name": "Shared record", "factor": 1.25, "contextual_value": value},)}
            for i, value in ((4, "Different North"), (8, False), (10, "Different Branch" if keep_case else "Branch"))
        })
        url = company_destination_href(owner.project_id, owner.workspace_id)
        group = context.company_transfer_group
        assert group is not None
        writes = []
        verification_blocked = (version, mode) == ("19.0", "REMOTE")
        hold_matching = (version, mode) == ("19.0", "LOCAL")
        matching_started = Event()
        matching_released = Event()

        def transport(*args):
            self.assertIsNone(getattr(_read_databases, "connections", None))
            url, _, body, _, _ = args
            payload = json.loads(body) if body else {}
            if url.endswith("/has_access") and payload.get("operation") == "write":
                return 200, True
            if url.endswith("/write"):
                company = payload["context"]["allowed_company_ids"][0]
                model = url.split("/")[-2]
                for row in destination.rows[company][model]:
                    if row["id"] in payload["ids"]:
                        row.update(payload["vals"])
                writes.append((company, model, payload["ids"]))
                return 200, None if verification_blocked else True
            if verification_blocked and writes and url.endswith(f"/{source.model}/search_read") and "contextual_value" in payload.get("fields", ()):
                return 403, {"message": "Controlled read-back interruption"}
            return destination(*args)

        def matching_gateway(state, secret, cancellation):
            if hold_matching and not matching_released.is_set():
                matching_started.set()
                self.assertTrue(matching_released.wait(30), "Controlled matching was not released")
            return Json2CompanyDestinationMatchingGateway(state, secret, transport=transport, cancellation=cancellation)

        native_gateway = Json2CompanyNativeProbeGateway(transport=transport)
        with (
            patch("impodo.web.composition.target_readers.Json2ReadConnector", side_effect=lambda config: Json2ReadConnector(config, transport=transport)),
            patch.object(group.matching, "_gateway_factory", matching_gateway),
            patch.object(group.execution, "_gateway", native_gateway),
            patch.object(group.execution._preparation, "_probe", native_gateway),
        ):
            page = self.client.get(url)
            self.assertEqual(page.status_code, 200, page.text)
            connection = self.client.post(url + "/connection", data={
                "csrf_token": _csrf(page.text), "revision": _hidden(page.text, "revision"),
                "acceptance_request_hash": _hidden(page.text, "acceptance_request_hash"),
                "odoo_connection_mode": mode,
                "odoo_base_url": "http://127.0.0.1:18070" if mode == "LOCAL" else "https://destination.example.test",
                "odoo_database": "fictional-destination", "read_api_key": "fictional-destination-reader", "read_api_key_storage": "vault",
            }, headers=POST_HEADERS, follow_redirects=False)
            self.assertEqual(connection.status_code, 303, connection.text)
            page = self.client.get(url)
            mapped = self.client.post(url + "/mapping", data={
                "csrf_token": _csrf(page.text), "revision": _hidden(page.text, "revision"),
                "acceptance_request_hash": _hidden(page.text, "acceptance_request_hash"),
                "review_token": _hidden(page.text, "review_token"),
                "mapping_operation_id": _hidden(page.text, "mapping_operation_id"),
                "expected_mapping_revision": _hidden(page.text, "expected_mapping_revision"),
                "destination_company": ["1", "2", "3"],
            }, headers=POST_HEADERS, follow_redirects=False)
            self.assertEqual(mapped.status_code, 303, mapped.text)
            page = self.client.get(url)
            matching = url + "/matching"
            self.assertIn(matching, page.text)
            before = tuple(destination.calls)
            page = self.client.get(matching)
            self.assertEqual(page.status_code, 200, page.text)
            self.assertEqual(tuple(destination.calls), before)
            self.assertIn(source.model, page.text)
            self.assertIn("1 logical records", page.text)
            self.assertNotIn(source.config.api_key, page.text)
            desc = group.source.describe(owner.workspace_id, actor=actor)
            key = next(c.stable_key for c in desc.datasets[0].columns if c.source_name == "name")
            form = {
                field: _hidden(page.text, field)
                for field in ("operation_id", "expected_revision", "mapping_receipt_hash", "metadata_hash")
            }
            form.update({"csrf_token": _csrf(page.text), "primary_key": key, "second_key": "", "third_key": "", "first_scope": "", "second_scope": "", "handling": "transfer"})

            def start(**overrides):
                return self.client.post(matching, data={**form, **overrides}, headers=POST_HEADERS, follow_redirects=False)

            self.assertEqual(start(primary_key="forged").status_code, 422)
            self.assertEqual(start(first_scope="forged_scope").status_code, 422)
            self.assertEqual(start(mapping_receipt_hash="wrong").status_code, 422)
            self.assertEqual(tuple(destination.calls), before)
            run = start()
            self.assertEqual(run.status_code, 303, run.text)
            progress = run.headers["location"]
            if hold_matching:
                try:
                    self.assertTrue(matching_started.wait(30))
                    resumed = self.client.get(matching, follow_redirects=False)
                    self.assertEqual(resumed.status_code, 303)
                    self.assertEqual(resumed.headers["location"], progress)
                    self._assert_overview(owner.project_id, progress, "Checking company records", "Stage 4 of 6", destination)
                finally:
                    matching_released.set()
            self._wait_for_review(progress)
            receipt = group.mapping_selection.current(owner.workspace_id, actor=actor)
            assert receipt is not None
            draft = group.drafts.load(owner.project_id, receipt.receipt.request.owner.group_id, actor=actor)
            self.assertEqual(draft.revision.request.mapping_selection_receipt_hash, receipt.receipt.content_hash)
            before = tuple(destination.calls)
            with patch.object(group.drafts, "read_page", wraps=group.drafts.read_page) as protected_page:
                page = self.client.get(matching)
                protected_page.assert_not_called()
                self.assertIn("Inspect saved record decisions", page.text)
                parameters = {"review_record": 1, "review_draft_hash": draft.revision.content_hash}
                self.assertEqual(self.client.get(matching, params={**parameters, "review_draft_hash": "wrong"}).status_code, 409)
                self.assertEqual(self.client.get(matching, params={**parameters, "review_record": 0}).status_code, 422)
                protected_page.assert_not_called()
                with collect_duckdb_request_timings() as detail_timing, count_duckdb_statements() as detail_sql:
                    detail = self.client.get(matching, params=parameters)
                protected_page.assert_called_once()
                self.assertEqual(detail.status_code, 200, detail.text)
                self.assertIn("Record 1 of 1", detail.text)
                self.assertIn("Saved record decisions", detail.text)
                self.assertIn("North → New North", detail.text)
                self.assertIn("Different North", detail.text)
                self.assertIn("Proposed update", detail.text)
                self.assertIn("contextual_value", detail.text)
                self.assertNotIn(source.config.api_key, detail.text)
                self.assertNotIn("fictional-destination-reader", detail.text)
                self.assertNotIn("<pre>999</pre>", detail.text)
                self.assertNotIn("Approve group review", detail.text)
                self.assertEqual(detail_timing.lock_retry_count, 0)
                self.assertLessEqual(detail_timing.connection_count, 19)
                self.assertLessEqual(detail_timing.schema_check_count, 18)
                self.assertLessEqual(len(detail_sql), 210)
                print("one group record details page", detail_timing.connection_count, detail_timing.schema_check_count, len(detail_sql))
            self.assertEqual(page.status_code, 200, page.text)
            self.assertIn("Saved group draft", page.text)
            self.assertIn("No load approved", page.text)
            self.assertIn("Safe preview · Odoo stays unchanged", page.text)
            self._assert_overview(owner.project_id, matching, "Review company matches", "Stage 4 of 6", destination)
            self.assertEqual(start().status_code, 303)
            self.assertEqual(start(handling="reuse_only").status_code, 422)
            self.assertEqual(start(operation_id=str(uuid4())).status_code, 422)
            self.assertEqual(tuple(source.calls), source_calls)
            self.assertEqual(tuple(destination.calls), before)

            branch_keep = None
            if keep_case:
                draft, page, branch_keep = self._exercise_keep(
                    matching, group, owner, actor, draft, destination,
                )
                self.assertFalse(writes)
                self.assertEqual(tuple(source.calls), source_calls)

            # Explicitly prepare the exact saved draft; the browser must not
            # approve or load on match/compile and all Odoo reads stay off-loop.
            self.assertEqual(draft.revision.request.totals.logical_updates, 1)
            self.assertIn("Prepare group review", page.text)
            prepare = self._review_form(page)
            before = tuple(destination.calls)
            self.assertEqual(self._review_post(matching, "prepare", prepare, draft_hash="wrong").status_code, 422)
            self.assertEqual(self._review_post(matching, "prepare", prepare, csrf_token="wrong").status_code, 403)
            self.assertEqual(tuple(destination.calls), before)
            outcome = self._review_post(matching, "prepare", prepare)
            self.assertEqual(outcome.status_code, 303, outcome.text)
            self._wait_for_review(outcome.headers["location"])
            with collect_duckdb_request_timings() as timings, count_duckdb_statements() as sql:
                page = self.client.get(matching)
            self.assertEqual(page.status_code, 200, page.text)
            self.assertIn("Prepared group", page.text)
            self.assertIn("Check group before approval", page.text)
            self.assertNotIn("Approve group review", page.text)
            self._assert_overview(owner.project_id, matching, "Review group transfer", "Stage 5 of 6", destination)
            print("compiled group page", version, mode, timings.connection_count, timings.schema_check_count, len(sql))
            self.assertEqual(timings.lock_retry_count, 0)
            # Same bounded local status owner now serves both approval and
            # execution controls (219 SQL observed versus 210 for approval alone).
            self.assertLessEqual(timings.connection_count, 18)
            self.assertLessEqual(timings.schema_check_count, 17)
            self.assertLessEqual(len(sql), 235)
            preflight = self._review_form(page, ("compilation_hash",))
            before = tuple(destination.calls)
            self.assertEqual(self._review_post(matching, "preflight", preflight, compilation_hash="wrong").status_code, 422)
            self.assertEqual(tuple(destination.calls), before)
            outcome = self._review_post(matching, "preflight", preflight)
            self.assertEqual(outcome.status_code, 303, outcome.text)
            self._wait_for_review(outcome.headers["location"])
            before = tuple(destination.calls)
            with collect_duckdb_request_timings() as timings, count_duckdb_statements() as sql:
                page = self.client.get(matching)
            self.assertEqual(page.status_code, 200, page.text)
            self.assertIn("Approve group review", page.text)
            self.assertIn("Safe preview · Odoo stays unchanged", page.text)
            self.assertEqual(tuple(destination.calls), before)
            print("preflight group page", version, mode, timings.connection_count, timings.schema_check_count, len(sql))
            self.assertEqual(timings.lock_retry_count, 0)
            self.assertLessEqual(timings.connection_count, 18)
            self.assertLessEqual(timings.schema_check_count, 17)
            self.assertLessEqual(len(sql), 235)
            approval = self._review_form(page, ("preflight_operation_id", "preflight_hash"))
            self.assertEqual(self._review_post(matching, "approve", approval, confirm_approval="no").status_code, 422)
            self.assertEqual(self._review_post(matching, "approve", approval, confirm_approval="yes", preflight_hash="wrong").status_code, 422)
            self.assertEqual(tuple(destination.calls), before)
            outcome = self._review_post(matching, "approve", approval, confirm_approval="yes")
            self.assertEqual(outcome.status_code, 303, outcome.text)
            self._wait_for_review(outcome.headers["location"])
            page = self.client.get(matching)
            self.assertEqual(page.status_code, 200, page.text)
            self.assertIn("Group review approved", page.text)
            self.assertNotIn("Approve group review", page.text)
            self._assert_overview(owner.project_id, matching, "Approved group review", "Stage 6 of 6", destination)
            self.assertEqual(tuple(destination.calls), before)
            self.assertEqual(tuple(source.calls), source_calls)
            self.assertNotIn(source.config.api_key, page.text)
            self.assertNotIn("Different North", page.text)
            self.assertNotIn("fictional-destination-reader", page.text)
            self.assertFalse(writes)
            self.assertIn("Load checked updates", page.text)
            self.assertIn("Odoo change · explicit action only", page.text)
            self.assertNotIn("Safe preview · Odoo stays unchanged", page.text)
            load = self._review_form(page, ("preflight_operation_id", "preflight_hash", "approval_hash"))
            self.assertEqual(self._review_post(matching, "execute", load, confirm_execute="no").status_code, 422)
            self.assertEqual(self._review_post(matching, "execute", load, confirm_execute="yes", approval_hash="wrong").status_code, 422)
            self.assertFalse(writes)
            self.assertEqual(tuple(destination.calls), before)
            outcome = self._review_post(matching, "execute", load, confirm_execute="yes")
            self.assertEqual(outcome.status_code, 303, outcome.text)
            self._wait_for_review(outcome.headers["location"], allow_interruption=verification_blocked)
            page = self.client.get(matching)
            self.assertEqual(page.status_code, 200, page.text)
            self.assertEqual(len(writes), 1)
            self.assertEqual(writes[0], (4, source.model, [999]))
            self.assertNotIn("Load checked updates", page.text)
            # A new or repeated forged load must never retransmit the native write.
            self.assertEqual(self._review_post(matching, "execute", load, confirm_execute="yes").status_code, 422)
            self.assertEqual(len(writes), 1)
            if verification_blocked:
                self.assertIn("Verify original load", page.text)
                self._assert_overview(owner.project_id, matching, "Verify original group load", "Stage 6 of 6", destination)
                recovery = self._review_form(page, ("approval_hash",))
                self.assertEqual(self._review_post(matching, "recover", recovery, confirm_recover="no").status_code, 422)
                self.assertEqual(self._review_post(matching, "recover", recovery, confirm_recover="yes", approval_hash="wrong").status_code, 422)
                verification_blocked = False
                outcome = self._review_post(matching, "recover", recovery, confirm_recover="yes")
                self.assertEqual(outcome.status_code, 303, outcome.text)
                self._wait_for_review(outcome.headers["location"])
                page = self.client.get(matching)
                self.assertEqual(page.status_code, 200, page.text)
            self.assertIn("Group load verified", page.text)
            self.assertIn("Safe preview · Odoo stays unchanged", page.text)
            self._assert_overview(owner.project_id, matching, "Group transfer verified", "Stage 6 of 6", destination)
            self.assertEqual(len(writes), 1)
            self.assertEqual(destination.rows[4][source.model][0]["contextual_value"], "North")
            if keep_case:
                self.assertEqual(destination.rows[10][source.model][0]["contextual_value"], "Different Branch")
                before = tuple(destination.calls)
                locked = self.client.get(matching, params={
                    "review_record": 1, "review_draft_hash": draft.revision.content_hash,
                })
                self.assertEqual(locked.status_code, 200, locked.text)
                self.assertNotIn("Remove KEEP choice", locked.text)
                (row,) = group.drafts.read_page(owner.project_id, draft.revision.request.owner.group_id, 1, actor=actor)
                self.assertEqual(self.client.post(
                    matching + "/records/1/keep",
                    data={
                        "csrf_token": _csrf(locked.text), "review_operation_id": str(uuid4()),
                        "mapping_receipt_hash": draft.revision.request.mapping_selection_receipt_hash,
                        "draft_revision": str(draft.revision.revision), "draft_hash": draft.revision.content_hash,
                        "comparison_hash": row["decision"]["comparison_hash"],
                        "effect_key": branch_keep, "keep_choice": "undo",
                    },
                    headers=POST_HEADERS, follow_redirects=False,
                ).status_code, 422)
                self.assertEqual(tuple(destination.calls), before)
            self.assertEqual(tuple(source.calls), source_calls)

    def _exercise_keep(self, matching, group, owner, actor, draft, destination):
        group_id = draft.revision.request.owner.group_id
        expected_keys = set()
        branch_key = None
        for target, choice in (("Different Branch", "keep"), ("Different North", "keep"), ("Different North", "undo")):
            (row,) = group.drafts.read_page(owner.project_id, group_id, 1, actor=actor)
            effect = next(
                decision["effect_key"]
                for compared, decision in zip(row["comparisons"], row["decision"]["effects"], strict=True)
                if any(item["destination_value"]["text"] == target for item in compared["comparisons"])
            )
            if branch_key is None:
                branch_key = effect
            detail = self.client.get(matching, params={
                "review_record": 1, "review_draft_hash": draft.revision.content_hash,
            })
            self.assertEqual(detail.status_code, 200, detail.text)
            self.assertIn(f'name="effect_key" value="{effect}"', detail.text)
            form = {
                name: _hidden(detail.text, name) for name in (
                    "review_operation_id", "mapping_receipt_hash", "draft_revision",
                    "draft_hash", "comparison_hash",
                )
            }
            form.update(csrf_token=_csrf(detail.text), effect_key=effect, keep_choice=choice)

            def post(**changes):
                return self.client.post(
                    matching + "/records/1/keep", data={**form, **changes},
                    headers=POST_HEADERS, follow_redirects=False,
                )

            before = tuple(destination.calls)
            self.assertEqual(post(csrf_token="wrong").status_code, 403)
            self.assertEqual(post(effect_key="sha256:" + "0" * 64).status_code, 422)
            self.assertEqual(post(comparison_hash="wrong").status_code, 422)
            self.assertEqual(post(draft_hash="stale").status_code, 422)
            self.assertEqual(tuple(destination.calls), before)
            started = post()
            self.assertEqual(started.status_code, 303, started.text)
            self._wait_for_review(started.headers["location"])
            before = tuple(destination.calls)
            self.assertEqual(post().status_code, 303)  # exact in-process replay
            self.assertEqual(post(keep_choice="undo" if choice == "keep" else "keep").status_code, 422)
            self.assertEqual(post(review_operation_id=str(uuid4())).status_code, 422)
            self.assertEqual(tuple(destination.calls), before)
            current = group.drafts.load(owner.project_id, group_id, actor=actor)
            self.assertEqual(current.revision.revision, draft.revision.revision + 1)
            draft = current
            (row,) = group.drafts.read_page(owner.project_id, group_id, 1, actor=actor)
            if choice == "keep":
                expected_keys.add(effect)
            else:
                expected_keys.remove(effect)
            self.assertEqual(set(row["decision"]["keep"]["keep_effect_keys"]), expected_keys)
            self.assertFalse(row["decision"]["keep"]["keep_membership"])
            self.assertIsNone(group.approvals.current_review(
                owner.project_id, group_id, actor=actor, expected_draft_revision=draft.revision.revision,
            ).approval)
        self.assertEqual(expected_keys, {branch_key})
        page = self.client.get(matching)
        self.assertEqual(page.status_code, 200, page.text)
        return draft, page, branch_key

    def _assert_overview(self, project_id, matching, title, stage, destination):
        before = tuple(destination.calls)
        with collect_duckdb_request_timings() as timing, count_duckdb_statements() as sql:
            page = self.client.get(f"/projects/{project_id}")
        self.assertEqual(page.status_code, 200, page.text)
        self.assertIn(title, page.text)
        self.assertIn(stage, page.text)
        self.assertIn(f'href="{matching}"', page.text)
        self.assertEqual(tuple(destination.calls), before)
        self.assertEqual(timing.lock_retry_count, 0)
        # Parent page reuses its one registry owner for these exact selected
        # group controls; neither row artifacts nor per-company stores open.
        self.assertLessEqual(timing.connection_count, 1)
        self.assertLessEqual(timing.schema_check_count, 1)
        self.assertLessEqual(len(sql), 100)
        print("group overview", title, timing.connection_count, timing.schema_check_count, len(sql))

    def _review_form(self, page, extra=()):
        form = {
            field: _hidden(page.text, field) for field in (
                "review_operation_id", "draft_revision", "draft_hash", "mapping_receipt_hash", *extra
            )
        }
        form["csrf_token"] = _csrf(page.text)
        return form

    def _review_post(self, matching, action, form, **overrides):
        return self.client.post(
            matching + "/review/" + action, data={**form, **overrides},
            headers=POST_HEADERS, follow_redirects=False,
        )

    def _wait_for_review(self, progress, *, allow_interruption=False):
        deadline = monotonic() + 90
        while monotonic() < deadline:
            result = self.client.get(progress, follow_redirects=False)
            if result.status_code == 303:
                return
            self.assertEqual(result.status_code, 200, result.text)
            if allow_interruption and "load or verification did not finish" in result.text:
                return
            self.assertNotIn("Record matching stopped", result.text)
            self.assertNotIn("review did not finish", result.text)
            sleep(2)
        self.fail("Group review did not finish")
