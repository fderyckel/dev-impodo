"""Browser company source capture reuses ordinary editor and the bounded worker."""
from __future__ import annotations

import re
from itertools import product
from time import monotonic, sleep
from unittest.mock import patch

from impodo.adapters.duckdb.unit_of_work import _read_databases
from impodo.adapters.odoo.company_scoped_capture import Json2CompanyScopedCapture
from impodo.adapters.odoo.connectors import Json2ReadConnector
from impodo.application.data_version.source_packages import SourcePackageState
from impodo.domain.odoo.contracts import MetadataRequest
from impodo.domain.odoo_capture import odoo_capture_selection_set_hash
from impodo.domain.odoo_database_binding import OdooDatabaseBindingRole
from impodo.domain.project.foundation import MigrationFoundationError
from impodo.web.composition.database_bindings import review_database_binding
from impodo.web.presenters.company_destination import company_destination_href
from impodo.web.routers.company_source import company_source_href
from impodo.web.target_credentials import (
    TargetCredentialRemovalReason,
    TargetCredentialRole,
    delete_target_credential,
    store_target_credential,
)
from tests.integration.odoo import test_company_scoped_capture as fixtures
from tests.support.browser_scenarios import (
    POST_HEADERS,
    ProjectSetupBrowserTestCase,
    ProjectWorkspaceBuilder,
    _csrf,
)
from tests.support.identity import resolve_local_actor


