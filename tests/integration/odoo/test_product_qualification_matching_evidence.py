"""Keep the live Product qualification's matching diagnostics value-free."""

from __future__ import annotations

import json
import unittest
from dataclasses import replace
from datetime import UTC, datetime
from unittest.mock import Mock, patch
from uuid import uuid4

from impodo.adapters.duckdb.unit_of_work import _read_databases
from impodo.domain.serialization import content_hash
from impodo.domain.shared.access import Capability
from impodo.domain.source_binding import OdooSourceBinding
from impodo.domain.workspace.contracts import SourceDataset, SourceSelection
from impodo.domain.workspace.destination_matching import (
    DestinationCreateFieldDecision,
    DestinationMatchPlan,
    DestinationModelMatch,
    DestinationRelationshipMatch,
)
from impodo.domain.workspace.workbench import (
    OdooConnectionMode,
    SourceMode,
    WorkspaceState,
)
from impodo.web.target_credentials import TargetCredential
from scripts import qualify_odoo_to_odoo_product as qualification

PRIVATE_TEXT = "private-synthetic-value"
PRIVATE_HASH = content_hash(PRIVATE_TEXT)


def _model(model: str, *, create: bool = False) -> DestinationModelMatch:
    return DestinationModelMatch(
        dataset_id=f"{PRIVATE_TEXT}-{model}",
        dataset_name=PRIVATE_TEXT,
        model=model,
        model_label=PRIVATE_TEXT,
        source_column_key=PRIVATE_TEXT,
        key_field="name",
        key_field_label=PRIVATE_TEXT,
        source_row_count=1,
        source_distinct_key_count=1,
        source_blank_row_count=0,
        source_duplicate_key_count=0,
        destination_existing_key_count=int(not create),
        destination_duplicate_key_count=0,
        destination_create_key_count=int(create),
        destination_key_binding_hash=PRIVATE_HASH,
        compatible_fields=("name",),
        missing_fields=(),
        incompatible_fields=(),
        destination_limit_reached=False,
        destination_handling="transfer" if create else "reference_only",
    )


def _plan(*, available: bool, reviewed: bool = True) -> DestinationMatchPlan:
    product = _model("product.template", create=True)
    unit = _model("uom.uom")
    relative_unit = DestinationRelationshipMatch(
        dataset_id=unit.dataset_id,
        dataset_name=PRIVATE_TEXT,
        model=unit.model,
        model_label=PRIVATE_TEXT,
        field_name="relative_uom_id",
        field_label=PRIVATE_TEXT,
        kind="many2one",
        related_dataset_id=unit.dataset_id,
        related_dataset_name=PRIVATE_TEXT,
        related_model=unit.model,
        related_model_label=PRIVATE_TEXT,
        related_key_field="name",
        operation="set",
        inverse_field=None,
        source_owner_count=int(available),
        source_link_count=0,
        source_blank_owner_count=int(available),
        destination_reused_link_count=0,
        incoming_link_count=0,
        missing_related_record_count=0,
        ambiguous_destination_link_count=0,
        source_evidence_available=available,
        required=False,
    )
    return DestinationMatchPlan(
        workspace_id=PRIVATE_TEXT,
        source_selection_hash=PRIVATE_HASH,
        source_schema_hash=PRIVATE_HASH,
        destination_target_hash=PRIVATE_HASH,
        destination_credential_binding_hash=PRIVATE_HASH,
        destination_read_principal_hash=PRIVATE_HASH,
        destination_read_permission_hash=PRIVATE_HASH,
        destination_read_context_hash=PRIVATE_HASH,
        destination_schema_snapshot_hash=PRIVATE_HASH,
        destination_record_snapshot_hash=PRIVATE_HASH,
        recorded_at=datetime.now(UTC),
        recorded_by=PRIVATE_TEXT,
        model_matches=(product, unit),
        relationship_matches=(relative_unit,),
        create_field_decisions=(
            DestinationCreateFieldDecision(
                dataset_id=product.dataset_id,
                model=product.model,
                model_label=PRIVATE_TEXT,
                field_name="type",
                field_label=PRIVATE_TEXT,
                field_type="selection",
                provider_kind="odoo_default",
                decision_kind="review",
                reason=PRIVATE_TEXT,
                field_contract_hash=PRIVATE_HASH,
                value_hash=PRIVATE_HASH,
                reviewed=reviewed,
            ),
        ),
        create_field_evidence_id=str(uuid4()),
        create_field_evidence_hash=PRIVATE_HASH,
    )


