"""Verify bounded native Account read-back through the actual closed JSON-2 reader."""

from __future__ import annotations

import json
import unittest
from dataclasses import replace
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from impodo.adapters.duckdb.unit_of_work import (
    DuckDbConnectionFactory,
    _read_databases,
    retain_databases_for_operation,
)
from impodo.adapters.odoo.company_account_native_readback import (
    Json2CompanyAccountReadbackGateway,
)
from impodo.adapters.odoo.connectors import Json2Config, Json2ReadConnector
from impodo.application.data_version.company_account_native_create import (
    prepare_company_account_create,
)
from impodo.application.data_version.company_account_native_readback import (
    CompanyAccountCreateJournalReceipt,
    CompanyAccountReadbackIssue,
    CompanyAccountReadbackStatus,
    readback_company_account_create,
)
from impodo.domain.execution.models import ExecutionRowAttempt, ExecutionRowStatus
from impodo.domain.execution.odoo_readback import OdooReadbackError
from impodo.domain.execution.odoo_scope import OdooApiScope, OdooModelScope
from impodo.domain.odoo.company_mapping import OdooReviewedCompanyMapping
from impodo.domain.odoo.company_transfer import OdooCompanyTransferScopeError
from impodo.domain.odoo_source_capture import OdooSourceCaptureCancelled
from impodo.domain.serialization import content_hash
from tests.application.data_version import test_company_account_native_create as native
from tests.domain.odoo import test_company_projection_mapping as mapping_fixtures
from tests.integration.odoo.test_company_transfer_access import _company_row

_MEMBERS = (8, 4)
_SELECTED = (8, 4, 10)
_FIELDS = ("account_type", "code", "company_ids", "name")
_MODELS = ("account.account", "account.code.mapping", "res.company")


class _Transport:
    def __init__(self, case, major):
        self.case = case
        self.major = major
        self.calls = []
        self.fail_at = None
        self.changed = False
        self.groups = [4]
        # Actual membership is deliberately not visible in the transport response
        # outside the currently authorized company context.
        self.actual_members = _MEMBERS
        self.hierarchy = [
            _company_row(4, "New North", None, 4),
            _company_row(8, "New South", None, 8),
            _company_row(10, "New Branch", 4, 4),
        ]

    def __call__(self, url, _headers, body, _timeout, _method):
        self.case.assertIsNone(getattr(_read_databases, "connections", None))
        payload = json.loads(body) if body else None
        endpoint = url.split("/json/2/")[-1] if "/json/2/" in url else "/web/version"
        self.calls.append((endpoint, payload))
        if endpoint == "/web/version":
            return 200, {"version": f"{self.major}.0"}
        if endpoint == "res.users/context_get":
            return 200, {"uid": 17}
        if endpoint == "res.users/search_read":
            return 200, [
                {
                    "id": 17,
                    "login": "test@example.invalid",
                    "company_id": [8, "South"],
                    "group_ids": self.groups,
                    "share": False,
                }
            ]
        if endpoint == "res.company/search_read":
            if payload["fields"] == ["id"]:
                return 200, [{"id": identifier} for identifier in _SELECTED]
            requested = payload["domain"][0][2]
            return 200, [row for row in self.hierarchy if row["id"] in requested]
        if endpoint.endswith("/has_access") and endpoint.split("/")[0] in _MODELS:
            return 200, True
        if endpoint == "ir.model.data/search_read":
            if self.fail_at == "external_missing":
                return 200, []
            if self.fail_at == "external_denied":
                return 403, {}
            module, name = native._EXTERNAL.split(".", 1)
            self.case.assertEqual(
                payload["domain"], [["module", "=", module], ["name", "in", [name]]]
            )
            self.case.assertEqual(payload["limit"], 1)
            self.case.assertEqual(
                payload["context"],
                {
                    "allowed_company_ids": list(_SELECTED),
                    "active_test": False,
                    "lang": "en_US",
                    "tz": "UTC",
                },
            )
            return 200, [
                {
                    "id": 996,
                    "module": module,
                    "name": name,
                    "model": "res.partner"
                    if self.fail_at == "external_wrong_model"
                    else "account.account",
                    "res_id": 702 if self.fail_at == "external_wrong_id" else 501,
                }
            ]
        if endpoint == "account.account/search_read":
            self.case.assertEqual(payload["domain"], [["id", "in", [501]]])
            self.case.assertEqual(payload["limit"], 1)
            allowed = tuple(payload["context"]["allowed_company_ids"])
            self.case.assertEqual(
                payload["context"],
                {
                    "allowed_company_ids": list(allowed),
                    "active_test": False,
                    "lang": "en_US",
                    "tz": "UTC",
                },
            )
            board = {
                "id": 501,
                "name": "Private account name",
                "account_type": "expense",
                "company_ids": [
                    company for company in self.actual_members if company in allowed
                ],
                "code": "600100" if allowed == (8,) else "400100",
            }
            if self.fail_at == "generation_changed":
                self.changed = True
            elif self.fail_at == "permission_changed":
                self.groups = [5]
            elif self.fail_at == "hierarchy_changed":
                self.hierarchy = [
                    {**row, "name": "Changed hierarchy"} for row in self.hierarchy
                ]
            elif self.fail_at == "member_extra" and allowed == _SELECTED:
                board["company_ids"] = [8, 4, 10]
            elif self.fail_at == "member_missing" and allowed == _SELECTED:
                board["company_ids"] = [8]
            elif self.fail_at == "member_malformed":
                board["company_ids"] = [8, 8]
            elif self.fail_at == "name_wrong" and allowed == (10,):
                board["name"] = "Changed name"
            elif (
                self.fail_at == "code_wrong"
                and allowed == (4,)
                or self.fail_at == "branch_code_wrong"
                and allowed == (10,)
            ):
                board["code"] = "999"
            elif self.fail_at == "missing_record" and allowed == (8,):
                return 200, []
            elif self.fail_at == "transport_lost":
                raise OSError("Test communication failure")
            self.case.assertEqual(
                set(payload["fields"]),
                {
                    "id",
                    *(
                        tuple(field for field in _FIELDS if field != "code")
                        if allowed == _SELECTED
                        else _FIELDS
                    ),
                },
            )
            return 200, [{field: board[field] for field in payload["fields"]}]
        self.case.fail(f"Unexpected/native write endpoint: {endpoint}")


