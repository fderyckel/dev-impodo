"""Qualification crosses the same reviewed Odoo source binding as the browser."""

from __future__ import annotations

import json
import unittest
from argparse import Namespace
from dataclasses import replace
from itertools import product
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient

from impodo.adapters.odoo.connectors import Json2Config, Json2ReadConnector
from impodo.adapters.protected_evidence.credential_vault import MemorySecretStore
from impodo.domain.odoo.company import OdooCompanySelection
from impodo.domain.odoo.contracts import ConnectorAuthenticationError, RecordRequest
from impodo.domain.odoo_database_binding import (
    OdooDatabaseBindingRole,
    database_scope_hash,
)
from impodo.domain.serialization import content_hash
from impodo.domain.shared.access import Capability
from impodo.domain.shared.models import OdooReadIdentity
from impodo.web.app import create_local_app
from scripts import qualify_odoo_to_odoo_product as qualification
from tests.support.browser_scenarios import (
    POST_HEADERS,
    ProjectWorkspaceBuilder,
    _browser_model_catalog,
    _csrf,
)
from tests.support.identity import resolve_local_actor


class ProductQualificationBindingTests(unittest.TestCase):
    def _prepare(
        self, storage, major, mode, *, reject_identity=False, reject_catalog=False
    ):
        source = Json2Config(
            base_url="http://127.0.0.1:18069"
            if mode == "LOCAL"
            else "https://source.example.test",
            database="fictional-source",
            api_key="private-read-key",
            connection_mode=mode,
            retries=0,
        )
        identities = []

        def catalog(state, key):
            self.assertEqual(key, source.api_key)
            snapshot = _browser_model_catalog(state)
            return replace(
                snapshot,
                fingerprint=replace(
                    snapshot.fingerprint,
                    odoo_version=f"{major}.0",
                    module_versions={"base": f"{major}.0.1.0"},
                ),
            )

        def read_identity(state, key, models):
            self.assertEqual(key, source.api_key)
            identities.append(tuple(models))
            if reject_identity:
                raise ConnectorAuthenticationError("private server body")
            fingerprint = catalog(state, key).fingerprint
            return OdooReadIdentity(
                target_hash=fingerprint.target_hash,
                principal_hash=content_hash("fictional-principal"),
                permission_hash=content_hash("fictional-permissions"),
                context_hash=OdooCompanySelection(
                    fingerprint.target_hash, 1, "Company"
                ).context_hash,
                readable_models=tuple(models),
                observed_at=fingerprint.snapshot_timestamp,
            )

        def model_reader(state, key):
            if reject_catalog:
                # This is the real shared connector's typed diagnostic path,
                # entered by the actual browser's synchronous read worker.
                def transport(url, _headers, _body, _timeout, _method):
                    if url.endswith("/web/version"):
                        return 200, {"version": f"{major}.0"}
                    return 404, {"message": "private server body and token"}

                return Json2ReadConnector(source, transport=transport).get_records(
                    (RecordRequest("ir.model", ("name",)),)
                )
            return catalog(state, key)

        app = create_local_app(
            storage,
            launch_token="launch-token",
            session_secret="session-secret",
            secret_store=MemorySecretStore(),
            connection_tester=lambda state, key: catalog(state, key).fingerprint,
            read_identity_probe=read_identity,
            model_catalog_reader=model_reader,
        )
        context = app.state.context
        actor = resolve_local_actor(context)
        created = ProjectWorkspaceBuilder(context).create(
            name="Fictional qualification",
            source_system=f"Odoo {major}",
            source_mode="ODOO",
        )
        configured = context.workspace_states.update_target(
            created.workspace_id,
            actor=actor,
            expected_revision=created.revision,
            odoo_connection_mode=mode,
            odoo_base_url=source.base_url,
            odoo_database=source.database,
            intended_applications=(),
            intended_models=(qualification.PRODUCT_MODEL,),
        )
        registered = context.workspace_states.register(
            configured.workspace_id,
            actor=actor,
            expected_revision=configured.revision,
        )
        return app, context, actor, source, registered.workspace_id, identities

    def _launch(self, client):
        self.assertEqual(
            client.get(
                "/launch?token=launch-token", follow_redirects=False
            ).status_code,
            303,
        )
        return _csrf(client.get("/projects").text)

    def test_actual_binding_route_enables_previously_blocked_catalogue_both_majors_modes(
        self,
    ):
        for major, mode in product((19, 20), ("LOCAL", "REMOTE")):
            with self.subTest(major=major, mode=mode), TemporaryDirectory() as storage:
                app, context, actor, source, workspace_id, identities = self._prepare(
                    storage, major, mode
                )
                try:
                    with TestClient(app) as client:
                        csrf = self._launch(client)
                        refresh_path = (
                            f"/workspaces/{workspace_id}/schema/models/refresh"
                        )
                        qualification._post(
                            client,
                            csrf,
                            f"/workspaces/{workspace_id}/sources/odoo-read-credential",
                            {"read_api_key": source.api_key},
                        )
                        # Reproduce the reported runner exactly: direct setup
                        # plus key save cannot authorize a native schema read.
                        self.assertEqual(
                            client.post(
                                refresh_path,
                                data={"csrf_token": csrf},
                                headers=POST_HEADERS,
                                follow_redirects=False,
                            ).status_code,
                            422,
                        )
                        self.assertEqual(identities, [])
                        qualification.check_source_connection(
                            client,
                            csrf,
                            context,
                            workspace_id,
                            source,
                        )
                        binding = context.odoo_database_bindings.require_current(
                            workspace_id,
                            OdooDatabaseBindingRole.SOURCE,
                            base_url=source.base_url,
                            database=source.database,
                            actor=actor,
                            capability=Capability.SOURCE_CONFIGURE,
                        )
                        self.assertEqual(
                            binding.scope_hash,
                            database_scope_hash(source.base_url, source.database),
                        )
                        qualification._post(client, csrf, refresh_path, {})
                        catalogue = context.queries.get_odoo_model_catalog(workspace_id)
                        self.assertIsNotNone(catalogue)
                        self.assertEqual(catalogue.odoo_version, f"{major}.0")
                        self.assertEqual(catalogue.connection_mode, mode)
                        self.assertIn(
                            qualification.PRODUCT_MODEL,
                            {item.name for item in catalogue.models},
                        )
                        self.assertEqual(identities, [("res.users",), ("ir.model",)])
                finally:
                    qualification.stop_context(context)

    def test_connection_redirect_cannot_admit_failed_remote_identity(self):
        with TemporaryDirectory() as storage:
            app, context, _, source, workspace_id, identities = self._prepare(
                storage,
                20,
                "REMOTE",
                reject_identity=True,
            )
            try:
                with TestClient(app) as client:
                    csrf = self._launch(client)
                    with self.assertRaises(
                        qualification.SourceConnectionQualificationError
                    ) as failed:
                        qualification.check_source_connection(
                            client,
                            csrf,
                            context,
                            workspace_id,
                            source,
                        )
                    self.assertEqual(identities, [("res.users",)])
                    for private in (
                        source.api_key,
                        source.base_url,
                        source.database,
                        "private server body",
                    ):
                        self.assertNotIn(private, str(failed.exception))
            finally:
                qualification.stop_context(context)

    def test_failed_native_browser_read_exports_only_safe_bounded_diagnostics(self):
        with TemporaryDirectory() as storage:
            app, context, _, source, workspace_id, _ = self._prepare(
                storage,
                20,
                "REMOTE",
                reject_catalog=True,
            )
            try:
                with TestClient(app) as client:
                    csrf = self._launch(client)

                    def trial(_args):
                        qualification.check_source_connection(
                            client,
                            csrf,
                            context,
                            workspace_id,
                            source,
                        )
                        with self.assertRaisesRegex(
                            qualification.QualificationError, "HTTP 422"
                        ):
                            qualification._post(
                                client,
                                csrf,
                                f"/workspaces/{workspace_id}/schema/models/refresh",
                                {},
                            )
                        return {"status": "FAILED", "phase": "source_schema"}

                    with patch.object(qualification, "_qualify", side_effect=trial):
                        receipt = qualification.qualify(Namespace())
                    self.assertEqual(
                        receipt["json2_read_failures"],
                        [
                            {
                                "model": "ir.model",
                                "method": "search_read",
                                "category": "http",
                                "attempt_count": 1,
                                "http_status": 404,
                            }
                        ],
                    )
                    for private in (
                        source.api_key,
                        source.base_url,
                        source.database,
                        "private server body",
                    ):
                        self.assertNotIn(private, json.dumps(receipt))
            finally:
                qualification.stop_context(context)
