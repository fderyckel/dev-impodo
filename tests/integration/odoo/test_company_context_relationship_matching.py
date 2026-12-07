"""Match protected context relationships through the shared Odoo engine."""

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
    CompanyLogicalIdentityIssue,
    CompanyLogicalIdentityStatus,
)
from impodo.domain.odoo.company_scoped_capture import OdooCompanyCaptureSelection
from impodo.domain.odoo.contracts import MetadataSnapshot, RecordSnapshot
from impodo.domain.odoo_capture import odoo_column_stable_key
from impodo.domain.odoo_relationship_scope import (
    OdooRelationshipCaptureAction,
    OdooRelationshipScope,
    OdooRelationshipScopeDecision,
)
from impodo.domain.odoo_source_scope import RelatedDataHandling
from impodo.domain.project.foundation import MigrationFoundationError
from impodo.domain.serialization import content_hash
from impodo.domain.shared.access import LOCAL_ACTOR
from impodo.domain.shared.models import (
    FieldMetadata,
    ModelMetadata,
    OdooReadIdentity,
    TargetFingerprint,
    TargetRecord,
)
from impodo.domain.workspace.destination_identity_evidence import (
    DestinationIdentityStatus,
)
from impodo.domain.workspace.errors import WorkspaceError
from impodo.web.composition.page_reads import run_local_operation_sync
from tests.application.workspace import test_destination_matching as match_fixtures
from tests.integration.odoo import test_company_group_identity_service as group_fixtures
from tests.integration.odoo import test_company_scoped_capture as capture_fixtures
from tests.support.database_probe import count_duckdb_statements

PARENT = "x.group_parent"
CHILD = "x.group_child"
NODE = "x.group_node"


class _GatewaySet:
    """Route model reads through the actual independently qualified gateways."""

    def __init__(self, fakes):
        self.gateways = {fake.model: fake.gateway() for fake in fakes}

    def recheck_scope(self, *args, **kwargs):
        for gateway in self.gateways.values():
            gateway.recheck_scope(*args, **kwargs)

    def probe_context(self, scope, selection, context, **kwargs):
        return self.gateways[selection.model].probe_context(
            scope, selection, context, **kwargs
        )

    def count_matching(self, request, *args, **kwargs):
        return self.gateways[request.model].count_matching(request, *args, **kwargs)

    def open_capture(self, request, *args, **kwargs):
        return self.gateways[request.model].open_capture(request, *args, **kwargs)


def _parent_fake(version, mode, *, missing=False):
    first = capture_fixtures._row(11, name="Parent A")
    second = capture_fixtures._row(12, name="Parent B")
    full = [first, second]
    return capture_fixtures.FictionalOtherModelOdoo(
        version,
        mode,
        model=PARENT,
        fields={
            "name": capture_fixtures._field("char"),
            "write_date": capture_fixtures._field("datetime", readonly=True),
        },
        rows={
            (3, 7, 9): full,
            (3,): full,
            (7,): full,
            (9,): [second] if missing else full,
        },
    )


def _child_fake(version, mode):
    def row(identifier, parent):
        return capture_fixtures._row(
            identifier, default_code="SAME", parent_id=[parent, f"Parent {parent}"]
        )

    return capture_fixtures.FictionalOtherModelOdoo(
        version,
        mode,
        model=CHILD,
        fields={
            "default_code": capture_fixtures._field("char"),
            "parent_id": capture_fixtures._field("many2one", relation=PARENT),
            "write_date": capture_fixtures._field("datetime", readonly=True),
        },
        rows={
            (3, 7, 9): [row(101, 11), row(102, 12)],
            (3,): [row(101, 11), row(102, 12)],
            (7,): [row(101, 12), row(102, 11)],
            (9,): [row(101, 11)],
        },
    )


def _node_fake(version, mode):
    def row(identifier, name, parent=False):
        return capture_fixtures._row(identifier, name=name, parent_id=parent)

    root_a = row(201, "Root A")
    root_b = row(202, "Root B")
    leaf_a = row(203, "Leaf", [201, "Root A"])
    leaf_b = row(204, "Leaf", [202, "Root B"])
    full = [root_a, root_b, leaf_a, leaf_b]
    return capture_fixtures.FictionalOtherModelOdoo(
        version,
        mode,
        model=NODE,
        fields={
            "name": capture_fixtures._field("char"),
            "parent_id": capture_fixtures._field("many2one", relation=NODE),
            "write_date": capture_fixtures._field("datetime", readonly=True),
        },
        rows={
            (3, 7, 9): full,
            (3,): full,
            (7,): full,
            (9,): full[:-1],
        },
    )


