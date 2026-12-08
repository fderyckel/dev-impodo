"""Exercise accepted-group Stage 4 through the actual local application routes."""

from __future__ import annotations

import re
import unittest
from dataclasses import replace
from datetime import UTC, datetime
from itertools import product
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from jinja2 import Environment, FileSystemLoader, select_autoescape
from starlette.datastructures import FormData

from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.adapters.duckdb.unit_of_work import _read_databases
from impodo.adapters.odoo.connectors import Json2ReadConnector
from impodo.application.data_version.company_destination_mapping_service import (
    CompanyDestinationDiscovery,
)
from impodo.domain.odoo.company import OdooCompanySelection, odoo_company_context_hash
from impodo.domain.odoo.company_transfer import (
    OdooCompanyHierarchyEntry,
    OdooCompanyTransferAccess,
    OdooVerifiedCompanyChoice,
)
from impodo.domain.odoo.source_company_scope import OdooSourceCompanyScope
from impodo.domain.odoo_database_binding import (
    OdooDatabaseBinding,
    OdooDatabaseBindingRole,
)
from impodo.domain.project.foundation import MigrationConflictError
from impodo.domain.serialization import content_hash
from impodo.domain.shared.access import LOCAL_ACTOR, Capability
from impodo.domain.shared.models import OdooReadIdentity, ProtectedOdooReadContext
from impodo.web.app import create_local_app
from impodo.web.company_destination_review import (
    CompanyDestinationReviewKey,
    CompanyDestinationReviewStore,
)
from impodo.web.presenters.company_destination import (
    company_destination_href,
    company_destination_review_view,
)
from impodo.web.routers.transfer_destination import group_destination_ordinals
from tests.integration.odoo import (
    test_company_destination_setup_runtime as setup_fixtures,
)
from tests.integration.odoo.test_company_destination_matching import (
    CompanyDestinationTransport,
)
from tests.support.browser_scenarios import (
    POST_HEADERS,
    ProjectSetupBrowserTestCase,
    ProjectWorkspaceBuilder,
    _csrf,
)
from tests.support.database_probe import count_duckdb_statements


def _hidden(html: str, name: str) -> str:
    match = re.search(fr'name="{name}" value="([^"]+)"', html)
    assert match is not None, f"Missing {name}"
    return match.group(1)


