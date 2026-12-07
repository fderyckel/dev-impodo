"""Verify model-neutral protected group views and context-local source rows."""

from __future__ import annotations

import unittest
from dataclasses import FrozenInstanceError, replace
from datetime import UTC, date, datetime
from uuid import uuid4

from impodo.domain.odoo.company import (
    OdooCompanySelection,
    odoo_company_context_hash,
)
from impodo.domain.odoo.company_capture_manifest import (
    CompanyCapturePageReference,
    CompanyCaptureSchemaReference,
    OdooCompanyCaptureManifest,
)
from impodo.domain.odoo.company_scoped_capture import (
    OdooCapturedCompanyRecord,
    OdooCompanyCaptureSelection,
    OdooCompanyObservation,
    company_capture_contexts,
)
from impodo.domain.odoo.company_source_projection import (
    CompanyLogicalRecord,
    CompanyProjectionModel,
)
from impodo.domain.odoo.company_transfer import (
    OdooCompanyHierarchyEntry,
    OdooCompanyTransferAccess,
    OdooVerifiedCompanyChoice,
)
from impodo.domain.odoo.source_company_scope import OdooSourceCompanyScope
from impodo.domain.odoo_capture import odoo_column_stable_key
from impodo.domain.project.foundation import MigrationFoundationError
from impodo.domain.serialization import content_hash
from impodo.domain.shared.models import OdooReadIdentity, ProtectedOdooReadContext

_STAMP = datetime(2026, 10, 1, 10, tzinfo=UTC)


def _scope(major, selected_ids=(7, 3, 9)):
    target = content_hash("fictional-target")
    entries = (
        OdooCompanyHierarchyEntry(OdooCompanySelection(target, 3, "North"), None, 3),
        OdooCompanyHierarchyEntry(OdooCompanySelection(target, 7, "South"), None, 7),
        OdooCompanyHierarchyEntry(OdooCompanySelection(target, 9, "Branch"), 3, 3),
    )

    def access(ids):
        return OdooCompanyTransferAccess(
            major,
            OdooReadIdentity(
                target,
                content_hash("fictional-principal"),
                content_hash("fictional-permission"),
                odoo_company_context_hash(ids[0], ids),
                ("res.company",),
                _STAMP.isoformat(),
            ),
            ProtectedOdooReadContext(ids[0], ids),
            tuple(entry for entry in entries if entry.company.company_id in ids),
        )

    return OdooSourceCompanyScope(
        str(uuid4()),
        str(uuid4()),
        content_hash("fictional-generation"),
        OdooVerifiedCompanyChoice(
            content_hash("fictional-database"), access((7, 3, 9)), access(selected_ids)
        ),
    )


def _binding(scope, model, scalars, relationships, membership, records):
    """Build the value-free shape of already verified fixture evidence."""
    contexts = company_capture_contexts(scope)
    counts = (len(records),) + tuple(
        sum(
            observation.company_id == context.primary_company_id
            for record in records
            for observation in record.observations
        )
        for context in contexts[1:]
    )
    protected_count = len(records) + sum(len(record.observations) for record in records)
    plan_hash = content_hash("fictional-plan")
    scoped = tuple(name for name, _, value_scope in scalars if value_scope != "SHARED")
    relationship_names = tuple(name for name, _, _, _ in relationships)
    manifest = OdooCompanyCaptureManifest(
        publication_id=str(uuid4()),
        project_id=scope.project_id,
        data_version_id=scope.data_version_id,
        dataset_id="fictional-dataset",
        model=model,
        odoo_major=scope.choice.selected.odoo_major,
        scope_hash=scope.content_hash,
        plan_hash=plan_hash,
        plan_revision=1,
        set_plan_hashes=(plan_hash,),
        context_hashes=tuple(
            odoo_company_context_hash(
                context.primary_company_id, context.allowed_company_ids
            )
            for context in contexts
        ),
        context_row_counts=counts,
        context_digests=tuple(content_hash(index) for index in range(len(contexts))),
        context_high_water_hash=content_hash("fictional-high-water"),
        reviewed_selection=OdooCompanyCaptureSelection(
            model,
            tuple(name for name, _, _ in scalars),
            relationship_names,
            membership_field=membership,
            no_direct_membership=membership is None,
        ),
        scoped_fields=scoped,
        relationship_fields=relationship_names,
        scalar_rules=scalars,
        relationship_rules=relationships,
        membership_field=membership,
        snapshot_hash=content_hash("fictional-snapshot"),
        snapshot_artifact_hash=content_hash("fictional-snapshot-artifact"),
        schema=CompanyCaptureSchemaReference(
            content_hash("fictional-logical-schema"),
            content_hash("fictional-schema-artifact"),
            100,
        ),
        pages=(
            CompanyCapturePageReference(
                content_hash("fictional-logical-page"),
                content_hash("fictional-page-artifact"),
                protected_count,
                100,
            ),
        )
        if protected_count
        else (),
        internal_anchor=len(scoped) == len(scalars),
    )
    return CompanyProjectionModel(
        manifest,
        scope,
        content_hash("fictional-package"),
        content_hash("fictional-acceptance"),
    )


