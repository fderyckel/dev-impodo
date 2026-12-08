"""Exercise the actual composed multi-company saved-data browser workflow."""

from __future__ import annotations

import re
from itertools import product
from unittest.mock import patch
from uuid import uuid4

from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.adapters.odoo.company_scoped_capture import Json2CompanyScopedCapture
from impodo.adapters.odoo.connectors import Json2ReadConnector
from impodo.application.data_version.source_packages import SourcePackageState
from impodo.domain.odoo.company_scoped_capture import OdooCompanyCaptureSelection
from impodo.domain.odoo_database_binding import OdooDatabaseBindingRole
from impodo.domain.project.foundation import MigrationConflictError
from impodo.web.composition.database_bindings import review_database_binding
from impodo.web.routers.company_archive_destination import (
    company_archive_destination_href,
)
from impodo.web.target_credentials import (
    TargetCredentialRemovalReason,
    TargetCredentialRole,
    delete_target_credential,
    store_target_credential,
)
from tests.integration.odoo.test_company_destination_setup_runtime import (
    accepted_group_source,
)
from tests.support.browser_scenarios import (
    POST_HEADERS,
    ProjectSetupBrowserTestCase,
    _csrf,
)
from tests.support.database_probe import count_duckdb_statements

_PASSWORD = "Fictional browser archive password"


def _field(html: str, name: str) -> str:
    match = re.search(fr'name="{name}" value="([^"]+)"', html)
    assert match is not None, f"Missing field: {name}"
    return match.group(1)


