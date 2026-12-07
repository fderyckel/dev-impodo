"""Join actual shared matcher results to a protected accepted company capture."""

from __future__ import annotations

import unittest
from dataclasses import asdict, fields, replace
from datetime import UTC, datetime
from itertools import product
from uuid import uuid4

from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.application.data_version.company_capture_evidence import (
    CompanyCaptureEvidenceVerifier,
)
from impodo.application.data_version.company_capture_publication import (
    CompanyCapturePublicationService,
)
from impodo.application.data_version.company_context_matching_source import (
    CompanyContextMatchingSourceService,
)
from impodo.application.data_version.company_group_identity_service import (
    CompanyContextMatchEvidence,
    CompanyGroupIdentityService,
)
from impodo.application.data_version.company_projection_admission import (
    CompanyProjectionAdmissionService,
)
from impodo.application.data_version.company_source_projection import (
    CompanySourceProjectionService,
)
from impodo.application.destination_matching_service import (
    DestinationMatchingService,
    DestinationMatchKeyChoice,
)
from impodo.domain.odoo.company_group_identity import (
    CompanyContextIdentityStatus,
    CompanyLogicalIdentityStatus,
)
from impodo.domain.odoo.company_mapping import (
    OdooCompanyMappingPair,
    OdooReviewedCompanyMapping,
)
from impodo.domain.odoo.company_projection_mapping import CompanyProjectionMapping
from impodo.domain.odoo.company_scoped_capture import OdooCompanyCaptureSelection
from impodo.domain.odoo.contracts import MetadataSnapshot, RecordSnapshot
from impodo.domain.odoo_capture import odoo_column_stable_key
from impodo.domain.project.foundation import MigrationFoundationError
from impodo.domain.serialization import content_hash
from impodo.domain.shared.access import LOCAL_ACTOR
from impodo.domain.shared.models import (
    FieldMetadata,
    ModelMetadata,
    OdooReadIdentity,
    TargetFingerprint,
    TargetRecord,
    target_identity_hash,
)
from impodo.domain.workspace.destination_identity_evidence import (
    protected_matching_origins_hash,
)
from impodo.domain.workspace.workbench import OdooConnectionMode
from impodo.web.composition.page_reads import run_local_operation_sync
from tests.application.workspace import test_destination_matching as match_fixtures
from tests.domain.odoo import test_company_projection_mapping as mapping_fixtures
from tests.integration.odoo import test_company_scoped_capture as capture_fixtures
from tests.support.database_probe import count_duckdb_statements
from tests.support.odoo_database_bindings import reviewed_destination