class CompanyAccountNativeReadbackTests(unittest.TestCase):
    def _fixture(self, major, mode, *, unknown=False):
        transport = _Transport(self, major)
        config = Json2Config(
            "http://127.0.0.1:18069" if mode == "LOCAL" else "https://example.invalid",
            "fictional",
            "fictional-key",
            connection_mode=mode,
            retries=0,
        )
        connector = Json2ReadConnector(config, transport=transport)
        current_choice = connector.verify_company_transfer_choice(
            connector.get_company_transfer_access(), _SELECTED
        )
        _, mapping = mapping_fixtures._fixture(major)
        binding = replace(
            mapping.destination_binding, scope_hash=current_choice.database_scope_hash
        )
        reviewed = OdooReviewedCompanyMapping(
            mapping.source_scope,
            binding,
            current_choice,
            mapping.reviewed_mapping.pairs,
        )
        mapping = replace(
            mapping,
            destination_binding=binding,
            destination_choice=current_choice,
            reviewed_mapping=reviewed,
        )
        owner = native._owner(native._logical_account(mapping), mapping)
        self.assertIsNotNone(owner)
        metadata, _ = native._metadata(mapping, major, mode)
        identity = Json2ReadConnector(
            replace(
                config,
                context={"allowed_company_ids": list(_MEMBERS), "active_test": False},
            ),
            transport=transport,
        ).probe_read_identity(_MODELS)
        prepared = prepare_company_account_create(
            owner,
            mapping,
            metadata=metadata,
            read_identity=identity,
            ownership=native.CompanyAccountNativeCreateTests()._ownership(
                owner, mapping
            ),
            proposed_external_id=native._EXTERNAL,
        )
        receipt = CompanyAccountCreateJournalReceipt(
            prepared.candidate,
            str(uuid4()),
            content_hash("journal snapshot"),
            ExecutionRowAttempt(
                owner.owner_key,
                owner.origin.model.manifest.dataset_id,
                1,
                "account.account",
                "CREATE",
                _FIELDS,
                native._EXTERNAL,
                status=ExecutionRowStatus.OUTCOME_UNKNOWN
                if unknown
                else ExecutionRowStatus.COMMITTED,
                attempt=1,
                odoo_id=None if unknown else 501,
            ),
        )
        transport.calls.clear()
        return (
            prepared,
            mapping,
            receipt,
            Json2CompanyAccountReadbackGateway(config, transport),
            transport,
        )

    def _read(
        self,
        prepared,
        mapping,
        receipt,
        gateway,
        transport,
        *,
        require_current=None,
        cancellation=None,
    ):
        def check():
            if transport.changed:
                raise RuntimeError("generation changed")

        return readback_company_account_create(
            prepared,
            mapping,
            receipt,
            gateway,
            require_current=require_current or check,
            cancellation=cancellation,
        )

    def test_exact_bounded_readback_both_majors_and_modes(self):
        for major, mode, unknown in product(
            (19, 20), ("LOCAL", "REMOTE"), (False, True)
        ):
            with self.subTest(major=major, mode=mode, unknown=unknown):
                fixture = self._fixture(major, mode, unknown=unknown)
                result = self._read(*fixture)
                self.assertEqual(
                    result.status, CompanyAccountReadbackStatus.OBSERVED_MATCH
                )
                self.assertIsNone(result.issue)
                self.assertEqual(result.checked_context_count, 3)
                self.assertEqual(result.observed_membership_count, 2)
                self.assertEqual(result.observed_target_id, 501)
                self.assertEqual(result.recovered_from_unknown, unknown)
                self.assertFalse(result.global_membership_complete)
                self.assertFalse(result.continuation_authorized)
                self.assertNotIn("501", repr(result))
                calls = fixture[-1].calls
                self.assertEqual(
                    sum(
                        endpoint == "ir.model.data/search_read" for endpoint, _ in calls
                    ),
                    1,
                )
                self.assertEqual(
                    [
                        tuple(payload["context"]["allowed_company_ids"])
                        for endpoint, payload in calls
                        if endpoint == "account.account/search_read"
                    ],
                    [_SELECTED, (8,), (4,), (10,)],
                )

    def test_hidden_membership_and_exact_membership_are_observationally_indistinguishable(
        self,
    ):
        # Both standard Odoo majors filter related company records under ordinary
        # read authority. Even all accessible ACTIVE companies do not establish
        # a global inventory, so an unassigned or archived membership can remain hidden.
        for major, mode in product((19, 20), ("LOCAL", "REMOTE")):
            with self.subTest(major=major, mode=mode):
                fixture = self._fixture(major, mode)
                transport = fixture[-1]
                exact = self._read(*fixture)
                exact_requests = tuple(transport.calls)
                self.assertEqual(
                    exact.status, CompanyAccountReadbackStatus.OBSERVED_MATCH
                )
                for hidden_company in (99, 100):
                    # The server intentionally returns exactly the same authorized
                    # projection; neither world grants complete membership authority.
                    transport.actual_members = (*_MEMBERS, hidden_company)
                    transport.calls.clear()
                    hidden = self._read(*fixture)
                    self.assertEqual(hidden, exact)
                    self.assertEqual(tuple(transport.calls), exact_requests)
                    self.assertFalse(hidden.global_membership_complete)
                    self.assertFalse(hidden.continuation_authorized)

    def test_mismatch_and_unknown_never_authorize_retry_or_dependents(self):
        failures = {
            "external_missing": (
                CompanyAccountReadbackStatus.UNKNOWN,
                CompanyAccountReadbackIssue.EXTERNAL_ID_UNAVAILABLE,
            ),
            "external_denied": (
                CompanyAccountReadbackStatus.UNKNOWN,
                CompanyAccountReadbackIssue.READ_AUTHORITY_UNAVAILABLE,
            ),
            "external_wrong_id": (
                CompanyAccountReadbackStatus.MISMATCH,
                CompanyAccountReadbackIssue.EXTERNAL_ID_MISMATCH,
            ),
            "external_wrong_model": (
                CompanyAccountReadbackStatus.MISMATCH,
                CompanyAccountReadbackIssue.EXTERNAL_ID_MISMATCH,
            ),
            "member_extra": (
                CompanyAccountReadbackStatus.MISMATCH,
                CompanyAccountReadbackIssue.MEMBERSHIP_MISMATCH,
            ),
            "member_missing": (
                CompanyAccountReadbackStatus.MISMATCH,
                CompanyAccountReadbackIssue.MEMBERSHIP_MISMATCH,
            ),
            "member_malformed": (
                CompanyAccountReadbackStatus.UNKNOWN,
                CompanyAccountReadbackIssue.READ_AUTHORITY_UNAVAILABLE,
            ),
            "name_wrong": (
                CompanyAccountReadbackStatus.MISMATCH,
                CompanyAccountReadbackIssue.SHARED_FIELDS_MISMATCH,
            ),
            "code_wrong": (
                CompanyAccountReadbackStatus.MISMATCH,
                CompanyAccountReadbackIssue.ROOT_CODE_MISMATCH,
            ),
            "branch_code_wrong": (
                CompanyAccountReadbackStatus.MISMATCH,
                CompanyAccountReadbackIssue.ROOT_CODE_MISMATCH,
            ),
            "missing_record": (
                CompanyAccountReadbackStatus.UNKNOWN,
                CompanyAccountReadbackIssue.TARGET_UNAVAILABLE,
            ),
            "transport_lost": (
                CompanyAccountReadbackStatus.UNKNOWN,
                CompanyAccountReadbackIssue.READ_AUTHORITY_UNAVAILABLE,
            ),
            "generation_changed": (
                CompanyAccountReadbackStatus.UNKNOWN,
                CompanyAccountReadbackIssue.READ_AUTHORITY_UNAVAILABLE,
            ),
            "permission_changed": (
                CompanyAccountReadbackStatus.UNKNOWN,
                CompanyAccountReadbackIssue.READ_AUTHORITY_UNAVAILABLE,
            ),
            "hierarchy_changed": (
                CompanyAccountReadbackStatus.UNKNOWN,
                CompanyAccountReadbackIssue.READ_AUTHORITY_UNAVAILABLE,
            ),
        }
        for major, mode, failure in product((19, 20), ("LOCAL", "REMOTE"), failures):
            with self.subTest(major=major, mode=mode, failure=failure):
                fixture = self._fixture(
                    major, mode, unknown=failure != "external_wrong_id"
                )
                fixture[-1].fail_at = failure
                result = self._read(*fixture)
                self.assertEqual((result.status, result.issue), failures[failure])
                self.assertIsNone(result.observed_target_id)
                self.assertFalse(result.recovered_from_unknown)
                self.assertFalse(result.continuation_authorized)
                self.assertFalse(result.global_membership_complete)
                ports = [endpoint for endpoint, _ in fixture[-1].calls]
                if failure.startswith("external_"):
                    self.assertNotIn("account.account/search_read", ports)
                if failure == "generation_changed":
                    self.assertEqual(ports[-1], "account.account/search_read")

    def test_invalid_intent_or_receipt_never_reads(self):
        prepared, mapping, receipt, gateway, transport = self._fixture(20, "LOCAL")
        for row in (
            replace(receipt.row, row_id=content_hash("unrelated")),
            replace(receipt.row, attempt=0),
            replace(receipt.row, odoo_id=0),
            replace(receipt.row, odoo_id=True),
            replace(receipt.row, status=ExecutionRowStatus.OUTCOME_UNKNOWN),
            replace(receipt.row, status=ExecutionRowStatus.PLANNED),
            replace(receipt.row, proposed_external_id="not.the_intent"),
            replace(receipt.row, field_names=("name",)),
        ):
            with self.subTest(row=row):
                with self.assertRaises(OdooCompanyTransferScopeError):
                    self._read(
                        prepared, mapping, replace(receipt, row=row), gateway, transport
                    )
                self.assertFalse(transport.calls)
        with self.assertRaises(OdooCompanyTransferScopeError):
            self._read(
                replace(prepared, _company_ids=(4, 8)),
                mapping,
                receipt,
                gateway,
                transport,
            )
        self.assertFalse(transport.calls)
        with self.assertRaises(OdooReadbackError):
            gateway.begin_context(
                mapping,
                (10, 4),
                OdooApiScope(
                    content_hash("scope"),
                    (
                        OdooModelScope(
                            "account.account",
                            write_fields=("name",),
                            read_fields=("name",),
                        ),
                    ),
                ),
                lambda: None,
            )
        self.assertFalse(transport.calls)
        with self.assertRaises(OdooSourceCaptureCancelled):
            self._read(
                prepared,
                mapping,
                receipt,
                gateway,
                transport,
                cancellation=lambda: True,
            )
        self.assertFalse(transport.calls)

    def test_generation_checks_close_local_databases_before_network(self):
        fixture = self._fixture(20, "LOCAL")
        with TemporaryDirectory() as directory:
            factory = DuckDbConnectionFactory()
            path = Path(directory) / "binding.duckdb"
            checks = []

            def require_current():
                with (
                    retain_databases_for_operation(),
                    factory.connect(path) as connection,
                ):
                    checks.append(connection.execute("SELECT 1").fetchone())

            result = self._read(*fixture, require_current=require_current)
            self.assertEqual(result.status, CompanyAccountReadbackStatus.OBSERVED_MATCH)
            self.assertTrue(checks)
            self.assertIsNone(getattr(_read_databases, "connections", None))
