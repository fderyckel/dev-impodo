"""Exercise exact child row masks from a persisted group DRAFT and checked capture."""

from __future__ import annotations

import unittest
from dataclasses import replace
from itertools import product
from uuid import uuid4

from impodo.adapters.duckdb.company_group_child_repository import (
    DuckDbCompanyGroupChildRepository,
)
from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.adapters.protected_company_compiled_drafts import (
    ProtectedCompanyCompiledDraftStore,
)
from impodo.application.data_version.company_context_matching_source import (
    CompanyContextMatchingSourceService,
)
from impodo.application.data_version.company_group_child_compilation import (
    build_company_child_compilation_inputs,
)
from impodo.application.data_version.company_group_child_masks import (
    CompanyChildRowAction,
    CompanyChildRowIssue,
    build_company_child_masks,
)
from impodo.application.data_version.company_group_child_plan import (
    ChildDraftUncompiledReason,
    compile_company_group_child_drafts,
)
from impodo.application.data_version.company_group_operation_ownership import (
    build_company_group_operation_ownership,
)
from impodo.application.data_version.company_group_review_service import (
    CompanyGroupReviewChoice,
    build_company_group_review_candidate,
)
from impodo.domain.cutover.models import MigrationCutoverError
from impodo.domain.odoo.company_group_review_decisions import CompanyReviewKeepChoices
from impodo.domain.odoo_source_capture import OdooSourceCaptureCancelled
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationFoundationError,
    MigrationNotFoundError,
)
from impodo.domain.run.models import MigrationRunPurpose, MigrationRunState
from impodo.domain.serialization import content_hash
from impodo.domain.shared.access import LOCAL_ACTOR
from impodo.domain.shared.models import target_record_binding_hash
from tests.integration.odoo import test_company_destination_admission as fixtures
from tests.integration.odoo import test_company_group_child_service as child_fixtures
from tests.integration.odoo import test_company_group_draft_service as draft_fixtures
from tests.support.database_probe import count_duckdb_statements


