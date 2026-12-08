"""Prepare company capture from the existing persisted ordinary source editor."""

from __future__ import annotations

from dataclasses import replace
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from impodo.adapters.duckdb.odoo_saved_company_archive import (
    OdooSavedCompanyArchiveBackend,
)
from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.adapters.duckdb.unit_of_work import _read_databases
from impodo.adapters.odoo.company_scoped_capture import Json2CompanyScopedCapture
from impodo.adapters.odoo.connectors import Json2ReadConnector
from impodo.application.data_version.source_packages import SourcePackageState
from impodo.application.odoo_saved_company_archive import OdooSavedCompanyArchiveService
from impodo.application.odoo_saved_company_data_service import (
    OdooSavedCompanyDataService,
)
from impodo.domain.odoo.company_transfer import OdooCompanyValueScope
from impodo.domain.odoo.contracts import MetadataRequest
from impodo.domain.odoo.source_company_scope import OdooSourceCompanyScope
from impodo.domain.odoo_capture import odoo_capture_selection_set_hash
from impodo.domain.odoo_database_binding import OdooDatabaseBindingRole
from impodo.domain.odoo_source_capture import (
    OdooSourceCaptureConfigurationError,
    OdooSourceCaptureConsistencyError,
)
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationFoundationError,
)
from impodo.web.composition.database_bindings import review_database_binding
from impodo.web.composition.page_reads import run_local_operation_sync
from impodo.web.target_credentials import (
    TargetCredentialRemovalReason,
    TargetCredentialRole,
    delete_target_credential,
    store_target_credential,
)
from tests.integration.odoo import test_company_scoped_capture as fixtures
from tests.support.browser_scenarios import (
    ProjectSetupBrowserTestCase,
    ProjectWorkspaceBuilder,
)
from tests.support.database_probe import count_duckdb_statements
from tests.support.identity import resolve_local_actor


