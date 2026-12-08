"""Exercise actual group destination JSON-2 reads with controlled transports."""

from __future__ import annotations

import json
import unittest
from dataclasses import replace
from datetime import UTC, datetime
from itertools import product

from impodo.adapters.odoo.company_destination_matching import (
    Json2CompanyDestinationMatchingGateway,
)
from impodo.adapters.odoo.connectors import Json2Config, Json2ReadConnector
from impodo.domain.odoo.company_mapping import (
    OdooCompanyMappingPair,
    OdooReviewedCompanyMapping,
)
from impodo.domain.odoo.company_projection_mapping import CompanyProjectionMapping
from impodo.domain.odoo.company_transfer import OdooCompanyTransferScopeError
from impodo.domain.odoo.contracts import ConnectorError, MetadataRequest, RecordRequest
from impodo.domain.serialization import content_hash
from impodo.domain.shared.models import target_identity_hash
from impodo.domain.workspace.workbench import (
    OdooConnectionMode,
    transfer_destination_workspace,
)
from tests.application.workspace import test_destination_matching as matching_fixtures
from tests.domain.odoo import test_company_source_projection as projection_fixtures
from tests.support.database_probe import count_duckdb_statements
from tests.support.odoo_database_bindings import reviewed_destination

_MODEL = "x_fictional.item"
_STAMP = datetime(2026, 10, 1, 10, tzinfo=UTC)
_PAIRS = {3: 4, 7: 8, 9: 10}


def _company_row(identifier, name, parent, root):
    return {
        "id": identifier,
        "name": name,
        "active": True,
        "parent_id": [parent, "Parent"] if parent is not None else False,
        "root_id": [root, "Root"],
    }


def _field(label):
    return {
        "string": label,
        "type": "char",
        "required": False,
        "readonly": False,
        "store": True,
        "company_dependent": False,
        "searchable": True,
        "sortable": True,
        "exportable": True,
    }


def _operand(value):
    return (
        value[0]
        if isinstance(value, list)
        and len(value) == 2
        and type(value[0]) is int
        and isinstance(value[1], str)
        else value
    )


def _domain_matches(domain, row):
    """Evaluate just the exact bounded domains produced by the shared matcher."""
    terms = iter(domain)

    def evaluate(term):
        if term in ("|", "&"):
            left = evaluate(next(terms))
            right = evaluate(next(terms))
            return left or right if term == "|" else left and right
        if term == "!":
            return not evaluate(next(terms))
        field, operator, expected = term
        value = _operand(row.get(field, False))
        if operator == "=":
            return value == expected
        if operator == "in":
            return value in expected
        raise AssertionError(f"Unexpected test domain operator: {operator}")

    evaluated = [evaluate(term) for term in terms]
    return all(evaluated)


