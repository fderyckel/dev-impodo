"""Verify the same portable hierarchy contract for standard and custom models."""

from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import UTC, datetime

from impodo.domain.hierarchy import MAX_PARENT_DEPTH
from impodo.domain.odoo_provenance import OdooOriginBatch, OdooRelationshipOriginColumn
from impodo.domain.serialization import canonical_json
from impodo.domain.shared.models import (
    BusinessReference,
    FieldMetadata,
    TargetRecord,
    portable_value,
)
from impodo.domain.workspace.hierarchical_transfer_identity import (
    HierarchyIdentitySpec,
    HierarchyTransferIdentityError,
    captured_hierarchy_references,
    hierarchy_identity_schema_problem,
    hierarchy_identity_token,
    hierarchy_record_references,
    is_hierarchical_identity_scope,
)

NATIVE = HierarchyIdentitySpec(
    "product.category",
    ("name",),
    ("parent_id", "company_id"),
    ("product.category", "res.company"),
)
CUSTOM = HierarchyIdentitySpec(
    "x.organizational_node",
    ("x_title", "x_sequence"),
    ("x_ancestor_id", "x_region_id"),
    ("x.organizational_node", "x.region"),
)
SELF = HierarchyIdentitySpec(
    "x.folder",
    ("x_code",),
    ("x_container_id",),
    ("x.folder",),
)


def _origin(
    spec,
    ordinal,
    ids,
    parents,
    external=None,
    *,
    omit_external=False,
    omit_parent=False,
):
    links = []
    if not omit_parent:
        links.append(
            OdooRelationshipOriginColumn(
                spec.scope_fields[0], "many2one", spec.model, parents
            )
        )
    if len(spec.scope_fields) == 2 and not omit_external:
        links.append(
            OdooRelationshipOriginColumn(
                spec.scope_fields[1],
                "many2one",
                spec.scope_models[1],
                external if external is not None else ((),) * len(ids),
            )
        )
    return OdooOriginBatch(
        ordinal,
        ids,
        (datetime.now(UTC),) * len(ids),
        tuple(sorted(links, key=lambda item: item.field_name)),
    )


def _target(spec, identifier, key, parent=False, external=False):
    values = dict(zip(spec.key_fields, key, strict=True))
    values[spec.scope_fields[0]] = parent
    if len(spec.scope_fields) == 2:
        values[spec.scope_fields[1]] = external
    return TargetRecord(spec.model, identifier, values)


def _fields(spec):
    return {
        **{
            field: FieldMetadata(
                field,
                "char",
                stored=True,
                searchable=True,
                exportable=True,
                company_dependent=False,
            )
            for field in spec.key_fields
        },
        **{
            field: FieldMetadata(
                field,
                "many2one",
                relation=model,
                stored=True,
                searchable=True,
                exportable=True,
                company_dependent=False,
            )
            for field, model in zip(spec.scope_fields, spec.scope_models, strict=True)
        },
    }