class CompanyCaptureAuthoringTests(ProjectSetupBrowserTestCase):
    def test_reviewed_complete_population_qualification_both_majors_modes(self):
        for version, mode in product(("19.0", "20.0"), ("LOCAL", "REMOTE")):
            with self.subTest(version=version, mode=mode):
                context = self.app.state.context
                runtime = context.company_source_capture
                assert runtime is not None
                identity = context.identity_resolver.resolve({"authenticated": True})
                actor = resolve_local_actor(context)
                fake = fixtures._global_fixture(version, mode)
                fake.fields["active"] = fixtures._field("boolean")
                created = ProjectWorkspaceBuilder(context).create(
                    name="Fictional company authoring", source_system="Synthetic Odoo", source_mode="ODOO",
                )
                state = context.workspace_states.update_target(
                    created.workspace_id, actor=actor, expected_revision=created.revision,
                    odoo_connection_mode=mode, odoo_base_url=fake.config.base_url,
                    odoo_database=fake.config.database, intended_applications=(),
                    intended_models=(fake.model,),
                )
                state = context.workspace_states.register(
                    state.workspace_id, actor=actor, expected_revision=state.revision,
                )
                workspace_id = state.workspace_id
                review_database_binding(
                    context, state, OdooDatabaseBindingRole.SOURCE, actor=actor,
                    scope=identity.organization_scope, authorization_receipt=identity.authorization,
                )
                credential = store_target_credential(
                    context.secret_store, state, TargetCredentialRole.READ,
                    fake.config.api_key, persistent=False,
                )

                def read_transport(*args, fake=fake):
                    self.assertIsNone(getattr(_read_databases, "connections", None))
                    return fake.read_transport(*args)

                reader = Json2ReadConnector(fake.config, transport=read_transport)
                # Store actual ordinary schema/selection through the same
                # services used by the browser, not constructed request data.
                metadata = reader.get_model_metadata((MetadataRequest(
                    fake.model, (), all_fields=True, include_unique_constraints=True,
                ),), include_create_defaults=False)
                context.schema_workspace.capture(
                    workspace_id, metadata,
                    read_credential_binding_hash=credential.binding_hash,
                    read_identity=reader.probe_read_identity((fake.model,)), actor=actor,
                )

                state = context.workspace_states.update_schema_scope(
                    workspace_id, actor=actor, expected_revision=state.revision,
                    permitted_models=(fake.model,), relationship_decisions=(),
                    relationship_root_models=(fake.model,),
                )
                ordinary_scope = context.queries.get_current_odoo_relationship_scope(workspace_id)
                self.assertIsNotNone(ordinary_scope)

                def choose(*, context=context, workspace_id=workspace_id, fake=fake, actor=actor, include_archived=True, fields=("name", "factor", "contextual_value"), **kwargs):
                    return context.sources.define_odoo_capture_selection(
                        workspace_id, dataset_name="fictional_measure", model=fake.model,
                        field_names=fields, include_archived=include_archived,
                        page_size=500, actor=actor, **kwargs,
                    )

                # Ordinary model and fields must be reviewed before adopting
                # a group scope; ordinary edits must stay blocked afterward.
                chosen = choose()
                selection_hash = odoo_capture_selection_set_hash((chosen,))
                relationship_reader = context.odoo_source_capture._relationship_scopes
                with patch.object(relationship_reader, "get_current_odoo_relationship_scope", wraps=relationship_reader.get_current_odoo_relationship_scope) as read_review:
                    prepared = context.odoo_source_capture.prepare_assessment(workspace_id, actor=actor)
                self.assertEqual(read_review.call_count, 1)
                self.assertEqual(prepared.relationship_scope, ordinary_scope)
                rotation_hook = []

                def raw_transport(*args, fake=fake, rotation_hook=rotation_hook):
                    self.assertIsNone(getattr(_read_databases, "connections", None))
                    if rotation_hook and args[0].endswith("/search_count"):
                        rotation_hook.pop()()
                    return fake.raw_transport(*args)

                with (
                    patch.object(runtime, "_reader_factory", lambda config, read=read_transport: Json2ReadConnector(config, transport=read)),
                    patch.object(runtime, "_gateway_factory", lambda config, read=read_transport, raw=raw_transport: Json2CompanyScopedCapture(config, read_transport=read, capture_transport=raw)),
                ):
                    discovery = runtime.discover(workspace_id, actor=actor)
                    with collect_duckdb_request_timings() as choice_timing, count_duckdb_statements() as choice_sql:
                        draft = runtime.save_reviewed_choice(
                            discovery, (3, 7, 9), expected_selection_set_hash=selection_hash, actor=actor,
                        )
                    self.assertIsNotNone(draft.odoo_company_scope)
                    scope = runtime._scopes.protected.read(draft.project_id, draft.data_version_id, draft.odoo_company_scope)
                    self.assertEqual(scope.content_hash, draft.odoo_company_scope.logical_hash)
                    payload = scope.to_protected_json()
                    self.assertEqual(OdooSourceCompanyScope.from_protected_json(payload), scope)
                    self.assertIn(selection_hash, payload)
                    self.assertNotIn(credential.binding_hash, payload)
                    self.assertNotIn(fake.config.api_key, payload)
                    self.assertIsNotNone(scope.authoring)
                    self.assertEqual(scope.authoring.selection_set_hash, selection_hash)
                    self.assertEqual(scope.authoring.relationship_scope, ordinary_scope)

                    # Source group authoring is now independent of ordinary
                    # editor tables, and cannot be silently overwritten.
                    with patch.object(context.odoo_source_capture, "prepare_assessment", side_effect=AssertionError("No ordinary plan reads after group authoring")):
                        before = len(fake.calls)
                        with collect_duckdb_request_timings() as timing, count_duckdb_statements() as sql:
                            plans = runtime.prepare_reviewed(
                                workspace_id, expected_package_revision=draft.revision,
                                expected_selection_set_hash=selection_hash, actor=actor,
                            )
                        self.assertEqual(len(plans), 1)
                        self.assertEqual(plans[0].selection.field_names, ("contextual_value", "factor", "name"))
                        self.assertEqual(plans[0].selection.company_scoped_fields, ())
                        self.assertEqual(plans[0].selection.relationship_names, ())
                        self.assertIsNone(plans[0].spec.membership_field)
                        self.assertEqual(
                            [(rule.projection.name, rule.scope) for rule in plans[0].spec.scalars],
                            [("contextual_value", OdooCompanyValueScope.COMPANY), ("factor", OdooCompanyValueScope.SHARED), ("name", OdooCompanyValueScope.SHARED)],
                        )
                        prepare_calls = len(fake.calls) - before
                        self.assertEqual(prepare_calls, 76)
                        self.assertLessEqual(choice_timing.connection_count, 10)
                        self.assertLessEqual(choice_timing.schema_check_count, 10)
                        self.assertLessEqual(len(choice_sql), 193)
                        self.assertEqual(choice_timing.lock_retry_count, 0)
                        self.assertLessEqual(timing.connection_count, 14)
                        self.assertLessEqual(timing.schema_check_count, 14)
                        self.assertLessEqual(len(sql), 144)
                        self.assertEqual(timing.lock_retry_count, 0)
                        print("authored company choice", version, mode, choice_timing.connection_count, choice_timing.schema_check_count, len(choice_sql))
                        print("authored company preparation", version, mode, timing.connection_count, timing.schema_check_count, len(sql), prepare_calls)

                        # Raw explicit-plan calls and a forged narrowed plan
                        # never reach Odoo for an authored company scope.
                        before = tuple(fake.calls)
                        with self.assertRaises(MigrationConflictError):
                            runtime.prepare(workspace_id, (plans[0].selection,), expected_package_revision=draft.revision, actor=actor)
                        with self.assertRaises(MigrationConflictError):
                            runtime.publish(workspace_id, plans, actor=actor)
                        with self.assertRaises((MigrationConflictError, OdooSourceCaptureConfigurationError)):
                            runtime.prepare_reviewed(workspace_id, expected_package_revision=draft.revision, expected_selection_set_hash="sha256:" + "0" * 64, actor=actor)
                        altered = replace(plans[0], selection=replace(plans[0].selection, field_names=("name",)))
                        with self.assertRaises(MigrationConflictError):
                            runtime.publish_reviewed(workspace_id, (altered,), expected_selection_set_hash=selection_hash, actor=actor)
                        self.assertEqual(tuple(fake.calls), before)
                        with self.assertRaisesRegex(MigrationFoundationError, "multi-company capture"):
                            choose(include_archived=False)
                        self.assertEqual(tuple(fake.calls), before)

                        # Fresh live metadata is still independently checked.
                        fake.fields["name"]["required"] = True
                        with self.assertRaisesRegex(MigrationConflictError, "metadata or source read authority"):
                            runtime.prepare_reviewed(workspace_id, expected_package_revision=draft.revision, expected_selection_set_hash=selection_hash, actor=actor)
                        fake.fields["name"].pop("required")

                        # A key replaced after preparation cannot authorize
                        # an active read or publication under the old plan.
                        store_target_credential(context.secret_store, state, TargetCredentialRole.READ, "fictional-replacement", persistent=False)
                        before = tuple(fake.calls)
                        with self.assertRaisesRegex(MigrationConflictError, "checking key"):
                            runtime.prepare_reviewed(workspace_id, expected_package_revision=draft.revision, expected_selection_set_hash=selection_hash, actor=actor)
                        with self.assertRaisesRegex(MigrationConflictError, "checking key"):
                            runtime.publish_reviewed(workspace_id, plans, expected_selection_set_hash=selection_hash, actor=actor)
                        self.assertEqual(tuple(fake.calls), before)
                        previous = draft
                        renewed = runtime.renew_reviewed_choice(runtime.discover(workspace_id, actor=actor), expected_selection_set_hash=selection_hash, actor=actor)
                        self.assertEqual(renewed.revision, previous.revision + 1)
                        self.assertNotEqual(renewed.odoo_company_scope, previous.odoo_company_scope)
                        before = tuple(fake.calls)
                        with self.assertRaises((MigrationConflictError, OdooSourceCaptureConsistencyError)):
                            runtime.publish_reviewed(workspace_id, plans, expected_selection_set_hash=selection_hash, actor=actor)
                        self.assertEqual(tuple(fake.calls), before)
                        draft = renewed
                        plans = runtime.prepare_reviewed(workspace_id, expected_package_revision=draft.revision, expected_selection_set_hash=selection_hash, actor=actor)

                        if (version, mode) == ("20.0", "LOCAL"):
                            # The final local package CAS rechecks the key even
                            # if it changed during the long native read. It
                            # cannot promote a now-stale authored capture.
                            rotation_hook.append(lambda context=context, state=state: store_target_credential(
                                context.secret_store, state, TargetCredentialRole.READ, "fictional-during-capture", persistent=False,
                            ))
                            with self.assertRaises(MigrationConflictError):
                                runtime.publish_reviewed(workspace_id, plans, expected_selection_set_hash=selection_hash, actor=actor)
                            self.assertEqual(runtime._packages.repository.get_source_package(draft.data_version_id), draft)
                            draft = runtime.renew_reviewed_choice(runtime.discover(workspace_id, actor=actor), expected_selection_set_hash=selection_hash, actor=actor)
                            plans = runtime.prepare_reviewed(workspace_id, expected_package_revision=draft.revision, expected_selection_set_hash=selection_hash, actor=actor)

                        before = len(fake.calls)
                        with collect_duckdb_request_timings() as publish_timing, count_duckdb_statements() as publish_sql:
                            published = runtime.publish_reviewed(workspace_id, plans, expected_selection_set_hash=selection_hash, actor=actor)
                        self.assertEqual(published.revision, draft.revision + 1)
                        self.assertEqual(published.odoo_company_scope, draft.odoo_company_scope)
                        self.assertEqual(published.datasets[0].row_count, 1)
                        self.assertLessEqual(publish_timing.connection_count, 20)
                        self.assertLessEqual(publish_timing.schema_check_count, 20)
                        self.assertLessEqual(len(publish_sql), 227)
                        self.assertEqual(publish_timing.lock_retry_count, 0)
                        self.assertEqual(len(fake.calls) - before, 308)
                        print("authored company publication", version, mode, publish_timing.connection_count, publish_timing.schema_check_count, len(publish_sql), len(fake.calls) - before)

                    # Acceptance authenticates the reviewed model/field set
                    # and immutable captures with no source key or RPC.
                    delete_target_credential(context.secret_store, state, TargetCredentialRole.READ, reason=TargetCredentialRemovalReason.USER_REQUESTED)
                    data = context.data_versions.get(draft.data_version_id, actor=actor)
                    before = tuple(fake.calls)
                    accepted = runtime.accept(
                        workspace_id, expected_data_version_revision=data.optimistic_revision,
                        expected_package_revision=published.revision, operation_id=str(uuid4()), actor=actor,
                    )
                    self.assertEqual(accepted.state, SourcePackageState.FROZEN)
                    self.assertEqual(accepted.odoo_company_scope, published.odoo_company_scope)
                    self.assertEqual(tuple(fake.calls), before)
                    if (version, mode) == ("20.0", "REMOTE"):
                        # The encrypted portable archive must authenticate the
                        # authored v2 scope without treating its historical
                        # credential commitment as receiving authority.
                        saved = OdooSavedCompanyDataService(
                            context.saved_odoo_data.repository, context.workspace_access,
                            context.company_transfer_group.source._projection,
                            local_operation=run_local_operation_sync,
                        )
                        frozen_data = context.data_versions.get(accepted.data_version_id, actor=actor)
                        definition, retained = saved.retain(
                            workspace_id, actor=actor, label="Fictional authored capture",
                            operation_id=str(uuid4()),
                            expected_acceptance_request_hash=accepted.company_acceptance.request_hash,
                            expected_data_version_revision=frozen_data.optimistic_revision,
                        )
                        archive = OdooSavedCompanyArchiveService(saved, OdooSavedCompanyArchiveBackend(
                            runtime._publication._artifacts, runtime._verifier._observations,
                        ))
                        with TemporaryDirectory() as folder:
                            path = Path(folder) / "fixture.impodo"
                            archive.export_version(definition.project_id, definition.saved_data_id, retained.version_number,
                                                   destination=path, password="Fictional archive transport password", actor=actor)
                            with collect_duckdb_request_timings() as offline_timing, count_duckdb_statements() as offline_sql:
                                receipt = archive.verify_import(definition.project_id, path, password="Fictional archive transport password", actor=actor)
                            self.assertEqual(receipt.source_version_hash, retained.content_hash)
                            self.assertEqual(offline_timing.connection_count, 0)
                            self.assertEqual(len(offline_sql), 0)
                        self.assertEqual(tuple(fake.calls), before)
