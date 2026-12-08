"""Exercise group destination admission against real local control and vault stores."""

from __future__ import annotations

import unittest
from dataclasses import replace
from itertools import product
from types import SimpleNamespace
from uuid import uuid4

from impodo.adapters.duckdb.migration_workspace_engine_database import (
    MigrationWorkspaceEngineDatabase,
)
from impodo.adapters.duckdb.migration_workspace_state_repository import (
    MigrationWorkspaceStateRepository,
)
from impodo.adapters.duckdb.odoo_database_binding_repository import (
    DuckDbOdooDatabaseBindingRepository,
)
from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.adapters.odoo.connectors import Json2Config, Json2ReadConnector
from impodo.application.data_version.company_capture_evidence import (
    CompanyCaptureEvidenceVerifier,
)
from impodo.application.data_version.company_capture_publication import (
    CompanyCapturePublicationService,
)
from impodo.application.data_version.company_context_matching_source import (
    CompanyContextMatchingSourceService,
)
from impodo.application.data_version.company_destination_admission import (
    CompanyDestinationCredential,
    CompanyDestinationMatchingAdmissionService,
)
from impodo.application.data_version.company_projection_admission import (
    CompanyProjectionAdmissionService,
)
from impodo.application.data_version.company_source_projection import (
    CompanySourceProjectionService,
)
from impodo.application.destination_matching_service import DestinationMatchKeyChoice
from impodo.application.workspace.service import MigrationWorkspaceService
from impodo.domain.odoo.company_mapping import (
    OdooCompanyMappingPair,
    OdooReviewedCompanyMapping,
)
from impodo.domain.odoo.company_projection_mapping import CompanyProjectionMapping
from impodo.domain.odoo.company_scoped_capture import OdooCompanyCaptureSelection
from impodo.domain.odoo_capture import odoo_column_stable_key
from impodo.domain.odoo_database_binding import (
    OdooDatabaseBinding,
    OdooDatabaseBindingRole,
    OdooDatabaseGeneration,
    OdooDatabaseGenerationConflict,
)
from impodo.domain.project.foundation import MigrationConflictError, utc_now
from impodo.domain.run.setup import MigrationRunTargetSetupService
from impodo.domain.serialization import content_hash
from impodo.domain.shared.access import (
    LOCAL_ACTOR,
    Actor,
    AuthorizationError,
    Capability,
)
from impodo.domain.workspace.errors import WorkspaceError
from impodo.domain.workspace.workbench import (
    OdooConnectionMode,
    SourceMode,
    WorkspaceState,
    WorkspaceStateError,
    WorkspaceStateService,
)
from impodo.web.composition.page_reads import run_local_operation_sync
from impodo.web.target_credentials import (
    TargetCredentialRole,
    get_target_credential,
    store_target_credential,
)
from tests.integration.odoo import (
    test_company_destination_matching as destination_fixtures,
)
from tests.integration.odoo import test_company_scoped_capture as capture_fixtures
from tests.support.database_probe import count_duckdb_statements


def _direct_scoped_source(version, mode):
    from tests.integration.odoo.test_company_context_relationship_matching import (
        CHILD,
        PARENT,
    )

    def row(identifier, parent, company):
        return capture_fixtures._row(
            identifier, default_code="SAME", parent_id=[parent, "Parent"],
            company_id=[company, "Company"], x_setting=f"Setting {identifier}",
        )

    north = (row(101, 11, 3), row(102, 12, 3))
    south = (row(103, 11, 7),)
    branch = (row(104, 12, 9),)
    return capture_fixtures.FictionalOtherModelOdoo(
        version, mode, model=CHILD,
        fields={
            "default_code": capture_fixtures._field("char"),
            "parent_id": capture_fixtures._field("many2one", relation=PARENT),
            "company_id": capture_fixtures._field("many2one", relation="res.company"),
            "x_setting": capture_fixtures._field("char", store=False),
            "write_date": capture_fixtures._field("datetime", readonly=True),
        },
        rows={(3, 7, 9): [*north, *south, *branch], (3,): list(north), (7,): list(south), (9,): list(branch)},
    )


