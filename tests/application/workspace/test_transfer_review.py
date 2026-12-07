from __future__ import annotations

import json
import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from impodo.application.transfer_order_service import TransferOrderService
from impodo.application.transfer_preflight_service import TransferPreflightService
from impodo.application.transfer_review_service import TransferReviewService
from impodo.domain.shared.access import (
    LOCAL_ACTOR,
    CapabilityAuthorizationPolicy,
)
from impodo.domain.workspace.destination_matching import DestinationMatchPlan
from impodo.domain.workspace.errors import WorkspaceError
from impodo.domain.workspace.transfer_review import (
    RetiredTransferReviewPackageError,
    TransferReviewApproval,
    TransferReviewPackage,
    transfer_review_actions_hash,
)
from impodo.domain.workspace.workbench import WorkspaceStateService
from tests.application.workspace.test_transfer_order import (
    _build,
    _match_plan,
    _model,
    _relation,
    _workspace,
)


class TransferReviewTests(unittest.TestCase):
    def test_hierarchical_identity_is_bound_without_write_authority(self) -> None:
        for external_scope in (False, True):
            with self.subTest(external_scope=external_scope):
                external = replace(
                    _model("x.region", "Region"), destination_handling="reference_only",
                )
                group = _model("x.group", "Group", existing=2)
                scope_fields = ("x_ancestor_id", "x_region_id") if external_scope else ("x_ancestor_id",)
                scope_ids = (group.dataset_id, external.dataset_id) if external_scope else (group.dataset_id,)
                group = replace(
                    group, scope_fields=scope_fields, scope_dataset_ids=scope_ids,
                    destination_handling="reuse_or_create",
                    compatible_fields=("name", "x_ancestor_id"),
                )
                owner = replace(
                    _model("x.record", "Record", create=1),
                    compatible_fields=("name", "x_group_id"),
                )
                link = replace(
                    _relation(owner, group, "x_group_id", required=True),
                    destination_reused_link_count=1, incoming_link_count=0,
                )
                models = (owner, group, external) if external_scope else (owner, group)
                match = _match_plan(models, (link,))
                self.assertEqual(DestinationMatchPlan.from_json(match.to_json()), match)
                package = _package(match)
                reviewed = next(item for item in package.datasets if item.model == group.model)
                self.assertTrue(reviewed.hierarchical_identity)
                self.assertEqual(reviewed.scope_dataset_ids, scope_ids)
                self.assertEqual(reviewed.scalar_write_fields, ())
                self.assertEqual(reviewed.relationship_write_fields, ())
                self.assertEqual(reviewed.destination_create_record_count, 0)
                self.assertEqual(package.relationships[0].field_name, "x_group_id")
                self.assertEqual(TransferReviewPackage.from_json(package.to_json()), package)

                with self.assertRaisesRegex(ValueError, "existing records and non-identity scalar fields"):
                    replace(reviewed, model_policy="upsert")
                if external_scope:
                    with self.assertRaisesRegex(ValueError, "selected existing-only identity"):
                        _match_plan((owner, group, replace(external, destination_handling="transfer")), (link,))
                missing = replace(group, destination_existing_key_count=1, destination_create_key_count=1)
                self.assertIn("DESTINATION_REUSE_RECORD_MISSING", missing.blocking_reasons)

    def test_package_combines_write_scope_order_relations_and_controls(self) -> None:
        product = replace(
            _model("product.template", "Product", existing=1, create=1),
            compatible_fields=("default_code", "name", "uom_id"),
            key_field="default_code",
            key_field_label="Internal Reference",
            excluded_missing_fields=("version",),
            excluded_source_row_numbers=(3,),
        )
        uom = _model("uom.uom", "Unit of Measure", existing=1, create=1)
        relation = replace(
            _relation(product, uom, "uom_id", required=True),
            inverse_field="product_ids",
            source_link_count=2,
            destination_reused_link_count=1,
            incoming_link_count=1,
        )
        match = _match_plan((product, uom), (relation,))

        package = _package(match)

        self.assertEqual(package.totals.dataset_count, 2)
        self.assertEqual(package.totals.wave_count, 2)
        self.assertEqual(package.totals.source_record_count, 4)
        self.assertEqual(package.totals.destination_existing_record_count, 2)
        self.assertEqual(package.totals.destination_create_record_count, 2)
        self.assertEqual(package.totals.source_relationship_link_count, 2)
        self.assertEqual(package.totals.destination_reused_link_count, 1)
        self.assertEqual(package.totals.incoming_link_count, 1)
        self.assertEqual(package.totals.post_create_link_count, 0)
        product_scope = next(
            item for item in package.datasets if item.model == "product.template"
        )
        self.assertEqual(
            product_scope.scalar_write_fields,
            ("default_code", "name"),
        )
        self.assertEqual(product_scope.relationship_write_fields, ("uom_id",))
        self.assertEqual(product_scope.excluded_source_fields, ("version",))
        self.assertEqual(product_scope.excluded_source_record_count, 1)
        self.assertEqual(package.relationships[0].operation, "set")
        self.assertEqual(package.relationships[0].inverse_field, "product_ids")
        self.assertEqual(package.relationships[0].phase, "create_or_update")
        self.assertEqual(
            package.export_plan.source_hashes["destination_matching"],
            match.content_hash,
        )
        self.assertEqual(TransferReviewPackage.from_json(package.to_json()), package)

    def test_optional_cycle_is_disclosed_as_post_create_work(self) -> None:
        alpha = _model("x.alpha", "Alpha", create=1)
        beta = _model("x.beta", "Beta", create=1)
        match = _match_plan(
            (alpha, beta),
            (
                _relation(alpha, beta, "beta_ids", kind="many2many"),
                _relation(beta, alpha, "alpha_id"),
            ),
        )

        package = _package(match)

        deferred = next(
            item for item in package.relationships if item.phase == "post_create"
        )
        self.assertEqual(
            (deferred.owner_model, deferred.field_name, deferred.operation),
            ("x.alpha", "beta_ids", "replace"),
        )
        self.assertEqual(package.totals.post_create_link_count, 1)

    def test_reuse_only_requires_every_destination_record_to_exist(self) -> None:
        product = _model("product.template", "Product", existing=1, create=1)
        match = _match_plan((product,), ())
        order = _build(match)
        workspace = replace(_workspace(match), transfer_order_plan=order)

        with self.assertRaisesRegex(WorkspaceError, "missing destination"):
            TransferReviewService().build(
                workspace,
                match,
                order,
                run_id=str(uuid4()),
                data_version_id=str(uuid4()),
                built_by=LOCAL_ACTOR.identity,
                model_policies={product.model: "reuse_only"},
            )

    def test_model_policy_is_bound_to_exact_review_package(self) -> None:
        contact = _model("res.partner", "Contact", existing=1, create=0)
        match = _match_plan((contact,), ())
        order = _build(match)
        workspace = replace(_workspace(match), transfer_order_plan=order)
        arguments = dict(
            run_id=str(uuid4()),
            data_version_id=str(uuid4()),
            built_by=LOCAL_ACTOR.identity,
        )
        reused = TransferReviewService().build(
            workspace, match, order,
            model_policies={contact.model: "reuse_only"}, **arguments,
        )
        updated = TransferReviewService().build(
            workspace, match, order,
            model_policies={contact.model: "upsert"}, **arguments,
        )

        self.assertEqual(reused.datasets[0].model_policy, "reuse_only")
        self.assertNotEqual(reused.export_plan.actions_hash, updated.export_plan.actions_hash)
        self.assertEqual(TransferReviewPackage.from_json(reused.to_json()), reused)

    def test_destination_reuse_handling_cannot_be_widened_in_review(self) -> None:
        company = replace(
            _model("res.company", "Company", existing=1, create=0),
            destination_handling="reuse_only",
        )
        match = _match_plan((company,), ())
        order = _build(match)
        workspace = replace(_workspace(match), transfer_order_plan=order)
        arguments = dict(
            run_id=str(uuid4()),
            data_version_id=str(uuid4()),
            built_by=LOCAL_ACTOR.identity,
        )

        with self.assertRaisesRegex(WorkspaceError, "matched as reuse only"):
            TransferReviewService().build(
                workspace,
                match,
                order,
                model_policies={company.model: "create_if_missing"},
                **arguments,
            )

        package = TransferReviewService().build(
            workspace,
            match,
            order,
            model_policies={company.model: "reuse_only"},
            **arguments,
        )
        self.assertEqual(package.datasets[0].model_policy, "reuse_only")

    def test_reuse_or_create_is_locked_to_minimum_create_scope(self) -> None:
        product = replace(
            _model("product.product", "Product", existing=1, create=1),
            compatible_fields=("default_code", "name", "note"),
            minimum_create_fields=("default_code", "name"),
            destination_handling="reuse_or_create",
        )
        match = _match_plan((product,), ())
        order = _build(match)
        workspace = replace(_workspace(match), transfer_order_plan=order)
        arguments = dict(
            run_id=str(uuid4()),
            data_version_id=str(uuid4()),
            built_by=LOCAL_ACTOR.identity,
        )

        package = TransferReviewService().build(
            workspace,
            match,
            order,
            **arguments,
        )

        self.assertEqual(package.datasets[0].model_policy, "create_if_missing")
        self.assertEqual(
            package.datasets[0].scalar_write_fields,
            ("default_code", "name"),
        )
        with self.assertRaisesRegex(
            WorkspaceError,
            "existing records must stay unchanged",
        ):
            TransferReviewService().build(
                workspace,
                match,
                order,
                model_policies={product.model: "upsert"},
                **arguments,
            )

    def test_reuse_or_create_blocks_unwritable_required_relationship(self) -> None:
        for field_group, blocker in (
            ("missing_fields", "DESTINATION_FIELDS_MISSING"),
            ("incompatible_fields", "DESTINATION_FIELDS_INCOMPATIBLE"),
        ):
            with self.subTest(field_group=field_group):
                product = replace(
                    _model("product.product", "Product", create=1),
                    compatible_fields=("name",),
                    **{field_group: ("uom_id",)},
                    minimum_create_fields=("name",),
                    minimum_create_relationship_fields=("uom_id",),
                    destination_handling="reuse_or_create",
                )
                uom = _model("uom.uom", "Unit of Measure", existing=1)
                relation = _relation(product, uom, "uom_id", required=True)
                match = _match_plan((product, uom), (relation,))
                workspace = _workspace(match)

                self.assertIn(blocker, product.write_blocking_reasons)
                self.assertFalse(
                    workspace.destination_match_ready(
                        source_selection_hash=match.source_selection_hash,
                        source_schema_hash=match.source_schema_hash,
                    )
                )

    def test_reuse_or_create_omits_optional_relationships(self) -> None:
        owner = replace(
            _model("x.owner", "Owner", create=1),
            compatible_fields=("name", "optional_id"),
            minimum_create_fields=("name",),
            destination_handling="reuse_or_create",
        )
        related = _model("x.related", "Related", existing=1)
        optional = replace(
            _relation(owner, related, "optional_id"),
            destination_reused_link_count=1,
            incoming_link_count=0,
        )
        match = _match_plan((owner, related), (optional,))
        order = _build(match)
        workspace = replace(_workspace(match), transfer_order_plan=order)

        package = TransferReviewService().build(
            workspace,
            match,
            order,
            run_id=str(uuid4()),
            data_version_id=str(uuid4()),
            built_by=LOCAL_ACTOR.identity,
        )

        reviewed = next(item for item in package.datasets if item.model == owner.model)
        self.assertFalse(reviewed.relationship_write_fields)
        self.assertFalse(
            any(
                item.owner_dataset_id == owner.dataset_id
                for item in package.relationships
            )
        )

    def test_reuse_or_create_rejects_required_relationship_outside_minimum_scope(
        self,
    ) -> None:
        owner = replace(
            _model("x.owner", "Owner", create=1),
            compatible_fields=("name", "required_id"),
            minimum_create_fields=("name",),
            destination_handling="reuse_or_create",
        )
        related = _model("x.related", "Related", existing=1)
        required = replace(
            _relation(owner, related, "required_id", required=True),
            destination_reused_link_count=1,
            incoming_link_count=0,
        )
        match = _match_plan((owner, related), (required,))
        order = _build(match)
        workspace = replace(_workspace(match), transfer_order_plan=order)

        with self.assertRaisesRegex(
            WorkspaceError,
            "required relationship outside its reviewed minimum-create scope",
        ):
            TransferReviewService().build(
                workspace,
                match,
                order,
                run_id=str(uuid4()),
                data_version_id=str(uuid4()),
                built_by=LOCAL_ACTOR.identity,
            )

    def test_reuse_or_create_with_no_creates_has_no_write_scope(self) -> None:
        owner = replace(
            _model("x.owner", "Owner", existing=1),
            compatible_fields=("name",),
            incompatible_fields=("required_id",),
            minimum_create_fields=("name",),
            destination_handling="reuse_or_create",
        )
        related = replace(
            _model("x.related", "Related", existing=1),
            destination_handling="reference_only",
        )
        required = replace(
            _relation(owner, related, "required_id", required=True),
            destination_reused_link_count=1,
            incoming_link_count=0,
        )
        match = _match_plan((owner, related), (required,))

        package = _package(match)

        reviewed = next(item for item in package.datasets if item.model == owner.model)
        self.assertFalse(owner.write_blocking_reasons)
        self.assertFalse(reviewed.scalar_write_fields)
        self.assertFalse(reviewed.relationship_write_fields)
        self.assertFalse(
            any(
                item.owner_dataset_id == owner.dataset_id
                for item in package.relationships
            )
        )

    def test_retired_review_formats_require_fresh_review(self) -> None:
        product = _model("product.template", "Product", create=1)
        current = _package(_match_plan((product,), ()))
        current_json = current.to_json()
        for retired_version in range(1, 9):
            with self.subTest(retired_version=retired_version):
                with self.assertRaisesRegex(RetiredTransferReviewPackageError, "rebuild and approve the transfer review"):
                    replace(current, contract_version=retired_version)
                with self.assertRaisesRegex(RetiredTransferReviewPackageError, "frozen source data is unchanged"):
                    TransferReviewPackage.from_json(json.dumps({"contract_version": retired_version}))
                with self.assertRaises(RetiredTransferReviewPackageError):
                    transfer_review_actions_hash(current.datasets, current.relationships, current.totals, contract_version=retired_version)
        self.assertEqual(current.to_json(), current_json)
        self.assertEqual(TransferReviewPackage.from_json(current_json), current)
        for invalid_version in (0, -1, 10, True, "9", None):
            with self.subTest(invalid_version=invalid_version):
                with self.assertRaises(ValueError) as caught:
                    TransferReviewPackage.from_json(json.dumps({"contract_version": invalid_version}))
                self.assertNotIsInstance(caught.exception, RetiredTransferReviewPackageError)
        for name in ("model_policy", "key_fields", "scope_fields", "identity_alias_count"):
            with self.subTest(missing_current_field=name):
                payload = json.loads(current_json)
                del payload["datasets"][0][name]
                with self.assertRaisesRegex(ValueError, "Stored transfer-review package is invalid"):
                    TransferReviewPackage.from_json(json.dumps(payload))


    def test_read_only_destination_field_allows_reuse_but_blocks_updates(self) -> None:
        contact = replace(
            _model("res.partner", "Contact", existing=1),
            incompatible_fields=("credit_limit",),
        )
        match = _match_plan((contact,), ())
        self.assertTrue(match.ready)
        order = _build(match)
        workspace = replace(_workspace(match), transfer_order_plan=order)
        arguments = dict(
            run_id=str(uuid4()),
            data_version_id=str(uuid4()),
            built_by=LOCAL_ACTOR.identity,
        )

        reused = TransferReviewService().build(
            workspace, match, order,
            model_policies={contact.model: "reuse_only"}, **arguments,
        )
        self.assertEqual(reused.datasets[0].model_policy, "reuse_only")
        approval = TransferReviewApproval.approve(
            reused,
            approval_id=str(uuid4()),
            actor=LOCAL_ACTOR,
            approved_at=datetime.now(UTC),
        )
        approved = replace(
            workspace,
            transfer_review_package=reused,
            transfer_review_approval=approval,
        )
        report = TransferPreflightService().build(
            approved, reused, approval, match, match,
            recorded_by=LOCAL_ACTOR.identity,
        )
        self.assertTrue(report.ready)
        with self.assertRaisesRegex(WorkspaceError, "incompatible destination"):
            TransferReviewService().build(
                workspace, match, order,
                model_policies={contact.model: "upsert"}, **arguments,
            )

    def test_required_create_gap_blocks_only_when_a_record_would_be_created(self) -> None:
        existing = replace(
            _model("res.partner", "Contact", existing=1, create=0),
            unresolved_create_fields=("company_id",),
        )
        existing_match = _match_plan((existing,), ())
        existing_package = _package(existing_match)
        self.assertEqual(existing_package.totals.destination_create_record_count, 0)

        incoming = replace(existing, destination_create_key_count=1,
                           source_row_count=2, source_distinct_key_count=2)
        incoming_match = _match_plan((incoming,), ())
        with self.assertRaisesRegex(WorkspaceError, "destination matching"):
            _package(incoming_match)

    def test_stateful_model_can_be_reused_but_cannot_use_plain_orm_writes(self) -> None:
        contact = replace(
            _model("x.transaction", "Transaction", existing=1, create=0),
            requires_workflow_handler=True,
        )
        match = _match_plan((contact,), ())
        order = _build(match)
        workspace = replace(_workspace(match), transfer_order_plan=order)
        arguments = dict(
            run_id=str(uuid4()), data_version_id=str(uuid4()),
            built_by=LOCAL_ACTOR.identity,
        )
        reused = TransferReviewService().build(
            workspace, match, order,
            model_policies={contact.model: "reuse_only"}, **arguments,
        )
        self.assertEqual(reused.datasets[0].model_policy, "reuse_only")
        with self.assertRaisesRegex(WorkspaceError, "business workflow handler"):
            TransferReviewService().build(
                workspace, match, order,
                model_policies={contact.model: "upsert"}, **arguments,
            )

    def test_approval_binds_exact_package_and_stable_actor_identity(self) -> None:
        product = _model("product.template", "Product", create=1)
        package = _package(_match_plan((product,), ()))
        approved_at = datetime.now(UTC)

        approval = TransferReviewApproval.approve(
            package,
            approval_id=str(uuid4()),
            actor=LOCAL_ACTOR,
            approved_at=approved_at,
            reason="Reviewed counts and field scope.",
        )

        self.assertTrue(approval.authorizes(package, at=approved_at))
        self.assertEqual(approval.approved_by, LOCAL_ACTOR.identity)
        self.assertEqual(approval.reason, "Reviewed counts and field scope.")
        self.assertEqual(
            TransferReviewApproval.from_json(approval.to_json()),
            approval,
        )
        changed = replace(
            package,
            export_plan=replace(
                package.export_plan,
                frozen_at=package.export_plan.frozen_at + timedelta(seconds=1),
            ),
        )
        self.assertFalse(approval.authorizes(changed, at=approved_at))

    def test_stale_destination_matching_cannot_be_frozen_for_review(self) -> None:
        product = _model("product.template", "Product", create=1)
        match = _match_plan((product,), ())
        order = _build(match)
        workspace = replace(
            _workspace(match),
            transfer_order_plan=order,
            destination_verified_at=match.recorded_at + timedelta(seconds=1),
        )

        with self.assertRaisesRegex(
            WorkspaceError,
            "Complete the current transfer order first",
        ):
            TransferReviewService().build(
                workspace,
                match,
                order,
                run_id=str(uuid4()),
                data_version_id=str(uuid4()),
                built_by=LOCAL_ACTOR.identity,
            )

    def test_workspace_service_persists_approval_and_invalidates_it_on_reorder(
        self,
    ) -> None:
        product = _model("product.template", "Product", create=1)
        match = _match_plan((product,), ())
        order = _build(match)
        initial = replace(_workspace(match), transfer_order_plan=order)
        package = TransferReviewService().build(
            initial,
            match,
            order,
            run_id=str(uuid4()),
            data_version_id=str(uuid4()),
            built_by=LOCAL_ACTOR.identity,
        )
        repository = _WorkspaceRepository(initial)
        states = WorkspaceStateService(
            repository,
            CapabilityAuthorizationPolicy(),
        )

        reviewed = states.save_transfer_review_package(
            initial.workspace_id,
            actor=LOCAL_ACTOR,
            expected_revision=initial.revision,
            package=package,
        )
        approval = TransferReviewApproval.approve(
            package,
            approval_id=str(uuid4()),
            actor=LOCAL_ACTOR,
            approved_at=datetime.now(UTC),
        )
        approved = states.approve_transfer_review(
            initial.workspace_id,
            actor=LOCAL_ACTOR,
            expected_revision=reviewed.revision,
            approval=approval,
        )

        self.assertTrue(
            approved.transfer_review_approved(
                source_selection_hash=match.source_selection_hash,
                source_schema_hash=match.source_schema_hash,
            )
        )
        replacement_order = TransferOrderService().build(
            approved,
            match,
            recorded_by="Data manager",
        )
        reordered = states.save_transfer_order_plan(
            initial.workspace_id,
            actor=LOCAL_ACTOR,
            expected_revision=approved.revision,
            plan=replacement_order,
        )
        self.assertIsNone(reordered.transfer_review_package)
        self.assertIsNone(reordered.transfer_review_approval)
        self.assertEqual(
            repository.events,
            [
                "WORKSPACE_TRANSFER_REVIEW_FROZEN",
                "WORKSPACE_TRANSFER_REVIEW_APPROVED",
                "WORKSPACE_TRANSFER_ORDER_PLANNED",
            ],
        )


def _package(match):
    order = _build(match)
    workspace = replace(_workspace(match), transfer_order_plan=order)
    return TransferReviewService().build(
        workspace,
        match,
        order,
        run_id=str(uuid4()),
        data_version_id=str(uuid4()),
        built_by=LOCAL_ACTOR.identity,
    )


class _WorkspaceRepository:
    def __init__(self, workspace) -> None:
        self.workspace = workspace
        self.events = []

    def get(self, _workspace_id):
        return self.workspace

    def assert_workspace_mutable(self, _workspace_id):
        return None

    def save(
        self,
        workspace,
        *,
        expected_revision,
        event_type,
        event_detail,
        actor,
    ):
        if self.workspace.revision != expected_revision:
            raise AssertionError("unexpected revision")
        self.workspace = workspace
        self.events.append(event_type)


if __name__ == "__main__":
    unittest.main()