class CompanySourceProjectionTests(unittest.TestCase):
    def test_account_origin_membership_visibility_and_blank_are_distinct(self):
        for major in (19, 20):
            with self.subTest(major=major):
                # Primary South, then North, then its branch: observed order
                # intentionally differs from numeric company-ID ordering.
                records = (
                    OdooCapturedCompanyRecord(
                        9012345,
                        _STAMP,
                        (("active", True), ("name", "Private North expenses")),
                        (("company_ids", (3, 99)),),
                        (
                            OdooCompanyObservation(
                                3, (("code", "600100"),), (("company_ids", (3, 99)),)
                            ),
                            OdooCompanyObservation(
                                9, (("code", "600100"),), (("company_ids", (3,)),)
                            ),
                        ),
                    ),
                    OdooCapturedCompanyRecord(
                        9012346,
                        _STAMP,
                        (("active", False), ("name", "Private South expenses")),
                        (("company_ids", (7,)),),
                        (
                            OdooCompanyObservation(
                                7, (("code", None),), (("company_ids", (7,)),)
                            ),
                        ),
                    ),
                )
                model = _binding(
                    _scope(major),
                    "account.account",
                    (
                        ("active", "boolean", "SHARED"),
                        ("code", "char", "ROOT_COMPANY"),
                        ("name", "char", "SHARED"),
                    ),
                    (("company_ids", "many2many", "res.company", None),),
                    "company_ids",
                    records,
                )
                south, north, branch = model.contexts
                self.assertEqual(
                    [item.company_id for item in model.contexts], [7, 3, 9]
                )
                self.assertEqual(
                    [item.root_company_id for item in model.contexts], [7, 3, 3]
                )
                self.assertEqual(
                    [item.source_name for item in model.columns],
                    ["active", "code", "name"],
                )
                self.assertEqual(
                    [item.stable_key for item in model.columns],
                    [
                        odoo_column_stable_key("account.account", item)
                        for item in ("active", "code", "name")
                    ],
                )
                first = CompanyLogicalRecord(model, 1, records[0])
                second = CompanyLogicalRecord(model, 2, records[1])
                self.assertEqual(first.direct_membership, (3, 99))
                self.assertEqual(
                    first.visible_contexts, (north.context_hash, branch.context_hash)
                )
                self.assertIsNone(first.context_record(south.context_hash))
                self.assertEqual(
                    tuple(view.context for view in first.visible_records()),
                    (north, branch),
                )
                north_view, branch_view = tuple(first.visible_records())
                self.assertEqual(north_view.relationships, (("company_ids", (3, 99)),))
                self.assertEqual(branch_view.relationships, (("company_ids", (3,)),))
                self.assertEqual(
                    north_view.to_source_row(1), branch_view.to_source_row(1)
                )
                self.assertIs(north_view.origin, branch_view.origin)
                self.assertIs(north_view.model, model)
                self.assertEqual(north_view.origin.record_id, 9012345)
                self.assertEqual(north_view.origin.row_ordinal, 1)
                self.assertEqual(north_view.origin.write_date, _STAMP)
                south_view = second.context_record(south.context_hash)
                self.assertIsNotNone(south_view)
                row = south_view.to_source_row(1)
                self.assertEqual(row.number, 1)
                self.assertEqual(south_view.origin.row_ordinal, 2)
                self.assertEqual(
                    row.values,
                    {"active": False, "code": None, "name": "Private South expenses"},
                )
                self.assertNotIn("company_ids", row.values)
                self.assertNotIn("id", row.values)
                row.values["code"] = "modified"
                self.assertIsNone(south_view.to_source_row(1).values["code"])
                with self.assertRaises(FrozenInstanceError):
                    first.origin.record_id = 5
                with self.assertRaises(MigrationFoundationError):
                    south_view.to_source_row(0)
                with self.assertRaisesRegex(
                    MigrationFoundationError, "accepted selection"
                ):
                    first.context_record(model.manifest.context_hashes[0])
                for protected in (
                    model,
                    first,
                    first.origin,
                    north,
                    north_view,
                    records[0],
                ):
                    self.assertNotIn("Private North expenses", repr(protected))
                    self.assertNotIn("9012345", repr(protected))

    def test_custom_projection_preserves_typed_values_and_context_relationships(self):
        for major in (19, 20):
            with self.subTest(major=major):
                # Membership absent by contract, contextual values still vary
                # between North and its branch despite a common root company.
                record = OdooCapturedCompanyRecord(
                    42,
                    None,
                    (("as_of", date(2026, 1, 5)), ("factor", 1.25)),
                    (("linked_item", (10, 20)),),
                    (
                        OdooCompanyObservation(
                            7, (("visible_value", None),), (("linked_item", ()),)
                        ),
                        OdooCompanyObservation(
                            3, (("visible_value", "North"),), (("linked_item", (10,)),)
                        ),
                        OdooCompanyObservation(
                            9, (("visible_value", "Branch"),), (("linked_item", (20,)),)
                        ),
                    ),
                )
                model = _binding(
                    _scope(major),
                    "x_custom.measure",
                    (
                        ("as_of", "date", "SHARED"),
                        ("factor", "float", "SHARED"),
                        ("visible_value", "char", "COMPANY"),
                    ),
                    (("linked_item", "many2many", "x_custom.item", None),),
                    None,
                    (record,),
                )
                logical = CompanyLogicalRecord(model, 1, record)
                self.assertIsNone(logical.direct_membership)
                self.assertEqual(
                    logical.broad_relationships, (("linked_item", (10, 20)),)
                )
                self.assertEqual(
                    [item.candidate_type for item in model.columns],
                    ["date", "decimal", "string"],
                )
                views = tuple(logical.visible_records())
                self.assertEqual(
                    [view.to_source_row(1).values["visible_value"] for view in views],
                    [None, "North", "Branch"],
                )
                self.assertEqual(
                    [view.relationships for view in views],
                    [
                        (("linked_item", ()),),
                        (("linked_item", (10,)),),
                        (("linked_item", (20,)),),
                    ],
                )
                for view in views:
                    row = view.to_source_row(1)
                    self.assertEqual(row.values["as_of"], date(2026, 1, 5))
                    self.assertEqual(row.values["factor"], 1.25)
                    self.assertNotIn("linked_item", row.values)

    def test_branch_only_all_scoped_model_keeps_root_and_omits_internal_anchor(self):
        for major in (19, 20):
            with self.subTest(major=major):
                scope = _scope(major, (9,))
                record = OdooCapturedCompanyRecord(
                    42,
                    None,
                    (),
                    (("x_members", ()),),
                    (
                        OdooCompanyObservation(
                            9, (("value", None),), (("x_members", ()),)
                        ),
                    ),
                )
                model = _binding(
                    scope,
                    "x_custom.measure",
                    (("value", "char", "COMPANY"),),
                    (("x_members", "many2many", "res.company", None),),
                    "x_members",
                    (record,),
                )
                (branch,) = model.contexts
                self.assertEqual(branch.root_company_id, 3)
                self.assertEqual(branch.scope_hash, scope.content_hash)
                self.assertEqual(branch.context_hash, model.manifest.context_hashes[0])
                self.assertTrue(model.manifest.internal_anchor)
                logical = CompanyLogicalRecord(model, 1, record)
                self.assertEqual(logical.direct_membership, ())
                self.assertEqual(logical.shared_values, ())
                view = logical.context_record(branch.context_hash)
                self.assertIsNotNone(view)
                self.assertEqual(view.to_source_row(1).values, {"value": None})
                self.assertEqual(
                    [item.source_name for item in model.columns], ["value"]
                )
                with self.assertRaisesRegex(
                    MigrationFoundationError, "accepted selection"
                ):
                    logical.context_record(odoo_company_context_hash(3, (3,)))

    def test_empty_model_descriptor_and_changed_scope_are_checked(self):
        scope = _scope(20)
        model = _binding(
            scope, "x_custom.measure", (("name", "char", "SHARED"),), (), None, ()
        )
        self.assertEqual(model.manifest.row_count, 0)
        self.assertEqual(len(model.contexts), 3)
        self.assertEqual([item.source_name for item in model.columns], ["name"])
        for changed in (
            replace(scope, generation_hash=content_hash("changed-generation")),
            _scope(19),
        ):
            with self.assertRaisesRegex(MigrationFoundationError, "source scope"):
                replace(model, scope=changed)
        with self.assertRaisesRegex(MigrationFoundationError, "source scope"):
            replace(
                model,
                manifest=replace(
                    model.manifest,
                    context_hashes=tuple(reversed(model.manifest.context_hashes)),
                ),
            )


if __name__ == "__main__":
    unittest.main()
