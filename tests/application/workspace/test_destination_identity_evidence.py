"""Shared protected identity decisions without changing ordinary match plans."""

from __future__ import annotations

import unittest
from collections import Counter
from dataclasses import replace
from itertools import product
from unittest.mock import Mock, patch

from impodo.application.destination_matching_service import (
    DestinationMatchingService,
    DestinationMatchKeyChoice,
)
from impodo.domain.odoo.contracts import RecordSnapshot
from impodo.domain.odoo_provenance import OdooOriginBatch, OdooRelationshipOriginColumn
from impodo.domain.shared.models import TargetRecord
from impodo.domain.workspace.destination_identity_evidence import (
    DestinationIdentityRowEvidence,
    protected_matching_origins_hash,
)
from impodo.domain.workspace.destination_identity_evidence import (
    DestinationIdentityStatus as Status,
)
from impodo.domain.workspace.errors import WorkspaceError
from tests.application.workspace import (
    test_aliased_saved_odoo_transfer as aliases,
)
from tests.application.workspace import test_category_transfer_execution as hierarchy
from tests.application.workspace import test_destination_matching as matching
from tests.application.workspace import test_scoped_odoo_transfer as scoped
from tests.application.workspace import test_scoped_saved_odoo_transfer as saved


class ScalarFixture:
    """A single, unrelated custom record type with an exact scalar key."""

    def __init__(self, major, mode, rows):
        base = scoped.ScopedTransferFixture(major, mode)
        self.workspace = base.workspace
        self.dataset = replace(base.child, row_count=len(rows))
        self.selection = replace(base.selection, datasets=(self.dataset,))
        self.schema = replace(
            base.schema,
            models=(
                replace(base.schema.models[0], fields=base.schema.models[0].fields[:2]),
            ),
        )
        self.model = "x.scope_record"
        self.metadata = replace(
            base.metadata, models={self.model: base.metadata.models[self.model]}
        )
        self.identity = replace(base.identity, readable_models=(self.model,))
        self.choices = (
            DestinationMatchKeyChoice(
                self.dataset.dataset_id,
                "product-code",
                destination_handling="reuse_only",
            ),
        )
        counts = Counter(row for row in rows if row)
        self.source = matching._SourceValues(
            {
                (self.dataset.dataset_id, "product-code"): tuple(
                    {"value": key, "count": count} for key, count in counts.items()
                )
            },
            {
                (self.dataset.dataset_id, ("product-code",)): tuple(
                    (row,) for row in rows
                )
            },
        )
        self.targets = ()
        self.requests = []
        self.local_active = False
        self.local_phases = 0
        self.complete = True

    def reader(self, _workspace, _key, _metadata_requests, record_requests):
        if self.local_active:
            raise AssertionError("Remote read inside retained local operation")
        self.requests.append(record_requests)
        return self.metadata, RecordSnapshot(
            self.metadata.fingerprint,
            {self.model: self.targets},
            {request.model: request.fields for request in record_requests},
            complete=self.complete,
        )

    def local_operation(self, operation):
        self.local_phases += 1
        self.local_active = True
        try:
            return operation()
        finally:
            self.local_active = False

    def match(self, **kwargs):
        return DestinationMatchingService(
            self.source,
            local_operation=self.local_operation,
        ).check(
            self.workspace,
            self.selection,
            self.schema,
            self.choices,
            api_key="fictional",
            credential_binding_hash=matching.BINDING_HASH,
            read_identity=self.identity,
            reader=self.reader,
            recorded_by="Data manager",
            **kwargs,
        )

    def target(self, identifier, key):
        return TargetRecord(self.model, identifier, {"default_code": key})


