"""Verify full ordered existing-reference keys through ordinary transfer replay."""

from dataclasses import replace
from itertools import product
from unittest import TestCase
from unittest.mock import patch

from impodo.application.transfer_preflight_service import TransferPreflightService
from impodo.domain.mapping.contracts import ValueMapping
from impodo.domain.preparation.source import SourceRow
from impodo.domain.shared.access import LOCAL_ACTOR
from impodo.domain.shared.models import (
    BusinessReference,
    TargetRecord,
    target_record_binding_hash,
)
from impodo.domain.workspace.contracts import SourceDatasetColumn
from impodo.domain.workspace.destination_matching import DestinationMatchPlan
from impodo.domain.workspace.errors import WorkspaceError
from impodo.domain.workspace.transfer_identity_aliases import identity_alias_token
from tests.application.workspace.test_aliased_odoo_transfer import (
    AliasedTransferFixture,
)

SOURCE_KEYS = (("Shared name", "Source A"), ("Shared name", "Source B"))
TARGET_KEYS = (("Different name", "Target A"), ("Different name", "Target B"))


class CompositeAliasedTransferFixture(AliasedTransferFixture):
    """An unrelated two-component reference model with repeated first values."""

    def __init__(self, major=19, mode="REMOTE", *, scoped=False, aliases=True):
        super().__init__(major, mode, scoped=scoped)
        self.parent = replace(
            self.parent,
            columns=(
                *self.parent.columns,
                SourceDatasetColumn(2, "x_region", "region-key", "TEXT"),
            ),
        )
        self.selection = replace(self.selection, datasets=(self.child, self.parent))
        child, parent = self.schema.models
        name = replace(
            parent.fields[0],
            name="name",
            stored=True,
            searchable=True,
            company_dependent=False,
            related=False,
        )
        region = replace(name, name="x_region", label="Region")
        self.schema = replace(
            self.schema, models=(child, replace(parent, fields=(name, region)))
        )
        metadata = self.metadata.models[parent.name]
        key = replace(
            metadata.fields["name"],
            stored=True,
            searchable=True,
            company_dependent=False,
            related=False,
        )
        self.metadata = replace(
            self.metadata,
            models={
                **self.metadata.models,
                parent.name: replace(
                    metadata,
                    fields={
                        "name": key,
                        "x_region": replace(key, name="x_region", label="Region"),
                    },
                ),
            },
        )
        self.rows[self.parent.dataset_id] = tuple(
            SourceRow(ordinal, {"name": value[0], "x_region": value[1]})
            for ordinal, value in enumerate(SOURCE_KEYS, 1)
        )
        self.choices = (
            self.choices[0],
            replace(
                self.choices[1],
                additional_source_column_keys=("region-key",),
                identity_aliases=tuple(
                    ValueMapping(
                        identity_alias_token(source), identity_alias_token(target)
                    )
                    for source, target in zip(SOURCE_KEYS, TARGET_KEYS, strict=True)
                )
                if aliases
                else (),
            ),
        )
        self.targets["x.scope_parent"] = tuple(
            TargetRecord(
                "x.scope_parent", record_id, {"name": key[0], "x_region": key[1]}
            )
            for record_id, key in zip(
                (901, 902),
                TARGET_KEYS if aliases else SOURCE_KEYS,
                strict=True,
            )
        )

    def match(self, relationship_scope=None, *, allow_composite_identity_aliases=True):
        return super().match(
            relationship_scope,
            allow_composite_identity_aliases=allow_composite_identity_aliases,
        )


