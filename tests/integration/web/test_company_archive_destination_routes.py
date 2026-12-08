"""Reopen receiver-owned archived company data through the shared destination UI."""

from __future__ import annotations

from itertools import product
from pathlib import Path
from time import monotonic, sleep
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.adapters.odoo.company_destination_matching import (
    Json2CompanyDestinationMatchingGateway,
)
from impodo.adapters.odoo.company_scoped_capture import Json2CompanyScopedCapture
from impodo.adapters.odoo.connectors import Json2ReadConnector
from impodo.web.app import create_local_app
from impodo.web.routers.company_archive_destination import (
    company_archive_destination_href,
)
from tests.integration.odoo.test_company_destination_matching import (
    CompanyDestinationTransport,
)
from tests.integration.odoo.test_company_destination_setup_runtime import (
    accepted_group_source,
)
from tests.integration.web import test_company_source_routes as source_routes
from tests.integration.web.test_company_saved_data_routes import _field
from tests.support.browser_scenarios import (
    POST_HEADERS,
    ProjectSetupBrowserTestCase,
    _csrf,
)
from tests.support.database_probe import count_duckdb_statements


class CompanyArchiveDestinationRouteTests(ProjectSetupBrowserTestCase):
    def test_archive_origin_uses_collective_destination_form_both_majors_modes(self):
        for major, mode in product(("19.0", "20.0"), ("LOCAL", "REMOTE")):
            with self.subTest(major=major, mode=mode):
                self._scenario(major, mode)

    def test_authored_archive_matching_saves_review_without_load_authority(self):
        for major, mode in product(("19.0", "20.0"), ("LOCAL", "REMOTE")):
            with self.subTest(major=major, mode=mode):
                self._scenario(major, mode, authored=True)

    def _scenario(self, major, mode, *, authored=False):
        if authored:
            context, actor, source, owner, runtime, selection_hash, read, raw = source_routes.CompanySourceRouteTests._reviewed(self, major, mode)
            with (
                patch.object(runtime, "_reader_factory", lambda config: Json2ReadConnector(config, transport=read)),
                patch.object(runtime, "_gateway_factory", lambda config: Json2CompanyScopedCapture(config, read_transport=read, capture_transport=raw)),
            ):
                discovery = runtime.discover(owner.workspace_id, actor=actor)
                selected = runtime.save_reviewed_choice(discovery, (3, 7, 9), expected_selection_set_hash=selection_hash, actor=actor)
                plans = runtime.prepare_reviewed(owner.workspace_id, expected_package_revision=selected.revision, expected_selection_set_hash=selection_hash, actor=actor)
                published = runtime.publish_reviewed(owner.workspace_id, plans, expected_selection_set_hash=selection_hash, actor=actor)
                data = context.data_versions.get(owner.data_version_id, actor=actor)
                package = runtime.accept(owner.workspace_id, expected_data_version_revision=data.optimistic_revision, expected_package_revision=published.revision, operation_id=str(uuid4()), actor=actor)
        else:
            context, identity, _, owner, package, source = accepted_group_source(self, major, mode)
            actor = identity.actor
        archive = context.saved_odoo_company_archive
        group = context.company_transfer_group
        assert archive is not None and group is not None and package.company_acceptance is not None
        source_calls = tuple(source.calls)
        definition, retained = archive.saved_data.retain(
            owner.workspace_id, actor=actor, label="Fictional archive",
            operation_id=str(uuid4()), expected_acceptance_request_hash=package.company_acceptance.request_hash,
            expected_data_version_revision=context.data_versions.get(owner.data_version_id, actor=actor).optimistic_revision,
        )
        receiver = context.migration_projects.create(
            actor=actor, display_name="Fictional archive receiver", migration_purpose="Review archive",
            source_system_identity="Encrypted archive",
        )
        path = Path(self.temporary.name) / f"{uuid4()}.impodo"
        archive.export_version(
            definition.project_id, definition.saved_data_id, retained.version_number,
            destination=path, password="fictional archive password", actor=actor,
        )
        imported = archive.retain_import(
            receiver.project_id, path, password="fictional archive password", actor=actor,
        )
        path.unlink()
        accepted = archive.accept_source_import(
            receiver.project_id, imported.import_id, actor=actor, expected_import_hash=imported.content_hash,
            expected_project_revision=receiver.optimistic_revision,
        )
        receipt = accepted.company_archive_acceptance
        assert receipt is not None
        url = company_archive_destination_href(receiver.project_id, receipt.data_version_id)
        self._assert_archive_overview(self.client, receiver.project_id, url)

        def post(suffix, payload):
            return self.client.post(url + suffix, data=payload, headers=POST_HEADERS, follow_redirects=False)

        page = self.client.get(url)
        self.assertEqual(page.status_code, 200, page.text)
        self.assertIn("Prepare archive destination", page.text)
        self.assertNotIn(source.config.api_key, page.text)
        self.assertEqual(self.client.get(
            company_archive_destination_href(owner.project_id, receipt.data_version_id)
        ).status_code, 404)
        prepare = {name: _field(page.text, name) for name in ("revision", "acceptance_request_hash")}
        prepare["csrf_token"] = _csrf(page.text)
        self.assertEqual(post("/prepare", {**prepare, "csrf_token": "forged"}).status_code, 403)
        self.assertEqual(post("/prepare", {**prepare, "revision": "999999"}).status_code, 422)
        self.assertEqual(post("/prepare", prepare).status_code, 303)
        self.assertEqual(post("/prepare", prepare).status_code, 303)
        self._assert_archive_overview(self.client, receiver.project_id, url)
        page = self.client.get(url)
        self.assertEqual(page.status_code, 200, page.text)
        self.assertIn("Archive destination preparation", page.text)
        fake_destination = CompanyDestinationTransport(major, fields={source.model: source.fields}, rows={
            i: {source.model: ({"id": 999, "name": "Shared record", "factor": 1.25, "contextual_value": value},)}
            for i, value in ((4, "Different North"), (8, False), (10, "Branch"))
        }) if authored else CompanyDestinationTransport(major)
        with (
            patch(
                "impodo.web.composition.target_readers.Json2ReadConnector",
                side_effect=lambda config: Json2ReadConnector(config, transport=fake_destination),
            ),
            patch.object(group.matching, "_gateway_factory", lambda workspace, secret, cancellation: Json2CompanyDestinationMatchingGateway(workspace, secret, transport=fake_destination, cancellation=cancellation)),
        ):
            connection = {name: _field(page.text, name) for name in ("revision", "acceptance_request_hash")}
            connection.update({
                "csrf_token": _csrf(page.text), "odoo_connection_mode": mode,
                "odoo_base_url": "http://127.0.0.1:18070" if mode == "LOCAL" else "https://destination.example.test",
                "odoo_database": "fictional-destination", "read_api_key": "fictional-destination-reader",
                "read_api_key_storage": "vault",
            })
            denied = post("/connection", {**connection, "odoo_base_url": source.config.base_url, "odoo_database": source.config.database})
            self.assertEqual(denied.status_code, 422)
            self.assertFalse(fake_destination.calls)
            self.assertEqual(post("/connection", connection).status_code, 303)
            page = self.client.get(url)
            self.assertEqual(page.status_code, 200, page.text)
            form = {
                name: _field(page.text, name) for name in (
                    "revision", "acceptance_request_hash", "review_token",
                    "mapping_operation_id", "expected_mapping_revision",
                )
            }
            form["csrf_token"] = _csrf(page.text)
            self.assertEqual(post("/mapping", {**form, "destination_company": ["1", "1", "3"]}).status_code, 422)
            self.assertEqual(post("/mapping", {**form, "destination_company": ["1", "2", "3"]}).status_code, 303)
            remote_calls = tuple(fake_destination.calls)
            page = self.client.get(url)
            self.assertEqual(page.status_code, 200, page.text)
            self.assertIn("Company matches saved", page.text)
            if authored:
                self.assertIn("Match records in all companies", page.text)
            else:
                self.assertNotIn("Match records in all companies", page.text)
            self.assertNotIn(source.config.api_key, page.text)
            self.assertNotIn("fictional-destination-reader", page.text)
            self.assertEqual(tuple(fake_destination.calls), remote_calls)
            if authored:
                matching = url + "/matching"
                desc = group.source.describe_archive(
                    receiver.project_id, receipt.data_version_id, actor=actor,
                    expected_acceptance_request_hash=receipt.request_hash,
                )
                selected = group.mapping_selection.current_archive(
                    receiver.project_id, receipt.data_version_id, actor=actor,
                    expected_acceptance_request_hash=receipt.request_hash,
                )
                assert selected is not None
                self.assertEqual(selected.receipt.request.acceptance, desc.acceptance)
                self.assertIsNone(group.drafts.current_archive(receiver.project_id, receipt.data_version_id, actor=actor, expected_acceptance_request_hash=receipt.request_hash))
                page = self.client.get(matching)
                self.assertEqual(page.status_code, 200, page.text)
                self.assertEqual(tuple(fake_destination.calls), remote_calls)
                key = next(column.stable_key for column in desc.datasets[0].columns if column.source_name == "name")
                choices = {field: _field(page.text, field) for field in ("operation_id", "expected_revision", "mapping_receipt_hash", "metadata_hash")}
                choices.update({"csrf_token": _csrf(page.text), "primary_key": key, "second_key": "", "third_key": "", "first_scope": "", "second_scope": "", "handling": "transfer"})
                self.assertEqual(post("/matching", {**choices, "metadata_hash": "stale"}).status_code, 422)
                self.assertEqual(tuple(fake_destination.calls), remote_calls)
                response = post("/matching", choices)
                self.assertEqual(response.status_code, 303, response.text)
                progress = response.headers["location"]
                deadline = monotonic() + 120
                while monotonic() < deadline:
                    result = self.client.get(progress, follow_redirects=False)
                    if result.status_code == 303:
                        break
                    self.assertEqual(result.status_code, 200, result.text)
                    self.assertNotIn("Record matching stopped", result.text)
                    sleep(1)
                else:
                    self.fail("Archive matching did not finish")
                page = self.client.get(matching)
                self.assertEqual(page.status_code, 200, page.text)
                self.assertIn("Archive matching review saved", page.text)
                self.assertNotIn("Load checked updates", page.text)
                self.assertNotIn("Approve group review", page.text)
                draft = group.drafts.current_archive(receiver.project_id, receipt.data_version_id, actor=actor, expected_acceptance_request_hash=receipt.request_hash)
                assert draft is not None
                remote_calls = tuple(fake_destination.calls)
                details = self.client.get(matching + f"?review_record=1&review_draft_hash={draft.revision.content_hash}")
                self.assertEqual(details.status_code, 200, details.text)
                self.assertIn("Compared field values", details.text)
                self.assertEqual(tuple(fake_destination.calls), remote_calls)
                self.assertFalse(any(call[0].endswith(("/write", "/create", "/unlink", "/load")) for call in remote_calls))
            # A fresh local application and browser session can reopen the
            # exact saved selection without another destination discovery.
            reopened = create_local_app(
                self.temporary.name, launch_token="archive-reopen", session_secret="archive-reopen-session",
                secret_store=self.secrets,
            )
            with TestClient(reopened) as browser:
                self.assertEqual(browser.get("/launch?token=archive-reopen", follow_redirects=False).status_code, 303)
                page = browser.get(url)
                self.assertEqual(page.status_code, 200, page.text)
                self.assertIn("Company matches saved", page.text)
                if authored:
                    self.assertIn("Match records in all companies", page.text)
                    review = browser.get(url + "/matching")
                    self.assertEqual(review.status_code, 200, review.text)
                    self.assertIn("Archive matching review saved", review.text)
                else:
                    self.assertNotIn("Match records in all companies", page.text)
                self._assert_archive_overview(browser, receiver.project_id, url)
            self.assertEqual(tuple(fake_destination.calls), remote_calls)
        self.assertEqual(tuple(source.calls), source_calls)

    def _assert_archive_overview(self, browser, project_id, url):
        with collect_duckdb_request_timings() as timing, count_duckdb_statements() as sql:
            page = browser.get(f"/projects/{project_id}")
        self.assertEqual(page.status_code, 200, page.text)
        self.assertIn("Prepare archived company destination", page.text)
        self.assertIn(f'href="{url}"', page.text)
        self.assertNotIn("Open Test run", page.text)
        self.assertNotIn("Open workspace overview", page.text)
        self.assertEqual(timing.lock_retry_count, 0)
        self.assertLessEqual(timing.connection_count, 1)
        self.assertLessEqual(timing.schema_check_count, 1)
        self.assertLessEqual(len(sql), 20)
        print("archive overview", timing.connection_count, timing.schema_check_count, len(sql))