class CompanyGroupIdentityServiceTests(unittest.TestCase):
    def _source(self, version, mode):
        fixture = capture_fixtures.CompanyScopedCaptureTests()
        self.addCleanup(fixture.doCleanups)
        fake, scopes, captures, binding, repository, draft = fixture.fixture(
            version=version, mode=mode, fake_factory=capture_fixtures._global_fixture
        )
        gateway = fake.gateway()
        plan = captures.prepare(
            binding,
            gateway,
            selection=OdooCompanyCaptureSelection(fake.model, ("contextual_value",)),
            actor=LOCAL_ACTOR,
            expected_package_revision=draft.revision,
        )
        published = CompanyCapturePublicationService(
            scopes, captures, fixture.test_artifacts, fixture.test_observations
        ).publish(binding, gateway, (plan,), actor=LOCAL_ACTOR)
        verifier = CompanyCaptureEvidenceVerifier(
            fixture.test_artifacts, fixture.test_observations
        )
        data = repository.get_data_version(published.data_version_id)
        frozen = scopes.accept_capture_set(
            binding,
            verifier,
            actor=LOCAL_ACTOR,
            expected_data_version_revision=data.optimistic_revision,
            expected_package_revision=published.revision,
            operation_id=str(uuid4()),
        )
        admission = CompanyProjectionAdmissionService(
            repository,
            scopes.access,
            scopes.bindings,
            scopes.protected,
            local_operation=run_local_operation_sync,
        )
        projection = CompanySourceProjectionService(admission, verifier)
        return fake, binding, frozen, projection

    def _destination(self, workspace, major, mode, accepted):
        target_url = (
            "http://127.0.0.1:8070"
            if mode == "LOCAL"
            else workspace.destination_odoo_base_url
        )
        target = target_identity_hash(
            connection_mode=mode,
            base_url=target_url,
            database=workspace.destination_odoo_database,
        )
        workspace = reviewed_destination(
            replace(
                workspace,
                destination_odoo_connection_mode=OdooConnectionMode(mode),
                destination_odoo_base_url=target_url,
                destination_verified_target_hash=target,
                destination_verified_odoo_version=f"{major}.0",
            )
        )
        scope = accepted.models[0].scope
        binding = replace(
            workspace.destination_database_binding, project_id=scope.project_id
        )
        workspace = replace(workspace, destination_database_binding=binding)
        pairs = {3: 4, 7: 8, 9: 10}
        choice = mapping_fixtures._destination_choice(major, (8, 4, 10))

        def access(value):
            return replace(
                value,
                identity=replace(
                    value.identity,
                    target_hash=target,
                    principal_hash=workspace.destination_verified_read_principal_hash,
                ),
                companies=tuple(
                    replace(entry, company=replace(entry.company, target_hash=target))
                    for entry in value.companies
                ),
            )

        choice = replace(
            choice,
            database_scope_hash=binding.scope_hash,
            discovery=access(choice.discovery),
            selected=access(choice.selected),
        )
        reviewed = OdooReviewedCompanyMapping(
            scope,
            binding,
            choice,
            tuple(
                OdooCompanyMappingPair(source, dest) for source, dest in pairs.items()
            ),
        )
        mapping = CompanyProjectionMapping(
            scope,
            accepted.receipt.acceptance.package_hash,
            accepted.receipt.acceptance.request_hash,
            reviewed,
            binding,
            choice,
            source_scope_hash=scope.content_hash,
        )
        return workspace, mapping

    def _match(self, workspace, context, source, major, mode, *, omit=False):
        (model,) = source.schema.models
        name = model.name
        (dataset,) = source.selection.datasets
        (column,) = dataset.columns
        key = column.source_name
        stable_key = column.stable_key
        choices = (DestinationMatchKeyChoice(dataset.dataset_id, stable_key),)
        source.require_matching_choices(choices)
        values = source.source_values.source_key_tuples(
            workspace.workspace_id, dataset.dataset_id, (stable_key,)
        )
        destination = replace(
            workspace, destination_company=context.destination_company
        )
        now = datetime.now(UTC)
        identity = OdooReadIdentity(
            context.destination_company.target_hash,
            context.destination_principal_hash,
            content_hash("business permissions"),
            context.destination_context_hash,
            (name,),
            now.isoformat(),
        )
        fingerprint = TargetFingerprint(
            identity.target_hash,
            mode,
            workspace.destination_odoo_database,
            f"{major}.0",
            now.isoformat(),
        )
        metadata_names = {item.name for item in fields(FieldMetadata)}
        metadata = MetadataSnapshot(
            fingerprint,
            {
                name: ModelMetadata(
                    name,
                    description=model.label,
                    fields={
                        field.name: FieldMetadata(
                            **{
                                field_name: value
                                for field_name, value in asdict(field).items()
                                if field_name in metadata_names
                            }
                        )
                        for field in model.fields
                    },
                    unique_constraints=model.unique_constraints,
                )
            },
        )
        target_records = tuple(
            TargetRecord(name, 900, {key: value})
            for value in dict.fromkeys(row[0] for row in values if row[0])
        )
        records = RecordSnapshot(fingerprint, {name: target_records}, {name: (key,)})

        def reader(current, _secret, _metadata, requests):
            self.assertEqual(current.odoo_company, context.destination_company)
            return metadata, records

        evidence = []
        plan = DestinationMatchingService(source.source_values).check(
            destination,
            source.selection,
            source.schema,
            choices,
            api_key="fictional key",
            credential_binding_hash=workspace.destination_verified_credential_binding_hash,
            read_identity=identity,
            reader=reader,
            recorded_by="Manager",
            source_origins=source.source_origins,
            relationship_scope=source.relationship_scope,
            excluded_source_rows={dataset.dataset_id: (1,)} if omit else None,
            identity_evidence_sink=evidence.append,
        )
        self.assertEqual(len(evidence), 1)
        return CompanyContextMatchEvidence(
            context.source.context_hash, plan, evidence[0], identity, identity
        )

    def test_shared_matcher_identity_decisions_join_exact_accepted_source_contexts(
        self,
    ):
        for major, mode in product((19, 20), ("LOCAL", "REMOTE")):
            with self.subTest(major=major, mode=mode):
                fake, binding, frozen, projection = self._source(f"{major}.0", mode)
                workspace = match_fixtures._workspace(datetime.now(UTC))
                calls = tuple(fake.calls)
                with (
                    collect_duckdb_request_timings() as input_timing,
                    count_duckdb_statements() as input_sql,
                ):
                    inputs = CompanyContextMatchingSourceService(projection).prepare(
                        binding.workspace_id,
                        actor=LOCAL_ACTOR,
                        matching_workspace_id=workspace.workspace_id,
                        required_columns={
                            frozen.datasets[0].dataset_id: (
                                odoo_column_stable_key(fake.model, "contextual_value"),
                            )
                        },
                    )
                accepted = inputs.projection
                self.assertLessEqual(input_timing.connection_count, 4)
                self.assertLessEqual(input_timing.schema_check_count, 4)
                self.assertLessEqual(len(input_sql), 44)
                self.assertEqual(tuple(fake.calls), calls)
                workspace, mapping = self._destination(workspace, major, mode, accepted)
                with (
                    collect_duckdb_request_timings() as match_timing,
                    count_duckdb_statements() as match_sql,
                ):
                    matches = tuple(
                        self._match(
                            workspace,
                            context,
                            inputs.context_for(context.source.context_hash),
                            major,
                            mode,
                        )
                        for context in mapping.contexts
                    )
                self.assertEqual(match_timing.connection_count, 0)
                self.assertEqual(match_timing.schema_check_count, 0)
                self.assertEqual(len(match_sql), 0)
                calls = tuple(fake.calls)
                service = CompanyGroupIdentityService(projection)
                with (
                    collect_duckdb_request_timings() as timings,
                    count_duckdb_statements() as sql,
                ):
                    candidate = service.reconcile(
                        binding.workspace_id,
                        actor=LOCAL_ACTOR,
                        inputs=inputs,
                        mapping=mapping,
                        matches=matches,
                    )
                self.assertEqual(
                    candidate.projection_hash, accepted.receipt.content_hash
                )
                ((_, (logical,)),) = candidate.models
                self.assertEqual(logical.origin.record_id, 101)
                self.assertEqual(logical.status, CompanyLogicalIdentityStatus.BLOCKED)
                self.assertIsNone(logical.destination_record_id)
                self.assertEqual(
                    {
                        context.source.company_id: logical.decision_for(
                            context.source.context_hash
                        ).status
                        for context in mapping.contexts
                    },
                    {
                        3: CompanyContextIdentityStatus.MATCHED,
                        7: CompanyContextIdentityStatus.BLANK,
                        9: CompanyContextIdentityStatus.MATCHED,
                    },
                )
                self.assertEqual(tuple(fake.calls), calls)
                self.assertLessEqual(timings.connection_count, 4)
                self.assertLessEqual(timings.schema_check_count, 4)
                self.assertLessEqual(len(sql), 44)
                if major == 20 and mode == "REMOTE":
                    # Explicit omission of the blank key must remain a blocked
                    # logical observation rather than disappearing from the group.
                    blank_context = next(
                        context
                        for context in mapping.contexts
                        if context.source.company_id == 7
                    )
                    omitted = self._match(
                        workspace,
                        blank_context,
                        inputs.context_for(blank_context.source.context_hash),
                        major,
                        mode,
                        omit=True,
                    )
                    omission = service.reconcile(
                        binding.workspace_id,
                        actor=LOCAL_ACTOR,
                        inputs=inputs,
                        mapping=mapping,
                        matches=tuple(
                            omitted
                            if match.source_context_hash == omitted.source_context_hash
                            else match
                            for match in matches
                        ),
                    )
                    ((_, (omitted_logical,)),) = omission.models
                    self.assertEqual(
                        omitted_logical.status, CompanyLogicalIdentityStatus.BLOCKED
                    )
                    self.assertEqual(
                        omitted_logical.decision_for(
                            blank_context.source.context_hash
                        ).status,
                        CompanyContextIdentityStatus.UNRESOLVED,
                    )
                first = matches[0]
                proof = first.evidence.models[0]
                self.assertIsNotNone(proof.rows[0].target_id)
                wrong = replace(proof.rows[0], source_token="different fictional key")
                changed = replace(
                    first,
                    evidence=replace(
                        first.evidence, models=(replace(proof, rows=(wrong,)),)
                    ),
                )
                with self.assertRaisesRegex(
                    MigrationFoundationError, "identity changed"
                ):
                    service.reconcile(
                        binding.workspace_id,
                        actor=LOCAL_ACTOR,
                        inputs=inputs,
                        mapping=mapping,
                        matches=(changed, *matches[1:]),
                    )
                stale = replace(
                    first,
                    evidence=replace(
                        first.evidence,
                        destination_binding_hash=content_hash("old generation binding"),
                    ),
                )
                with self.assertRaisesRegex(
                    MigrationFoundationError, "reviewed destination context"
                ):
                    service.reconcile(
                        binding.workspace_id,
                        actor=LOCAL_ACTOR,
                        inputs=inputs,
                        mapping=mapping,
                        matches=(stale, *matches[1:]),
                    )
                for field_name in ("source_selection_hash", "source_schema_hash"):
                    # Even internally consistent matcher evidence must refer
                    # to the authenticated singleton input, not another view.
                    unrelated_plan = replace(
                        first.plan,
                        **{field_name: content_hash("unrelated source evidence")},
                    )
                    unrelated = replace(
                        first,
                        plan=unrelated_plan,
                        evidence=replace(
                            first.evidence, plan_hash=unrelated_plan.content_hash
                        ),
                    )
                    with self.assertRaisesRegex(
                        MigrationFoundationError, "accepted source context"
                    ):
                        service.reconcile(
                            binding.workspace_id,
                            actor=LOCAL_ACTOR,
                            inputs=inputs,
                            mapping=mapping,
                            matches=(unrelated, *matches[1:]),
                        )
                reference_plan = replace(
                    first.plan,
                    model_matches=(
                        replace(
                            first.plan.model_matches[0],
                            destination_handling="reference_only",
                        ),
                    ),
                )
                reference = replace(
                    first,
                    plan=reference_plan,
                    evidence=replace(
                        first.evidence, plan_hash=reference_plan.content_hash
                    ),
                )
                with self.assertRaisesRegex(
                    MigrationFoundationError, "identity evidence is unavailable"
                ):
                    service.reconcile(
                        binding.workspace_id,
                        actor=LOCAL_ACTOR,
                        inputs=inputs,
                        mapping=mapping,
                        matches=(reference, *matches[1:]),
                    )
                if major == 20 and mode == "REMOTE":
                    wrong_scope = replace(
                        first,
                        evidence=replace(
                            first.evidence,
                            relationship_scope_hash=content_hash(
                                "different relationship review"
                            ),
                        ),
                    )
                    with self.assertRaisesRegex(
                        MigrationFoundationError,
                        "relationship or origin evidence changed",
                    ):
                        service.reconcile(
                            binding.workspace_id,
                            actor=LOCAL_ACTOR,
                            inputs=inputs,
                            mapping=mapping,
                            matches=(wrong_scope, *matches[1:]),
                        )
                    # A coherent but different protected numeric origin must
                    # not pass merely because scalar matching keys agree.
                    selected = inputs.context_for(first.source_context_hash)
                    (dataset,) = selected.selection.datasets
                    (batch,) = selected.source_origins[dataset.dataset_id]
                    changed_view = replace(
                        selected,
                        source_origins={
                            dataset.dataset_id: (replace(batch, odoo_ids=(999,)),)
                        },
                    )
                    changed_inputs = replace(
                        inputs,
                        contexts=tuple(
                            changed_view
                            if view.context_hash == selected.context_hash
                            else view
                            for view in inputs.contexts
                        ),
                    )
                    with self.assertRaisesRegex(
                        MigrationFoundationError,
                        "relationship or origin evidence changed",
                    ):
                        service.reconcile(
                            binding.workspace_id,
                            actor=LOCAL_ACTOR,
                            inputs=changed_inputs,
                            mapping=mapping,
                            matches=matches,
                        )
                    changed_match = replace(
                        first,
                        evidence=replace(
                            first.evidence,
                            source_origins_hash=protected_matching_origins_hash(
                                changed_view.source_origins
                            ),
                        ),
                    )
                    with self.assertRaisesRegex(
                        MigrationFoundationError, "context origin changed"
                    ):
                        service.reconcile(
                            binding.workspace_id,
                            actor=LOCAL_ACTOR,
                            inputs=changed_inputs,
                            mapping=mapping,
                            matches=(changed_match, *matches[1:]),
                        )
                    # Whitespace changes the typed stored value but not its
                    # portable identity; current evidence must still agree.
                    retained = selected.source_values._datasets[dataset.dataset_id]
                    (values,) = retained.rows
                    changed_values = replace(retained, rows=((f" {values[0]} ",),))
                    changed_view = replace(
                        selected,
                        source_values=replace(
                            selected.source_values,
                            _datasets={dataset.dataset_id: changed_values},
                        ),
                    )
                    changed_inputs = replace(
                        inputs,
                        contexts=tuple(
                            changed_view
                            if view.context_hash == selected.context_hash
                            else view
                            for view in inputs.contexts
                        ),
                    )
                    with self.assertRaisesRegex(
                        MigrationFoundationError, "matching scalar observation changed"
                    ):
                        service.reconcile(
                            binding.workspace_id,
                            actor=LOCAL_ACTOR,
                            inputs=changed_inputs,
                            mapping=mapping,
                            matches=matches,
                        )
                with self.assertRaisesRegex(
                    MigrationFoundationError, "every selected company"
                ):
                    service.reconcile(
                        binding.workspace_id,
                        actor=LOCAL_ACTOR,
                        inputs=inputs,
                        mapping=mapping,
                        matches=matches[:-1],
                    )