class CompanyDestinationRouteTests(ProjectSetupBrowserTestCase):
    def test_collective_group_stage_and_retry_both_majors_modes(self):
        for version, mode in product(("19.0", "20.0"), ("LOCAL", "REMOTE")):
            with self.subTest(version=version, mode=mode):
                self._scenario(version, mode)

    def _scenario(self, version, mode):
        context, identity, state, owner, _, fake_source = (
            setup_fixtures.accepted_group_source(self, version, mode)
        )
        actor = identity.actor
        url = company_destination_href(owner.project_id, state.workspace_id)
        source_calls = tuple(fake_source.calls)
        destination = "http://127.0.0.1:18070" if mode == "LOCAL" else "https://destination.example.test"
        fake_destination = CompanyDestinationTransport(version)

        def transport(url, headers, body, timeout, method):
            self.assertIsNone(getattr(_read_databases, "connections", None))
            self.assertEqual(headers["Authorization"], "bearer fictional-destination-reader")
            return fake_destination(url, headers, body, timeout, method)

        def reader(config):
            self.assertEqual(config.base_url, destination)
            self.assertEqual(config.database, "fictional-destination")
            self.assertEqual(config.connection_mode, mode)
            return Json2ReadConnector(config, transport=transport)

        with patch("impodo.web.composition.target_readers.Json2ReadConnector", side_effect=reader):
            project = self.client.get(f"/projects/{owner.project_id}")
            self.assertEqual(project.status_code, 200, project.text)
            self.assertIn(f'href="{url}"', project.text)
            self.assertIn("Stage 4 of 6", project.text)
            self.assertNotIn("Review and save Recipe", project.text)
            page = self.client.get(url)
            self.assertEqual(page.status_code, 200, page.text)
            self.assertIn("3 source companies", page.text)
            self.assertIn("Check and save destination", page.text)
            self.assertNotIn("fictional-destination-reader", page.text)
            self.assertFalse(fake_destination.calls)
            csrf = _csrf(page.text)
            connection = {
                "csrf_token": csrf,
                "revision": _hidden(page.text, "revision"),
                "acceptance_request_hash": _hidden(page.text, "acceptance_request_hash"),
                "odoo_connection_mode": mode,
                "odoo_base_url": destination,
                "odoo_database": "fictional-destination",
                "read_api_key": "fictional-destination-reader",
                "read_api_key_storage": "vault",
            }
            def post_connection(values):
                return self.client.post(url + "/connection", data=values, headers=POST_HEADERS, follow_redirects=False)

            self.assertEqual(post_connection({**connection, "csrf_token": "invalid"}).status_code, 403)
            self.assertEqual(post_connection({**connection, "revision": "999"}).status_code, 422)
            self.assertEqual(post_connection({**connection, "unexpected": "value"}).status_code, 422)
            self.assertFalse(fake_destination.calls)
            if version == "19.0" and mode == "LOCAL":
                other = ProjectWorkspaceBuilder(context).create(name="Unrelated project", source_system="Other", source_mode="ODOO")
                other_owner = context.migration_workspaces.get(other.workspace_id, actor=actor)
                forged_project = company_destination_href(other_owner.project_id, state.workspace_id)
                self.assertEqual(self.client.get(forged_project).status_code, 404)
                ordinary = company_destination_href(other_owner.project_id, other.workspace_id)
                self.assertEqual(self.client.get(ordinary).status_code, 409)
                with TestClient(self.app) as anonymous:
                    self.assertEqual(anonymous.get(url).status_code, 401)
                self.assertFalse(fake_destination.calls)
            with collect_duckdb_request_timings() as setup_timing, count_duckdb_statements() as setup_sql:
                connected = post_connection(connection)
            self.assertEqual(connected.status_code, 303, connected.text)
            self.assertEqual(connected.headers["location"], url)
            self.assertEqual(len(fake_destination.calls), 10)
            with collect_duckdb_request_timings() as page_timing, count_duckdb_statements() as page_sql:
                choices = self.client.get(url)
            self.assertEqual(choices.status_code, 200, choices.text)
            self.assertIn("Match companies", choices.text)
            self.assertIn("New North", choices.text)
            self.assertIn("New Branch", choices.text)
            self.assertEqual(choices.text.count('name="destination_company"'), 3)
            self.assertNotIn("fictional-destination-reader", choices.text)
            self.assertNotIn("fictional-destination-reader", str(self.client.cookies))
            self.assertEqual(len(fake_destination.calls), 10, "Refresh must not duplicate discovery")
            form = {
                "csrf_token": _csrf(choices.text),
                "revision": _hidden(choices.text, "revision"),
                "acceptance_request_hash": _hidden(choices.text, "acceptance_request_hash"),
                "review_token": _hidden(choices.text, "review_token"),
                "mapping_operation_id": _hidden(choices.text, "mapping_operation_id"),
                "expected_mapping_revision": _hidden(choices.text, "expected_mapping_revision"),
            }
            def map_companies(selected, **overrides):
                return self.client.post(url + "/mapping", data={**form, "destination_company": selected, **overrides}, headers=POST_HEADERS, follow_redirects=False)

            duplicate = map_companies(["1", "1", "3"])
            self.assertEqual(duplicate.status_code, 422, duplicate.text)
            self.assertIn("distinct destination company", duplicate.text)
            self.assertEqual(len(fake_destination.calls), 10)
            self.assertEqual(duplicate.text.count('value="1" selected'), 2)
            self.assertEqual(map_companies(["1", "2", "3"], review_token="forged").status_code, 422)
            self.assertEqual(len(fake_destination.calls), 10)
            self.assertEqual(map_companies(["1", "2", "3"], expected_mapping_revision="99").status_code, 422)
            self.assertEqual(map_companies(["1", "2", "3"], mapping_operation_id=str(uuid4())).status_code, 422)
            self.assertEqual(len(fake_destination.calls), 10)
            with collect_duckdb_request_timings() as map_timing, count_duckdb_statements() as map_sql:
                mapped = map_companies(["1", "2", "3"])
            for timing, sql, ceiling in (
                (setup_timing, setup_sql, (11, 10, 200)),
                (page_timing, page_sql, (8, 7, 83)),
                (map_timing, map_sql, (16, 15, 196)),
            ):
                self.assertLessEqual(timing.connection_count, ceiling[0])
                self.assertLessEqual(timing.schema_check_count, ceiling[1])
                self.assertLessEqual(len(sql), ceiling[2])
                self.assertEqual(timing.lock_retry_count, 0)
            self.assertEqual(mapped.status_code, 303, mapped.text)
            refreshed = self.client.get(url)
            self.assertEqual(refreshed.status_code, 200, refreshed.text)
            self.assertIn("All 3 saved", refreshed.text)
            self.assertIn("No transfer approved", refreshed.text)
            self.assertNotIn("Approve and load", refreshed.text)
            self.assertEqual(refreshed.text.count('name="destination_company"'), 0)
            self.assertIn("New North", refreshed.text)
            self.assertIn("New Branch", refreshed.text)
            after = tuple(fake_destination.calls)
            with collect_duckdb_request_timings() as refresh_timing, count_duckdb_statements() as refresh_sql:
                self.assertEqual(self.client.get(url).status_code, 200)
            self.assertLessEqual(refresh_timing.connection_count, 8)
            self.assertLessEqual(refresh_timing.schema_check_count, 7)
            self.assertLessEqual(len(refresh_sql), 83)
            self.assertEqual(refresh_timing.lock_retry_count, 0)
            self.assertEqual(tuple(fake_destination.calls), after)
            saved = context.company_transfer_group.mapping_selection.current(state.workspace_id, actor=actor)
            self.assertIsNotNone(saved)
            self.assertEqual(saved.receipt.revision, 1)
            replay = map_companies(["1", "2", "3"])
            self.assertEqual(replay.status_code, 303, replay.text)
            self.assertEqual(tuple(fake_destination.calls), after)
            self.assertEqual(context.company_transfer_group.mapping_selection.current(state.workspace_id, actor=actor).receipt, saved.receipt)
            changed = map_companies(["3", "2", "1"])
            self.assertEqual(changed.status_code, 422, changed.text)
            self.assertEqual(tuple(fake_destination.calls), after)
            # Rebuild the real application/router/cache against the same durable
            # Project and persistent fake vault. No source or destination RPC.
            reopened = create_local_app(self.temporary.name, launch_token="reopen-launch", session_secret="reopen-secret", secret_store=self.secrets)
            with TestClient(reopened) as restarted:
                self.assertEqual(restarted.get("/launch?token=reopen-launch", follow_redirects=False).status_code, 303)
                with collect_duckdb_request_timings() as reopen_timing, count_duckdb_statements() as reopen_sql:
                    restored = restarted.get(url)
                self.assertEqual(restored.status_code, 200, restored.text)
                self.assertIn("All 3 saved", restored.text)
                self.assertIn("New North", restored.text)
                self.assertNotIn("fictional-destination-reader", restored.text)
                self.assertLessEqual(reopen_timing.connection_count, 18)
                self.assertLessEqual(reopen_timing.schema_check_count, 17)
                self.assertLessEqual(len(reopen_sql), 201)
                self.assertEqual(reopen_timing.lock_retry_count, 0)
                self.assertEqual(tuple(fake_destination.calls), after)
            if version == "20.0" and mode == "LOCAL":
                # A second local browser cannot reuse the consumed launcher
                # token. Direct cache-session isolation is checked below.
                with TestClient(self.app) as unrelated_session:
                    self.assertEqual(unrelated_session.get("/launch?token=launch-secret", follow_redirects=False).status_code, 401)
                    self.assertEqual(unrelated_session.get(url).status_code, 401)
                    foreign = unrelated_session.post(
                        url + "/mapping",
                        data={**form, "destination_company": ["1", "2", "3"]},
                        headers=POST_HEADERS, follow_redirects=False,
                    )
                    self.assertEqual(foreign.status_code, 401)
                    self.assertEqual(tuple(fake_destination.calls), after)
                current = context.odoo_database_bindings.require_current(
                    state.workspace_id, OdooDatabaseBindingRole.DESTINATION,
                    base_url=destination, database="fictional-destination", actor=actor,
                    capability=Capability.EXPORT_PLAN_APPROVE,
                )
                context.odoo_database_bindings.declare_recreated(
                    state.workspace_id, base_url=destination, database="fictional-destination",
                    expected_generation_hash=current.generation_hash, operation_id=str(uuid4()),
                    reason="Fictional group destination reset", actor=actor,
                    scope=identity.organization_scope, authorization_receipt=identity.authorization,
                )
                self.assertEqual(map_companies(["1", "2", "3"]).status_code, 409)
                self.assertEqual(tuple(fake_destination.calls), after)
        self.assertEqual(tuple(fake_source.calls), source_calls)