class CompanyDestinationTransport:
    """Reusable fictional JSON-2 destination for tests of the actual adapter."""

    def __init__(self, version, *, fields=None, rows=None):
        self.version = version
        self.companies = (
            _company_row(4, "New North", None, 4),
            _company_row(8, "New South", None, 8),
            _company_row(10, "New Branch", 4, 4),
        )
        self.primary = 8
        self.groups = [5]
        self.fields = (
            fields if fields is not None else {_MODEL: {"name": _field("Name")}}
        )
        self.rows = (
            rows
            if rows is not None
            else {
                identifier: {_MODEL: ({"id": identifier * 100, "name": "Shared"},)}
                for identifier in (4, 8, 10)
            }
        )
        self.fields_by_company = {}
        self.defaults_by_company = {}
        self.denied_models = set()
        self.deny_constraints = False
        self.constraint_rows = []
        self.calls = []

    @property
    def transport(self):
        """Return the injected callable; no live Odoo endpoint is accessed."""
        return self

    def __call__(self, url, _headers, body, _timeout, method):
        payload = json.loads(body) if body else {}
        self.calls.append((url, payload, method))
        if url.endswith("/web/version"):
            return 200, {"version": self.version}
        model, operation = url.split("/")[-2:]
        context = payload["context"]
        enabled = tuple(context.get("allowed_company_ids", ()))
        company = enabled[0] if enabled else self.primary
        if model == "res.users":
            if operation == "context_get":
                return 200, {"uid": 17}
            if operation == "search_read":
                return 200, [
                    {
                        "id": 17,
                        "login": "fictional-destination@example.test",
                        "company_id": [self.primary, "Primary"],
                        "group_ids": self.groups,
                        "share": False,
                    }
                ]
        if operation == "has_access":
            if payload["operation"] != "read":
                raise AssertionError("Unexpected write-access probe")
            return 200, model not in self.denied_models
        if model == "res.company" and operation == "search_read":
            if payload["fields"] == ["id"]:
                return 200, [{"id": row["id"]} for row in self.companies]
            selected = payload["domain"][0][2]
            return 200, [row for row in self.companies if row["id"] in selected]
        if model == "ir.model" and operation == "search_read":
            requested = payload["domain"][0][2]
            return 200, [
                {"id": index, "model": name}
                for index, name in enumerate(sorted(self.fields), 1)
                if name in requested
            ]
        if model == "ir.model.constraint" and operation == "search_read":
            return (
                (403, {"message": "Fixture denied constraints"})
                if self.deny_constraints
                else (200, self.constraint_rows)
            )
        if model in self.fields:
            if (
                len(enabled) != 1
                or context.get("active_test") is not False
                or context.get("lang") != "en_US"
                or context.get("tz") != "UTC"
            ):
                raise AssertionError(
                    "Matching business reads must stay in the exact stable singleton"
                )
            if operation == "fields_get":
                fields = self.fields_by_company.get(company, self.fields)[model]
                return 200, {
                    name: values
                    for name, values in fields.items()
                    if not payload["allfields"] or name in payload["allfields"]
                }
            if operation == "default_get":
                defaults = self.defaults_by_company.get(company, {}).get(model, {})
                return 200, {
                    name: value
                    for name, value in defaults.items()
                    if name in payload["fields"]
                }
            if operation == "search_read":
                candidates = [
                    row
                    for row in self.rows.get(company, {}).get(model, ())
                    if _domain_matches(payload["domain"], row)
                ]
                start = payload.get("offset", 0)
                return 200, [
                    {name: row[name] for name in payload["fields"] if name in row}
                    for row in candidates[start : start + payload["limit"]]
                ]
        raise AssertionError(
            f"Unexpected controlled destination request: {model}/{operation}"
        )


def _fixture(major, mode, selected=(7, 3, 9), *, transport=None):
    scope = projection_fixtures._scope(major, selected)
    fake = transport or CompanyDestinationTransport(f"{major}.0")
    workspace = matching_fixtures._workspace(_STAMP)
    target_url = (
        "http://127.0.0.1:18069"
        if mode == "LOCAL"
        else workspace.destination_odoo_base_url
    )
    target = target_identity_hash(
        connection_mode=mode,
        base_url=target_url,
        database=workspace.destination_odoo_database,
    )
    connector = Json2ReadConnector(
        Json2Config(
            base_url=target_url,
            database=workspace.destination_odoo_database,
            api_key="fictional-key",
            connection_mode=mode,
        ),
        transport=fake,
        now=lambda: _STAMP,
    )
    discovery = connector.get_company_transfer_access()
    choice = connector.verify_company_transfer_choice(
        discovery, tuple(_PAIRS[identifier] for identifier in selected)
    )
    workspace = reviewed_destination(
        replace(
            workspace,
            destination_odoo_connection_mode=OdooConnectionMode(mode),
            destination_odoo_base_url=target_url,
            destination_verified_target_hash=target,
            destination_verified_odoo_version=f"{major}.0",
            destination_verified_read_principal_hash=choice.selected.identity.principal_hash,
        )
    )
    binding = replace(
        workspace.destination_database_binding, project_id=scope.project_id
    )
    workspace = replace(workspace, destination_database_binding=binding)
    reviewed = OdooReviewedCompanyMapping(
        scope,
        binding,
        choice,
        tuple(
            OdooCompanyMappingPair(identifier, _PAIRS[identifier])
            for identifier in selected
        ),
    )
    mapping = CompanyProjectionMapping(
        scope,
        content_hash("package"),
        content_hash("request"),
        reviewed,
        binding,
        choice,
        source_scope_hash=scope.content_hash,
    )
    fake.calls.clear()
    gateway = Json2CompanyDestinationMatchingGateway(
        workspace, "fictional-key", transport=fake, now=lambda: _STAMP
    )
    return workspace, mapping, gateway, fake


