"""Exercise real group capture composition using the established source vault."""

from __future__ import annotations

from itertools import product
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.adapters.duckdb.unit_of_work import _read_databases
from impodo.adapters.odoo.company_scoped_capture import Json2CompanyScopedCapture
from impodo.adapters.odoo.connectors import Json2ReadConnector
from impodo.application.data_version.source_packages import SourcePackageState
from impodo.domain.odoo.company_scoped_capture import OdooCompanyCaptureSelection
from impodo.domain.odoo_capture import odoo_column_stable_key
from impodo.domain.odoo_database_binding import OdooDatabaseBindingRole
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationFoundationError,
)
from impodo.domain.shared.access import Capability
from impodo.web.composition.database_bindings import review_database_binding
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


class CompanySourceCaptureRuntimeTests(ProjectSetupBrowserTestCase):
    def test_verified_choice_capture_and_offline_acceptance_both_majors_modes(self):
        for version, mode in product(("19.0", "20.0"), ("LOCAL", "REMOTE")):
            with self.subTest(version=version, mode=mode):
                fake = fixtures._global_fixture(version, mode)
                context = self.app.state.context
                runtime = context.company_source_capture
                assert runtime is not None
                identity = context.identity_resolver.resolve({"authenticated": True})
                actor = resolve_local_actor(context)
                created = ProjectWorkspaceBuilder(context).create(
                    name="Fictional group capture runtime",
                    source_system="Synthetic Odoo",
                    source_mode="ODOO",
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
                owner = context.migration_workspaces.get(workspace_id, actor=actor)
                binding = review_database_binding(
                    context, state, OdooDatabaseBindingRole.SOURCE, actor=actor,
                    scope=identity.organization_scope,
                    authorization_receipt=identity.authorization,
                )

                def read_transport(*args, fake=fake):
                    self.assertIsNone(getattr(_read_databases, "connections", None))
                    return fake.read_transport(*args)

                def raw_transport(*args, fake=fake):
                    self.assertIsNone(getattr(_read_databases, "connections", None))
                    return fake.raw_transport(*args)

                with (
                    patch.object(runtime, "_reader_factory", lambda config, read=read_transport: Json2ReadConnector(config, transport=read)),
                    patch.object(runtime, "_gateway_factory", lambda config, read=read_transport, raw=raw_transport: Json2CompanyScopedCapture(config, read_transport=read, capture_transport=raw)),
                ):
                    before = tuple(fake.calls)
                    with self.assertRaisesRegex(MigrationFoundationError, "source checking key"):
                        runtime.discover(workspace_id, actor=actor)
                    self.assertEqual(tuple(fake.calls), before)
                    store_target_credential(
                        context.secret_store, state, TargetCredentialRole.READ,
                        fake.config.api_key, persistent=False,
                    )
                    with collect_duckdb_request_timings() as discovered_timing, count_duckdb_statements() as discovered_sql:
                        discovery = runtime.discover(workspace_id, actor=actor)
                    self.assertEqual(discovery.binding_hash, binding.content_hash)
                    self.assertEqual(discovery.access.odoo_major, int(version[:2]))
                    with collect_duckdb_request_timings() as saved_timing, count_duckdb_statements() as saved_sql:
                        draft = runtime.save_choice(discovery, (3, 7, 9), actor=actor)
                    self.assertEqual(draft.revision, discovery.package_revision + 1)
                    before = tuple(fake.calls)
                    with self.assertRaises(MigrationConflictError):
                        runtime.save_choice(discovery, (3, 7), actor=actor)
                    self.assertEqual(tuple(fake.calls), before)
                    selection = OdooCompanyCaptureSelection(
                        fake.model, ("name", "factor", "contextual_value"),
                        company_scoped_fields=("contextual_value",), no_direct_membership=True,
                    )
                    plans = runtime.prepare(
                        workspace_id, (selection,), expected_package_revision=draft.revision,
                        actor=actor,
                    )
                    with collect_duckdb_request_timings() as published_timing, count_duckdb_statements() as published_sql:
                        published = runtime.publish(workspace_id, plans, actor=actor)
                    self.assertEqual(published.revision, draft.revision + 1)
                    self.assertEqual(published.datasets[0].row_count, 1)
                    delete_target_credential(
                        context.secret_store, state, TargetCredentialRole.READ,
                        reason=TargetCredentialRemovalReason.USER_REQUESTED,
                    )
                    data = context.data_versions.get(owner.data_version_id, actor=actor)
                    operation_id = str(uuid4())
                    before = tuple(fake.calls)
                    with collect_duckdb_request_timings() as accepted_timing, count_duckdb_statements() as accepted_sql:
                        accepted = runtime.accept(
                            workspace_id, expected_data_version_revision=data.optimistic_revision,
                            expected_package_revision=published.revision,
                            operation_id=operation_id, actor=actor,
                        )
                    self.assertEqual(accepted.state, SourcePackageState.FROZEN)
                    self.assertIsNotNone(accepted.company_acceptance)
                    self.assertEqual(tuple(fake.calls), before)
                    group = context.company_transfer_group
                    assert group is not None
                    dataset_id = accepted.datasets[0].dataset_id
                    key = odoo_column_stable_key(fake.model, "contextual_value")
                    matching_workspace_id = str(uuid4())
                    # Use the actual composed matching source, not independently
                    # reconstructed test services, after forgetting the source key.
                    with collect_duckdb_request_timings() as projection_timing, count_duckdb_statements() as projection_sql:
                        inputs = group.source.prepare(
                            workspace_id, actor=actor,
                            matching_workspace_id=matching_workspace_id,
                            required_columns={dataset_id: (key,)},
                        )
                    self.assertEqual(inputs.projection.receipt.acceptance, accepted.company_acceptance)
                    self.assertEqual(len(inputs.contexts), 3)
                    views = {
                        item.company_id: inputs.context_for(item.context_hash)
                        for item in inputs.projection.models[0].contexts
                    }
                    self.assertEqual(set(views), {3, 7, 9})
                    for company_id, expected in ((3, "North"), (7, None), (9, "Branch")):
                        self.assertEqual(views[company_id].source_values.source_condition_rows(
                            matching_workspace_id, dataset_id, (key,),
                        ), ((expected,),))
                    self.assertEqual(tuple(fake.calls), before)
                    self.assertLessEqual(projection_timing.connection_count, 4)
                    self.assertLessEqual(projection_timing.schema_check_count, 4)
                    self.assertLessEqual(len(projection_sql), 44)
                    self.assertEqual(projection_timing.lock_retry_count, 0)
                    if (version, mode) == ("20.0", "LOCAL"):
                        # Exercise the deployed archive composition with no
                        # source credential and a distinct receiving Project.
                        archive = context.saved_odoo_company_archive
                        assert archive is not None
                        assert accepted.company_acceptance is not None
                        current = context.data_versions.get(owner.data_version_id, actor=actor)
                        definition, _ = archive.saved_data.retain(
                            workspace_id, actor=actor, label="Fictional saved group",
                            operation_id=str(uuid4()),
                            expected_acceptance_request_hash=accepted.company_acceptance.request_hash,
                            expected_data_version_revision=current.optimistic_revision,
                        )
                        path = Path(self.temporary.name) / "company-group.impodo"
                        password = "synthetic archive passphrase"
                        archive.export_version(
                            definition.project_id, definition.saved_data_id, 1,
                            destination=path, password=password, actor=actor,
                        )
                        receiver = context.migration_projects.create(
                            actor=actor, display_name="Receiving group",
                            migration_purpose="Archive roundtrip",
                            source_system_identity="Synthetic archive",
                        )
                        imported = archive.retain_import(
                            receiver.project_id, path, password=password, actor=actor,
                        )
                        path.unlink()
                        package = archive.accept_source_import(
                            receiver.project_id, imported.import_id, actor=actor,
                            expected_import_hash=imported.content_hash,
                            expected_project_revision=receiver.optimistic_revision,
                        )
                        assert package.company_archive_acceptance is not None
                        rows = []
                        archive.scan_accepted_source(
                            receiver.project_id, package.data_version_id, actor=actor,
                            expected_acceptance_request_hash=package.company_archive_acceptance.request_hash,
                            consume_logical=rows.append,
                        )
                        self.assertEqual(len(rows), 1)
                        self.assertEqual(tuple(fake.calls), before)
                    # A completed historical acceptance remains a receipt after
                    # an explicit reset; it does not authorize a fresh capture.
                    generation = context.odoo_database_bindings.current(
                        workspace_id, base_url=state.odoo_base_url,
                        database=state.odoo_database, actor=actor,
                        capability=Capability.SOURCE_CONFIGURE,
                        scope=identity.organization_scope,
                        authorization_receipt=identity.authorization,
                    )
                    context.odoo_database_bindings.declare_recreated(
                        workspace_id, base_url=state.odoo_base_url, database=state.odoo_database,
                        expected_generation_hash=generation.generation_hash,
                        operation_id=str(uuid4()), reason="Fictional reset after accepted source",
                        actor=actor, scope=identity.organization_scope,
                        authorization_receipt=identity.authorization,
                    )
                    self.assertEqual(
                        runtime.accept(
                            workspace_id, expected_data_version_revision=data.optimistic_revision,
                            expected_package_revision=published.revision,
                            operation_id=operation_id, actor=actor,
                        ),
                        accepted,
                    )
                    self.assertEqual(tuple(fake.calls), before)
                    # Local structural ceilings include both pre- and post-RPC
                    # authority fences. They are not wall-clock performance targets.
                    for timing, sql, budget in (
                        (discovered_timing, discovered_sql, (8, 8, 90)),
                        (saved_timing, saved_sql, (12, 12, 145)),
                        (published_timing, published_sql, (18, 18, 190)),
                        (accepted_timing, accepted_sql, (8, 8, 123)),
                    ):
                        self.assertLessEqual(timing.connection_count, budget[0])
                        self.assertLessEqual(timing.schema_check_count, budget[1])
                        self.assertLessEqual(len(sql), budget[2])
                        self.assertEqual(timing.lock_retry_count, 0)
