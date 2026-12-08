"""Protect ordinary reviewed relationship actions throughout group capture and matching."""

from __future__ import annotations

from dataclasses import asdict, replace
from datetime import UTC, datetime
from itertools import product
from unittest import TestCase
from uuid import uuid4

from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.application.data_version.company_capture_authoring import (
    derive_reviewed_company_selection_set,
)
from impodo.application.data_version.company_capture_evidence import (
    CompanyCaptureEvidenceVerifier,
)
from impodo.application.data_version.company_capture_publication import (
    CompanyCapturePublicationService,
)
from impodo.application.data_version.company_context_matching_source import (
    CompanyContextMatchingSourceService,
)
from impodo.application.data_version.company_projection_admission import (
    CompanyProjectionAdmissionService,
)
from impodo.application.data_version.company_source_projection import (
    CompanySourceProjectionService,
)
from impodo.application.odoo_source_capture_service import PreparedOdooCaptureAssessment
from impodo.domain.odoo.company_scoped_capture import OdooCompanyCaptureSelection
from impodo.domain.odoo.source_company_scope import OdooSourceCompanyScope
from impodo.domain.odoo_capture import (
    OdooCaptureFilterPolicy,
    OdooCaptureSelection,
    odoo_capture_selection_set_hash,
    odoo_column_stable_key,
)
from impodo.domain.odoo_relationship_scope import (
    OdooRelationshipCaptureAction,
    OdooRelationshipScope,
    OdooRelationshipScopeDecision,
)
from impodo.domain.odoo_source_capture import plan_odoo_source_capture
from impodo.domain.odoo_source_policy import odoo_source_policy_hash
from impodo.domain.odoo_source_scope import RelatedDataHandling
from impodo.domain.project.foundation import MigrationFoundationError
from impodo.domain.serialization import content_hash
from impodo.domain.shared.access import LOCAL_ACTOR
from impodo.domain.workspace.contracts import OdooSchemaCatalog, SchemaOrigin
from impodo.domain.workspace.errors import WorkspaceError
from impodo.web.composition.page_reads import run_local_operation_sync
from tests.integration.odoo import test_company_scoped_capture as capture_fixtures
from tests.integration.odoo.test_company_context_relationship_matching import (
    CHILD,
    NODE,
    PARENT,
    _child_fake,
    _GatewaySet,
    _node_fake,
    _parent_fake,
)
from tests.support.database_probe import count_duckdb_statements

SUPPORT = "x.group_support"
CREDENTIAL_HASH = "sha256:" + "7" * 64


def _scope(models, decisions):
    return OdooRelationshipScope.create(
        scope_id=str(uuid4()), version=1, root_models=tuple(model.name for model in models),
        decisions=tuple(sorted(decisions, key=lambda item: item.identity)),
        recorded_at=datetime.now(UTC), recorded_by="Fictional data manager",
    )


