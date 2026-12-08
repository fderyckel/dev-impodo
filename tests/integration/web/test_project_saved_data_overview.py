"""Exercise contextual saved-data entry points and offline project summaries."""

from dataclasses import replace
from datetime import UTC, datetime
from html import unescape
from unittest.mock import patch
from uuid import uuid4

from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.domain.odoo_saved_data import SavedOdooDataDefinition
from impodo.domain.project.models import MigrationProjectStatus
from impodo.domain.serialization import content_hash
from impodo.domain.shared.access import Capability
from impodo.web.presenters.project_saved_data import active_saved_data_action, saved_data_action
from tests.support.browser_scenarios import ProjectSetupBrowserTestCase
from tests.support.database_probe import count_duckdb_statements
from tests.support.identity import resolve_local_actor


class ProjectSavedDataOverviewTests(ProjectSetupBrowserTestCase):
    def _project(self, mode):
        response = self._post(
            "/projects/new",
            {
                "csrf_token": self.csrf,
                "display_name": f"Saved data overview {mode}",
                "source_mode": mode,
            },
        )
        self.assertEqual(response.status_code, 303, response.text)
        return response.headers["location"]

    def test_secondary_actions_follow_source_and_open_package_import(self):
        for mode in ("FILE", "ODOO"):
            with self.subTest(mode=mode):
                path = self._project(mode)
                page = self.client.get(path)
                self.assertEqual(page.status_code, 200, page.text)
                self.assertNotIn("Keep clean data ready", page.text)
                self.assertNotIn('id="project-saved-odoo-data-title"', page.text)
                self.assertEqual("Set up saved Odoo data" in page.text, mode == "ODOO")
                import_url = f"{path}/saved-odoo-data?task=import#import-saved-data"
                self.assertIn(f'href="{import_url}"', page.text)
                entry = self.client.get(import_url)
                self.assertEqual(entry.status_code, 200, entry.text)
                self.assertIn('id="import-saved-data" open', entry.text)

    def test_existing_sets_on_file_project_use_one_bounded_summary_read(self):
        path = self._project("FILE")
        project_id = path.split("/")[-1]
        context = self.app.state.context
        (workspace,) = context.migration_workspaces.list_for_project(
            project_id, actor=resolve_local_actor(context)
        )
        repository = context.saved_odoo_data.repository
        now = datetime.now(UTC)
        definition = SavedOdooDataDefinition(
            saved_data_id=str(uuid4()),
            project_id=project_id,
            label="Pilot configuration",
            revision=1,
            source_workspace_id=workspace.workspace_id,
            source_target_hash=content_hash("database"),
            source_company_hash=content_hash("company"),
            odoo_major=20,
            config_json="{}",
            latest_version=None,
            created_at=now,
            updated_at=now,
        )
        repository.create_definition(definition, source_binding_hash=None)
        solo_page = self.client.get(path)
        self.assertEqual(solo_page.status_code, 200, solo_page.text)
        self.assertIn('id="project-current-title">Pilot configuration', solo_page.text)
        self.assertIn("No data captured yet", solo_page.text)
        self.assertNotIn('id="project-saved-odoo-data-title"', solo_page.text)
        view = solo_page.context
        candidate = replace(view["overview_action"], saved_data_candidate=True)
        overview = view["saved_data_overview"]
        actor = resolve_local_actor(context)
        with patch.object(
            context.saved_odoo_data.source_companies,
            "source_labels",
            return_value=("dev-odoo", "North"),
        ) as labels:
            allowed = saved_data_action(
                candidate, overview, view["project"], context=context, actor=actor
            )
            self.assertIn("Source database dev-odoo · Company North", allowed.detail)
            restricted = replace(
                actor, capabilities=frozenset({Capability.PROJECT_VIEW})
            )
            restricted_view = saved_data_action(
                candidate, overview, view["project"], context=context, actor=restricted
            )
            imported = replace(
                overview, sets=(replace(overview.sets[0], imported=True),)
            )
            package_view = saved_data_action(
                candidate, imported, view["project"], context=context, actor=actor
            )
            labels.assert_called_once()
            self.assertNotIn("North", restricted_view.detail)
            self.assertNotIn("North", package_view.detail)
        for index in range(4):
            repository.create_definition(
                replace(
                    definition, saved_data_id=str(uuid4()), label=f"Pilot set {index}"
                ),
                source_binding_hash=None,
            )
        with (
            collect_duckdb_request_timings() as timing,
            count_duckdb_statements() as sql,
        ):
            items = repository.list_set_summaries(project_id, limit=4)
        self.assertEqual(len(items), 4)
        self.assertEqual(timing.connection_count, 1)
        self.assertEqual(timing.schema_check_count, 1)
        self.assertLessEqual(len(sql), 6)  # Existence, registry validation and one joined query.
        page = self.client.get(path)
        self.assertEqual(page.status_code, 200, page.text)
        self.assertEqual(
            page.text.count("Configuration saved · No data captured yet"), 3
        )
        self.assertIn("View saved sets", page.text)
        self.assertNotIn("Set up saved Odoo data", page.text)
        manager = context.saved_odoo_jobs
        with patch.object(manager._runner, "submit"):
            job = manager.enqueue(
                project_id,
                items[-1].saved_data_id,
                kind="UPDATE",
                work=lambda _: "/result",
            )
        progress_url = (
            f"{path}/saved-odoo-data?selected={job.saved_data_id}&job={job.job_id}"
        )
        with patch(
            "impodo.web.routers.migration_projects.project_overview_action",
            side_effect=AssertionError("A running saved-data job must skip workspace projection"),
        ):
            busy = self.client.get(path)
        self.assertIn(progress_url, unescape(busy.text))
        self.assertNotIn("Set up saved Odoo data", busy.text)
        for status in (MigrationProjectStatus.CLOSED, MigrationProjectStatus.ARCHIVED):
            self.assertIsNone(active_saved_data_action(
                busy.context["saved_data_overview"], replace(view["project"], status=status)
            ))
        progress_page = self.client.get(progress_url)
        self.assertEqual(progress_page.status_code, 200, progress_page.text)
        self.assertIn(
            f'href="{progress_url}">Refresh progress', unescape(progress_page.text)
        )
        unrelated = self.client.get(self._project("FILE"))
        self.assertNotIn("Pilot set", unrelated.text)
        self.assertNotIn(job.job_id, unrelated.text)

    def test_group_summary_has_no_singleton_actions_and_direct_detail_is_conflict(self):
        from impodo.domain.odoo_saved_company_data import (
            SavedOdooCompanyConfiguration,
            SavedOdooCompanySetWorkflowError,
        )
        from impodo.domain.odoo_saved_data import SavedOdooSetSummary

        path = self._project("FILE")
        project_id = path.split("/")[-1]
        context = self.app.state.context
        (workspace,) = context.migration_workspaces.list_for_project(
            project_id, actor=resolve_local_actor(context)
        )
        repository = context.saved_odoo_data.repository
        now = datetime.now(UTC)
        company_hash = content_hash("fictional companies")
        configuration = SavedOdooCompanyConfiguration(
            3, company_hash, (("x_custom.measure", content_hash("review")),),
            content_hash("retention request"),
        )
        definition = SavedOdooDataDefinition(
            saved_data_id=str(uuid4()),
            project_id=project_id,
            label="Fictional company group",
            revision=2,
            source_workspace_id=workspace.workspace_id,
            source_target_hash=content_hash("database"),
            source_company_hash=company_hash,
            odoo_major=20,
            config_json=configuration.encode(),
            latest_version=1,
            created_at=now,
            updated_at=now,
        )
        summary = SavedOdooSetSummary(
            definition.saved_data_id, definition.label, 1, now,
            workspace.workspace_id, definition.source_target_hash,
            company_hash, False, 3,
        )
        saved_path = f"{path}/saved-odoo-data"
        selected = f"{saved_path}?selected={definition.saved_data_id}"
        version_path = f"{saved_path}/{definition.saved_data_id}/versions/1"
        # The actual group persistence and evidence gates are exercised in
        # test_company_saved_capture_retention; here isolate presentation.
        with (
            patch.object(repository, "list_definitions", return_value=(definition,)),
            patch.object(repository, "list_set_summaries", return_value=(summary,)),
            patch.object(repository, "get_definition", side_effect=SavedOdooCompanySetWorkflowError()),
            patch.object(context.saved_odoo_data.source_companies, "source_labels") as source_labels,
        ):
            landing = self.client.get(path)
            self.assertEqual(landing.status_code, 200, landing.text)
            self.assertIn("Fictional company group", landing.text)
            self.assertIn("3 companies", landing.text)
            self.assertNotIn(f'href="{selected}"', landing.text)
            listing = self.client.get(saved_path)
            self.assertEqual(listing.status_code, 200, listing.text)
            self.assertIn(
                f'href="{saved_path}?group={definition.saved_data_id}#company-capture"',
                listing.text,
            )
            self.assertNotIn(f'href="{selected}#capture-configuration"', listing.text)
            for route in (selected, f"{version_path}/compare", f"{version_path}/retention"):
                with self.subTest(route=route):
                    response = self.client.get(route)
                    self.assertEqual(response.status_code, 409, response.text)
                    self.assertIn("multi-company saved set", response.text)
            source_labels.assert_not_called()