class CompanySavedDataRouteTests(ProjectSetupBrowserTestCase):
    def _retain_form(self, page, *, refresh=False):
        fields = ("workspace_id", "acceptance_request_hash", "data_version_revision", "operation_id")
        if refresh:
            fields += ("group", "revision", "latest_version_hash")
        return {
            "csrf_token": _csrf(page.text),
            **{name: _field(page.text, name) for name in fields},
            **({} if refresh else {"label": "Fictional saved companies"}),
        }

    def _post_form(self, path, form):
        return self.client.post(path, data=form, headers=POST_HEADERS, follow_redirects=False)

    def test_offline_retain_export_import_both_majors_and_modes(self):
        for major, mode in product(("19.0", "20.0"), ("LOCAL", "REMOTE")):
            with self.subTest(major=major, mode=mode):
                self._scenario(major, mode)

    def _scenario(self, major, mode):
        context, identity, state, owner, package, fake = accepted_group_source(self, major, mode)
        actor = identity.actor
        archive = context.saved_odoo_company_archive
        assert archive is not None
        self.assertIsNotNone(package.company_acceptance)
        url = f"/projects/{owner.project_id}/saved-odoo-data"
        source_url = f"{url}?source_workspace_id={state.workspace_id}"
        calls = tuple(fake.calls)
        with (
            patch("impodo.web.routers.saved_odoo_data.saved_source_companies", side_effect=AssertionError("Source must remain offline")),
            collect_duckdb_request_timings() as page_timing,
            count_duckdb_statements() as page_sql,
        ):
            page = self.client.get(source_url)
        self.assertEqual(page.status_code, 200, page.text)
        self.assertIn("Save multi-company capture", page.text)
        self.assertNotIn("Save capture configuration", page.text)
        self.assertNotIn(fake.config.api_key, page.text)
        self.assertLessEqual(page_timing.connection_count, 3)
        self.assertLessEqual(page_timing.schema_check_count, 3)
        self.assertLessEqual(len(page_sql), 55)
        form = self._retain_form(page)
        retain_url = url + "/retain-company-capture"
        self.assertEqual(self._post_form(retain_url, {**form, "csrf_token": "forged"}).status_code, 403)
        self.assertEqual(self._post_form(retain_url, {**form, "data_version_revision": "999"}).status_code, 422)
        with collect_duckdb_request_timings() as retention_timing, count_duckdb_statements() as retention_sql:
            saved = self._post_form(retain_url, form)
        self.assertEqual(saved.status_code, 303, saved.text)
        self.assertLessEqual(retention_timing.connection_count, 10)
        self.assertLessEqual(retention_timing.schema_check_count, 10)
        self.assertLessEqual(len(retention_sql), 140)
        self.assertEqual(self._post_form(retain_url, form).headers["location"], saved.headers["location"])
        group_url = saved.headers["location"]
        group_id = group_url.split("group=")[1]
        definition, first = archive.saved_data.repository.get_latest_company_version(owner.project_id, group_id)
        self.assertEqual(definition.company_set_count, 3)
        self.assertEqual(first.version_number, 1)
        with collect_duckdb_request_timings() as group_timing, count_duckdb_statements() as group_sql:
            group_page = self.client.get(group_url)
        self.assertEqual(group_page.status_code, 200, group_page.text)
        self.assertIn("Download protected package", group_page.text)
        self.assertNotIn("Restore all", group_page.text)
        self.assertLessEqual(group_timing.connection_count, 3)
        self.assertLessEqual(group_timing.schema_check_count, 3)
        self.assertLessEqual(len(group_sql), 55)
        if major == "20.0" and mode == "REMOTE":
            self._refresh(context, identity, state, fake, url, group_url, definition, first)
            calls = tuple(fake.calls)
        download_url = f"{url}/{group_id}/versions/1/download"
        download = {"csrf_token": _csrf(group_page.text), "company_set": "yes", "package_password": _PASSWORD}
        self.assertEqual(self._post_form(download_url, {**download, "include_destination_profiles": "yes"}).status_code, 422)
        response = self._post_form(download_url, download)
        self.assertEqual(response.status_code, 200, response.text if response.status_code != 200 else "")
        self.assertIn("saved-odoo-v1.impodo", response.headers["content-disposition"])
        self.assertEqual(tuple(fake.calls), calls)
        receiver = context.migration_projects.create(
            actor=actor, display_name="Independent fictional receiving project",
            migration_purpose="Receive frozen company archive", source_system_identity="Archive",
        )
        import_url = f"/projects/{receiver.project_id}/saved-odoo-data/import"
        def import_file(password):
            return self.client.post(
                import_url, data={"csrf_token": self.csrf, "package_password": password, "company_set": "yes"},
                files={"package_file": ("saved.impodo", response.content, "application/octet-stream")},
                headers=POST_HEADERS, follow_redirects=False,
            )
        self.assertEqual(import_file("incorrect password").status_code, 422)
        self.assertFalse(context.data_versions.list(receiver.project_id, actor=actor))
        imported = import_file(_PASSWORD)
        self.assertEqual(imported.status_code, 303, imported.text)
        roots = context.data_versions.list(receiver.project_id, actor=actor)
        self.assertEqual(len(roots), 1)
        self.assertEqual(imported.headers["location"], company_archive_destination_href(receiver.project_id, roots[0].data_version_id))
        received = context.data_version_source_projection.packages.repository.get_source_package(roots[0].data_version_id)
        assert received is not None
        self.assertEqual(received.state, SourcePackageState.FROZEN)
        self.assertIsNotNone(received.company_archive_acceptance)
        self.assertIsNone(received.company_acceptance)
        self.assertFalse(context.migration_workspaces.list_for_project(receiver.project_id, actor=actor))
        self.assertEqual(import_file(_PASSWORD).status_code, 303)
        self.assertEqual(context.data_versions.list(receiver.project_id, actor=actor), roots)
        self.assertEqual(tuple(fake.calls), calls)

    def _refresh(self, context, identity, state, fake, url, group_url, definition, first):
        actor = identity.actor
        page = self.client.get(group_url)
        self.assertIn("Capture a fresh version", page.text)
        start_url = f"{url}/{definition.saved_data_id}/start-company-refresh"
        start_form = {"csrf_token": _csrf(page.text), "revision": _field(page.text, "revision"), "latest_version_hash": _field(page.text, "latest_version_hash")}
        capture_calls = tuple(fake.calls)
        self.assertEqual(self._post_form(start_url, {**start_form, "latest_version_hash": "forged"}).status_code, 422)
        started = self._post_form(start_url, start_form)
        self.assertEqual(started.status_code, 303, started.text)
        self.assertEqual(self._post_form(start_url, start_form).headers["location"], started.headers["location"])
        self.assertEqual(tuple(fake.calls), capture_calls)
        workspace_id = started.headers["location"].split("/")[2]
        self.assertNotEqual(workspace_id, state.workspace_id)
        successor = context.migration_workspaces.get(workspace_id, actor=actor)
        new_state = context.queries.get(workspace_id)
        fresh = context.workspace_states.register(
            workspace_id, actor=actor, expected_revision=new_state.revision,
        )
        review_database_binding(
            context, fresh, OdooDatabaseBindingRole.SOURCE, actor=actor,
            scope=identity.organization_scope, authorization_receipt=identity.authorization,
        )
        store_target_credential(context.secret_store, fresh, TargetCredentialRole.READ, fake.config.api_key, persistent=False)
        runtime = context.company_source_capture
        with (
            patch.object(runtime, "_reader_factory", lambda config: Json2ReadConnector(config, transport=fake.read_transport)),
            patch.object(runtime, "_gateway_factory", lambda config: Json2CompanyScopedCapture(config, read_transport=fake.read_transport, capture_transport=fake.raw_transport)),
        ):
            discovered = runtime.discover(fresh.workspace_id, actor=actor)
            draft = runtime.save_choice(discovered, (3, 7, 9), actor=actor)
            plans = runtime.prepare(
                fresh.workspace_id,
                (OdooCompanyCaptureSelection(fake.model, ("contextual_value",), no_direct_membership=True),),
                expected_package_revision=draft.revision, actor=actor,
            )
            published = runtime.publish(fresh.workspace_id, plans, actor=actor)
        runtime.accept(
            fresh.workspace_id, expected_data_version_revision=context.data_versions.get(successor.data_version_id, actor=actor).optimistic_revision,
            expected_package_revision=published.revision, operation_id=str(uuid4()), actor=actor,
        )
        delete_target_credential(context.secret_store, fresh, TargetCredentialRole.READ, reason=TargetCredentialRemovalReason.USER_REQUESTED)
        calls = tuple(fake.calls)
        resumed = self._post_form(start_url, start_form)
        self.assertEqual(resumed.status_code, 303, resumed.text)
        self.assertEqual(resumed.headers["location"], group_url + f"&source_workspace_id={fresh.workspace_id}")
        self.assertEqual(tuple(fake.calls), calls)
        page = self.client.get(resumed.headers["location"])
        self.assertEqual(page.status_code, 200, page.text)
        self.assertIn("Save next version", page.text)
        form = self._retain_form(page, refresh=True)
        self.assertEqual(self._post_form(url + "/retain-company-capture", form).status_code, 303)
        archive = context.saved_odoo_company_archive
        latest, second = archive.saved_data.repository.get_latest_company_version(definition.project_id, definition.saved_data_id)
        self.assertEqual(second.version_number, 2)
        _, still_first = archive.saved_data.repository.get_company_version(definition.project_id, definition.saved_data_id, 1)
        self.assertEqual(still_first, first)
        self.assertEqual(latest.latest_version, 2)
        compared = self.client.get(group_url + "&version=2&compare=yes")
        self.assertEqual(compared.status_code, 200, compared.text)
        self.assertIn("Changes · Versions 1 to 2", compared.text)
        self.assertIn("Company 1 (overlapping records)", compared.text)
        saved = archive.saved_data
        recovery = context.saved_odoo_read_use_recovery
        saved_ids = (definition.project_id, definition.saved_data_id)
        original = saved._verify_retained

        def observe(*args, **kwargs):
            older, = recovery.review(*saved_ids, 1, actor=actor)
            newer, = recovery.review(*saved_ids, 2, actor=actor)
            self.assertEqual(older.holder, newer.holder)
            self.assertIsNotNone(older.holder)
            self.assertEqual(older.claims, newer.claims)
            with self.assertRaises(MigrationConflictError):
                recovery.recover(*saved_ids, 1, older.claim.use_id, expected_evidence_hash=older.content_hash, actor=actor)
            return original(*args, **kwargs)

        with (
            patch.object(saved, "_verify_retained", side_effect=observe),
            patch.object(saved.repository, "release_version_uses", side_effect=RuntimeError("Fictional group comparison interruption")),
            self.assertRaisesRegex(RuntimeError, "comparison interruption"),
        ):
            saved.compare_previous(*saved_ids, 2, actor=actor)
        older, = recovery.review(*saved_ids, 1, actor=actor)
        newer, = recovery.review(*saved_ids, 2, actor=actor)
        recovery.recover(*saved_ids, 1, older.claim.use_id, expected_evidence_hash=older.content_hash, actor=actor)
        self.assertFalse(recovery.review(*saved_ids, 1, actor=actor))
        self.assertFalse(recovery.review(*saved_ids, 2, actor=actor))
        self.assertEqual(
            saved.repository.get_read_use(*saved_ids, 1, older.claim.use_id)[2].recovered_at,
            saved.repository.get_read_use(*saved_ids, 2, newer.claim.use_id)[2].recovered_at,
        )
        self.assertEqual(tuple(fake.calls), calls)