def _direct_scoped_destination(source_fake):
    from tests.integration.odoo.test_company_context_relationship_matching import (
        CHILD,
        PARENT,
    )

    field = destination_fixtures._field
    metadata = {
        PARENT: {"name": field("Name")},
        CHILD: {
            "default_code": field("Code"),
            "company_id": {**field("Company"), "type": "many2one", "relation": "res.company"},
            "parent_id": {**field("Parent"), "type": "many2one", "relation": PARENT},
            "x_setting": {**field("Setting"), "store": False},
        },
    }
    company_mapping = {3: 4, 7: 8, 9: 10}
    rows = {
        target: {
            PARENT: ({"id": 901, "name": "Parent A"}, {"id": 902, "name": "Parent B"}),
            CHILD: tuple({
                "id": 1000 + row["id"],
                "default_code": row["default_code"],
                "company_id": [target, "Mapped company"],
                "parent_id": [890 + row["parent_id"][0], "Mapped parent"],
                "x_setting": "Previous setting",
            } for row in source_fake.rows[(source,)]),
        }
        for source, target in company_mapping.items()
    }
    return metadata, rows


def _direct_create_source(version, mode, *, shared=False):
    def row(identifier, company):
        return capture_fixtures._row(
            identifier, code="SAME", description=f"Fictional {identifier}",
            company_id=[company, "Company"],
        )
    north, south, branch = row(101, 3), row(102, 7), row(103, 9)
    return capture_fixtures.FictionalOtherModelOdoo(
        version, mode, model="x.group_owned",
        fields={
            "code": capture_fixtures._field("char", required=True),
            "description": capture_fixtures._field("char"),
            "company_id": capture_fixtures._field("many2one", relation="res.company"),
            "write_date": capture_fixtures._field("datetime", readonly=True),
        },
        rows={
            (3, 7, 9): [north] if shared else [north, south, branch],
            (3,): [north], (7,): [north] if shared else [south],
            (9,): [north] if shared else [branch],
        },
    )


