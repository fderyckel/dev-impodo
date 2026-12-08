"""Review a real accepted group source's first destination, without source credentials."""

from __future__ import annotations

import json
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from impodo.adapters.duckdb.company_group_execution_journal import (
    DuckDbCompanyGroupExecutionJournal,
)
from impodo.adapters.duckdb.company_group_execution_repository import (
    DuckDbCompanyGroupExecutionRepository,
)
from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.adapters.duckdb.unit_of_work import _read_databases
from impodo.adapters.odoo.company_destination_matching import (
    Json2CompanyDestinationMatchingGateway,
)
from impodo.adapters.odoo.company_group_native_probe import (
    Json2CompanyNativeProbeGateway,
)
from impodo.adapters.odoo.company_scoped_capture import Json2CompanyScopedCapture
from impodo.adapters.odoo.connectors import Json2ReadConnector
from impodo.application.data_version.company_group_execution_service import (
    CompanyGroupExecutionService,
)
from impodo.application.data_version.company_group_native_dispatch import (
    CompanyGroupNativeDispatcher,
)
from impodo.application.destination_matching_service import DestinationMatchKeyChoice
from impodo.application.shared.secrets import SecretStoreError
from impodo.domain.odoo.company_mapping import OdooCompanyMappingPair
from impodo.domain.odoo.company_scoped_capture import OdooCompanyCaptureSelection
from impodo.domain.odoo_capture import odoo_column_stable_key
from impodo.domain.odoo_database_binding import OdooDatabaseBindingRole
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationNotFoundError,
)
from impodo.domain.run.models import MigrationRunPurpose
from impodo.domain.shared.access import Capability
from impodo.domain.workspace.workbench import (
    WorkspaceStateError,
    configure_transfer_destination_state,
)
from impodo.web.composition.database_bindings import review_database_binding
from impodo.web.composition.page_reads import run_local_operation_sync
from impodo.web.target_credentials import (
    TargetCredentialRemovalReason,
    TargetCredentialRole,
    delete_target_credential,
    get_target_credential,
    store_target_credential,
)
from tests.integration.odoo import (
    test_company_destination_matching as destination_fixtures,
)
from tests.integration.odoo import test_company_scoped_capture as source_fixtures
from tests.integration.odoo.test_company_destination_matching import (
    CompanyDestinationTransport,
)
from tests.support.browser_scenarios import (
    ProjectSetupBrowserTestCase,
    ProjectWorkspaceBuilder,
)
from tests.support.database_probe import count_duckdb_statements


def accepted_group_source(browser: ProjectSetupBrowserTestCase, version, mode, *, matchable=False, native_values=False):
    context = browser.app.state.context
    identity = context.identity_resolver.resolve({"authenticated": True})
    actor = identity.actor
    runtime = context.company_source_capture
    assert runtime is not None
    fake = source_fixtures._global_fixture(version, mode)
    if matchable:
        fake.rows[(7,)][0]["contextual_value"] = "Central"
    if native_values:
        fake.fields["x_setting"] = source_fixtures._field("char", store=False)
        for company_context, value in (
            ((3, 7, 9), "North setting"), ((3,), "North setting"),
            ((7,), "Central setting"), ((9,), "Branch setting"),
        ):
            fake.rows[company_context][0]["x_setting"] = value
    created = ProjectWorkspaceBuilder(context).create(
        name="Fictional accepted group destination setup",
        source_system="Synthetic Odoo", source_mode="ODOO",
    )
    state = context.workspace_states.update_target(
        created.workspace_id, actor=actor, expected_revision=created.revision,
        odoo_connection_mode=mode, odoo_base_url=fake.config.base_url,
        odoo_database=fake.config.database, intended_applications=(), intended_models=(fake.model,),
    )
    state = context.workspace_states.register(
        state.workspace_id, actor=actor, expected_revision=state.revision,
    )
    owner = context.migration_workspaces.get(state.workspace_id, actor=actor)
    review_database_binding(
        context, state, OdooDatabaseBindingRole.SOURCE, actor=actor,
        scope=identity.organization_scope, authorization_receipt=identity.authorization,
    )
    store_target_credential(
        context.secret_store, state, TargetCredentialRole.READ,
        fake.config.api_key, persistent=False,
    )
    with (
        patch.object(runtime, "_reader_factory", lambda config: Json2ReadConnector(config, transport=fake.read_transport)),
        patch.object(runtime, "_gateway_factory", lambda config: Json2CompanyScopedCapture(config, read_transport=fake.read_transport, capture_transport=fake.raw_transport)),
    ):
        discovered = runtime.discover(state.workspace_id, actor=actor)
        draft = runtime.save_choice(discovered, (3, 7, 9), actor=actor)
        plans = runtime.prepare(
            state.workspace_id,
            (OdooCompanyCaptureSelection(
                fake.model, ("contextual_value",) + (("x_setting",) if native_values else ()),
                no_direct_membership=True,
            ),),
            expected_package_revision=draft.revision, actor=actor,
        )
        published = runtime.publish(state.workspace_id, plans, actor=actor)
    delete_target_credential(context.secret_store, state, TargetCredentialRole.READ, reason=TargetCredentialRemovalReason.USER_REQUESTED)
    data = context.data_versions.get(owner.data_version_id, actor=actor)
    package = runtime.accept(
        state.workspace_id, expected_data_version_revision=data.optimistic_revision,
        expected_package_revision=published.revision, operation_id=str(uuid4()), actor=actor,
    )
    return context, identity, state, owner, package, fake