class CompanySourceRouteTests(ProjectSetupBrowserTestCase):
    def _reviewed(self, version, mode):
        context = self.app.state.context
        actor = resolve_local_actor(context)
        fake = fixtures._global_fixture(version, mode)
        fake.fields["active"] = fixtures._field("boolean")
        created = ProjectWorkspaceBuilder(context).create(
            name="Fictional company source", source_system="Synthetic Odoo", source_mode="ODOO",
        )
        state = context.workspace_states.update_target(
            created.workspace_id, actor=actor, expected_revision=created.revision,
            odoo_connection_mode=mode, odoo_base_url=fake.config.base_url,
            odoo_database=fake.config.database, intended_applications=(), intended_models=(fake.model,),
        )
        state = context.workspace_states.register(state.workspace_id, actor=actor, expected_revision=state.revision)
        identity = context.identity_resolver.resolve({"authenticated": True})
        review_database_binding(
            context, state, OdooDatabaseBindingRole.SOURCE, actor=actor,
            scope=identity.organization_scope, authorization_receipt=identity.authorization,
        )
        credential = store_target_credential(context.secret_store, state, TargetCredentialRole.READ, fake.config.api_key, persistent=False)

        def read(*args):
            self.assertIsNone(getattr(_read_databases, "connections", None))
            return fake.read_transport(*args)

        def raw(*args):
            self.assertIsNone(getattr(_read_databases, "connections", None))
            return fake.raw_transport(*args)

        reader = Json2ReadConnector(fake.config, transport=read)
        metadata = reader.get_model_metadata((MetadataRequest(fake.model, (), all_fields=True, include_unique_constraints=True),), include_create_defaults=False)
        context.schema_workspace.capture(
            state.workspace_id, metadata, read_credential_binding_hash=credential.binding_hash,
            read_identity=reader.probe_read_identity((fake.model,)), actor=actor,
        )
        state = context.workspace_states.update_schema_scope(
            state.workspace_id, actor=actor, expected_revision=state.revision,
            permitted_models=(fake.model,), relationship_decisions=(), relationship_root_models=(fake.model,),
        )
        chosen = context.sources.define_odoo_capture_selection(
            state.workspace_id, dataset_name="fictional_measure", model=fake.model,
            field_names=("name", "factor", "contextual_value"), include_archived=True,
            page_size=500, actor=actor,
        )
        owner = context.migration_workspaces.get(state.workspace_id, actor=actor)
        runtime = context.company_source_capture
        self.assertIsNotNone(runtime)
        return context, actor, fake, owner, runtime, odoo_capture_selection_set_hash((chosen,)), read, raw

    def test_review_capture_and_destination_handoff_both_majors_modes(self):
        for version, mode in product(("19.0", "20.0"), ("LOCAL", "REMOTE")):
            with self.subTest(version=version, mode=mode):
                self._case(version, mode)

    def _case(self, version, mode):
        context, _actor, fake, owner, runtime, selection_hash, read, raw = self._reviewed(version, mode)
        url = company_source_href(owner.project_id, owner.workspace_id)
        interrupt = version == "20.0" and mode == "REMOTE"
        original_accept = runtime.accept
        failed_once = False

        def accept(*args, **kwargs):
            nonlocal failed_once
            if interrupt and not failed_once:
                failed_once = True
                raise MigrationFoundationError("Fictional interruption before registry acceptance")
            return original_accept(*args, **kwargs)

        with (
            patch.object(runtime, "_reader_factory", lambda config: Json2ReadConnector(config, transport=read)),
            patch.object(runtime, "_gateway_factory", lambda config: Json2CompanyScopedCapture(config, read_transport=read, capture_transport=raw)),
            patch.object(runtime, "accept", side_effect=accept),
        ):
            before = tuple(fake.calls)
            ordinary_page = self.client.get(f"/workspaces/{owner.workspace_id}/sources")
            self.assertEqual(ordinary_page.status_code, 200, ordinary_page.text)
            self.assertIn(url + "/check", ordinary_page.text)
            self.assertIn("Choose multiple companies", ordinary_page.text)
            self.assertEqual(tuple(fake.calls), before)
            # Unreviewed hash / forged CSRF must never contact Odoo.
            def check(**overrides):
                return self.client.post(url + "/check", data={"csrf_token": self.csrf, "selection_hash": selection_hash, **overrides}, headers=POST_HEADERS, follow_redirects=False)
            self.assertEqual(check(csrf_token="wrong").status_code, 403)
            self.assertEqual(check(selection_hash="wrong").status_code, 422)
            self.assertEqual(tuple(fake.calls), before)
            page = check()
            self.assertEqual(page.status_code, 200, page.text)
            self.assertIn("Download and freeze selected companies", page.text)
            self.assertNotIn(fake.config.api_key, page.text)
            token = re.search(r'name="review_token" value="([^"]+)"', page.text)
            self.assertIsNotNone(token, page.text)
            assert token is not None
            reviewed_calls = tuple(fake.calls)
            def start(companies):
                return self.client.post(url + "/capture", data={"csrf_token": _csrf(page.text), "review_token": token.group(1), "company": companies}, headers=POST_HEADERS, follow_redirects=False)
            self.assertEqual(start(["1"]).status_code, 422)
            self.assertEqual(start(["1", "99"]).status_code, 422)
            self.assertEqual(start(["1", "1"]).status_code, 422)
            self.assertEqual(tuple(fake.calls), reviewed_calls)
            response = start(["1", "2", "3"])
            self.assertEqual(response.status_code, 303, response.text)
            progress = response.headers["location"]
            job_page = self.client.get(progress)
            self.assertEqual(job_page.status_code, 200, job_page.text)
            self.assertIn(progress + "/status", job_page.text)
            self.assertNotIn(fake.config.api_key, job_page.text)
            status = self._wait_for_job(progress)
            if interrupt:
                self.assertEqual(status["status"], "FAILED", status)
                published = context.data_versions.repository.get_source_package(owner.data_version_id)
                self.assertEqual(published.state, SourcePackageState.DRAFT)
                self.assertTrue(published.datasets)
                state = context.queries.get(owner.workspace_id)
                delete_target_credential(context.secret_store, state, TargetCredentialRole.READ, reason=TargetCredentialRemovalReason.USER_REQUESTED)
                after_publish = tuple(fake.calls)
                # The ordinary Source page must lead back to the exact group
                # draft, even if the browser closed before the freeze commit.
                old_page = self.client.get(f"/workspaces/{owner.workspace_id}/sources", follow_redirects=False)
                self.assertEqual(old_page.status_code, 303, old_page.text)
                self.assertEqual(old_page.headers["location"], url)
                resume_page = self.client.get(url)
                self.assertEqual(resume_page.status_code, 200, resume_page.text)
                self.assertIn("Finish freezing verified source", resume_page.text)
                retry = self.client.post(url + "/resume", data={"csrf_token": _csrf(resume_page.text), "package_revision": str(published.revision), "read_api_key": "", "remember_read_api_key": "0"}, headers=POST_HEADERS, follow_redirects=False)
                self.assertEqual(retry.status_code, 303, retry.text)
                status = self._wait_for_job(retry.headers["location"])
                self.assertEqual(tuple(fake.calls), after_publish)
            self.assertEqual(status["status"], "SUCCEEDED", status)
            self.assertEqual(status["redirect_url"], company_destination_href(owner.project_id, owner.workspace_id))
            package = context.data_versions.repository.get_source_package(owner.data_version_id)
            self.assertEqual(package.state, SourcePackageState.FROZEN)
            self.assertIsNotNone(package.company_acceptance)
            finished_calls = tuple(fake.calls)
            source = self.client.get(url, follow_redirects=False)
            self.assertEqual(source.status_code, 303)
            self.assertEqual(source.headers["location"], status["redirect_url"])
            self.assertEqual(tuple(fake.calls), finished_calls)

    def _wait_for_job(self, progress):
        deadline = monotonic() + 90
        while True:
            status_response = self.client.get(progress + "/status")
            self.assertEqual(status_response.status_code, 200, status_response.text)
            status = status_response.json()
            if status["status"] not in {"QUEUED", "RUNNING"}:
                return status
            if monotonic() > deadline:
                self.fail(f"Group job did not finish: {status}")
            sleep(0.1)