def company_destination_fixture(
    test_case, version, mode, *, compare_extra=False, compare_membership=False,
    compare_company=False, missing_target=False, scoped_parent=False,
    direct_create=False, direct_create_shared=False,
):
    """Seed a real draft engine, verify its configured destination, then freeze capture."""
    fixture = capture_fixtures.CompanyScopedCaptureTests()
    test_case.addCleanup(fixture.doCleanups)
    source_fake, scopes, captures, source_binding, foundation, draft = fixture.fixture(
        version=version,
        mode=mode,
        fake_factory=(
            (lambda v, m: _direct_create_source(v, m, shared=direct_create_shared))
            if direct_create else _direct_scoped_source if scoped_parent else capture_fixtures._global_fixture
        ),
    )
    if scoped_parent or direct_create:
        assert not (compare_extra or compare_membership or compare_company or missing_target)
    else:
        source_fake.rows[(7,)][0]["contextual_value"] = "Central"
    if compare_company:
        source_fake.fields["x_setting"] = capture_fixtures._field("char", store=False)
        for source_context, value in (((3, 7, 9), "North setting"), ((3,), "North setting"), ((7,), "Central setting"), ((9,), "Branch setting")):
            source_fake.rows[source_context][0]["x_setting"] = value
    if compare_membership:
        source_fake.fields["x_members"] = capture_fixtures._field("many2many", relation="res.company")
        for source_context, member_ids in (((3, 7, 9), [3, 7]), ((3,), [3]), ((7,), [7]), ((9,), [])):
            source_fake.rows[source_context][0]["x_members"] = member_ids
    access = scopes.access
    bindings = scopes.bindings
    secret_store = fixture.test_secret_store
    project_evidence = fixture.test_project_evidence
    ledger = DuckDbOdooDatabaseBindingRepository(foundation.database)
    state_reader = MigrationWorkspaceStateRepository(
        MigrationWorkspaceEngineDatabase(foundation.database),
        foundation,
        database_bindings=ledger,
    )
    owner = foundation.get_migration_workspace(source_binding.workspace_id)
    MigrationRunTargetSetupService(foundation, access.authorization).replace(
        owner.migration_run_id,
        actor=LOCAL_ACTOR,
        expected_revision=None,
        connection_mode=mode,
        base_url=source_fake.config.base_url,
        database=source_fake.config.database,
        intended_applications=(),
    )
    destination_url = (
        "http://127.0.0.1:18070"
        if mode == "LOCAL"
        else "https://destination.example.test"
    )
    config = Json2Config(
        base_url=destination_url,
        database="fictional-destination",
        api_key="fictional-destination-reader",
        connection_mode=mode,
        retries=0,
    )
    destination_fields = {
        "contextual_value": {**destination_fixtures._field("Contextual value"), "store": False},
    }
    if compare_extra:
        destination_fields["factor"] = {**destination_fixtures._field("Factor"), "type": "float"}
    if compare_company:
        destination_fields["x_setting"] = {**destination_fixtures._field("Setting"), "store": False}
    if compare_membership:
        destination_fields["x_members"] = {**destination_fixtures._field("Members"), "type": "many2many", "relation": "res.company"}
    destination_rows = {
        company: {source_fake.model: ({"id": 501, "contextual_value": value, **({"factor": 2.5} if compare_extra else {}), **({"x_members": members} if compare_membership else {}), **({"x_setting": "Other setting"} if compare_company else {})},)}
        for company, value, members in ((4, "North", [4, 12]), (8, "Central", [8]), (10, "Branch", []))
    }
    if missing_target:
        destination_rows = {company: {source_fake.model: ()} for company in (4, 8, 10)}
    destination_metadata = {source_fake.model: destination_fields}
    if scoped_parent:
        destination_metadata, destination_rows = _direct_scoped_destination(source_fake)
    if direct_create:
        field = destination_fixtures._field
        destination_metadata = {
            source_fake.model: {
                "code": {**field("Code"), "required": True},
                "description": field("Description"),
                "company_id": {**field("Company"), "type": "many2one", "relation": "res.company"},
            }
        }
        destination_rows = {company: {source_fake.model: ()} for company in (4, 8, 10)}
    transport = destination_fixtures.CompanyDestinationTransport(
        version, fields=destination_metadata, rows=destination_rows,
    )
    if direct_create:
        transport.constraint_rows = [{
            "id": 10, "model": [1, "Fictional model"],
            "name": "owned_code_unique", "definition": "UNIQUE(code, company_id)",
        }]
    if compare_membership:
        transport.companies = (*transport.companies, destination_fixtures._company_row(12, "Outside branch", 4, 4))
    reader = Json2ReadConnector(config, transport=transport)
    choice = reader.verify_company_transfer_choice(
        reader.get_company_transfer_access(),
        (8, 4, 10),
    )
    current_generation = ledger.current(
        source_binding.organization_id,
        choice.database_scope_hash,
    )
    destination_binding = ledger.bind(
        OdooDatabaseBinding(
            owner.workspace_id,
            owner.project_id,
            current_generation.organization_id,
            OdooDatabaseBindingRole.DESTINATION,
            current_generation.scope_hash,
            current_generation.generation_hash,
            LOCAL_ACTOR.identity,
            utc_now(),
            str(uuid4()),
        ),
        expected_generation_hash=current_generation.generation_hash,
    )
    # Initialization is an actual persisted draft engine without any verified
    # evidence. The dedicated group setup command is a subsequent slice.
    state_reader.initialize_workbench(
        WorkspaceState(
            workspace_id=owner.workspace_id,
            name=owner.display_name,
            source_system="Fictional Odoo",
            source_mode=SourceMode.ODOO,
            odoo_connection_mode=OdooConnectionMode(mode),
            odoo_base_url=source_fake.config.base_url,
            odoo_database=source_fake.config.database,
            destination_odoo_connection_mode=OdooConnectionMode(mode),
            destination_odoo_base_url=config.base_url,
            destination_odoo_database=config.database,
        ),
        actor=LOCAL_ACTOR,
    )
    unverified = state_reader.get(owner.workspace_id)
    test_case.assertFalse(unverified.destination_verified)
    credential = store_target_credential(
        secret_store,
        unverified,
        TargetCredentialRole.DESTINATION_TRANSFER,
        config.api_key,
        persistent=False,
    )
    workspace = WorkspaceStateService(state_reader, access).verify_transfer_destination(
        owner.workspace_id,
        actor=LOCAL_ACTOR,
        expected_revision=unverified.revision,
        target_hash=choice.selected.identity.target_hash,
        credential_binding_hash=credential.binding_hash,
        read_principal_hash=choice.selected.identity.principal_hash,
        odoo_version=version,
    )
    test_case.assertTrue(workspace.destination_verified)
    if scoped_parent:
        from tests.integration.odoo.test_company_context_relationship_matching import (
            CHILD,
            PARENT,
            _GatewaySet,
            _parent_fake,
            _reviewed_scope,
        )
        parent = _parent_fake(version, mode)
        source_fakes = (source_fake, parent)
        source_gateway = _GatewaySet(source_fakes)
        selections = (
            OdooCompanyCaptureSelection(CHILD, ("default_code", "x_setting"), ("parent_id",), membership_field="company_id"),
            OdooCompanyCaptureSelection(PARENT, ("name",)),
        )
    elif direct_create:
        source_fakes = (source_fake,)
        source_gateway = source_fake.gateway()
        selections = (OdooCompanyCaptureSelection(source_fake.model, ("code", "description"), membership_field="company_id"),)
    else:
        source_fakes = (source_fake,)
        source_gateway = source_fake.gateway()
        selections = (OdooCompanyCaptureSelection(
            source_fake.model,
            ("contextual_value",) + (("factor",) if compare_extra else ()) + (("x_setting",) if compare_company else ()),
            membership_field="x_members" if compare_membership else None,
        ),)
    plans = tuple(
        captures.prepare(
            source_binding, source_gateway, selection=selection, actor=LOCAL_ACTOR,
            expected_package_revision=draft.revision,
        ) for selection in selections
    )
    published = CompanyCapturePublicationService(
        scopes, captures, fixture.test_artifacts, fixture.test_observations,
    ).publish(source_binding, source_gateway, plans, actor=LOCAL_ACTOR)
    verifier = CompanyCaptureEvidenceVerifier(
        fixture.test_artifacts, fixture.test_observations
    )
    data = foundation.get_data_version(published.data_version_id)
    frozen = scopes.accept_capture_set(
        source_binding,
        verifier,
        actor=LOCAL_ACTOR,
        expected_data_version_revision=data.optimistic_revision,
        expected_package_revision=published.revision,
        operation_id=str(uuid4()),
    )
    projection = CompanySourceProjectionService(
        CompanyProjectionAdmissionService(
            foundation,
            access,
            bindings,
            scopes.protected,
            local_operation=run_local_operation_sync,
        ),
        verifier,
    )
    key_by_dataset = {
        dataset.dataset_id: (odoo_column_stable_key(
            dataset.source.model, "code" if direct_create else ("default_code" if dataset.source.model == source_fake.model else "name") if scoped_parent else "contextual_value"
        ),)
        for dataset in frozen.datasets
    }
    if scoped_parent:
        inputs = CompanyContextMatchingSourceService(projection).prepare(
            owner.workspace_id, actor=LOCAL_ACTOR, matching_workspace_id=owner.workspace_id,
            required_columns=key_by_dataset,
            required_relationships={
                dataset.dataset_id: ("parent_id",)
                for dataset in frozen.datasets if dataset.source.model == source_fake.model
            },
            reviewed_relationship_scope=_reviewed_scope(frozen, fixture.test_observations),
        )
    else:
        inputs = CompanyContextMatchingSourceService(projection).prepare(
            owner.workspace_id, actor=LOCAL_ACTOR, matching_workspace_id=owner.workspace_id,
            required_columns=key_by_dataset,
        )
    choices = tuple(
        DestinationMatchKeyChoice(
            dataset.dataset_id, key_by_dataset[dataset.dataset_id][0],
            destination_handling="reuse_only" if scoped_parent and dataset.source.model != source_fake.model else "transfer",
            scope_fields=("parent_id",) if scoped_parent and dataset.source.model == source_fake.model else (),
        )
        for dataset in frozen.datasets
    )
    accepted = inputs.projection
    scope = accepted.models[0].scope
    reviewed = OdooReviewedCompanyMapping(
        scope,
        destination_binding,
        choice,
        tuple(
            OdooCompanyMappingPair(source, dest)
            for source, dest in ((3, 4), (7, 8), (9, 10))
        ),
    )
    mapping = CompanyProjectionMapping(
        scope,
        accepted.receipt.acceptance.package_hash,
        accepted.receipt.acceptance.request_hash,
        reviewed,
        destination_binding,
        choice,
        source_scope_hash=scope.content_hash,
    )

    def read_credential(state):
        saved = get_target_credential(
            secret_store, state, TargetCredentialRole.DESTINATION_TRANSFER
        )
        if saved is None:
            return None
        return CompanyDestinationCredential(saved.secret, saved.binding_hash)

    service = CompanyDestinationMatchingAdmissionService(
        access,
        bindings,
        state_reader,
        read_credential,
        local_operation=run_local_operation_sync,
    )
    return SimpleNamespace(
        source_fake=source_fake,
        source_fakes=source_fakes,
        source_binding=source_binding,
        destination_binding=destination_binding,
        foundation=foundation,
        access=access,
        bindings=bindings,
        state_reader=state_reader,
        artifacts=fixture.test_artifacts,
        project_evidence=project_evidence,
        secret_store=secret_store,
        workspace=workspace,
        projection=projection,
        inputs=inputs,
        mapping=mapping,
        choices=choices,
        transport=transport,
        admission_service=service,
        read_credential=read_credential,
        ledger=ledger,
    )