class CompanyGroupChildMaskTests(unittest.TestCase):
    def _prepare(self, version, mode, **options):
        fixture = fixtures.company_destination_fixture(self, version, mode, **options)
        drafts = draft_fixtures.CompanyGroupDraftServiceTests._service(fixture)
        checked = draft_fixtures.CompanyGroupDraftServiceTests._check(fixture)
        children = child_fixtures.CompanyGroupChildServiceTests._service(fixture)
        return fixture, checked, drafts, children

    def _persist(self, fixture, checked, drafts, children, *, keeps=()):
        group_id = str(uuid4())
        operation_id = str(uuid4())
        draft = draft_fixtures.CompanyGroupDraftServiceTests._save(
            drafts, fixture, checked, group_id, str(uuid4()), keeps=keeps
        )
        receipt = children.provision_checked(
            fixture.inputs,
            fixture.mapping,
            checked,
            actor=LOCAL_ACTOR,
            group_id=group_id,
            expected_draft_revision=draft.revision.revision,
            operation_id=operation_id,
            purpose=MigrationRunPurpose.TEST,
            keep_choices=keeps,
        )
        reopened = children.resume_from_draft(
            fixture.inputs,
            fixture.mapping,
            actor=LOCAL_ACTOR,
            group_id=group_id,
            expected_draft_revision=draft.revision.revision,
            operation_id=operation_id,
        )
        self.assertEqual(receipt, reopened)
        view = drafts.load(
            draft.revision.request.owner.project_id,
            group_id,
            actor=LOCAL_ACTOR,
            revision=draft.revision.revision,
        )
        self.assertEqual(view.revision, draft.revision)
        return view.revision, reopened

    def _build(self, fixture, checked, review, ownership, draft, receipt):
        before = tuple(fixture.transport.calls), tuple(fixture.source_fake.calls)
        with (
            collect_duckdb_request_timings() as timings,
            count_duckdb_statements() as sql,
        ):
            candidate = build_company_child_masks(
                fixture.inputs,
                fixture.mapping,
                checked.candidate,
                review,
                ownership,
                checked.matches,
                draft,
                receipt,
            )
        self.assertEqual(
            before,
            (tuple(fixture.transport.calls), tuple(fixture.source_fake.calls)),
        )
        self.assertEqual(timings.connection_count, 0)
        self.assertEqual(timings.schema_check_count, 0)
        self.assertEqual(timings.lock_retry_count, 0)
        self.assertEqual(len(sql), 0)
        self.assertEqual(candidate.child_receipt_hash, receipt.content_hash)
        self.assertEqual(candidate.group_review_hash, review.content_hash)
        self.assertEqual(candidate.operation_ownership_hash, ownership.content_hash)
        self.assertEqual(
            tuple(item.child for item in candidate.contexts),
            receipt.children,
        )
        return candidate

    def _compilation(
        self, fixture, checked, review, ownership, draft, receipt, children
    ):
        """Reopen the committed group DRAFT and reauthenticate full source once."""
        before = tuple(fixture.transport.calls), tuple(fixture.source_fake.calls)
        with (
            collect_duckdb_request_timings() as timings,
            count_duckdb_statements() as sql,
        ):
            result = children.compile_drafts(
                CompanyContextMatchingSourceService(fixture.projection),
                fixture.inputs,
                fixture.mapping,
                checked,
                review,
                ownership,
                actor=LOCAL_ACTOR,
                group_id=draft.request.owner.group_id,
                expected_draft_revision=draft.revision,
                operation_id=receipt.request.operation_id,
            )
        compiled, plans = result.inputs, result.plans
        # Full source authentication, exact group admission, target setup and common row compilation.
        # The three-context fixture adds a bulk lookup plus three target
        # insertions and three audit events to the 16/16/196 source gate.
        self.assertLessEqual(timings.connection_count, 16)
        self.assertLessEqual(timings.schema_check_count, 16)
        self.assertLessEqual(len(sql), 203)
        self.assertEqual(timings.lock_retry_count, 0)
        with (
            collect_duckdb_request_timings() as projected_timing,
            count_duckdb_statements() as projected_sql,
        ):
            rows = tuple(
                tuple(dataset.iter_rows())
                for context in compiled.contexts
                for dataset in context.datasets
            )
            self.assertEqual(plans, compile_company_group_child_drafts(compiled))
        self.assertEqual(projected_timing.connection_count, 0)
        self.assertEqual(projected_timing.schema_check_count, 0)
        self.assertFalse(projected_sql)
        self.assertEqual(
            before,
            (tuple(fixture.transport.calls), tuple(fixture.source_fake.calls)),
        )
        self.assertEqual(
            compiled.mask_candidate.child_receipt_hash, receipt.content_hash
        )
        self.assertEqual(len(compiled.target_contexts), len(receipt.children))
        for context, target, mapped in zip(
            compiled.contexts,
            compiled.target_contexts,
            fixture.mapping.contexts,
            strict=True,
        ):
            setup = fixture.foundation.get_migration_run_target_setup(
                context.child.migration_run_id
            )
            self.assertEqual(setup, target.setup)
            self.assertEqual(target.child, context.child)
            self.assertEqual(target.company, mapped.destination_company)
            self.assertEqual(
                target.setup.company_binding_hash,
                mapped.destination_company.binding_hash,
            )
            self.assertEqual(
                target.setup.company_workspace_id, context.child.workspace_id
            )
            self.assertEqual(target.setup.project_id, receipt.request.project_id)
            run = fixture.foundation.get_migration_run(context.child.migration_run_id)
            self.assertIs(run.state, MigrationRunState.DRAFT)
            self.assertIsNone(run.target_binding_id)
            with self.assertRaises(MigrationConflictError):
                fixture.foundation.migration_run_is_mutable(run.migration_run_id)
            with self.assertRaises(MigrationNotFoundError):
                fixture.foundation.resolve_workspace_access_context(
                    context.child.workspace_id
                )
        arguments = {
            "actor": LOCAL_ACTOR,
            "group_id": draft.request.owner.group_id,
            "expected_draft_revision": draft.revision,
            "operation_id": receipt.request.operation_id,
        }
        with (
            collect_duckdb_request_timings() as publication_timing,
            count_duckdb_statements() as publication_sql,
        ):
            durable = children.publish_compiled_drafts(
                CompanyContextMatchingSourceService(fixture.projection),
                fixture.inputs,
                fixture.mapping,
                checked,
                review,
                ownership,
                **arguments,
            )
        print(
            "group compiled publication",
            publication_timing.connection_count,
            publication_timing.schema_check_count,
            len(publication_sql),
        )
        self.assertLessEqual(publication_timing.connection_count, 24)
        self.assertLessEqual(publication_timing.schema_check_count, 24)
        self.assertLessEqual(len(publication_sql), 300)
        self.assertEqual(publication_timing.lock_retry_count, 0)
        self.assertEqual(durable.request.child_receipt, receipt)
        self.assertEqual(
            tuple(item.plan_hash for item in durable.request.children),
            tuple(plan.content_hash for plan in plans),
        )
        restarted = child_fixtures.CompanyGroupChildServiceTests._service(fixture)
        with (
            collect_duckdb_request_timings() as reopen_timing,
            count_duckdb_statements() as reopen_sql,
        ):
            reopened = restarted.reopen_compiled_drafts(
                draft.request.owner.project_id,
                draft.request.owner.group_id,
                actor=LOCAL_ACTOR,
                expected_draft_revision=draft.revision,
            )
        self.assertEqual(reopened, durable)
        self.assertLessEqual(reopen_timing.connection_count, 5)
        self.assertLessEqual(reopen_timing.schema_check_count, 5)
        self.assertLessEqual(len(reopen_sql), 64)
        self.assertEqual(reopen_timing.lock_retry_count, 0)
        self.assertEqual(
            tuple(
                content_hash(item)
                for item in ProtectedCompanyCompiledDraftStore(
                    fixture.project_evidence
                ).read(durable)
            ),
            tuple(plan.content_hash for plan in plans),
        )
        self.assertEqual(
            before, (tuple(fixture.transport.calls), tuple(fixture.source_fake.calls))
        )
        if draft.request.authority.odoo_major == 20 and all(
            not plan.rows for plan in plans
        ):
            replayed = restarted.publish_compiled_drafts(
                CompanyContextMatchingSourceService(fixture.projection),
                fixture.inputs,
                fixture.mapping,
                checked,
                review,
                ownership,
                **arguments,
            )
            self.assertEqual(replayed, durable)
            first = durable.artifacts[0]
            key = fixture.project_evidence.artifact_storage_key(
                draft.request.owner.project_id,
                artifact_kind="odoo-company-compiled-drafts",
                artifact_id=first.artifact_id,
                logical_hash=first.logical_hash,
            )
            path = fixture.project_evidence._path(key)
            original = path.read_bytes()
            self.assertNotIn(b"Shared record", original)
            path.write_bytes(original[:-1] + bytes((original[-1] ^ 1,)))
            try:
                with self.assertRaises(MigrationCutoverError):
                    restarted.reopen_compiled_drafts(
                        draft.request.owner.project_id,
                        draft.request.owner.group_id,
                        actor=LOCAL_ACTOR,
                        expected_draft_revision=draft.revision,
                    )
            finally:
                path.write_bytes(original)
        return compiled, rows, plans

    def test_existing_company_updates_and_shared_keep_choices(self):
        for major, mode in product(("19.0", "20.0"), ("LOCAL", "REMOTE")):
            with self.subTest(major=major, mode=mode):
                fixture, checked, drafts, children = self._prepare(
                    major,
                    mode,
                    compare_extra=True,
                    compare_company=True,
                    compare_membership=True,
                )
                ((dataset, (decision,)),) = checked.review.models
                self.assertEqual(checked.review.totals.blocked, 1)
                draft, receipt = self._persist(
                    fixture,
                    checked,
                    drafts,
                    children,
                )
                blocked = self._build(
                    fixture,
                    checked,
                    checked.review,
                    checked.ownership,
                    draft,
                    receipt,
                )
                self.assertEqual(len(blocked.contexts), 3)
                for context in blocked.contexts:
                    ((name, (row,)),) = context.datasets
                    self.assertEqual(name, dataset)
                    self.assertEqual(row.action, CompanyChildRowAction.BLOCKED)
                    self.assertEqual(
                        row.issue, CompanyChildRowIssue.LOGICAL_REVIEW_BLOCKED
                    )
                    self.assertFalse(row.scalar_fields)
                (shared,) = [
                    effect
                    for effect in decision.effects
                    if effect.comparison.effect.field_name == "factor"
                ]
                kept_context = next(
                    context.source.context_hash
                    for context in fixture.mapping.contexts
                    if context.destination_company.company_id == 10
                )
                (branch_setting,) = [
                    effect
                    for effect in decision.effects
                    if effect.comparison.effect.field_name == "x_setting"
                    and effect.comparison.effect.source_context_hashes
                    == (kept_context,)
                ]
                keep = CompanyGroupReviewChoice(
                    dataset,
                    1,
                    CompanyReviewKeepChoices(
                        decision.comparison_hash,
                        (shared.effect_key, branch_setting.effect_key),
                        keep_membership=True,
                    ),
                )
                review = build_company_group_review_candidate(
                    checked.candidate,
                    checked.matches,
                    checked.order,
                    choices=(keep,),
                )
                ownership = build_company_group_operation_ownership(
                    fixture.inputs,
                    fixture.mapping,
                    checked.candidate,
                    review,
                    checked.matches,
                )
                draft, receipt = self._persist(
                    fixture, checked, drafts, children, keeps=(keep,)
                )
                masks = self._build(fixture, checked, review, ownership, draft, receipt)
                ((_, (owner,)),) = ownership.models
                self.assertEqual(len(masks.contexts), 3)
                for context in masks.contexts:
                    ((name, (row,)),) = context.datasets
                    self.assertEqual(name, dataset)
                    self.assertEqual(row.source_row, 1)
                    self.assertEqual(row.logical_key, owner.owner_key)
                    self.assertEqual(row.destination_record_id, 501)
                    if context.child.projection.source_context_hash == kept_context:
                        self.assertEqual(
                            row.action, CompanyChildRowAction.REUSE_EXISTING
                        )
                        self.assertFalse(row.scalar_fields)
                    else:
                        self.assertEqual(
                            row.action, CompanyChildRowAction.UPDATE_EXISTING
                        )
                        self.assertEqual(row.scalar_fields, ("x_setting",))
                    self.assertIsNone(row.issue)
                with self.assertRaisesRegex(
                    MigrationFoundationError, "complete authenticated source"
                ):
                    build_company_child_compilation_inputs(
                        fixture.inputs,
                        fixture.mapping,
                        checked.candidate,
                        review,
                        ownership,
                        checked.matches,
                        draft,
                        receipt,
                    )
                compiled, compiler_rows, plans = self._compilation(
                    fixture,
                    checked,
                    review,
                    ownership,
                    draft,
                    receipt,
                    children,
                )
                self.assertEqual(compiled.mask_candidate, masks)
                self.assertEqual(
                    tuple(item.child for item in compiled.contexts),
                    receipt.children,
                )
                actual_values = set()
                for context, (row,), original in zip(
                    compiled.contexts,
                    compiler_rows,
                    fixture.inputs.contexts,
                    strict=True,
                ):
                    (compiler_dataset,) = context.datasets
                    self.assertEqual(
                        context.selection.content_hash,
                        original.selection.content_hash,
                    )
                    self.assertEqual(
                        context.selection.datasets, original.selection.datasets
                    )
                    self.assertEqual(context.schema, original.schema)
                    self.assertEqual(
                        context.relationship_scope, original.relationship_scope
                    )
                    self.assertEqual(
                        compiler_dataset.origins, original.source_origins[dataset]
                    )
                    shared = row.as_source_row()
                    self.assertEqual(shared.number, 1)
                    self.assertEqual(shared.values["factor"], 1.25)
                    value = shared.values["x_setting"]
                    if original.context_hash == kept_context:
                        self.assertEqual(value, "Branch setting")
                        self.assertFalse(row.scalar_values)
                    else:
                        self.assertEqual(row.scalar_values, (("x_setting", value),))
                        actual_values.add(value)
                        forged = replace(
                            compiler_dataset,
                            _reviewed_values=((("x_setting", "unreviewed"),),),
                        )
                        with self.assertRaisesRegex(
                            MigrationFoundationError, "field values changed"
                        ):
                            next(forged.iter_rows())
                    shared.values["x_setting"] = "Unrelated mutation"
                    self.assertEqual(row.as_source_row().values["x_setting"], value)
                    self.assertEqual(
                        next(compiler_dataset.iter_rows()).scalar_values,
                        row.scalar_values,
                    )
                self.assertEqual(
                    actual_values,
                    {"North setting", "Central setting"},
                )
                self.assertEqual(len(plans), 3)
                self.assertEqual(
                    sum(
                        row.disposition == "UPDATE"
                        for plan in plans
                        for row in plan.rows
                    ),
                    2,
                )
                self.assertEqual(
                    sum(
                        row.disposition == "UNCHANGED"
                        for plan in plans
                        for row in plan.rows
                    ),
                    1,
                )
                for plan, (source_row,) in zip(plans, compiler_rows, strict=True):
                    self.assertFalse(plan.uncompiled)
                    (row,) = plan.rows
                    self.assertEqual(
                        row.target_binding_hash,
                        target_record_binding_hash(row.target_model, 501),
                    )
                    self.assertEqual(row.source_row, source_row.mask.source_row)
                    self.assertFalse(row.proposed_external_id)
                    self.assertEqual(
                        tuple((item.field, item.value) for item in row.fields),
                        source_row.scalar_values,
                    )
                    self.assertEqual(
                        row.schedule_ordinal, 0 if source_row.scalar_values else -1
                    )
                    self.assertNotIn("destination_record_id", row.portable_dict())
                self.assertEqual(len({plan.rows[0].row_id for plan in plans}), 3)
                with self.assertRaisesRegex(
                    MigrationFoundationError, "actual group child target setup"
                ):
                    compile_company_group_child_drafts(
                        replace(compiled, target_contexts=())
                    )
                first_context, *rest = compiled.contexts
                (first_dataset,) = first_context.datasets
                forged = replace(
                    first_dataset,
                    _identities=(
                        replace(first_dataset._identities[0], source_token="forged"),
                    ),
                )
                with self.assertRaisesRegex(
                    MigrationFoundationError, "portable matching identity changed"
                ):
                    compile_company_group_child_drafts(
                        replace(
                            compiled,
                            contexts=(
                                replace(first_context, datasets=(forged,)),
                                *rest,
                            ),
                        )
                    )

    def test_shared_create_remains_one_logical_dependency_and_checks_bindings(self):
        for major, mode in product(("19.0", "20.0"), ("LOCAL", "REMOTE")):
            with self.subTest(major=major, mode=mode):
                fixture, checked, drafts, children = self._prepare(
                    major,
                    mode,
                    missing_target=True,
                    compare_company=True,
                    compare_membership=True,
                )
                draft, receipt = self._persist(fixture, checked, drafts, children)
                masks = self._build(
                    fixture,
                    checked,
                    checked.review,
                    checked.ownership,
                    draft,
                    receipt,
                )
                ((dataset, (owner,)),) = checked.ownership.models
                self.assertEqual(checked.ownership.owner_count, 1)
                self.assertEqual(len(masks.contexts), 3)
                for context in masks.contexts:
                    ((name, (row,)),) = context.datasets
                    self.assertEqual(name, dataset)
                    self.assertEqual(row.logical_key, owner.owner_key)
                    self.assertEqual(
                        row.action, CompanyChildRowAction.GROUP_CREATE_DEPENDENT
                    )
                    self.assertIsNone(row.destination_record_id)
                    self.assertFalse(row.scalar_fields)
                    self.assertIsNone(row.issue)
                compiled, compiler_rows, plans = self._compilation(
                    fixture,
                    checked,
                    checked.review,
                    checked.ownership,
                    draft,
                    receipt,
                    children,
                )
                self.assertEqual(compiled.mask_candidate, masks)
                for plan in plans:
                    self.assertFalse(plan.rows)
                    (obligation,) = plan.uncompiled
                    self.assertEqual(
                        obligation.reason,
                        ChildDraftUncompiledReason.LOGICAL_CREATE_REQUIRED,
                    )
                    self.assertEqual(obligation.logical_key, owner.owner_key)
                    self.assertEqual(obligation.source_row, 1)
                if major == "20.0" and mode == "LOCAL":
                    repository = DuckDbCompanyGroupChildRepository(fixture.foundation)
                    first_target, second_target, *_ = compiled.target_contexts
                    with self.assertRaises(MigrationFoundationError):
                        replace(first_target, company=second_target.company)
                    with self.assertRaises(MigrationConflictError):
                        repository.bind_target_setups(
                            draft,
                            receipt,
                            compiled.target_contexts[:-1],
                            actor=LOCAL_ACTOR,
                        )
                    changed = replace(
                        first_target,
                        setup=replace(
                            first_target.setup, intended_applications=("different",)
                        ),
                    )
                    with self.assertRaises(MigrationConflictError):
                        repository.bind_target_setups(
                            draft,
                            receipt,
                            (changed, *compiled.target_contexts[1:]),
                            actor=LOCAL_ACTOR,
                        )
                    replay = tuple(
                        replace(
                            item,
                            setup=replace(
                                item.setup,
                                updated_at=item.setup.updated_at.replace(microsecond=0),
                            ),
                        )
                        for item in compiled.target_contexts
                    )
                    self.assertEqual(
                        repository.bind_target_setups(
                            draft, receipt, replay, actor=LOCAL_ACTOR
                        ),
                        compiled.target_contexts,
                    )
                for (row,) in compiler_rows:
                    self.assertEqual(
                        row.mask.action, CompanyChildRowAction.GROUP_CREATE_DEPENDENT
                    )
                    self.assertIsNone(row.mask.destination_record_id)
                    self.assertFalse(row.scalar_values)
                    with self.assertRaises(MigrationFoundationError):
                        replace(row.mask, scalar_fields=("contextual_value",))
                first, *other = receipt.children
                changed_context = replace(
                    first.projection,
                    source_schema_hash=content_hash("foreign schema"),
                )
                changed_receipt = replace(
                    receipt,
                    request=replace(
                        receipt.request,
                        contexts=(
                            changed_context,
                            *(item.projection for item in other),
                        ),
                    ),
                    children=(replace(first, projection=changed_context), *other),
                )
                changed_owner = replace(owner, destination_record_id=999)
                changed_authority = replace(
                    draft,
                    request=replace(
                        draft.request,
                        authority=replace(
                            draft.request.authority,
                            destination_read_principal_hash=content_hash(
                                "foreign principal"
                            ),
                        ),
                    ),
                )
                rehashed_child = replace(
                    receipt,
                    request=replace(
                        receipt.request, draft_hash=changed_authority.content_hash
                    ),
                )
                for changed_draft, candidate_receipt, ownership in (
                    (
                        replace(
                            draft,
                            actor=replace(
                                draft.actor, display_name="Unrelated reviewer"
                            ),
                        ),
                        receipt,
                        checked.ownership,
                    ),
                    (draft, changed_receipt, checked.ownership),
                    (changed_authority, rehashed_child, checked.ownership),
                    (
                        draft,
                        receipt,
                        replace(
                            checked.ownership, models=((dataset, (changed_owner,)),)
                        ),
                    ),
                ):
                    with self.assertRaises(MigrationFoundationError):
                        self._build(
                            fixture,
                            checked,
                            checked.review,
                            ownership,
                            changed_draft,
                            candidate_receipt,
                        )
                with self.assertRaises(OdooSourceCaptureCancelled):
                    build_company_child_masks(
                        fixture.inputs,
                        fixture.mapping,
                        checked.candidate,
                        checked.review,
                        checked.ownership,
                        checked.matches,
                        draft,
                        receipt,
                        cancellation=lambda: True,
                    )


if __name__ == "__main__":
    unittest.main()