class ProductQualificationMatchingEvidenceTests(unittest.TestCase):
    def test_relationship_only_blocker_is_retained_and_reported(self) -> None:
        plan = _plan(available=False)
        self.assertFalse(plan.ready)
        self.assertTrue(plan.row_inclusion_confirmed)
        self.assertTrue(all(item.ready for item in plan.model_matches))
        self.assertTrue(all(not item.write_blocking_reasons for item in plan.model_matches))
        report = qualification._matching_diagnostics(plan)
        self.assertFalse(report["ready"])
        self.assertTrue(report["row_inclusion_confirmed"])
        self.assertEqual(report["relationships"], [{
            "model": "uom.uom",
            "field": "relative_uom_id",
            "related_model": "uom.uom",
            "required": False,
            "source_evidence_available": False,
            "source_owners": 0,
            "source_links": 0,
            "source_blank_owners": 0,
            "destination_reused_links": 0,
            "incoming_links": 0,
            "missing_related_records": 0,
            "ambiguous_destination_links": 0,
            "blocking_reasons": ["SOURCE_RELATION_EVIDENCE_MISSING"],
        }])
        with self.assertRaisesRegex(qualification.QualificationError, "SOURCE_RELATION_EVIDENCE_MISSING"):
            qualification._require_matching_ready(plan)
        self.assertNotIn(PRIVATE_TEXT, json.dumps(report))
        self.assertNotIn(PRIVATE_HASH, json.dumps(report))
        self.assertNotIn(plan.create_field_evidence_id or "not-a-reference", json.dumps(report))

    def test_success_and_pending_default_reports_keep_only_safe_decisions(self) -> None:
        plan = _plan(available=True)
        qualification._require_matching_ready(plan)
        report = qualification._matching_diagnostics(plan)
        self.assertTrue(report["ready"])
        self.assertTrue(report["create_field_defaults_complete"])
        self.assertEqual(report["pending_create_field_decision_count"], 0)
        self.assertEqual(report["create_field_decisions"], [{
            "model": "product.template",
            "field": "type",
            "provider": "odoo_default",
            "decision": "review",
            "reviewed": True,
        }])
        for payload in (report, qualification._matching_diagnostics(_plan(available=True, reviewed=False))):
            self.assertNotIn(PRIVATE_TEXT, json.dumps(payload))
            self.assertNotIn(PRIVATE_HASH, json.dumps(payload))
        pending = qualification._matching_diagnostics(_plan(available=True, reviewed=False))
        self.assertFalse(pending["create_field_defaults_complete"])
        self.assertEqual(pending["pending_create_field_decision_count"], 1)

    def test_lists_are_bounded_without_losing_totals(self) -> None:
        plan = _plan(available=True)
        expanded = replace(
            plan,
            relationship_matches=tuple(
                replace(plan.relationship_matches[0], field_name=f"field_{index:03d}")
                for index in range(130)
            ),
        )
        report = qualification._matching_diagnostics(expanded)
        self.assertEqual(report["relationship_count"], 130)
        relationships = report["relationships"]
        assert isinstance(relationships, list)
        self.assertEqual(len(relationships), 128)

    def test_repeat_with_existing_product_still_requires_relationship_readiness(self) -> None:
        for available in (True, False):
            with self.subTest(available=available):
                plan = _plan(available=available)
                repeated = replace(
                    plan,
                    model_matches=(
                        replace(
                            plan.model_matches[0],
                            destination_create_key_count=0,
                            destination_existing_key_count=1,
                        ),
                        *plan.model_matches[1:],
                    ),
                )
                if available:
                    qualification._require_repeat_matching_ready(repeated)
                else:
                    with self.assertRaisesRegex(qualification.QualificationError, "SOURCE_RELATION_EVIDENCE_MISSING"):
                        qualification._require_repeat_matching_ready(repeated)

    def test_repeat_uses_current_scope_and_one_batched_local_evidence_operation(self) -> None:
        plan = _plan(available=True)
        workspace = WorkspaceState(
            plan.workspace_id, "Fictional Product", "Odoo", source_mode=SourceMode.ODOO,
            destination_odoo_connection_mode=OdooConnectionMode.REMOTE,
            destination_odoo_base_url="https://destination.example.test",
            destination_odoo_database="fictional-destination",
            destination_match_plan=plan,
        )
        selection = SourceSelection(
            str(uuid4()), 1, str(uuid4()), datetime.now(UTC), PRIVATE_TEXT,
            tuple(
                SourceDataset(
                    item.dataset_id, item.dataset_name,
                    OdooSourceBinding(
                        PRIVATE_HASH, item.model, PRIVATE_HASH, PRIVATE_HASH,
                        PRIVATE_HASH, PRIVATE_HASH, PRIVATE_HASH, PRIVATE_HASH,
                    ),
                    item.source_row_count, (),
                )
                for item in plan.model_matches
            ),
            plan.source_selection_hash,
        )
        context = Mock()
        actor = Mock()
        actor.identity.display_name = PRIVATE_TEXT
        credentials = TargetCredential("private-api-key", PRIVATE_HASH)
        origins = {item.dataset_id: (Mock(),) for item in selection.datasets}
        scope = object()
        protected = object()
        schema = Mock()
        identity = Mock()
        owner_calls = []

        def local_value(value):
            def read(*_args, **_kwargs):
                owner = getattr(_read_databases, "connections", None)
                self.assertIsNotNone(owner)
                owner_calls.append(owner)
                return value
            return read

        def remote_value(value):
            def read(*_args, **_kwargs):
                self.assertIsNone(getattr(_read_databases, "connections", None))
                return value
            return read

        context.odoo_provenance.read_current_origins_by_dataset.side_effect = local_value(origins)
        context.queries.get_current_odoo_relationship_scope.side_effect = local_value(scope)
        context.workspace_access.resolve.side_effect = local_value(Mock(project_id="fictional-project"))
        context.destination_create_fields.read.side_effect = local_value(protected)
        context.read_identity_probe.side_effect = remote_value(identity)
        with (
            patch.object(qualification, "resolve_local_actor", return_value=actor),
            patch.object(qualification, "DestinationMatchingService") as service,
            patch.object(qualification, "carry_destination_create_field_reviews", return_value=plan) as carry,
        ):
            service.return_value.check.side_effect = remote_value(plan)
            self.assertIs(qualification._fresh_match(context, workspace, selection, schema, credentials), plan)
        self.assertEqual(len(owner_calls), 4)
        self.assertTrue(all(owner is owner_calls[0] for owner in owner_calls))
        context.odoo_provenance.read_current_origins_by_dataset.assert_called_once_with(
            workspace.workspace_id, actor=actor,
            dataset_ids=tuple(item.dataset_id for item in selection.datasets),
        )
        context.queries.get_current_odoo_relationship_scope.assert_called_once_with(workspace.workspace_id)
        context.workspace_access.resolve.assert_called_once_with(
            workspace.workspace_id, actor=actor, capability=Capability.PROTECTED_EVIDENCE_READ,
        )
        self.assertIs(service.return_value.check.call_args.kwargs["source_origins"], origins)
        self.assertIs(service.return_value.check.call_args.kwargs["relationship_scope"], scope)
        self.assertIs(service.return_value.check.call_args.kwargs["read_identity"], identity)
        carry.assert_called_once_with(plan, plan, protected)


if __name__ == "__main__":
    unittest.main()