class CompanyDestinationAdmissionTests(unittest.TestCase):
    def test_current_real_stores_all_majors_modes_and_bounded_control(self):
        for version, mode in product(("19.0", "20.0"), ("LOCAL", "REMOTE")):
            with self.subTest(version=version, mode=mode):
                fixture = company_destination_fixture(self, version, mode)
                source_calls = tuple(fixture.source_fake.calls)
                destination_calls = tuple(fixture.transport.calls)
                with (
                    collect_duckdb_request_timings() as timings,
                    count_duckdb_statements() as sql,
                ):
                    admitted = fixture.admission_service.admit(
                        fixture.inputs,
                        fixture.mapping,
                        actor=LOCAL_ACTOR,
                    )
                    fixture.admission_service.assert_current(
                        admitted, actor=LOCAL_ACTOR
                    )
                self.assertEqual(admitted.binding, fixture.destination_binding)
                self.assertTrue(admitted.workspace.destination_verified)
                self.assertEqual(admitted.mapping_hash, fixture.mapping.content_hash)
                self.assertEqual(
                    admitted.source_receipt_hash,
                    fixture.inputs.projection.receipt.content_hash,
                )
                self.assertEqual(tuple(fixture.source_fake.calls), source_calls)
                self.assertEqual(tuple(fixture.transport.calls), destination_calls)
                self.assertEqual(timings.connection_count, 8)
                self.assertEqual(timings.schema_check_count, 8)
                self.assertLessEqual(len(sql), 96)
                with self.assertRaisesRegex(WorkspaceStateError, "multi-company"):
                    fixture.state_reader.get(admitted.workspace.workspace_id)
                with self.assertRaisesRegex(WorkspaceStateError, "multi-company"):
                    fixture.state_reader.get_with_source_package(
                        admitted.workspace.workspace_id
                    )

    def test_denial_before_credential_and_rotation_invalidate_current_read(self):
        fixture = company_destination_fixture(self, "20.0", "REMOTE")
        receipt = fixture.inputs.projection.receipt.acceptance
        with self.assertRaises(MigrationConflictError):
            fixture.state_reader.get_company_destination_state(
                fixture.workspace.workspace_id,
                accepted_receipt=replace(
                    receipt, package_hash=content_hash("other package")
                ),
                verified_binding=fixture.destination_binding,
            )
        with self.assertRaises(MigrationConflictError):
            fixture.state_reader.get_company_destination_state(
                fixture.workspace.workspace_id,
                accepted_receipt=receipt,
                verified_binding=fixture.source_binding,
            )
        reads = []
        service = CompanyDestinationMatchingAdmissionService(
            fixture.access,
            fixture.bindings,
            fixture.state_reader,
            lambda state: (
                reads.append(state.workspace_id) or fixture.read_credential(state)
            ),
            local_operation=run_local_operation_sync,
        )
        denied = Actor(LOCAL_ACTOR.identity, frozenset({Capability.PROJECT_VIEW}))
        with self.assertRaises(AuthorizationError):
            service.admit(fixture.inputs, fixture.mapping, actor=denied)
        first, *remaining = fixture.inputs.contexts
        wrong = replace(
            first,
            source_values=replace(
                first.source_values, matching_workspace_id=str(uuid4())
            ),
        )
        with self.assertRaises(MigrationConflictError):
            service.admit(
                replace(fixture.inputs, contexts=(wrong, *remaining)),
                fixture.mapping,
                actor=LOCAL_ACTOR,
            )
        self.assertEqual(reads, [])
        admitted = service.admit(fixture.inputs, fixture.mapping, actor=LOCAL_ACTOR)
        other = Actor(
            replace(LOCAL_ACTOR.identity, subject_id="different"),
            LOCAL_ACTOR.capabilities,
        )
        with self.assertRaisesRegex(MigrationConflictError, "actor changed"):
            service.assert_current(admitted, actor=other)
        self.assertEqual(len(reads), 1)
        store_target_credential(
            fixture.secret_store,
            admitted.workspace,
            TargetCredentialRole.DESTINATION_TRANSFER,
            "replacement",
            persistent=False,
        )
        with self.assertRaisesRegex(WorkspaceError, "current destination transfer key"):
            service.assert_current(admitted, actor=LOCAL_ACTOR)
        self.assertEqual(len(reads), 2)
        owner = fixture.foundation.get_migration_workspace(
            admitted.workspace.workspace_id
        )
        MigrationWorkspaceService(
            fixture.foundation, fixture.access.authorization
        ).close(
            owner.workspace_id,
            actor=LOCAL_ACTOR,
            expected_revision=owner.optimistic_revision,
        )
        with self.assertRaisesRegex(MigrationConflictError, "active workspace"):
            service.assert_current(admitted, actor=LOCAL_ACTOR)
        self.assertEqual(len(reads), 2)
        binding = fixture.destination_binding
        fixture.ledger.declare(
            OdooDatabaseGeneration(
                binding.organization_id,
                binding.scope_hash,
                1,
                previous_generation_hash=binding.generation_hash,
                operation_id=str(uuid4()),
                actor=LOCAL_ACTOR.identity,
                declared_at=utc_now(),
                reason="Fictional test reset",
            ),
            expected_generation_hash=binding.generation_hash,
        )
        with self.assertRaises(OdooDatabaseGenerationConflict):
            service.assert_current(admitted, actor=LOCAL_ACTOR)
        self.assertEqual(len(reads), 2)
