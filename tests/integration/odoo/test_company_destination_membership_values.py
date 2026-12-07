"""Keep direct company membership evidence partial and bound to exact matched IDs."""

from __future__ import annotations

import unittest
from dataclasses import replace
from itertools import product
from unittest.mock import patch

from impodo.adapters.odoo import company_destination_scalar_reads as scalar_reads
from impodo.domain.odoo.company_destination_values import (
    CompanyDestinationMembershipIssue,
    CompanyDestinationMembershipObservation,
)
from impodo.domain.odoo.company_group_membership_review import CompanyMembershipKind
from impodo.domain.odoo.contracts import ConnectorError, MetadataRequest, RecordRequest
from impodo.domain.odoo_source_policy import odoo_source_policy
from tests.integration.odoo import test_company_destination_matching as matching
from tests.integration.odoo import test_company_destination_scalar_values as fixtures
from tests.support.database_probe import count_duckdb_statements

_MODEL = fixtures._MODEL
_MEMBERS = "direct_members"


def _member_field(kind, **changes):
    return fixtures._field("Direct membership", kind, relation="res.company", **changes)


def _matched_with_membership(session, workspace, context):
    return session.reader(
        matching._context_workspace(workspace, context),
        "fictional-key",
        (
            MetadataRequest(
                _MODEL, ("name",), all_fields=True, include_unique_constraints=True
            ),
        ),
        (
            RecordRequest(
                _MODEL, ("name", _MEMBERS), (("name", "in", ("Shared",)),), limit=501
            ),
        ),
    )


def _fixture(major, mode, *, kind, raw, fields=None, extra=False, selected=(9,)):
    if fields is None:
        fields = {
            _MODEL: {
                "name": fixtures._field("Name"),
                _MEMBERS: _member_field(kind),
                **({"extra": fixtures._field("Extra")} if extra else {}),
            }
        }
    rows = {
        memberships: {
            _MODEL: ({"id": 44, "name": "Shared", _MEMBERS: raw, "extra": "new"},)
        }
        for memberships in (4, 8, 10)
    }
    workspace, mapping, gateway, fake = fixtures._fixture(
        major,
        mode,
        selected=selected,
        fields=fields,
        rows=rows,
    )
    rules = (
        (("extra", "char", "SHARED"), ("name", "char", "SHARED"))
        if extra
        else (("name", "char", "SHARED"),)
    )
    model = fixtures._model(mapping, rules, membership=(_MEMBERS, kind))
    return workspace, mapping, gateway, fake, model