def _context_workspace(workspace, context):
    return replace(
        transfer_destination_workspace(
            replace(workspace, destination_company=context.destination_company)
        ),
        intended_models=(_MODEL,),
    )


def _read(session, workspace, context):
    return session.reader(
        _context_workspace(workspace, context),
        "fictional-key",
        (
            MetadataRequest(
                _MODEL, ("name",), all_fields=True, include_unique_constraints=True
            ),
        ),
        (RecordRequest(_MODEL, ("name",), (("name", "in", ("Shared",)),), limit=501),),
    )


class CompanyDestinationMatchingGatewayTests(unittest.TestCase):
    def test_matches_exact_singletons_and_closes_group_on_both_majors_and_modes(self):
        for major, mode in product((19, 20), ("LOCAL", "REMOTE")):
            with self.subTest(major=major, mode=mode):
                workspace, mapping, gateway, fake = _fixture(major, mode)
                with count_duckdb_statements() as statements:
                    gateway.recheck_company_choice(mapping)
                    for context in mapping.contexts:
                        session = gateway.begin_context(mapping, context, (_MODEL,))
                        metadata, records = _read(session, workspace, context)
                        company = context.destination_company.company_id
                        self.assertEqual(
                            records.records[_MODEL][0].odoo_id, company * 100
                        )
                        self.assertEqual(
                            metadata.fingerprint.target_hash,
                            context.destination_company.target_hash,
                        )
                        final = session.finish()
                        context.require_read_identity(
                            final, (_MODEL,), previous=session.read_identity
                        )
                    gateway.recheck_company_choice(mapping)
                self.assertEqual(statements, [])
                business = [
                    (payload, verb)
                    for url, payload, verb in fake.calls
                    if f"/{_MODEL}/" in url
                ]
                self.assertEqual(
                    {
                        tuple(payload["context"]["allowed_company_ids"])
                        for payload, _ in business
                    },
                    {(4,), (8,), (10,)},
                )
                for context in mapping.contexts:
                    company = context.destination_company.company_id
                    self.assertEqual(
                        sum(
                            url.endswith(f"/{_MODEL}/fields_get")
                            and payload["context"]["allowed_company_ids"] == [company]
                            for url, payload, _ in fake.calls
                        ),
                        2,
                    )
                    self.assertEqual(
                        sum(
                            url.endswith(f"/{_MODEL}/search_read")
                            and payload["context"]["allowed_company_ids"] == [company]
                            for url, payload, _ in fake.calls
                        ),
                        1,
                    )
                with self.assertRaises(ConnectorError):
                    gateway.begin_context(mapping, mapping.contexts[0], (_MODEL,))

    def test_branch_only_does_not_widen_to_root_and_rejects_wrong_request(self):
        workspace, mapping, gateway, fake = _fixture(20, "REMOTE", (9,))
        gateway.recheck_company_choice(mapping)
        (context,) = mapping.contexts
        session = gateway.begin_context(mapping, context, (_MODEL,))
        with self.assertRaisesRegex(ConnectorError, "reviewed model"):
            session.reader(
                _context_workspace(workspace, context),
                "fictional-key",
                (
                    MetadataRequest(
                        _MODEL,
                        ("name",),
                        all_fields=True,
                        include_unique_constraints=True,
                    ),
                ),
                (RecordRequest(_MODEL, ("name",), (), limit=501),),
            )
        _read(session, workspace, context)
        session.finish()
        gateway.recheck_company_choice(mapping)
        self.assertEqual(context.destination_root_company_id, 4)
        business_contexts = {
            tuple(payload["context"]["allowed_company_ids"])
            for url, payload, _ in fake.calls
            if f"/{_MODEL}/" in url
        }
        self.assertEqual(business_contexts, {(10,)})

    def test_same_context_reuses_connector_but_keeps_its_own_defaults(self):
        for major, mode in product((19, 20), ("LOCAL", "REMOTE")):
            with self.subTest(major=major, mode=mode):
                fake = CompanyDestinationTransport(
                    f"{major}.0",
                    fields={
                        _MODEL: {
                            "name": _field("Name"),
                            "code": {**_field("Code"), "required": True},
                        }
                    },
                )
                fake.defaults_by_company = {
                    identifier: {_MODEL: {"code": f"Default-{identifier}"}}
                    for identifier in (4, 8, 10)
                }
                workspace, mapping, gateway, fake = _fixture(
                    major, mode, transport=fake
                )
                gateway.recheck_company_choice(mapping)
                for context in mapping.contexts:
                    session = gateway.begin_context(mapping, context, (_MODEL,))
                    start = len(fake.calls)
                    first, _ = _read(session, workspace, context)
                    second, _ = _read(session, workspace, context)
                    self.assertEqual(first.fingerprint, second.fingerprint)
                    self.assertEqual(first.create_defaults, second.create_defaults)
                    self.assertEqual(
                        first.create_defaults[_MODEL]["code"],
                        f"Default-{context.destination_company.company_id}",
                    )
                    self.assertFalse(
                        any(
                            url.endswith("/web/version")
                            for url, _, _ in fake.calls[start:]
                        )
                    )
                    session.finish()
                    self.assertEqual(
                        sum(
                            url.endswith("/web/version")
                            for url, _, _ in fake.calls[start:]
                        ),
                        1,
                    )
                gateway.recheck_company_choice(mapping)

    def test_fails_closed_on_access_metadata_and_global_company_drift(self):
        for change in (
            "permissions",
            "metadata",
            "version",
            "company",
            "constraints",
            "cross_company",
        ):
            with self.subTest(change=change):
                workspace, mapping, gateway, fake = _fixture(19, "LOCAL")
                gateway.recheck_company_choice(mapping)
                first = mapping.contexts[0]
                session = gateway.begin_context(mapping, first, (_MODEL,))
                if change == "constraints":
                    fake.deny_constraints = True
                    with self.assertRaisesRegex(
                        ConnectorError, "metadata is incomplete"
                    ):
                        _read(session, workspace, first)
                    continue
                _read(session, workspace, first)
                if change == "permissions":
                    fake.denied_models.add(_MODEL)
                    with self.assertRaises(ConnectorError):
                        session.finish()
                elif change == "metadata":
                    fake.fields = {_MODEL: {"name": _field("Changed name")}}
                    with self.assertRaisesRegex(ConnectorError, "metadata changed"):
                        session.finish()
                elif change == "version":
                    fake.version = "20.0"
                    with self.assertRaises(
                        (ConnectorError, OdooCompanyTransferScopeError)
                    ):
                        session.finish()
                elif change == "cross_company":
                    session.finish()
                    second = mapping.contexts[1]
                    fake.fields_by_company[second.destination_company.company_id] = {
                        _MODEL: {"name": _field("Changed name")}
                    }
                    session = gateway.begin_context(mapping, second, (_MODEL,))
                    with self.assertRaisesRegex(ConnectorError, "descriptors differ"):
                        _read(session, workspace, second)
                else:
                    session.finish()
                    for context in mapping.contexts[1:]:
                        session = gateway.begin_context(mapping, context, (_MODEL,))
                        _read(session, workspace, context)
                        session.finish()
                    fake.companies = tuple(
                        {**row, "name": "Changed"} if row["id"] == 8 else row
                        for row in fake.companies
                    )
                    with self.assertRaises(
                        (ConnectorError, OdooCompanyTransferScopeError)
                    ):
                        gateway.recheck_company_choice(mapping)