def _reviewed_scope(frozen, observations):
    # Read actual qualified metadata; explicit review never invents a link.
    from impodo.domain.odoo.company_capture_manifest import (
        COMPANY_CAPTURE_MANIFEST_KEY,
        OdooCompanyCaptureManifest,
    )

    manifests = tuple(
        OdooCompanyCaptureManifest.from_dict(
            dataset.manifest[COMPANY_CAPTURE_MANIFEST_KEY]
        )
        for dataset in frozen.datasets
    )
    decisions = []
    for manifest in manifests:
        model = observations.read_schema(manifest).to_schema_model()
        if model.name not in {CHILD, NODE}:
            continue
        field = next(field for field in model.fields if field.name == "parent_id")
        decisions.append(
            OdooRelationshipScopeDecision(
                source_model=model.name,
                field_name=field.name,
                relation_model=field.relation,
                required=field.required,
                handling=RelatedDataHandling.NEEDS_DECISION,
                action=OdooRelationshipCaptureAction.CAPTURE_LINKED,
                relationship_type=field.type,
            )
        )
    return OdooRelationshipScope.create(
        scope_id=str(uuid4()),
        version=1,
        root_models=tuple(manifest.model for manifest in manifests),
        decisions=tuple(sorted(decisions, key=lambda item: item.identity)),
        recorded_at=datetime.now(UTC),
        recorded_by="Data manager",
    )


