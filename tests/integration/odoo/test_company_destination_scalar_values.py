"""Read exact comparison values through the real company-destination gateway."""

from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import UTC, date, datetime
from itertools import product
from unittest.mock import patch

from impodo.adapters.odoo import company_destination_scalar_reads as scalar_reads
from impodo.domain.odoo.company_destination_values import CompanyDestinationScalarIssue
from impodo.domain.odoo.company_scoped_capture import (
    OdooCapturedCompanyRecord,
    OdooCompanyObservation,
)
from impodo.domain.odoo.contracts import ConnectorError, MetadataRequest, RecordRequest
from impodo.domain.odoo_source_policy import odoo_source_policy
from impodo.domain.serialization import content_hash
from tests.domain.odoo import test_company_source_projection as projection_fixtures
from tests.integration.odoo import test_company_destination_matching as fixtures
from tests.support.database_probe import count_duckdb_statements

_MODEL = fixtures._MODEL


def _field(name, kind="char", **changes):
    return {**fixtures._field(name), "type": kind, **changes}


def _model(mapping, field_rules, *, row_count=1, model_name=_MODEL, membership=None):
    source_records = (
        OdooCapturedCompanyRecord(
            1,
            fixtures._STAMP,
            (),
            (),
            tuple(
                OdooCompanyObservation(context.source.company_id, (), ())
                for context in mapping.contexts
            ),
        ),
    )
    relationships = (
        ((membership[0], membership[1], "res.company", None),)
        if membership is not None
        else ()
    )
    model = projection_fixtures._binding(
        mapping.source_scope,
        model_name,
        field_rules,
        relationships,
        membership[0] if membership is not None else None,
        source_records,
    )
    manifest = model.manifest
    if row_count > 1:
        # Keep the accepted fixture's protected page size bounded even when the
        # exact comparison request must span several record chunks.
        count = manifest.protected_row_count * row_count
        page = manifest.pages[0]
        manifest = replace(
            manifest,
            context_row_counts=tuple(row_count for _ in manifest.context_hashes),
            pages=tuple(
                replace(
                    page,
                    row_count=min(500, count - start),
                    logical_hash=content_hash(("page", start)),
                    artifact_hash=content_hash(("artifact", start)),
                )
                for start in range(0, count, 500)
            ),
        )
    return replace(
        model,
        manifest=manifest,
        source_package_hash=mapping.source_package_hash,
        acceptance_request_hash=mapping.acceptance_request_hash,
    )


def _fixture(
    major,
    mode,
    *,
    selected=(7, 3, 9),
    fields=None,
    rows=None,
    transport_type=fixtures.CompanyDestinationTransport,
):
    fake = transport_type(f"{major}.0", fields=fields, rows=rows)
    return fixtures._fixture(major, mode, selected, transport=fake)


def _business_reads(fake):
    return [
        payload
        for url, payload, _ in fake.calls
        if url.endswith(f"/{_MODEL}/search_read")
    ]


class _FaultyScalarTransport(fixtures.CompanyDestinationTransport):
    fault = None

    def __call__(self, url, headers, body, timeout, method):
        status, result = super().__call__(url, headers, body, timeout, method)
        payload = self.calls[-1][1]
        if (
            url.endswith(f"/{_MODEL}/search_read")
            and payload["domain"][0][0] == "id"
            and result
        ):
            if self.fault == "missing":
                result = []
            elif self.fault == "wrong_id":
                result = [{**result[0], "id": 99999}]
            elif self.fault == "extra":
                result = [*result, {**result[0], "id": 99999}]
            elif self.fault == "omitted":
                result[0].pop("extra")
            elif self.fault == "changed_key":
                result[0]["name"] = "Changed"
            elif self.fault == "invalid_value":
                result[0]["extra"] = ["not a scalar"]
        return status, result