class CompanyDestinationChoiceRenderingTests(unittest.TestCase):
    @staticmethod
    def _access(ids: tuple[int, ...], namespace: str) -> OdooCompanyTransferAccess:
        target = content_hash(namespace)
        identity = OdooReadIdentity(
            target, content_hash("fictional-principal"), content_hash("fictional-permission"),
            odoo_company_context_hash(ids[0], ids), ("res.company",), "2026-12-08T10:00:00+00:00",
        )
        return OdooCompanyTransferAccess(
            20, identity, ProtectedOdooReadContext(ids[0], ids),
            tuple(OdooCompanyHierarchyEntry(OdooCompanySelection(target, identifier, "Fictional company"), None, identifier) for identifier in ids),
        )

    def test_large_collective_choice_list_is_linear_and_session_scoped(self):
        source_ids = tuple(range(10_001, 10_102))
        destination_ids = tuple(range(20_001, 20_102))
        source_access = self._access(source_ids, "source")
        dest_access = self._access(destination_ids, "destination")
        source_scope = OdooSourceCompanyScope(
            str(uuid4()), str(uuid4()), content_hash("source-gen"),
            OdooVerifiedCompanyChoice(content_hash("source-db"), source_access, source_access),
        )
        workspace_id = str(uuid4())
        binding = OdooDatabaseBinding(
            workspace_id, source_scope.project_id, "fictional-organization",
            OdooDatabaseBindingRole.DESTINATION, content_hash("destination-db"),
            content_hash("destination-gen"), LOCAL_ACTOR.identity, datetime.now(UTC), str(uuid4()),
        )
        discovery = CompanyDestinationDiscovery(
            workspace_id, content_hash("accepted"), 2, source_scope, binding,
            1, content_hash("credential"), dest_access,
            (LOCAL_ACTOR.identity.issuer, LOCAL_ACTOR.identity.subject_id),
        )
        key = CompanyDestinationReviewKey(LOCAL_ACTOR, "fictional-session", source_scope.project_id, workspace_id)
        store = CompanyDestinationReviewStore()
        review = store.remember(key, discovery)
        self.assertEqual(store.require_submission(key, review.token), review)
        with self.assertRaisesRegex(MigrationConflictError, "changed or expired"):
            store.require_submission(replace(key, session_token="other-session"), review.token)
        view = company_destination_review_view(review)
        self.assertTrue(view.searchable)
        self.assertEqual(len({option.name for option in view.choices}), 101)
        template_root = Path(__file__).resolve().parents[3] / "src" / "impodo" / "web" / "templates"
        environment = Environment(loader=FileSystemLoader(template_root), autoescape=select_autoescape(("html",)))
        rendered = environment.get_template("transfer/_company_destination_matches.html").render(
            group_review=view, group_destination_href="/fictional", csrf_token="fictional-csrf",
            state=SimpleNamespace(revision=1), group_status=SimpleNamespace(acceptance_request_hash=discovery.acceptance_request_hash),
        )
        self.assertEqual(rendered.count("<option"), 101)
        self.assertEqual(rendered.count('name="destination_company"'), 101)
        self.assertNotIn('value="20001"', rendered)
        form = FormData([("destination_company", option.name) for option in view.choices])
        ordinals = group_destination_ordinals(form, review)
        self.assertEqual(ordinals, tuple(range(1, 102)))
        self.assertEqual(tuple(pair.destination_company_id for pair in review.pairs(ordinals)), destination_ids)