class DestinationIdentityEvidenceTests(unittest.TestCase):
    def test_all_statuses_keep_the_context_row_order_and_only_unique_id(self):
        for major, mode in product((19, 20), ("LOCAL", "REMOTE")):
            with self.subTest(major=major, mode=mode):
                fixture = ScalarFixture(
                    major,
                    mode,
                    (
                        "duplicate",
                        "unique",
                        "duplicate",
                        None,
                        "missing",
                        "ambiguous",
                        None,
                    ),
                )
                fixture.targets = (
                    fixture.target(991, "duplicate"),
                    fixture.target(992, "unique"),
                    fixture.target(993, "ambiguous"),
                    fixture.target(994, "ambiguous"),
                )
                observed = []
                plan = fixture.match(
                    identity_evidence_sink=observed.append,
                    excluded_source_rows={fixture.dataset.dataset_id: (7,)},
                )
                self.assertEqual(len(observed), 1)
                evidence = observed[0]
                self.assertEqual(evidence.plan_hash, plan.content_hash)
                self.assertEqual(
                    evidence.destination_binding_hash,
                    fixture.workspace.destination_database_binding.content_hash,
                )
                self.assertEqual(
                    evidence.models[0].dataset_id, fixture.dataset.dataset_id
                )
                self.assertEqual(
                    tuple(
                        (row.source_row_number, row.status, row.target_id)
                        for row in evidence.models[0].rows
                    ),
                    (
                        (1, Status.SOURCE_DUPLICATE, None),
                        (2, Status.TARGET_UNIQUE, 992),
                        (3, Status.SOURCE_DUPLICATE, None),
                        (4, Status.SOURCE_BLANK, None),
                        (5, Status.TARGET_MISSING, None),
                        (6, Status.TARGET_AMBIGUOUS, None),
                        (7, Status.OMITTED, None),
                    ),
                )
                self.assertEqual(evidence.models[0].rows[3].source_token, "")
                self.assertEqual(evidence.models[0].rows[6].source_token, "")
                for payload in (
                    repr(evidence),
                    repr(evidence.models[0].rows),
                    plan.to_json(),
                ):
                    self.assertNotIn('"duplicate"', payload)
                    self.assertNotIn("'duplicate'", payload)
                    self.assertNotIn("source_token", payload)
                    self.assertNotIn("target_id", payload)
                self.assertNotIn("992", repr(evidence.models[0].rows))
                self.assertEqual(len(fixture.requests), 1)
                self.assertEqual(fixture.local_phases, 2)

    def test_ordinary_path_does_not_enumerate_rows_or_change_requests_and_plan(self):
        fixture = ScalarFixture(20, "REMOTE", ("first", "second"))
        fixture.targets = (
            fixture.target(1001, "first"),
            fixture.target(1002, "second"),
        )
        with patch.object(
            fixture.source,
            "source_key_tuples",
            side_effect=AssertionError("Unexpected ordinary row enumeration"),
        ) as reader:
            ordinary = fixture.match()
            reader.assert_not_called()
        ordinary_calls = tuple(fixture.requests)
        ordinary_local = fixture.local_phases
        fixture.requests.clear()
        fixture.local_phases = 0
        observed = []
        original = fixture.source.source_key_tuples

        def read_rows(*args):
            self.assertTrue(fixture.local_active)
            return original(*args)

        def observe(evidence):
            self.assertFalse(fixture.local_active)
            observed.append(evidence)

        with (
            patch.object(
                fixture.source, "source_key_tuples", side_effect=read_rows
            ) as reader,
            patch.object(
                fixture.source,
                "source_identity_counts",
                side_effect=AssertionError("Unexpected second source scan"),
            ) as counts,
        ):
            reviewed = fixture.match(identity_evidence_sink=observe)
            reader.assert_called_once()
            counts.assert_not_called()
        self.assertEqual(tuple(fixture.requests), ordinary_calls)
        self.assertEqual(fixture.local_phases, ordinary_local)
        self.assertEqual(replace(reviewed, recorded_at=ordinary.recorded_at), ordinary)
        self.assertEqual(observed[0].plan_hash, reviewed.content_hash)

    def test_truncation_never_returns_selected_or_missing_target(self):
        fixture = ScalarFixture(19, "LOCAL", ("unique", "ambiguous", "missing"))
        fixture.targets = (
            fixture.target(1001, "unique"),
            fixture.target(1002, "ambiguous"),
            fixture.target(1003, "ambiguous"),
        )
        sink = Mock()
        with patch(
            "impodo.application.destination_matching_service.DESTINATION_MATCH_RECORD_LIMIT",
            3,
        ):
            plan = fixture.match(identity_evidence_sink=sink)
        self.assertTrue(plan.model_matches[0].destination_limit_reached)
        rows = sink.call_args.args[0].models[0].rows
        self.assertEqual(
            tuple((row.status, row.target_id) for row in rows),
            ((Status.TARGET_UNRESOLVED, None),) * 3,
        )

    def test_claimed_complete_read_without_complete_key_fields_is_unresolved(self):
        fixture = ScalarFixture(20, "REMOTE", ("unique", "missing"))
        fixture.targets = (fixture.target(1001, "unique"),)
        sink = Mock()
        original = fixture.reader

        def incomplete(*args):
            metadata, records = original(*args)
            return metadata, replace(records, requested_fields={fixture.model: ()})

        with patch.object(fixture, "reader", side_effect=incomplete):
            plan = fixture.match(identity_evidence_sink=sink)
        self.assertFalse(plan.model_matches[0].destination_limit_reached)
        rows = sink.call_args.args[0].models[0].rows
        self.assertEqual(
            tuple((row.status, row.target_id) for row in rows),
            ((Status.TARGET_UNRESOLVED, None),) * 2,
        )

    def test_incomplete_or_different_source_or_consumer_failure_emits_no_evidence(self):
        fixture = ScalarFixture(19, "REMOTE", ("source-key",))
        fixture.targets = (fixture.target(1001, "source-key"),)
        sink = Mock()
        fixture.complete = False
        with self.assertRaises(WorkspaceError):
            fixture.match(identity_evidence_sink=sink)
        fixture.complete = True
        for malformed_rows in ((), (("source-key", "extra-key"),)):
            with (
                patch.object(
                    fixture.source, "source_key_tuples", return_value=malformed_rows
                ),
                self.assertRaisesRegex(WorkspaceError, "frozen matching rows"),
            ):
                fixture.match(identity_evidence_sink=sink)
        failed = Mock(side_effect=RuntimeError("Candidate discarded"))
        with self.assertRaisesRegex(RuntimeError, "Candidate discarded"):
            fixture.match(identity_evidence_sink=sink, record_snapshot_sink=failed)
        sink.assert_not_called()

    def test_scoped_rows_and_parent_aliases_use_shared_source_tokens_both_majors(self):
        for major, mode in product((19, 20), ("LOCAL", "REMOTE")):
            with self.subTest(major=major, mode=mode):
                fixture = aliases._fixture(major, mode)
                plans = saved._plans(fixture)
                ordinary = saved._match(fixture, plans)
                requests = tuple(fixture.calls)
                fixture.calls.clear()
                observed = []
                reviewed = DestinationMatchingService(fixture).check(
                    fixture.workspace,
                    fixture.selection,
                    fixture.schema,
                    fixture.choices,
                    api_key="fixture-key",
                    credential_binding_hash=matching.BINDING_HASH,
                    read_identity=fixture.identity,
                    reader=fixture.reader,
                    recorded_by="Data manager",
                    source_origins=fixture.origins,
                    restore_plans=plans,
                    identity_evidence_sink=observed.append,
                )
                self.assertEqual(tuple(fixture.calls), requests)
                self.assertEqual(reviewed.model_matches, ordinary.model_matches)
                self.assertEqual(
                    observed[0].source_origins_hash,
                    protected_matching_origins_hash(fixture.origins),
                )
                self.assertIsNone(observed[0].relationship_scope_hash)
                models = {model.model: model for model in observed[0].models}
                parents = models["x.scope_parent"].rows
                children = models["x.scope_record"].rows
                self.assertEqual(
                    tuple((row.source_token, row.target_id) for row in parents),
                    (("Parent A", 901), ("Parent B", 902)),
                )
                self.assertEqual(
                    tuple((row.status, row.target_id) for row in children),
                    ((Status.TARGET_UNIQUE, 1001), (Status.TARGET_MISSING, None)),
                )
                self.assertNotEqual(children[0].source_token, children[1].source_token)
                self.assertNotIn("Renamed", children[0].source_token)

    def test_compound_hierarchy_tokens_are_prepared_once_and_preserve_empty_model(self):
        for major in (19, 20):
            with self.subTest(major=major):
                fixture = hierarchy._CustomHierarchyFixture(major, optional_scope=True)
                fixture.source_values.rows[
                    (fixture.product.dataset_id, ("document-code",))
                ] = (("P001",),)
                observed = []
                plan = fixture.check(identity_evidence_sink=observed.append)
                by_model = {model.model: model.rows for model in observed[0].models}
                self.assertEqual(observed[0].plan_hash, plan.content_hash)
                self.assertEqual(
                    tuple(row.target_id for row in by_model["x.node"]),
                    tuple(range(50, 55)),
                )
                self.assertEqual(
                    len({row.source_token for row in by_model["x.node"]}), 5
                )
                self.assertEqual(by_model["x.region"], ())
                self.assertEqual(
                    by_model["x.document"][0].status, Status.TARGET_MISSING
                )

    def test_protected_row_contract_disallows_unproven_target_and_hides_values(self):
        with self.assertRaises(ValueError):
            DestinationIdentityRowEvidence(1, Status.TARGET_MISSING, "fictional", 101)
        with self.assertRaises(ValueError):
            DestinationIdentityRowEvidence(1, Status.TARGET_UNIQUE, "fictional", None)
        with self.assertRaises(ValueError):
            DestinationIdentityRowEvidence(1, Status.OMITTED, "fictional", None)
        row = DestinationIdentityRowEvidence(1, Status.TARGET_UNIQUE, "fictional", 101)
        self.assertNotIn("fictional", repr(row))
        self.assertNotIn("101", repr(row))

    def test_origin_digest_binds_exact_columns_and_empty_dataset_coverage(self):
        relation = OdooRelationshipOriginColumn(
            "x_parent_id", "many2one", "x.parent", ((44,), ())
        )
        page = OdooOriginBatch(1, (101, 102), (None, None), (relation,))
        digest = protected_matching_origins_hash({"child": (page,), "empty": ()})
        self.assertEqual(
            digest, protected_matching_origins_hash({"empty": (), "child": (page,)})
        )
        changed = replace(page, relationships=(replace(relation, values=((45,), ())),))
        self.assertNotEqual(
            digest, protected_matching_origins_hash({"child": (changed,), "empty": ()})
        )
        self.assertNotEqual(digest, protected_matching_origins_hash({"child": (page,)}))
        self.assertNotEqual(
            digest,
            protected_matching_origins_hash(
                {"child": (replace(page, odoo_ids=(103, 104)),), "empty": ()}
            ),
        )