class CompanyDestinationMembershipValuesTests(unittest.TestCase):
    def test_singleton_reads_return_typed_partial_membership_and_reuse_scalar_batch(
        self,
    ):
        values = (
            ("many2one", [4, "North"], (4,)),
            ("many2one", False, ()),
            ("many2many", [8, 4], (4, 8)),
            ("many2many", [], ()),
        )
        for major, mode, (kind, raw, expected) in product(
            (19, 20), ("LOCAL", "REMOTE"), values
        ):
            with self.subTest(major=major, mode=mode, kind=kind, raw=raw):
                workspace, mapping, gateway, fake, model = _fixture(
                    major, mode, kind=kind, raw=raw, extra=True
                )
                with count_duckdb_statements() as statements:
                    gateway.recheck_company_choice(mapping)
                    (context,) = mapping.contexts
                    session = gateway.begin_context(mapping, context, (_MODEL,))
                    matching._read(session, workspace, context)
                    (record,) = session.read_scalar_values(model, (44,))
                    session.finish()
                    gateway.recheck_company_choice(mapping)
                self.assertEqual(statements, [])
                self.assertEqual(record.values, (("extra", "new"), ("name", "Shared")))
                observed = record.membership
                self.assertIsNotNone(observed)
                self.assertEqual(observed.field_name, _MEMBERS)
                self.assertEqual(observed.kind, CompanyMembershipKind(kind))
                self.assertEqual(observed.company_ids, expected)
                self.assertIsNone(observed.unavailable_reason)
                self.assertFalse(observed.global_membership_complete)
                self.assertEqual(
                    repr(observed),
                    "<CompanyDestinationMembershipObservation protected>",
                )
                self.assertEqual(record.target_id, 44)
                self.assertEqual(
                    record.source_context_hash, context.source.context_hash
                )
                self.assertEqual(
                    record.destination_context_hash, context.destination_context_hash
                )
                self.assertEqual(record.mapping_hash, mapping.content_hash)
                match, review = fixtures._business_reads(fake)
                self.assertEqual(match["fields"], ["id", "name"])
                self.assertEqual(review["fields"], ["id", _MEMBERS, "extra", "name"])
                self.assertEqual(review["domain"], [["id", "in", [44]]])
                self.assertEqual(review["limit"], 2)
                self.assertEqual(review["context"]["allowed_company_ids"], [10])
                self.assertEqual(
                    sum(
                        url.endswith(f"/{_MODEL}/fields_get")
                        for url, _, _ in fake.calls
                    ),
                    2,
                )

    def test_reuses_matching_projection_without_extra_read(self):
        for major, mode in product((19, 20), ("LOCAL", "REMOTE")):
            with self.subTest(major=major, mode=mode):
                workspace, mapping, gateway, fake, model = _fixture(
                    major, mode, kind="many2many", raw=[10]
                )
                gateway.recheck_company_choice(mapping)
                (context,) = mapping.contexts
                session = gateway.begin_context(mapping, context, (_MODEL,))
                _matched_with_membership(session, workspace, context)
                count = len(fake.calls)
                (record,) = session.read_scalar_values(model, (44,))
                self.assertEqual(len(fake.calls), count)
                self.assertEqual(record.membership.company_ids, (10,))
                session.finish()
                gateway.recheck_company_choice(mapping)
                self.assertEqual(len(fixtures._business_reads(fake)), 1)

    def test_unsupported_membership_shape_is_unavailable_not_blank_or_read(self):
        for major, mode, (descriptor, expected) in product(
            (19, 20),
            ("LOCAL", "REMOTE"),
            (
                (None, CompanyDestinationMembershipIssue.MISSING_FIELD),
                (
                    _member_field("many2one"),
                    CompanyDestinationMembershipIssue.INCOMPATIBLE_FIELD,
                ),
                (
                    {**_member_field("many2many"), "relation": "x_other.model"},
                    CompanyDestinationMembershipIssue.INCOMPATIBLE_FIELD,
                ),
                (
                    _member_field("many2many", store=False),
                    CompanyDestinationMembershipIssue.INCOMPATIBLE_FIELD,
                ),
            ),
        ):
            with self.subTest(major=major, mode=mode, descriptor=descriptor):
                fields = {
                    _MODEL: {
                        "name": fixtures._field("Name"),
                        **({_MEMBERS: descriptor} if descriptor is not None else {}),
                    }
                }
                workspace, mapping, gateway, fake, model = _fixture(
                    major, mode, kind="many2many", raw=False, fields=fields
                )
                gateway.recheck_company_choice(mapping)
                (context,) = mapping.contexts
                session = gateway.begin_context(mapping, context, (_MODEL,))
                matching._read(session, workspace, context)
                count = len(fake.calls)
                (record,) = session.read_scalar_values(model, (44,))
                self.assertEqual(len(fake.calls), count)
                self.assertEqual(record.membership.field_name, _MEMBERS)
                self.assertEqual(
                    record.membership.kind, CompanyMembershipKind.MANY2MANY
                )
                self.assertIsNone(record.membership.company_ids)
                self.assertEqual(record.membership.unavailable_reason, expected)
                self.assertFalse(record.membership.global_membership_complete)
                session.finish()
                gateway.recheck_company_choice(mapping)

    def test_changed_omitted_or_invalid_membership_fails_closed(self):
        for kind, original, updated in (
            ("many2one", [4, "North"], [8, "South"]),
            ("many2many", [4, 10], [4, 8]),
            ("many2many", [4], [4, 4]),
            ("many2many", [4], [True]),
            ("many2many", [4], "invalid"),
            ("many2many", [4], None),
        ):
            with self.subTest(kind=kind, updated=updated):
                workspace, mapping, gateway, fake, model = _fixture(
                    20, "REMOTE", kind=kind, raw=original, extra=True
                )
                gateway.recheck_company_choice(mapping)
                (context,) = mapping.contexts
                session = gateway.begin_context(mapping, context, (_MODEL,))
                _matched_with_membership(session, workspace, context)
                (row,) = fake.rows[10][_MODEL]
                if updated is None:
                    del row[_MEMBERS]
                else:
                    row[_MEMBERS] = updated
                with self.assertRaises(ConnectorError):
                    session.read_scalar_values(model, (44,))
                with self.assertRaises(ConnectorError):
                    session.finish()

    def test_membership_metadata_drift_blocks_closing_fence(self):
        workspace, mapping, gateway, fake, model = _fixture(
            19, "LOCAL", kind="many2many", raw=[4]
        )
        gateway.recheck_company_choice(mapping)
        (context,) = mapping.contexts
        session = gateway.begin_context(mapping, context, (_MODEL,))
        matching._read(session, workspace, context)
        session.read_scalar_values(model, (44,))
        fake.fields_by_company[10] = {
            _MODEL: {**fake.fields[_MODEL], _MEMBERS: _member_field("many2one")}
        }
        with self.assertRaises(ConnectorError):
            session.finish()

    def test_membership_bytes_share_existing_row_group_and_member_bounds(self):
        for bounds, expected in (
            ({"max_relationship_members_per_row": 1}, "membership"),
            ({"max_row_bytes": 33}, "bounded evidence size"),
            ({"max_snapshot_bytes": 33}, "bounded group evidence"),
        ):
            with self.subTest(bounds=bounds):
                workspace, mapping, gateway, _, model = _fixture(
                    20, "LOCAL", kind="many2many", raw=[4, 10]
                )
                gateway.recheck_company_choice(mapping)
                (context,) = mapping.contexts
                session = gateway.begin_context(mapping, context, (_MODEL,))
                matching._read(session, workspace, context)
                # 8 ID + 6 scalar + 4 membership offset + 16 IDs = 34 bytes.
                policy = replace(odoo_source_policy(20), **bounds)
                with (
                    patch.object(
                        scalar_reads, "odoo_source_policy", return_value=policy
                    ),
                    self.assertRaisesRegex(ConnectorError, expected),
                ):
                    session.read_scalar_values(model, (44,))
                with self.assertRaises(ConnectorError):
                    session.finish()

    def test_protected_observation_rejects_untyped_or_ambiguous_evidence(self):
        for ids, issue in (
            (None, None),
            ((True,), None),
            ((), CompanyDestinationMembershipIssue.MISSING_FIELD),
        ):
            with self.subTest(ids=ids, issue=issue), self.assertRaises(ValueError):
                CompanyDestinationMembershipObservation(
                    _MEMBERS, CompanyMembershipKind.MANY2MANY, ids, issue
                )


if __name__ == "__main__":
    unittest.main()