class CompanyContextRelationshipMatchingTests(unittest.TestCase):
    def _prepare(self, major, mode, *, missing=False):
        version = f"{major}.0"
        fixture = capture_fixtures.CompanyScopedCaptureTests()
        self.addCleanup(fixture.doCleanups)
        parent, scopes, captures, binding, repository, draft = fixture.fixture(
            version=version,
            mode=mode,
            fake_factory=lambda version, mode: _parent_fake(
                version, mode, missing=missing
            ),
        )
        fakes = (parent, _child_fake(version, mode), _node_fake(version, mode))
        gateway = _GatewaySet(fakes)
        selections = (
            OdooCompanyCaptureSelection(PARENT, ("name",)),
            OdooCompanyCaptureSelection(CHILD, ("default_code",), ("parent_id",)),
            OdooCompanyCaptureSelection(NODE, ("name",), ("parent_id",)),
        )
        plans = tuple(
            captures.prepare(
                binding,
                gateway,
                selection=selection,
                actor=LOCAL_ACTOR,
                expected_package_revision=draft.revision,
            )
            for selection in selections
        )
        published = CompanyCapturePublicationService(
            scopes, captures, fixture.test_artifacts, fixture.test_observations
        ).publish(binding, gateway, plans, actor=LOCAL_ACTOR)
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
        projection = CompanySourceProjectionService(
            CompanyProjectionAdmissionService(
                repository,
                scopes.access,
                scopes.bindings,
                scopes.protected,
                local_operation=run_local_operation_sync,
            ),
            verifier,
        )
        workspace = match_fixtures._workspace(datetime.now(UTC))
        key_names = {PARENT: "name", CHILD: "default_code", NODE: "name"}
        keys = {
            dataset.dataset_id: (
                odoo_column_stable_key(
                    dataset.source.model, key_names[dataset.source.model]
                ),
            )
            for dataset in frozen.datasets
        }
        links = {
            dataset.dataset_id: ("parent_id",)
            for dataset in frozen.datasets
            if dataset.source.model in {CHILD, NODE}
        }
        review = _reviewed_scope(frozen, fixture.test_observations)
        before = tuple(tuple(fake.calls) for fake in fakes)
        with (
            collect_duckdb_request_timings() as timings,
            count_duckdb_statements() as sql,
        ):
            inputs = CompanyContextMatchingSourceService(projection).prepare(
                binding.workspace_id,
                actor=LOCAL_ACTOR,
                matching_workspace_id=workspace.workspace_id,
                required_columns=keys,
                required_relationships=links,
                reviewed_relationship_scope=review,
            )
        self.assertLessEqual(timings.connection_count, 4)
        self.assertLessEqual(timings.schema_check_count, 4)
        self.assertLessEqual(len(sql), 44)
        self.assertEqual(timings.lock_retry_count, 0)
        self.assertEqual(tuple(tuple(fake.calls) for fake in fakes), before)
        workspace, mapping = (
            group_fixtures.CompanyGroupIdentityServiceTests()._destination(
                workspace, major, mode, inputs.projection
            )
        )
        return binding, projection, inputs, workspace, mapping

    def _targets(self, company, *, conflict=False, missing=False):
        first_parent, second_parent = (902, 901) if company == 7 else (901, 902)
        first_id = 1009 if conflict and company == 7 else 1001
        first_leaf = 3009 if conflict and company == 7 else 3003
        targets = {
            PARENT: (
                TargetRecord(PARENT, 901, {"name": "Parent A"}),
                TargetRecord(PARENT, 902, {"name": "Parent B"}),
            ),
            CHILD: (
                TargetRecord(
                    CHILD, first_id, {"default_code": "SAME", "parent_id": first_parent}
                ),
                TargetRecord(
                    CHILD, 1002, {"default_code": "SAME", "parent_id": second_parent}
                ),
            ),
            NODE: (
                TargetRecord(NODE, 3001, {"name": "Root A", "parent_id": False}),
                TargetRecord(NODE, 3002, {"name": "Root B", "parent_id": False}),
                TargetRecord(NODE, first_leaf, {"name": "Leaf", "parent_id": 3001}),
                TargetRecord(NODE, 3004, {"name": "Leaf", "parent_id": 3002}),
            ),
        }
        if company == 9:
            targets[CHILD] = targets[CHILD][:1]
            targets[NODE] = targets[NODE][:-1]
        if missing:
            targets[PARENT] = targets[PARENT][:1]
        return targets

    def _match(
        self, workspace, context, view, major, mode, *, conflict=False, missing=False
    ):
        key_fields = {PARENT: "name", CHILD: "default_code", NODE: "name"}
        choices = tuple(
            DestinationMatchKeyChoice(
                dataset.dataset_id,
                odoo_column_stable_key(
                    dataset.source.model, key_fields[dataset.source.model]
                ),
                destination_handling="reuse_only"
                if dataset.source.model in {PARENT, NODE}
                else "transfer",
                scope_fields=("parent_id",)
                if dataset.source.model in {CHILD, NODE}
                else (),
            )
            for dataset in view.selection.datasets
        )
        view.require_matching_choices(choices)
        destination = replace(
            workspace, destination_company=context.destination_company
        )
        now = datetime.now(UTC)
        names = tuple(sorted(model.name for model in view.schema.models))
        identity = OdooReadIdentity(
            context.destination_company.target_hash,
            context.destination_principal_hash,
            content_hash("business permissions"),
            context.destination_context_hash,
            names,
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
                model.name: ModelMetadata(
                    model.name,
                    description=model.label,
                    fields={
                        field.name: FieldMetadata(
                            **{
                                name: value
                                for name, value in asdict(field).items()
                                if name in metadata_names
                            }
                        )
                        for field in model.fields
                    },
                    unique_constraints=model.unique_constraints,
                )
                for model in view.schema.models
            },
        )
        targets = self._targets(
            context.source.company_id, conflict=conflict, missing=missing
        )
        calls = []

        def reader(current, _secret, _metadata, requests):
            self.assertEqual(current.odoo_company, context.destination_company)
            calls.append(tuple(request.model for request in requests))
            requested = {request.model: request.fields for request in requests}
            return metadata, RecordSnapshot(
                fingerprint, {model: targets[model] for model in requested}, requested
            )

        evidence = []
        plan = DestinationMatchingService(view.source_values).check(
            destination,
            view.selection,
            view.schema,
            choices,
            api_key="fictional key",
            credential_binding_hash=workspace.destination_verified_credential_binding_hash,
            read_identity=identity,
            reader=reader,
            recorded_by="Data manager",
            source_origins=view.source_origins,
            relationship_scope=view.relationship_scope,
            identity_evidence_sink=evidence.append,
        )
        self.assertEqual(len(calls), 2)
        self.assertEqual(set(calls[0]), {PARENT, NODE})
        self.assertEqual(set(calls[1]), {CHILD})
        self.assertEqual(len(evidence), 1)
        return CompanyContextMatchEvidence(
            context.source.context_hash, plan, evidence[0], identity, identity
        )

    def test_actual_scoped_and_hierarchy_matching_reconcile_contexts(self):
        for major, mode in product((19, 20), ("LOCAL", "REMOTE")):
            with self.subTest(major=major, mode=mode):
                binding, projection, inputs, workspace, mapping = self._prepare(
                    major, mode
                )
                views = {
                    context.source.company_id: inputs.context_for(
                        context.source.context_hash
                    )
                    for context in mapping.contexts
                }
                dataset_ids = {
                    dataset.source.model: dataset.dataset_id
                    for dataset in views[3].selection.datasets
                }
                expected_links = {3: ((11,), (12,)), 7: ((12,), (11,)), 9: ((11,),)}
                for company, view in views.items():
                    (batch,) = view.source_origins[dataset_ids[CHILD]]
                    (column,) = batch.relationships
                    self.assertEqual(column.field_name, "parent_id")
                    self.assertEqual(column.values, expected_links[company])
                    self.assertEqual(
                        batch.odoo_ids, (101,) if company == 9 else (101, 102)
                    )
                with (
                    collect_duckdb_request_timings() as match_timing,
                    count_duckdb_statements() as match_sql,
                ):
                    matches = tuple(
                        self._match(
                            workspace,
                            context,
                            views[context.source.company_id],
                            major,
                            mode,
                        )
                        for context in mapping.contexts
                    )
                    conflicting = tuple(
                        self._match(
                            workspace,
                            context,
                            views[context.source.company_id],
                            major,
                            mode,
                            conflict=True,
                        )
                        for context in mapping.contexts
                    )
                self.assertEqual(match_timing.connection_count, 0)
                self.assertEqual(match_timing.schema_check_count, 0)
                self.assertEqual(len(match_sql), 0)
                for match in matches:
                    by_model = {item.model: item for item in match.evidence.models}
                    self.assertTrue(
                        all(
                            row.status is DestinationIdentityStatus.TARGET_UNIQUE
                            for item in by_model.values()
                            for row in item.rows
                        )
                    )
                    self.assertNotEqual(
                        by_model[CHILD].rows[0].source_token,
                        by_model[NODE].rows[0].source_token,
                    )
                service = CompanyGroupIdentityService(projection)
                with (
                    collect_duckdb_request_timings() as timings,
                    count_duckdb_statements() as sql,
                ):
                    result = service.reconcile(
                        binding.workspace_id,
                        actor=LOCAL_ACTOR,
                        inputs=inputs,
                        mapping=mapping,
                        matches=matches,
                    )
                self.assertLessEqual(timings.connection_count, 4)
                self.assertLessEqual(timings.schema_check_count, 4)
                self.assertLessEqual(len(sql), 44)
                by_dataset = dict(result.models)
                for model in (CHILD, NODE):
                    self.assertTrue(
                        all(
                            item.status is CompanyLogicalIdentityStatus.MATCHED
                            for item in by_dataset[dataset_ids[model]]
                        )
                    )
                first, second = by_dataset[dataset_ids[CHILD]]
                self.assertEqual(
                    (first.destination_record_id, second.destination_record_id),
                    (1001, 1002),
                )
                branch = views[9].context_hash
                self.assertIs(
                    second.decision_for(branch).status,
                    CompanyContextIdentityStatus.UNAVAILABLE,
                )
                conflicted = dict(
                    service.reconcile(
                        binding.workspace_id,
                        actor=LOCAL_ACTOR,
                        inputs=inputs,
                        mapping=mapping,
                        matches=conflicting,
                    ).models
                )
                for item in (
                    conflicted[dataset_ids[CHILD]][0],
                    conflicted[dataset_ids[NODE]][2],
                ):
                    self.assertIs(item.status, CompanyLogicalIdentityStatus.BLOCKED)
                    self.assertIn(
                        CompanyLogicalIdentityIssue.CONFLICTING_TARGETS, item.issues
                    )
                    self.assertIsNone(item.destination_record_id)
                north = next(
                    context
                    for context in mapping.contexts
                    if context.source.company_id == 3
                )
                view = views[3]
                child_id = dataset_ids[CHILD]
                (batch,) = view.source_origins[child_id]
                (column,) = batch.relationships
                changed = replace(
                    view,
                    source_origins={
                        **view.source_origins,
                        child_id: (
                            replace(
                                batch,
                                relationships=(replace(column, values=((12,), (11,))),),
                            ),
                        ),
                    },
                )
                changed_inputs = replace(
                    inputs,
                    contexts=tuple(
                        changed if item.context_hash == changed.context_hash else item
                        for item in inputs.contexts
                    ),
                )
                changed_match = self._match(workspace, north, changed, major, mode)
                # The altered origins produce a coherent alternate match plan
                # with the same selection/schema. The accepted source re-scan
                # must catch this even though all evidence hashes agree.
                with self.assertRaisesRegex(
                    MigrationFoundationError, "relationship origins changed"
                ):
                    service.reconcile(
                        binding.workspace_id,
                        actor=LOCAL_ACTOR,
                        inputs=changed_inputs,
                        mapping=mapping,
                        matches=tuple(
                            changed_match
                            if match.source_context_hash
                            == changed_match.source_context_hash
                            else match
                            for match in matches
                        ),
                    )
                with self.assertRaisesRegex(
                    WorkspaceError, "scope.*parent|parent.*scope"
                ):
                    self._match(workspace, north, views[3], major, mode, missing=True)

    def test_parent_not_visible_in_captured_context_never_uses_broad_origin(self):
        for major, mode in ((19, "LOCAL"), (20, "REMOTE")):
            with self.subTest(major=major, mode=mode):
                _, _, inputs, workspace, mapping = self._prepare(
                    major, mode, missing=True
                )
                branch = next(
                    context
                    for context in mapping.contexts
                    if context.source.company_id == 9
                )
                view = inputs.context_for(branch.source.context_hash)
                with self.assertRaisesRegex(
                    WorkspaceError, "scope.*parent|parent.*scope"
                ):
                    self._match(workspace, branch, view, major, mode)