class AuthoredCompanyRelationshipPolicyTests(TestCase):
    def _fixture(self, major, mode):
        version = f"{major}.0"
        fixture = capture_fixtures.CompanyScopedCaptureTests()
        self.addCleanup(fixture.doCleanups)
        parent, scopes, captures, binding, repository, draft = fixture.fixture(
            version=version, mode=mode, fake_factory=_parent_fake,
        )
        child = _child_fake(version, mode)
        child.fields["support_id"] = capture_fixtures._field("many2one", relation=SUPPORT)
        for rows in child.rows.values():
            for row in rows:
                row["support_id"] = row["parent_id"]
        node = _node_fake(version, mode)
        support = capture_fixtures.FictionalOtherModelOdoo(
            version, mode, model=SUPPORT, fields=parent.fields, rows=parent.rows,
        )
        fakes = (parent, child, node, support)
        gateway = _GatewaySet(fakes)
        selecteds = (
            OdooCompanyCaptureSelection(PARENT, ("name",)),
            OdooCompanyCaptureSelection(CHILD, ("default_code",), ("parent_id", "support_id")),
            OdooCompanyCaptureSelection(NODE, ("name",), ("parent_id",)),
            OdooCompanyCaptureSelection(SUPPORT, ("name",)),
        )
        # Real controlled metadata from the same qualified gateway shapes the
        # ordinary editor's reviewed schema before committing the group scope.
        raw_scope = scopes.protected.read(draft.project_id, draft.data_version_id, draft.odoo_company_scope)
        models = tuple(
            gateway.probe_context(raw_scope, selected, raw_scope.choice.selected.context).schema.to_schema_model()
            for selected in selecteds
        )
        now = datetime.now(UTC)
        identity = raw_scope.choice.selected.identity
        schema = OdooSchemaCatalog(
            workspace_id=binding.workspace_id, policy_hash=odoo_source_policy_hash(major),
            captured_at=now, captured_by="Fictional data manager", connection_mode=mode,
            database=parent.config.database, odoo_version=version,
            models=models, content_hash=content_hash(tuple(asdict(model) for model in models)),
            origin=SchemaOrigin.LIVE_API, read_credential_binding_hash=CREDENTIAL_HASH,
            read_principal_hash=identity.principal_hash, read_permission_hash=identity.permission_hash,
            read_context_hash=identity.context_hash, connection_target_hash=identity.target_hash,
        )
        actions = {
            (CHILD, "parent_id"): (PARENT, OdooRelationshipCaptureAction.MATCH_EXISTING),
            (CHILD, "support_id"): (SUPPORT, OdooRelationshipCaptureAction.PRESERVE_LINKED),
            (NODE, "parent_id"): (NODE, OdooRelationshipCaptureAction.CAPTURE_LINKED),
        }
        review = _scope(models, (
            OdooRelationshipScopeDecision(
                owner, name, related, False, RelatedDataHandling.NEEDS_DECISION, action,
                relationship_type="many2one",
            ) for (owner, name), (related, action) in actions.items()
        ))
        selections = tuple(OdooCaptureSelection.create(
            selection_id=str(uuid4()), version=1, data_version_id=draft.data_version_id,
            dataset_name=selected.model.replace(".", "_"), model=selected.model,
            field_names=selected.field_names, filter_policy=OdooCaptureFilterPolicy.ALL_MATCHING_RECORDS,
            max_rows=10_000, policy_hash=schema.policy_hash, connection_target_hash=schema.connection_target_hash,
            schema_scope_hash=schema.content_hash, read_principal_hash=schema.read_principal_hash,
            read_permission_hash=schema.read_permission_hash, context_hash=schema.read_context_hash,
            created_at=now, created_by="Fictional data manager",
        ) for selected in selecteds)
        prepared = PreparedOdooCaptureAssessment(binding.workspace_id, tuple((
            plan_odoo_source_capture(
                selection, schema, allowed_relationships=frozenset(actions),
                reference_models=review.reference_models, leaf_models=review.leaf_models,
                create_if_missing_models=review.create_if_missing_models,
            ), schema, selection,
        ) for selection in selections), review)
        selection_set_hash = odoo_capture_selection_set_hash(selections)
        authored = derive_reviewed_company_selection_set(
            prepared, expected_selection_set_hash=selection_set_hash,
            expected_data_version_id=draft.data_version_id,
            expected_credential_binding_hash=CREDENTIAL_HASH,
        ).snapshot(binding, credential_binding_hash=CREDENTIAL_HASH)
        self.assertEqual(authored.relationship_scope, review)
        missing_link = OdooRelationshipScopeDecision(
            NODE, "child_ids", NODE, False, RelatedDataHandling.NEEDS_DECISION,
            OdooRelationshipCaptureAction.CAPTURE_LINKED, relationship_type="one2many",
        )
        with self.assertRaisesRegex(MigrationFoundationError, "relationship action is not supported"):
            replace(authored, relationship_scope_json=_scope(models, (*review.decisions, missing_link)).to_json())
        changed = _scope(models, tuple(
            replace(item, action=OdooRelationshipCaptureAction.CAPTURE_LINKED)
            if item.identity == (CHILD, "parent_id") else item for item in review.decisions
        ))
        changed_review = replace(authored, relationship_scope_json=changed.to_json())
        self.assertNotEqual(replace(raw_scope, authoring=authored).content_hash,
                            replace(raw_scope, authoring=changed_review).content_hash)
        # This fixture has no writable source credential; the authoring
        # commitment and controlled read transport exercise the same CAS.
        draft = scopes.save(
            binding, raw_scope.choice, actor=LOCAL_ACTOR, authoring=authored,
            expected_package_revision=draft.revision, validate_source_authority=lambda: None,
        )
        scoped = scopes.protected.read(draft.project_id, draft.data_version_id, draft.odoo_company_scope)
        self.assertEqual(OdooSourceCompanyScope.from_protected_json(scoped.to_protected_json()), scoped)
        plans = captures.prepare_many(
            binding, gateway, actor=LOCAL_ACTOR, selections=None,
            expected_package_revision=draft.revision, source_authority_hash=authored.authority_hash,
            expected_reviewed_selection_hash=selection_set_hash,
        )
        published = CompanyCapturePublicationService(
            scopes, captures, fixture.test_artifacts, fixture.test_observations,
        ).publish(binding, gateway, plans, actor=LOCAL_ACTOR, source_authority_hash=authored.authority_hash,
                  expected_reviewed_selection_hash=selection_set_hash, validate_source_authority=lambda: None)
        verifier = CompanyCaptureEvidenceVerifier(fixture.test_artifacts, fixture.test_observations)
        data = repository.get_data_version(published.data_version_id)
        frozen = scopes.accept_capture_set(
            binding, verifier, actor=LOCAL_ACTOR,
            expected_data_version_revision=data.optimistic_revision,
            expected_package_revision=published.revision, operation_id=str(uuid4()),
        )
        projector = CompanySourceProjectionService(
            CompanyProjectionAdmissionService(repository, scopes.access, scopes.bindings, scopes.protected,
                                              local_operation=run_local_operation_sync), verifier,
        )
        service = CompanyContextMatchingSourceService(projector)
        keys = {
            dataset.dataset_id: (odoo_column_stable_key(dataset.source.model, "default_code" if dataset.source.model == CHILD else "name"),)
            for dataset in frozen.datasets
        }
        return service, binding.workspace_id, keys, actions, review, models, fakes

    def test_all_three_exact_actions_automatically_retain_links_and_reject_reinterpretation(self):
        for major, mode in product((19, 20), ("LOCAL", "REMOTE")):
            with self.subTest(major=major, mode=mode):
                service, source, keys, actions, review, models, fakes = self._fixture(major, mode)
                workspace = str(uuid4())
                before = tuple(tuple(fake.calls) for fake in fakes)
                with collect_duckdb_request_timings() as timings, count_duckdb_statements() as sql:
                    matching = service.prepare(source, actor=LOCAL_ACTOR, matching_workspace_id=workspace, required_columns=keys)
                self.assertLessEqual(timings.connection_count, 4)
                self.assertLessEqual(timings.schema_check_count, 4)
                self.assertLessEqual(len(sql), 44)
                self.assertEqual(timings.lock_retry_count, 0)
                checked = matching.contexts[0].relationship_review
                for context in matching.contexts:
                    self.assertEqual({decision.identity: decision.action for decision in context.relationship_scope.decisions},
                                     {identity: action for identity, (_, action) in actions.items()})
                    child = next(model.manifest.dataset_id for model in matching.projection.models if model.manifest.model == CHILD)
                    self.assertEqual(context.source_origin_fields[child], ("parent_id", "support_id"))
                # Rechecking the exact previous restriction cannot mint new
                # actions; same selection does not need another source call.
                repeated = service.prepare(source, actor=LOCAL_ACTOR, matching_workspace_id=workspace,
                                          required_columns=keys, checked_relationship_review=checked)
                self.assertEqual(repeated.contexts[0].relationship_review.content_hash, checked.content_hash)
                altered = tuple(replace(item, action=OdooRelationshipCaptureAction.CAPTURE_LINKED)
                                if item.identity == (CHILD, "parent_id") else item for item in review.decisions)
                with self.assertRaisesRegex(WorkspaceError, "relationship actions changed"):
                    service.prepare(source, actor=LOCAL_ACTOR, matching_workspace_id=workspace,
                                    required_columns=keys, reviewed_relationship_scope=_scope(models, altered))
                spoofed = OdooRelationshipScope.create(
                    scope_id=checked.scope.scope_id, version=checked.scope.version, decisions=altered,
                    root_models=checked.scope.root_models, recorded_at=datetime.now(UTC),
                    recorded_by="Fictional changed review",
                )
                with self.assertRaisesRegex(MigrationFoundationError, "relationship review changed"):
                    service.prepare(source, actor=LOCAL_ACTOR, matching_workspace_id=workspace,
                                    required_columns=keys, checked_relationship_review=replace(checked, scope=spoofed))
                self.assertEqual(tuple(tuple(fake.calls) for fake in fakes), before)