class CompositeAliasedTransferTests(TestCase):
    def test_existing_only_composite_aliases_bind_source_target_and_related_scope(self):
        for major, mode, scoped in product(
            (19, 20), ("LOCAL", "REMOTE"), (False, True)
        ):
            with self.subTest(major=major, mode=mode, scoped=scoped):
                fixture = CompositeAliasedTransferFixture(major, mode, scoped=scoped)
                snapshot = fixture.compile()
                self.assertTrue(fixture.report.ready)
                match = fixture.match_plan
                self.assertEqual(DestinationMatchPlan.from_json(match.to_json()), match)
                parents = tuple(
                    row for row in snapshot.rows if row.target_model == "x.scope_parent"
                )
                self.assertEqual(
                    tuple(row.source_identity for row in parents), SOURCE_KEYS
                )
                self.assertEqual(
                    tuple(row.business_identity for row in parents), TARGET_KEYS
                )
                self.assertTrue(
                    all(
                        row.disposition == "UNCHANGED" and not row.fields
                        for row in parents
                    )
                )
                children = tuple(
                    row for row in snapshot.rows if row.target_model == "x.scope_record"
                )
                for child, target, record_id in zip(
                    children, TARGET_KEYS, (901, 902), strict=True
                ):
                    if scoped:
                        self.assertEqual(
                            child.business_scope,
                            (
                                BusinessReference(
                                    "x.scope_parent",
                                    target,
                                    target_fields=("name", "x_region"),
                                ),
                            ),
                        )
                    link = next(
                        intent for intent in child.fields if intent.field == "parent_id"
                    )
                    self.assertEqual(link.value.key, target)
                    self.assertEqual(link.related_identity_fields, ("name", "x_region"))
                    self.assertEqual(
                        link.target_binding_hashes,
                        (target_record_binding_hash("x.scope_parent", record_id),),
                    )
                public = match.to_json()
                self.assertNotIn("Source A", public)
                self.assertNotIn("Target A", public)
                requests = [
                    request
                    for chunk in fixture.calls
                    for request in chunk
                    if request.model == "x.scope_parent"
                ]
                self.assertEqual(len(requests), 1)
                self.assertEqual(requests[0].fields, ("name", "x_region"))
                self.assertEqual(
                    requests[0].domain,
                    (
                        "|",
                        "&",
                        ("name", "=", TARGET_KEYS[0][0]),
                        ("x_region", "=", TARGET_KEYS[0][1]),
                        "&",
                        ("name", "=", TARGET_KEYS[1][0]),
                        ("x_region", "=", TARGET_KEYS[1][1]),
                    ),
                )

    def test_composite_aliases_do_not_repeat_source_identity_reads(self):
        for major in (19, 20):
            with self.subTest(major=major):
                fixture = CompositeAliasedTransferFixture(major)
                with patch.object(
                    fixture, "source_key_tuples", wraps=fixture.source_key_tuples
                ) as reads:
                    fixture.match()
                self.assertEqual(
                    sum(
                        call.args[1] == fixture.parent.dataset_id
                        for call in reads.call_args_list
                    ),
                    1,
                )

    def test_missing_ambiguous_or_changed_composite_keys_stop_load(self):
        for major in (19, 20):
            fixture = CompositeAliasedTransferFixture(major, "LOCAL")
            target = fixture.targets["x.scope_parent"]
            for bad in (target[:1], (*target, replace(target[0], odoo_id=944))):
                fixture.targets["x.scope_parent"] = bad
                with (
                    self.subTest(major=major, target_count=len(bad)),
                    self.assertRaisesRegex(
                        WorkspaceError, "alias must resolve to exactly one"
                    ),
                ):
                    fixture.match()
            fixture.targets["x.scope_parent"] = target
            fixture.approve()
            original = fixture.match_plan
            fixture.targets["x.scope_parent"] = (
                replace(target[0], odoo_id=944),
                target[1],
            )
            fresh = fixture.match()
            report = TransferPreflightService().build(
                fixture.approved,
                fixture.package,
                fixture.approval,
                original,
                fresh,
                recorded_by=LOCAL_ACTOR.identity,
            )
            self.assertFalse(report.ready)

    def test_group_default_and_unqualified_numeric_components_stop_before_remote_reads(
        self,
    ):
        for major in (19, 20):
            fixture = CompositeAliasedTransferFixture(major)
            with (
                self.subTest(major=major),
                patch.object(
                    fixture, "reader", side_effect=AssertionError("No remote read")
                ),
            ):
                with self.assertRaisesRegex(WorkspaceError, "ordinary or saved"):
                    fixture.match(allow_composite_identity_aliases=False)
                child, parent = fixture.schema.models
                fixture.schema = replace(
                    fixture.schema,
                    models=(
                        child,
                        replace(
                            parent,
                            fields=tuple(
                                replace(field, type="integer")
                                if field.name == "x_region"
                                else field
                                for field in parent.fields
                            ),
                        ),
                    ),
                )
                with self.assertRaisesRegex(WorkspaceError, "text or selection"):
                    fixture.match()

    def test_changed_target_component_metadata_is_not_accepted(self):
        fixture = CompositeAliasedTransferFixture(20)
        model = fixture.metadata.models["x.scope_parent"]
        fixture.metadata = replace(
            fixture.metadata,
            models={
                **fixture.metadata.models,
                "x.scope_parent": replace(
                    model,
                    fields={
                        **model.fields,
                        "x_region": replace(model.fields["x_region"], searchable=False),
                    },
                ),
            },
        )
        with self.assertRaisesRegex(WorkspaceError, "capabilities changed"):
            fixture.match()