class CompanyDestinationSetupRuntimeTests(ProjectSetupBrowserTestCase):
    def test_initial_setup_and_collective_mapping_both_majors_modes(self):
        for version, mode in product(("19.0", "20.0"), ("LOCAL", "REMOTE")):
            with self.subTest(version=version, mode=mode):
                self._scenario(version, mode)


    def test_archive_destination_setup_is_offline_and_never_ordinary(self):
        for version, mode in product(("19.0", "20.0"), ("LOCAL", "REMOTE")):
            with self.subTest(version=version, mode=mode):
                self._archive_scenario(version, mode)

    def _archive_scenario(self, version, mode):
        context, identity, state, owner, package, source = accepted_group_source(self, version, mode, matchable=True, native_values=True)
        actor = identity.actor
        source_calls = tuple(source.calls)
        archive = context.saved_odoo_company_archive
        assert archive is not None
        group = context.company_transfer_group
        assert group is not None
        assert package.company_acceptance is not None
        definition, retained = archive.saved_data.retain(
            state.workspace_id, actor=actor, label="Fictional archived group",
            operation_id=str(uuid4()),
            expected_acceptance_request_hash=package.company_acceptance.request_hash,
            expected_data_version_revision=context.data_versions.get(owner.data_version_id, actor=actor).optimistic_revision,
        )
        receiving = context.migration_projects.create(
            actor=actor, display_name="Fictional archive receiver",
            migration_purpose="Review an offline group destination", source_system_identity="Encrypted archive",
        )
        with TemporaryDirectory() as directory:
            path = Path(directory) / "group.impodo"
            archive.export_version(
                definition.project_id, definition.saved_data_id, retained.version_number,
                destination=path, password="fictional-archive-password", actor=actor,
            )
            imported = archive.retain_import(
                receiving.project_id, path, password="fictional-archive-password", actor=actor,
            )
        accepted = archive.accept_source_import(
            receiving.project_id, imported.import_id, actor=actor,
            expected_import_hash=imported.content_hash,
            expected_project_revision=receiving.optimistic_revision,
        )
        receipt = accepted.company_archive_acceptance
        assert receipt is not None
        project = context.migration_projects.get(receiving.project_id, actor=actor)
        coordinator = archive.prepare_restore_coordinator(
            project.project_id, receipt.data_version_id, actor=actor,
            expected_acceptance_request_hash=receipt.request_hash,
            expected_project_revision=project.optimistic_revision,
        )
        setup = group.destination_setup
        initial = setup.initial_archive(
            project.project_id, receipt.data_version_id, actor=actor,
            expected_acceptance_request_hash=receipt.request_hash,
        )
        self.assertEqual(initial.workspace.workspace_id, coordinator.workspace_id)
        self.assertIsNone(initial.workspace.source_database_binding)
        self.assertEqual(initial.workspace.odoo_base_url, "")
        self.assertEqual(initial.workspace.odoo_database, "")
        self.assertFalse(initial.workspace.destination_configured)
        with self.assertRaises(MigrationNotFoundError):
            setup.initial(coordinator.workspace_id, actor=actor)
        destination = "http://127.0.0.1:18070" if mode == "LOCAL" else "https://destination.example.test"
        intent = {
            "expected_acceptance_request_hash": receipt.request_hash,
            "expected_revision": initial.workspace.revision, "connection_mode": mode,
            "base_url": destination, "database": "fictional-archive-destination",
            "api_key": "fictional-destination-reader", "persistent": False,
            "actor": actor, "scope": identity.organization_scope,
            "authorization_receipt": identity.authorization,
        }
        fake_destination = CompanyDestinationTransport(
            version,
            fields={source.model: {
                "contextual_value": {**destination_fixtures._field("Contextual value"), "store": False},
                "x_setting": {**destination_fixtures._field("Setting"), "store": False},
            }},
            rows={company: {source.model: ({"id": 501, "contextual_value": value, "x_setting": "Previous setting"},)}
                  for company, value in ((4, "North"), (8, "Central"), (10, "Branch"))},
        )

        def transport(url, headers, body, timeout, method):
            self.assertIsNone(getattr(_read_databases, "connections", None))
            return fake_destination(url, headers, body, timeout, method)

        def reader(config):
            self.assertEqual(config.base_url, destination)
            self.assertEqual(config.database, "fictional-archive-destination")
            return Json2ReadConnector(config, transport=transport)

        with patch("impodo.web.composition.target_readers.Json2ReadConnector", side_effect=reader):
            with self.assertRaises(MigrationConflictError):
                setup.check_and_save_archive(project.project_id, receipt.data_version_id, **{**intent, "expected_revision": 999})
            with self.assertRaises(MigrationConflictError):
                setup.check_and_save_archive(project.project_id, receipt.data_version_id, **{**intent, "base_url": source.config.base_url, "database": source.config.database})
            with self.assertRaises(SecretStoreError):
                setup.check_and_save_archive(project.project_id, receipt.data_version_id, **{**intent, "api_key": ""})
            self.assertFalse(fake_destination.calls)
            with collect_duckdb_request_timings() as timing, count_duckdb_statements() as sql:
                discovered = setup.check_and_save_archive(project.project_id, receipt.data_version_id, **intent)
            self.assertLessEqual(timing.connection_count, 14)
            self.assertLessEqual(len(sql), 250)
            self.assertEqual(timing.lock_retry_count, 0)
            self.assertEqual(discovered.source_workspace_id, coordinator.workspace_id)
            self.assertEqual(discovered.source_scope.archive_origin, receipt.archive_origin)
            self.assertIs(discovered.destination_binding.role, OdooDatabaseBindingRole.DESTINATION)
            remote_calls = tuple(fake_destination.calls)
            status = setup.status_archive(
                project.project_id, receipt.data_version_id, actor=actor,
                expected_acceptance_request_hash=receipt.request_hash,
                scope=identity.organization_scope, authorization_receipt=identity.authorization,
            )
            self.assertTrue(status.ready_to_check_companies)
            self.assertIsNone(status.workspace.source_database_binding)
            self.assertEqual(status.workspace.odoo_base_url, "")
            self.assertEqual(status.destination_binding, discovered.destination_binding)
            self.assertEqual(tuple(fake_destination.calls), remote_calls)
            with self.assertRaises((MigrationConflictError, WorkspaceStateError)):
                setup.check_and_save_archive(project.project_id, receipt.data_version_id, **intent)
            self.assertEqual(tuple(fake_destination.calls), remote_calls)
            self.assertIsNone(group.mapping_selection.current_archive(
                project.project_id, receipt.data_version_id, actor=actor,
                expected_acceptance_request_hash=receipt.request_hash,
            ))
            pairs = tuple(OdooCompanyMappingPair(source, target) for source, target in ((3, 4), (7, 8), (9, 10)))
            reopened_discovery = group.mapping.discover_archive(
                project.project_id, receipt.data_version_id, discovered.destination_binding,
                actor=actor, expected_acceptance_request_hash=receipt.request_hash,
            )
            operation_id = str(uuid4())
            with collect_duckdb_request_timings() as mapping_timing, count_duckdb_statements() as mapping_sql:
                selected = group.mapping_selection.confirm(
                    reopened_discovery, pairs, actor=actor, expected_revision=None, operation_id=operation_id,
                )
            self.assertLessEqual(mapping_timing.connection_count, 18)
            self.assertLessEqual(len(mapping_sql), 350)
            self.assertEqual(mapping_timing.lock_retry_count, 0)
            self.assertEqual(selected.receipt.request.to_dict()["origin"], "ENCRYPTED_ARCHIVE")
            self.assertEqual(selected.receipt.request.to_dict()["contract_version"], 2)
            self.assertEqual(selected.receipt.request.archive_coordinator, coordinator)
            self.assertEqual(selected.receipt.request.acceptance, receipt)
            self.assertEqual(selected.mapping.reviewed_mapping.pairs, pairs)
            after_mapping = tuple(fake_destination.calls)
            reopened = group.mapping_selection.current_archive(
                project.project_id, receipt.data_version_id, actor=actor,
                expected_acceptance_request_hash=receipt.request_hash,
            )
            assert reopened is not None
            self.assertEqual(reopened.receipt, selected.receipt)
            self.assertEqual(group.mapping_selection.current_archive_receipt(
                project.project_id, receipt.data_version_id, actor=actor,
                expected_acceptance_request_hash=receipt.request_hash,
            ), selected.receipt)
            self.assertEqual(reopened.mapping, selected.mapping)
            self.assertEqual(group.mapping_selection.confirm(
                reopened.discovery, pairs, actor=actor, expected_revision=None, operation_id=operation_id,
            ).receipt, selected.receipt)
            self.assertEqual(tuple(fake_destination.calls), after_mapping)
            with self.assertRaises(MigrationConflictError):
                group.mapping_selection.confirm(
                    reopened.discovery, pairs, actor=actor, expected_revision=None, operation_id=str(uuid4()),
                )
            with self.assertRaises(MigrationNotFoundError):
                group.source.prepare(coordinator.workspace_id, actor=actor,
                    matching_workspace_id=coordinator.workspace_id, required_columns={"fictional": ("key",)},
                )
            self.assertEqual(tuple(fake_destination.calls), after_mapping)
            dataset = accepted.datasets[0]
            key = odoo_column_stable_key(source.model, "contextual_value")
            inputs = group.source.prepare_archive(
                project.project_id, receipt.data_version_id,
                actor=actor, expected_acceptance_request_hash=receipt.request_hash,
                matching_workspace_id=coordinator.workspace_id,
                required_columns={dataset.dataset_id: (key,)},
            )
            self.assertEqual(inputs.source_workspace_id, coordinator.workspace_id)
            self.assertEqual(inputs.projection.receipt.acceptance, receipt)

            def gateway(workspace, secret, cancellation):
                return Json2CompanyDestinationMatchingGateway(
                    workspace, secret, transport=transport, cancellation=cancellation,
                )

            with patch.object(group.matching, "_gateway_factory", gateway):
                checked = group.matching.check(
                    actor=actor, inputs=inputs, mapping=reopened.mapping,
                    choices=(DestinationMatchKeyChoice(dataset.dataset_id, key),),
                )
            self.assertEqual(checked.review.totals.logical_updates, 1)
            self.assertTrue(checked.review.decisions_complete)
            self.assertEqual(checked.ownership.owner_count, 1)
            self.assertTrue(checked.order.ready)
            for url, _, _ in fake_destination.calls:
                self.assertFalse(url.endswith(("/create", "/write", "/unlink", "/load")))
            self.assertIsNone(group.drafts.current_archive_revision(
                project.project_id, receipt.data_version_id, actor=actor,
                expected_acceptance_request_hash=receipt.request_hash,
            ))
            after_match = tuple(fake_destination.calls)
            draft_operation_id = str(uuid4())
            saved = group.drafts.save_checked(
                inputs, reopened.mapping, checked, actor=actor,
                group_id=selected.receipt.request.owner.group_id,
                operation_id=draft_operation_id, expected_revision=None,
                mapping_selection_receipt_hash=selected.receipt.content_hash,
            )
            request = saved.revision.request
            self.assertEqual(request.to_dict()["contract_version"], 3)
            self.assertEqual(request.to_dict()["origin"], "ENCRYPTED_ARCHIVE")
            self.assertEqual(request.source_archive_coordinator, coordinator)
            self.assertEqual(request.acceptance, receipt)
            current_draft = group.drafts.current_archive(
                project.project_id, receipt.data_version_id, actor=actor,
                expected_acceptance_request_hash=receipt.request_hash,
            )
            self.assertEqual(current_draft.revision, saved.revision)
            self.assertEqual(group.drafts.current_archive_revision(
                project.project_id, receipt.data_version_id, actor=actor,
                expected_acceptance_request_hash=receipt.request_hash,
            ), saved.revision)
            self.assertEqual(group.drafts.save_checked(
                inputs, reopened.mapping, checked, actor=actor,
                group_id=selected.receipt.request.owner.group_id,
                operation_id=draft_operation_id, expected_revision=None,
                mapping_selection_receipt_hash=selected.receipt.content_hash,
            ).revision, saved.revision)
            _, rows = group.drafts.load_review_rows(
                project.project_id, request.owner.group_id, actor=actor,
                revision=saved.revision.revision,
            )
            self.assertEqual(len(tuple(rows)), 1)
            child_operation_id = str(uuid4())
            repository = context.migration_projects.repository

            def provision(**options):
                return group.children.provision_checked(
                    inputs, reopened.mapping, checked, actor=actor,
                    group_id=request.owner.group_id, expected_draft_revision=saved.revision.revision,
                    operation_id=child_operation_id, purpose=MigrationRunPurpose.TEST,
                    **options,
                )

            if version == "20.0" and mode == "LOCAL":
                def interrupt(stage):
                    if stage == "GROUP_CHILD_ROOTS_RESERVED":
                        raise RuntimeError("Fictional interruption before child stores")
                with self.assertRaisesRegex(RuntimeError, "before child stores"):
                    provision(fault=interrupt)
                # The archive remains readable while the exact child root
                # reservation is pending, without treating those roots as
                # ordinary or inventing a live source database binding.
                self.assertEqual(archive.reopen_restore_coordinator(
                    project.project_id, receipt.data_version_id, actor=actor,
                    expected_acceptance_request_hash=receipt.request_hash,
                ), coordinator)
                children = group.children.resume_from_draft(
                    inputs, reopened.mapping, actor=actor, group_id=request.owner.group_id,
                    expected_draft_revision=saved.revision.revision, operation_id=child_operation_id,
                )
            else:
                children = provision()
            self.assertEqual(len(children.children), 3)
            self.assertEqual(provision(), children)
            self.assertEqual(tuple(fake_destination.calls), after_match)
            self.assertEqual(len(context.migration_runs.list(project.project_id, actor=actor)), 4)
            self.assertEqual(len(context.migration_workspaces.list_for_project(project.project_id, actor=actor)), 4)
            for child in children.children:
                with self.assertRaises(MigrationNotFoundError):
                    repository.resolve_workspace_access_context(child.workspace_id)

            with (
                patch.object(group.matching, "_gateway_factory", gateway),
                collect_duckdb_request_timings() as compile_timing,
                count_duckdb_statements() as compile_sql,
            ):
                compiled = group.children.prepare_checked_draft(
                    group.source, inputs, reopened.mapping, group.matching, actor=actor,
                    group_id=request.owner.group_id, expected_draft_revision=saved.revision.revision,
                    operation_id=child_operation_id,
                )
            self.assertEqual(compiled.request.child_receipt, children)
            self.assertEqual(len(compiled.request.children), 3)
            self.assertEqual(sum(child.compiled_rows for child in compiled.request.children), 3)
            self.assertEqual(sum(child.unresolved_rows for child in compiled.request.children), 0)
            self.assertLessEqual(compile_timing.connection_count, 70)
            self.assertLessEqual(len(compile_sql), 900)
            self.assertEqual(compile_timing.lock_retry_count, 0)
            after_compile = tuple(fake_destination.calls)
            self.assertEqual(group.children.reopen_compiled_drafts(
                project.project_id, request.owner.group_id, actor=actor,
                expected_draft_revision=saved.revision.revision,
            ), compiled)
            self.assertEqual(group.children.prepare_checked_draft(
                group.source, inputs, reopened.mapping, group.matching, actor=actor,
                group_id=request.owner.group_id, expected_draft_revision=saved.revision.revision,
                operation_id=child_operation_id,
            ), compiled)
            self.assertEqual(tuple(fake_destination.calls), after_compile)
            # Tampered context ownership must fail the accepted archive
            # fence, not silently admit an unrelated sibling workspace.
            if version == "20.0" and mode == "LOCAL":
                with repository.database.connect(repository.registry_path) as connection:
                    child = children.children[0]
                    connection.execute(
                        "UPDATE company_group_child_context SET projection_hash = ? WHERE workspace_id = ?",
                        ["sha256:" + "0" * 64, child.workspace_id],
                    )
                try:
                    with self.assertRaisesRegex(MigrationConflictError, "child root inventory"):
                        archive.reopen_restore_coordinator(
                            project.project_id, receipt.data_version_id, actor=actor,
                            expected_acceptance_request_hash=receipt.request_hash,
                        )
                finally:
                    with repository.database.connect(repository.registry_path) as connection:
                        connection.execute(
                            "UPDATE company_group_child_context SET projection_hash = ? WHERE workspace_id = ?",
                            [child.projection.content_hash, child.workspace_id],
                        )
            self._archive_native_scalar_restore(
                context, group, inputs, reopened.mapping, request.owner.group_id,
                saved.revision.revision, actor, source, fake_destination,
                transport, gateway, lost_reply=(version, mode) == ("19.0", "REMOTE"),
                check_drift=(version, mode) == ("20.0", "LOCAL"),
            )
        self.assertEqual(
            archive.reopen_restore_coordinator(
                project.project_id, receipt.data_version_id, actor=actor,
                expected_acceptance_request_hash=receipt.request_hash,
            ),
            coordinator,
        )
        self.assertEqual(tuple(source.calls), source_calls)
        with self.assertRaises(MigrationNotFoundError):
            context.odoo_database_bindings.get(
                coordinator.workspace_id, OdooDatabaseBindingRole.SOURCE,
                base_url=source.config.base_url, database=source.config.database,
                actor=actor, capability=Capability.PROTECTED_EVIDENCE_READ,
            )

    def _archive_native_scalar_restore(
        self, context, group, inputs, mapping, group_id, revision, actor,
        source, destination, read_transport, matching_gateway, *, lost_reply, check_drift,
    ):
        """The same exact native subset, with a physically independent offline source."""
        args = {
            "actor": actor, "group_id": group_id, "expected_draft_revision": revision,
        }
        writes = []
        before_source = tuple(source.calls)

        def native_transport(url, headers, body, timeout, method):
            self.assertIsNone(getattr(_read_databases, "connections", None))
            payload = json.loads(body) if body else {}
            if url.endswith("/has_access") and payload.get("operation") == "write":
                return 200, True
            if url.endswith("/write"):
                company = payload["context"]["allowed_company_ids"][0]
                vals = payload["vals"]
                self.assertEqual(set(vals), {"x_setting"})
                rows = destination.rows[company][source.model]
                self.assertEqual(payload["ids"], [501])
                for row in rows:
                    if row["id"] in payload["ids"]:
                        row.update(vals)
                writes.append((company, vals["x_setting"]))
                return 200, None if lost_reply else True
            return read_transport(url, headers, body, timeout, method)

        def dispatcher():
            repository = DuckDbCompanyGroupExecutionRepository(group.approvals._repository)
            probe = Json2CompanyNativeProbeGateway(transport=native_transport)
            service = CompanyGroupExecutionService(
                context.workspace_access, group.matching._admission, group.drafts,
                group.approvals._compiled, group.preflight, group.approvals,
                repository, probe, local_operation=run_local_operation_sync,
            )
            return CompanyGroupNativeDispatcher(
                service, repository,
                DuckDbCompanyGroupExecutionJournal(repository, context.workspace_states.repository),
                group.matching._admission, probe, local_operation=run_local_operation_sync,
            )

        with patch.object(group.matching, "_gateway_factory", matching_gateway):
            preflight = group.approvals.check_and_record(
                inputs, mapping, **args, operation_id=str(uuid4()),
            )
            self.assertTrue(preflight.report.no_drift)
            confirmation = {
                **args, "preflight_operation_id": preflight.request.operation_id,
                "expected_preflight_hash": preflight.content_hash,
            }
            approved = group.approvals.approve(inputs, mapping, **confirmation)
            self.assertFalse(writes)
            execution = dispatcher()
            if check_drift:
                row = destination.rows[4][source.model][0]
                original = row["x_setting"]
                row["x_setting"] = "Changed after approval"
                try:
                    with self.assertRaises(MigrationConflictError):
                        execution.execute(
                            inputs, mapping, **confirmation, expected_approval_hash=approved.content_hash,
                        )
                    self.assertFalse(writes)
                finally:
                    row["x_setting"] = original
            with collect_duckdb_request_timings() as timing, count_duckdb_statements() as sql:
                result = execution.execute(
                    inputs, mapping, **confirmation, expected_approval_hash=approved.content_hash,
                )
            self.assertEqual(timing.lock_retry_count, 0)
            print("archive-native-dispatch", source.config.connection_mode, source.version,
                  timing.connection_count, timing.schema_check_count, len(sql), len(writes))
            self.assertEqual(len(writes), 1 if lost_reply else 3)
            if lost_reply:
                self.assertEqual(len(result.children), 1)
                self.assertEqual(result.children[0].run.status.value, "OUTCOME_UNKNOWN")
            else:
                self.assertTrue(result.complete)
                self.assertEqual(dict(writes), {4: "North setting", 8: "Central setting", 10: "Branch setting"})
            self.assertTrue(all(child.verification.status.value == "VERIFIED" for child in result.children))
            original_writes = tuple(writes)
            with self.assertRaises(MigrationConflictError):
                execution.execute(
                    inputs, mapping, **confirmation, expected_approval_hash=approved.content_hash,
                )
            self.assertEqual(tuple(writes), original_writes)
            # A new dispatcher/repository reconstructs the same journal from
            # persisted archive and exact approval evidence; never retransmit.
            restarted = dispatcher()
            with collect_duckdb_request_timings() as recovery, count_duckdb_statements() as recovery_sql:
                recovered = restarted.recover(
                    inputs, mapping, **args, expected_approval_hash=approved.content_hash,
                )
            self.assertEqual(recovery.lock_retry_count, 0)
            print("archive-native-recovery", source.config.connection_mode, source.version,
                  recovery.connection_count, recovery.schema_check_count, len(recovery_sql))
            self.assertEqual(recovered.request, result.request)
            self.assertEqual(tuple(child.claim for child in recovered.children), tuple(child.claim for child in result.children))
            self.assertTrue(all(child.verification.status.value == "VERIFIED" for child in recovered.children))
            self.assertEqual(tuple(writes), original_writes)
            if not lost_reply:
                repeat = group.matching.check(
                    inputs=inputs, mapping=mapping, actor=actor,
                    choices=(DestinationMatchKeyChoice(inputs.projection.models[0].manifest.dataset_id,
                        odoo_column_stable_key(source.model, "contextual_value")),),
                )
                self.assertEqual(repeat.review.totals.unchanged, 1)
            self.assertEqual(tuple(source.calls), before_source)
            self.assertFalse(any(url.endswith(("/create", "/unlink", "/load")) for url, _, _ in destination.calls))

    def _scenario(self, version, mode):
        context, identity, state, owner, package, fake = accepted_group_source(self, version, mode)
        actor = identity.actor
        source_calls = tuple(fake.calls)
        root_run = context.migration_runs.get(owner.migration_run_id, actor=actor)
        source_target = context.migration_run_target_setup.get(owner.migration_run_id, actor=actor)
        group = context.company_transfer_group
        assert group is not None
        setup = group.destination_setup
        initial = setup.initial(state.workspace_id, actor=actor)
        self.assertEqual(initial.workspace.revision, state.revision)
        self.assertFalse(initial.workspace.destination_configured)
        destination = "http://127.0.0.1:18070" if mode == "LOCAL" else "https://destination.example.test"
        intent = {
            "expected_acceptance_request_hash": initial.acceptance_request_hash,
            "expected_revision": initial.workspace.revision, "connection_mode": mode,
            "base_url": destination, "database": "fictional-destination",
            "api_key": "fictional-destination-reader", "persistent": False,
            "actor": actor, "scope": identity.organization_scope,
            "authorization_receipt": identity.authorization,
        }
        fake_destination = CompanyDestinationTransport(version)
        candidate = configure_transfer_destination_state(
            initial.workspace, odoo_connection_mode=mode,
            odoo_base_url=destination, odoo_database="fictional-destination",
        )
        mutate = None

        def transport(url, headers, body, timeout, method):
            nonlocal mutate
            self.assertIsNone(getattr(_read_databases, "connections", None))
            self.assertEqual(headers["Authorization"], "bearer fictional-destination-reader")
            if mutate is not None:
                action, mutate = mutate, None
                action()
            return fake_destination(url, headers, body, timeout, method)

        def reader(config):
            self.assertEqual(config.base_url, destination)
            self.assertEqual(config.database, "fictional-destination")
            self.assertEqual(config.connection_mode, mode)
            self.assertEqual(config.context, {"active_test": False, "lang": "en_US", "tz": "UTC"})
            return Json2ReadConnector(config, transport=transport)

        def binding():
            return context.odoo_database_bindings.get(
                state.workspace_id, OdooDatabaseBindingRole.DESTINATION,
                base_url=destination, database="fictional-destination",
                actor=actor, capability=Capability.EXPORT_PLAN_APPROVE,
            )

        # The ordinary path must remain blocked after acceptance.
        with self.assertRaisesRegex(WorkspaceStateError, "multi-company transfer workflow"):
            context.workspace_states.configure_transfer_destination(
                state.workspace_id, actor=actor, expected_revision=state.revision,
                odoo_connection_mode=mode, odoo_base_url=destination, odoo_database="fictional-destination",
            )
        with patch("impodo.web.composition.target_readers.Json2ReadConnector", side_effect=reader):
            with self.assertRaises(MigrationConflictError):
                setup.check_and_save(state.workspace_id, **{**intent, "expected_revision": initial.workspace.revision + 1})
            with self.assertRaises(MigrationConflictError):
                setup.check_and_save(state.workspace_id, **{**intent, "expected_acceptance_request_hash": "sha256:" + "0" * 64})
            with self.assertRaises(WorkspaceStateError):
                setup.check_and_save(state.workspace_id, **{**intent, "base_url": fake.config.base_url, "database": fake.config.database})
            with self.assertRaises(SecretStoreError):
                setup.check_and_save(state.workspace_id, **{**intent, "api_key": ""})
            self.assertFalse(fake_destination.calls)
            self.assertIsNone(binding())
            if version == "20.0" and mode == "LOCAL":
                def replace_key():
                    store_target_credential(context.secret_store, candidate, TargetCredentialRole.DESTINATION_TRANSFER, "fictional-concurrent-key", persistent=False)

                mutate = replace_key
                with self.assertRaisesRegex(SecretStoreError, "changed during checking"):
                    setup.check_and_save(state.workspace_id, **intent)
                self.assertIsNone(binding())
                current_key = get_target_credential(context.secret_store, candidate, TargetCredentialRole.DESTINATION_TRANSFER)
                assert current_key is not None
                self.assertEqual(current_key.secret, "fictional-concurrent-key")
                delete_target_credential(context.secret_store, candidate, TargetCredentialRole.DESTINATION_TRANSFER, reason=TargetCredentialRemovalReason.USER_REQUESTED)
                current_generation = context.odoo_database_bindings.current(
                    state.workspace_id, base_url=destination, database="fictional-destination", actor=actor,
                    capability=Capability.EXPORT_PLAN_APPROVE, scope=identity.organization_scope,
                    authorization_receipt=identity.authorization,
                )

                def declare_recreated():
                    context.odoo_database_bindings.declare_recreated(
                        state.workspace_id, base_url=destination, database="fictional-destination",
                        expected_generation_hash=current_generation.generation_hash, operation_id=str(uuid4()),
                        reason="Fictional target reset during review", actor=actor,
                        scope=identity.organization_scope, authorization_receipt=identity.authorization,
                    )

                mutate = declare_recreated
                with self.assertRaisesRegex(MigrationConflictError, "declared recreated during checking"):
                    setup.check_and_save(state.workspace_id, **intent)
                self.assertIsNone(binding())
                self.assertIsNone(get_target_credential(context.secret_store, candidate, TargetCredentialRole.DESTINATION_TRANSFER))
                self.assertEqual(setup.initial(state.workspace_id, actor=actor).workspace, initial.workspace)
            existing_key = None
            if version == "19.0" and mode == "REMOTE":
                existing_key = store_target_credential(
                    context.secret_store, candidate, TargetCredentialRole.DESTINATION_TRANSFER,
                    "fictional-destination-reader", persistent=False,
                )
                intent["api_key"] = ""
            remote_before = len(fake_destination.calls)
            with collect_duckdb_request_timings() as timings, count_duckdb_statements() as sql:
                discovery = setup.check_and_save(state.workspace_id, **intent)
            self.assertLessEqual(timings.connection_count, 10)
            self.assertLessEqual(timings.schema_check_count, 10)
            self.assertLessEqual(len(sql), 200)
            self.assertEqual(len(fake_destination.calls) - remote_before, 10)
            self.assertEqual(timings.lock_retry_count, 0)
            if existing_key is not None:
                self.assertEqual(discovery.credential_binding_hash, existing_key.binding_hash)
            self.assertIsNotNone(binding())
            self.assertEqual(discovery.destination_binding, binding())
            self.assertEqual(discovery.destination_workspace_revision, initial.workspace.revision + 1)
            self.assertEqual(discovery.access.context.allowed_company_ids, (8, 4, 10))
            self.assertEqual(sum(url.endswith("/res.company/search_read") and payload.get("fields") != ["id"] for url, payload, _ in fake_destination.calls[remote_before:]), 1)
            checked_source = package.company_acceptance
            assert checked_source is not None
            self.assertEqual(discovery.acceptance_request_hash, checked_source.request_hash)
            # The returned choices are the actual checked destination;
            # mapping independently verifies only the exact selected subset.
            pairs = tuple(OdooCompanyMappingPair(source, target) for source, target in ((3, 4), (7, 8), (9, 10)))
            mapping = group.mapping.verify_mapping(discovery, pairs, actor=actor)
            self.assertEqual(mapping.destination_binding, discovery.destination_binding)
            self.assertEqual(mapping.source_package_hash, checked_source.package_hash)
            remote_after = tuple(fake_destination.calls)
            with self.assertRaises((MigrationConflictError, WorkspaceStateError)):
                setup.check_and_save(state.workspace_id, **intent)
            self.assertEqual(tuple(fake_destination.calls), remote_after)
        self.assertEqual(tuple(fake.calls), source_calls)
        self.assertEqual(context.migration_run_target_setup.get(owner.migration_run_id, actor=actor), source_target)
        self.assertEqual(context.migration_runs.get(owner.migration_run_id, actor=actor), root_run)
        with self.assertRaisesRegex(WorkspaceStateError, "multi-company transfer workflow"):
            context.queries.get(state.workspace_id)