class CompanyDestinationScalarValuesTests(unittest.TestCase):
    def test_reuses_complete_matching_projection_on_both_majors_and_modes(self):
        for major, mode in product((19, 20), ("LOCAL", "REMOTE")):
            with self.subTest(major=major, mode=mode):
                workspace, mapping, gateway, fake = _fixture(major, mode)
                model = _model(mapping, (("name", "char", "SHARED"),))
                with count_duckdb_statements() as statements:
                    gateway.recheck_company_choice(mapping)
                    for context in mapping.contexts:
                        session = gateway.begin_context(mapping, context, (_MODEL,))
                        fixtures._read(session, workspace, context)
                        count = len(fake.calls)
                        target_id = context.destination_company.company_id * 100
                        (record,) = session.read_scalar_values(model, (target_id,))
                        self.assertEqual(len(fake.calls), count)
                        self.assertEqual(record.model, _MODEL)
                        self.assertEqual(record.dataset_id, model.manifest.dataset_id)
                        self.assertEqual(record.target_id, target_id)
                        self.assertEqual(record.mapping_hash, mapping.content_hash)
                        self.assertEqual(
                            record.source_context_hash, context.source.context_hash
                        )
                        self.assertEqual(
                            record.destination_context_hash,
                            context.destination_context_hash,
                        )
                        self.assertEqual(record.values, (("name", "Shared"),))
                        self.assertEqual(record.unavailable_fields, ())
                        self.assertIsNone(record.membership)
                        self.assertEqual(
                            repr(record), "<CompanyDestinationScalarRecord protected>"
                        )
                        session.finish()
                    gateway.recheck_company_choice(mapping)
                self.assertEqual(statements, [])
                self.assertEqual(len(_business_reads(fake)), 3)

    def test_reads_only_missing_coverage_in_exact_singleton_and_keeps_typed_blanks(
        self,
    ):
        rules = (
            ("blank", "char", "SHARED"),
            ("date_value", "date", "SHARED"),
            ("flag", "boolean", "SHARED"),
            ("float_value", "float", "SHARED"),
            ("missing", "char", "SHARED"),
            ("name", "char", "SHARED"),
            ("scope_changed", "char", "SHARED"),
            ("stamp", "datetime", "SHARED"),
            ("type_changed", "char", "SHARED"),
        )
        fields = {
            _MODEL: {
                "blank": _field("Blank"),
                "date_value": _field("Date", "date"),
                "flag": _field("Flag", "boolean"),
                "float_value": _field("Float", "float"),
                "name": _field("Name"),
                "scope_changed": _field("Contextual", store=False),
                "stamp": _field("Stamp", "datetime"),
                "type_changed": _field("Changed", "integer"),
            }
        }
        for major, mode in product((19, 20), ("LOCAL", "REMOTE")):
            with self.subTest(major=major, mode=mode):
                rows = {
                    10: {
                        _MODEL: (
                            {
                                "id": 44,
                                "name": "Shared",
                                "blank": False,
                                "flag": False,
                                "date_value": "2026-10-01",
                                "float_value": 4,
                                "stamp": "2026-10-01 10:00:00",
                                "scope_changed": "Not read",
                                "type_changed": 3,
                            },
                        )
                    }
                }
                workspace, mapping, gateway, fake = _fixture(
                    major, mode, selected=(9,), fields=fields, rows=rows
                )
                model = _model(mapping, rules)
                gateway.recheck_company_choice(mapping)
                (context,) = mapping.contexts
                session = gateway.begin_context(mapping, context, (_MODEL,))
                fixtures._read(session, workspace, context)
                (record,) = session.read_scalar_values(model, (44,))
                session.finish()
                gateway.recheck_company_choice(mapping)
                self.assertEqual(
                    record.values,
                    (
                        ("blank", None),
                        ("date_value", date(2026, 10, 1)),
                        ("flag", False),
                        ("float_value", 4.0),
                        ("name", "Shared"),
                        ("stamp", datetime(2026, 10, 1, 10, tzinfo=UTC)),
                    ),
                )
                self.assertIs(type(dict(record.values)["float_value"]), float)
                self.assertEqual(
                    record.unavailable_fields,
                    ("missing", "scope_changed", "type_changed"),
                )
                self.assertEqual(
                    dict(record.unavailable_reasons),
                    {
                        "missing": CompanyDestinationScalarIssue.MISSING_FIELD,
                        "scope_changed": CompanyDestinationScalarIssue.DIFFERENT_VALUE_SCOPE,
                        "type_changed": CompanyDestinationScalarIssue.INCOMPATIBLE_FIELD,
                    },
                )
                match, review = _business_reads(fake)
                self.assertEqual(match["fields"], ["id", "name"])
                self.assertEqual(review["domain"], [["id", "in", [44]]])
                self.assertEqual(review["limit"], 2)
                self.assertEqual(
                    review["fields"], ["id", *(name for name, _ in record.values)]
                )
                self.assertEqual(review["context"]["allowed_company_ids"], [10])
                self.assertEqual(
                    sum(
                        url.endswith(f"/{_MODEL}/fields_get")
                        for url, _, _ in fake.calls
                    ),
                    2,
                )

    def test_failed_exact_id_read_or_changed_match_cannot_close_session(self):
        for fault in (
            "missing",
            "wrong_id",
            "extra",
            "omitted",
            "changed_key",
            "invalid_value",
        ):
            with self.subTest(fault=fault):
                fields = {_MODEL: {"name": _field("Name"), "extra": _field("Extra")}}
                rows = {10: {_MODEL: ({"id": 44, "name": "Shared", "extra": "value"},)}}
                workspace, mapping, gateway, fake = _fixture(
                    19,
                    "REMOTE",
                    selected=(9,),
                    fields=fields,
                    rows=rows,
                    transport_type=_FaultyScalarTransport,
                )
                model = _model(
                    mapping, (("extra", "char", "SHARED"), ("name", "char", "SHARED"))
                )
                gateway.recheck_company_choice(mapping)
                (context,) = mapping.contexts
                session = gateway.begin_context(mapping, context, (_MODEL,))
                fixtures._read(session, workspace, context)
                fake.fault = fault
                with self.assertRaises(ConnectorError):
                    session.read_scalar_values(model, (44,))
                with self.assertRaises(ConnectorError):
                    session.finish()

    def test_unobserved_target_cannot_enter_comparison_or_close_session(self):
        workspace, mapping, gateway, fake = _fixture(20, "LOCAL", selected=(9,))
        model = _model(mapping, (("name", "char", "SHARED"),))
        gateway.recheck_company_choice(mapping)
        (context,) = mapping.contexts
        session = gateway.begin_context(mapping, context, (_MODEL,))
        fixtures._read(session, workspace, context)
        count = len(fake.calls)
        with self.assertRaisesRegex(ConnectorError, "not observed"):
            session.read_scalar_values(model, (555,))
        self.assertEqual(len(fake.calls), count)
        with self.assertRaises(ConnectorError):
            session.finish()

    def test_retained_byte_budget_is_shared_across_contexts(self):
        workspace, mapping, gateway, _ = _fixture(19, "LOCAL")
        model = _model(mapping, (("name", "char", "SHARED"),))
        gateway.recheck_company_choice(mapping)
        # A single target consumes 8 ID bytes + 6 value bytes. Two contexts
        # must exceed this deliberately reduced aggregate model budget.
        small_policy = replace(odoo_source_policy(19), max_snapshot_bytes=20)
        with patch.object(
            scalar_reads, "odoo_source_policy", return_value=small_policy
        ):
            first, second, *_ = mapping.contexts
            session = gateway.begin_context(mapping, first, (_MODEL,))
            fixtures._read(session, workspace, first)
            session.read_scalar_values(
                model, (first.destination_company.company_id * 100,)
            )
            session.finish()
            session = gateway.begin_context(mapping, second, (_MODEL,))
            fixtures._read(session, workspace, second)
            with self.assertRaisesRegex(ConnectorError, "bounded group evidence"):
                session.read_scalar_values(
                    model, (second.destination_company.company_id * 100,)
                )
            with self.assertRaises(ConnectorError):
                session.finish()

    def test_large_comparison_uses_existing_bounded_id_batches(self):
        fields = {_MODEL: {"name": _field("Name"), "extra": _field("Extra")}}
        ids = tuple(range(1, 502))
        rows = {
            10: {
                _MODEL: tuple(
                    {"id": identifier, "name": f"Key-{identifier}", "extra": "value"}
                    for identifier in ids
                )
            }
        }
        workspace, mapping, gateway, fake = _fixture(
            20, "REMOTE", selected=(9,), fields=fields, rows=rows
        )
        model = _model(
            mapping,
            (("extra", "char", "SHARED"), ("name", "char", "SHARED")),
            row_count=len(ids),
        )
        gateway.recheck_company_choice(mapping)
        (context,) = mapping.contexts
        session = gateway.begin_context(mapping, context, (_MODEL,))
        session.reader(
            fixtures._context_workspace(workspace, context),
            "fictional-key",
            (
                MetadataRequest(
                    _MODEL, ("name",), all_fields=True, include_unique_constraints=True
                ),
            ),
            tuple(
                RecordRequest(
                    _MODEL,
                    ("name",),
                    (
                        (
                            "name",
                            "in",
                            tuple(f"Key-{identifier}" for identifier in chunk),
                        ),
                    ),
                    limit=501,
                )
                for chunk in (ids[:500], ids[500:])
            ),
        )
        offset = len(fake.calls)
        records = session.read_scalar_values(model, ids)
        self.assertEqual(tuple(record.target_id for record in records), ids)
        requests = [
            payload
            for url, payload, _ in fake.calls[offset:]
            if url.endswith(f"/{_MODEL}/search_read")
        ]
        self.assertEqual(
            {tuple(payload["domain"][0][2]) for payload in requests},
            {ids[:500], ids[500:]},
        )
        self.assertTrue(
            all(len(payload["domain"][0][2]) <= 500 for payload in requests)
        )
        session.finish()
        gateway.recheck_company_choice(mapping)