class HierarchicalTransferIdentityTests(unittest.TestCase):
    def test_structural_scope_has_no_model_name_or_field_name_convention(self):
        for spec in (NATIVE, CUSTOM, SELF):
            ids = ("self", "support") if len(spec.scope_fields) == 2 else ("self",)
            values = {
                "key_fields": spec.key_fields,
                "scope_fields": spec.scope_fields,
                "scope_dataset_ids": ids,
                "dataset_id": "self",
            }
            with self.subTest(spec=spec):
                self.assertTrue(is_hierarchical_identity_scope(**values))
                for changed in (
                    {"key_fields": ("id",)},
                    {"key_fields": (spec.key_fields[0], spec.key_fields[0])},
                    {"scope_fields": (spec.key_fields[0],)},
                    {"scope_dataset_ids": ("other", *ids[1:])},
                    {"scope_dataset_ids": ("self", "self")},
                    {"scope_dataset_ids": ("self", " ")},
                    {"scope_fields": ()},
                ):
                    self.assertFalse(
                        is_hierarchical_identity_scope(**(values | changed))
                    )
        for models in (("x.other",), ("x.folder", "x.folder"), ()):
            with self.assertRaises(HierarchyTransferIdentityError):
                replace(SELF, scope_models=models)

    def test_exact_native_single_key_token_keeps_prior_portable_shape(self):
        refs = captured_hierarchy_references(
            NATIVE,
            key_rows=((" Root / literal ",), ("Leaf",)),
            origins=(_origin(NATIVE, 1, (12, 19), ((), (12,))),),
        )
        root = BusinessReference(
            NATIVE.model,
            (" Root / literal ",),
            (None, None),
            NATIVE.key_fields,
            NATIVE.scope_fields,
        )
        leaf = BusinessReference(
            NATIVE.model,
            ("Leaf",),
            (root, None),
            NATIVE.key_fields,
            NATIVE.scope_fields,
        )
        self.assertEqual(refs, (root, leaf))
        self.assertEqual(
            hierarchy_identity_token(NATIVE, root),
            canonical_json(
                {
                    "identity": " Root / literal ",
                    "scope": (None, None),
                }
            ),
        )
        self.assertEqual(
            hierarchy_identity_token(NATIVE, leaf),
            canonical_json(
                {
                    "identity": "Leaf",
                    "scope": portable_value((root, None)),
                }
            ),
        )

    def test_custom_compound_key_hierarchy_preserves_literal_values_and_source_order(
        self,
    ):
        key_rows = (
            (" Leaf / name ", 0),
            ("Other root", -2),
            ("Root", 7),
            ("Middle", 4),
        )
        actual = captured_hierarchy_references(
            CUSTOM,
            key_rows=key_rows,
            origins=(
                _origin(CUSTOM, 3, (31, 45), ((), (31,))),
                _origin(CUSTOM, 1, (12, 16), ((45,), ())),
            ),
        )
        root = BusinessReference(
            CUSTOM.model,
            ("Root", 7),
            (None, None),
            CUSTOM.key_fields,
            CUSTOM.scope_fields,
        )
        middle = BusinessReference(
            CUSTOM.model,
            ("Middle", 4),
            (root, None),
            CUSTOM.key_fields,
            CUSTOM.scope_fields,
        )
        self.assertEqual(actual[0].key, (" Leaf / name ", 0))
        self.assertEqual(actual[0].scope, (middle, None))
        self.assertEqual(actual[3], middle)
        target = hierarchy_record_references(
            CUSTOM,
            (
                _target(CUSTOM, 904, ("Middle", 4), [903, "irrelevant display label"]),
                _target(CUSTOM, 903, ("Root", 7), None),
                _target(CUSTOM, 901, (" Leaf / name ", 0), 904),
                _target(CUSTOM, 902, ("Other root", -2)),
            ),
        )
        self.assertEqual(tuple(target[item] for item in (901, 902, 903, 904)), actual)
        self.assertEqual(
            hierarchy_identity_token(CUSTOM, actual[0]),
            canonical_json(
                {
                    "identity": (" Leaf / name ", 0),
                    "scope": portable_value((middle, None)),
                }
            ),
        )
        changed = replace(actual[0], key=(" Leaf / name ", "0"))
        self.assertNotEqual(
            hierarchy_identity_token(CUSTOM, actual[0]),
            hierarchy_identity_token(CUSTOM, changed),
        )

    def test_single_self_scope_allows_roots_and_equal_keys_beneath_distinct_parents(
        self,
    ):
        valid = captured_hierarchy_references(
            SELF,
            key_rows=(("A",), ("B",), ("Same",), ("Same",), (" Same ",)),
            origins=(_origin(SELF, 1, (1, 2, 3, 4, 5), ((), (), (1,), (2,), (1,))),),
        )
        self.assertEqual(valid[0].scope, (None,))
        self.assertNotEqual(
            hierarchy_identity_token(SELF, valid[2]),
            hierarchy_identity_token(SELF, valid[3]),
        )
        self.assertNotEqual(
            hierarchy_identity_token(SELF, valid[2]),
            hierarchy_identity_token(SELF, valid[4]),
        )
        with self.assertRaisesRegex(HierarchyTransferIdentityError, "duplicate"):
            captured_hierarchy_references(
                SELF,
                key_rows=(("A",), ("Same",), ("Same",)),
                origins=(_origin(SELF, 1, (1, 2, 3), ((), (1,), (1,))),),
            )
        targets = hierarchy_record_references(
            SELF,
            (
                _target(SELF, 1, ("A",)),
                _target(SELF, 2, ("Same",), 1),
                _target(SELF, 3, ("Same",), 1),
            ),
        )
        self.assertEqual(len(targets), 3)
        self.assertEqual(targets[2], targets[3])

    def test_external_scope_must_be_explicitly_blank_not_absent(self):
        for spec, key in ((NATIVE, ("A",)), (CUSTOM, ("A", 1))):
            for batch, reason in (
                (
                    _origin(spec, 1, (1,), ((),), omit_external=True),
                    spec.scope_fields[1],
                ),
                (_origin(spec, 1, (1,), ((),), ((8,),)), "populated"),
                (_origin(spec, 1, (1,), ((),), omit_parent=True), spec.scope_fields[0]),
            ):
                with (
                    self.subTest(spec=spec, reason=reason),
                    self.assertRaisesRegex(HierarchyTransferIdentityError, reason),
                ):
                    captured_hierarchy_references(
                        spec, key_rows=(key,), origins=(batch,)
                    )

    def test_complete_source_requires_all_ordinals_keys_and_unique_origins(self):
        cases = (
            ((("A",),), (_origin(SELF, 2, (1,), ((),)),)),
            ((("A",), ("B",)), (_origin(SELF, 1, (1,), ((),)),)),
            (
                (("A",), ("B",)),
                (_origin(SELF, 1, (1,), ((),)), _origin(SELF, 2, (1,), ((),))),
            ),
            ((), (_origin(SELF, 1, (1,), ((),)),)),
            (((None,),), (_origin(SELF, 1, (1,), ((),)),)),
            (((False,),), (_origin(SELF, 1, (1,), ((),)),)),
            (((1.5,),), (_origin(SELF, 1, (1,), ((),)),)),
            (((" ",),), (_origin(SELF, 1, (1,), ((),)),)),
        )
        for keys, origins in cases:
            with (
                self.subTest(keys=keys),
                self.assertRaises(HierarchyTransferIdentityError),
            ):
                captured_hierarchy_references(SELF, key_rows=keys, origins=origins)
        self.assertEqual(
            captured_hierarchy_references(SELF, key_rows=(), origins=()), ()
        )

    def test_source_and_target_reject_missing_ancestors_cycles_and_excess_depth(self):
        cases = [(((7,),), "missing"), (((1,),), "cycle"), (((2,), (1,)), "cycle")]
        ids = tuple(range(1, MAX_PARENT_DEPTH + 2))
        cases.append((((), *((value,) for value in ids[:-1])), "depth"))
        for parents, reason in cases:
            ids = tuple(range(1, len(parents) + 1))
            keys = tuple((f"Node {i}",) for i in ids)
            with self.subTest(reason=reason):
                with self.assertRaisesRegex(HierarchyTransferIdentityError, reason):
                    captured_hierarchy_references(
                        SELF, key_rows=keys, origins=(_origin(SELF, 1, ids, parents),)
                    )
                with self.assertRaisesRegex(HierarchyTransferIdentityError, reason):
                    hierarchy_record_references(
                        SELF,
                        tuple(
                            _target(
                                SELF, identifier, key, parent[0] if parent else False
                            )
                            for identifier, key, parent in zip(
                                ids, keys, parents, strict=True
                            )
                        ),
                    )

    def test_target_rejects_missing_owned_malformed_or_duplicate_records(self):
        valid = _target(CUSTOM, 1, ("A", 1))
        cases = (
            (
                replace(
                    valid,
                    values={
                        name: value
                        for name, value in valid.values.items()
                        if name != "x_region_id"
                    },
                ),
            ),
            (_target(CUSTOM, 1, ("A", 1), external=[8, "Region"]),),
            (_target(CUSTOM, 1, ("A", 1), external=0),),
            (_target(CUSTOM, 1, ("A", 1), parent=[]),),
            (_target(CUSTOM, 1, ("A", 1), parent=True),),
            (_target(CUSTOM, 1, ("A", 1), parent=[7, None]),),
            (valid, valid),
        )
        for records in cases:
            with (
                self.subTest(records=records),
                self.assertRaises(HierarchyTransferIdentityError),
            ):
                hierarchy_record_references(CUSTOM, records)

    def test_metadata_requires_exact_stored_searchable_scope_for_arbitrary_fields(self):
        fields = _fields(CUSTOM)
        fields["x_sequence"] = replace(fields["x_sequence"], type="integer")
        for key_type in ("char", "text", "selection"):
            with self.subTest(key_type=key_type):
                fields["x_title"] = replace(fields["x_title"], type=key_type)
                self.assertIsNone(hierarchy_identity_schema_problem(CUSTOM, fields))
        for invalid in (
            replace(fields["x_title"], company_dependent=True),
            replace(fields["x_title"], stored=False),
            replace(fields["x_title"], searchable=None),
            replace(fields["x_title"], type="float"),
            replace(fields["x_ancestor_id"], relation="x.other"),
            replace(fields["x_ancestor_id"], required=True),
            replace(fields["x_region_id"], exportable=False),
        ):
            self.assertIsNotNone(
                hierarchy_identity_schema_problem(
                    CUSTOM, fields | {invalid.name: invalid}
                )
            )
        target_fields = fields | {
            "x_title": replace(fields["x_title"], exportable=None)
        }
        self.assertIsNone(
            hierarchy_identity_schema_problem(
                CUSTOM, target_fields, require_exportable=False
            )
        )
        self.assertIsNotNone(hierarchy_identity_schema_problem(CUSTOM, target_fields))
