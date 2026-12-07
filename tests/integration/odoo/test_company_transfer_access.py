"""Exercise bounded multi-company discovery through the JSON-2 read boundary."""

from __future__ import annotations

import json
import unittest
from dataclasses import replace
from datetime import UTC, datetime
from hashlib import sha256
from itertools import product
from uuid import uuid4

from impodo.adapters.odoo.connectors import Json2Config, Json2ReadConnector
from impodo.domain.odoo.company import OdooCompanySelection
from impodo.domain.odoo.company_mapping import (
    OdooCompanyMappingPair,
    OdooReviewedCompanyMapping,
)
from impodo.domain.odoo.company_transfer import (
    OdooAccountRootCode,
    OdooCompanyTransferScopeError,
    OdooCompanyValueScope,
    qualify_account_code_context,
    require_reviewed_account_root_codes,
)
from impodo.domain.odoo.contracts import (
    ConnectorConfigurationError,
    ConnectorIncompleteResultError,
)
from impodo.domain.odoo.source_company_scope import OdooSourceCompanyScope
from impodo.domain.odoo_database_binding import (
    OdooDatabaseBinding,
    OdooDatabaseBindingRole,
)
from impodo.domain.serialization import content_hash
from impodo.domain.shared.access import ActorIdentity
from impodo.domain.shared.models import FieldMetadata, canonical_json_bytes


def _company_row(company_id, name, parent, root):
    return {
        "id": company_id,
        "name": name,
        "active": True,
        "parent_id": [parent, "Parent"] if parent is not None else False,
        "root_id": [root, "Root"],
    }


class CompanyTransferAccessTests(unittest.TestCase):
    def connector(
        self, *, version="20.0", mode="REMOTE", companies=(3, 7, 9),
        hierarchy=None, rechecked_companies=None, changed_groups=False, context=None,
        scoped_hierarchy=False, changed_selected_hierarchy=False, database="fictional",
    ):
        rows = hierarchy if hierarchy is not None else [
            _company_row(3, "North", None, 3),
            _company_row(7, "South", None, 7),
            _company_row(9, "North branch", 3, 3),
        ]
        calls = []
        identity_reads = 0
        company_reads = 0

        def transport(url, _headers, body, _timeout, _method):
            nonlocal identity_reads, company_reads
            payload = json.loads(body) if body else None
            calls.append((url, payload))
            if url.endswith("/web/version"):
                return 200, {"version": version}
            if url.endswith("/res.users/context_get"):
                return 200, {"uid": 17}
            if url.endswith("/res.users/search_read"):
                identity_reads += 1
                return 200, [{
                    "id": 17,
                    "login": "fictional@example.test",
                    "company_id": [companies[0], "North"],
                    "group_ids": [5] if changed_groups and identity_reads > 1 else [4],
                    "share": False,
                }]
            if url.endswith("/res.company/search_read"):
                if payload["fields"] == ["id"]:
                    company_reads += 1
                    active_companies = (
                        rechecked_companies
                        if company_reads > 1 and rechecked_companies is not None
                        else companies
                    )
                    return 200, [{"id": identifier} for identifier in active_companies]
                if scoped_hierarchy:
                    requested = payload["domain"][0][2]
                    result = [row for row in rows if row["id"] in requested]
                    if changed_selected_hierarchy and len(requested) < len(companies):
                        result = [{**row, "name": "A changed name"} for row in result]
                    return 200, result
                return 200, rows
            if url.endswith("/res.company/has_access"):
                return 200, True
            self.fail("Unexpected company-discovery endpoint")

        return Json2ReadConnector(
            Json2Config(
                base_url="http://127.0.0.1:18069" if mode == "LOCAL" else "https://odoo.example.test",
                database=database,
                api_key="fictional-key",
                connection_mode=mode,
                context=context or {},
            ),
            transport=transport,
        ), calls

    def test_discovery_reads_exactly_the_active_scope_on_both_majors_and_modes(self):
        for version, mode in product(("19.0", "20.0+e"), ("LOCAL", "REMOTE")):
            with self.subTest(version=version, mode=mode):
                connector, calls = self.connector(version=version, mode=mode)
                access = connector.get_company_transfer_access()
                self.assertEqual(access.odoo_major, int(version.split(".")[0]))
                self.assertEqual(access.context.allowed_company_ids, (3, 7, 9))
                self.assertEqual(
                    [(entry.company.company_id, entry.parent_company_id, entry.root_company_id)
                     for entry in access.companies],
                    [(3, None, 3), (7, None, 7), (9, 3, 3)],
                )
                self.assertEqual(access.choose_company_context((9, 3, 7)), (3, 7, 9))
                self.assertEqual(access.choose_company_context((9, 7)), (7, 9))
                self.assertEqual(access.choose_company_context((9,)), (9,))
                self.assertEqual(len(calls), 10)
                hierarchy = [
                    payload for url, payload in calls
                    if url.endswith("/res.company/search_read") and payload["fields"] != ["id"]
                ]
                self.assertEqual(hierarchy, [{
                    "domain": [["id", "in", [3, 7, 9]], ["active", "=", True]],
                    "fields": ["id", "name", "active", "parent_id", "root_id"],
                    "limit": 4,
                    "order": "id asc",
                    "context": {"allowed_company_ids": [3, 7, 9], "active_test": True},
                }])
                for bad in ((), (False,), (3, 3), (3, 99)):
                    with self.assertRaises(OdooCompanyTransferScopeError):
                        access.choose_company_context(bad)

    def test_selected_scope_is_independently_read_in_exact_order(self):
        for version, mode in product(("19.0", "20.0"), ("LOCAL", "REMOTE")):
            with self.subTest(version=version, mode=mode):
                connector, calls = self.connector(
                    version=version, mode=mode, scoped_hierarchy=True,
                )
                discovery = connector.get_company_transfer_access()
                choice = connector.verify_company_transfer_choice(discovery, (9, 7))
                self.assertEqual(choice.selected.context.allowed_company_ids, (7, 9))
                self.assertEqual(choice.selected.identity.principal_hash, discovery.identity.principal_hash)
                self.assertNotEqual(choice.selected.identity.context_hash, discovery.identity.context_hash)
                self.assertEqual(
                    [entry.company.company_id for entry in choice.selected.companies], [7, 9]
                )
                # Discovery also preserves the root evidence for the selected branch.
                self.assertEqual(choice.selected.companies[1].root_company_id, 3)
                self.assertEqual(
                    choice.discovery.companies[0].company.company_id, 3,
                )
                selected_calls = [
                    (url, payload) for url, payload in calls
                    if payload and payload.get("context", {}).get("allowed_company_ids") == [7, 9]
                ]
                self.assertEqual(len(selected_calls), 9)
                self.assertEqual([
                    payload["domain"] for url, payload in selected_calls
                    if url.endswith("/res.company/search_read") and payload["fields"] != ["id"]
                ], [[["id", "in", [7, 9]], ["active", "=", True]]])

    def test_all_active_selection_pins_the_primary_company_and_exact_list(self):
        for version, mode in product(("19.0", "20.0"), ("LOCAL", "REMOTE")):
            with self.subTest(version=version, mode=mode):
                connector, calls = self.connector(
                    version=version, mode=mode, companies=(7, 3, 9), scoped_hierarchy=True,
                )
                discovery = connector.get_company_transfer_access()
                choice = connector.verify_company_transfer_choice(discovery, (3, 9, 7))
                self.assertEqual(choice.selected.context.allowed_company_ids, (7, 3, 9))
                self.assertEqual(choice.selected.identity.context_hash, discovery.identity.context_hash)
                self.assertEqual(calls[-1][1]["context"]["allowed_company_ids"], [7, 3, 9])

    def test_reviewed_company_mapping_binds_distinct_verified_contexts(self):
        for version, mode in product(("19.0", "20.0"), ("LOCAL", "REMOTE")):
            with self.subTest(version=version, mode=mode):
                source, _ = self.connector(version=version, mode=mode, scoped_hierarchy=True)
                destination, _ = self.connector(
                    version=version, mode=mode, companies=(4, 8, 10),
                    database="fictional_destination", scoped_hierarchy=True,
                    hierarchy=[_company_row(4, "New North", None, 4),
                               _company_row(8, "New South", None, 8),
                               _company_row(10, "New branch", 4, 4)],
                )
                source_choice = source.verify_company_transfer_choice(
                    source.get_company_transfer_access(), (3, 7, 9),
                )
                destination_choice = destination.verify_company_transfer_choice(
                    destination.get_company_transfer_access(), (4, 8, 10),
                )
                scope = OdooSourceCompanyScope(
                    str(uuid4()), str(uuid4()), content_hash("source_generation"), source_choice,
                )
                binding = OdooDatabaseBinding(
                    str(uuid4()), scope.project_id, "fictional_organization",
                    OdooDatabaseBindingRole.DESTINATION, destination_choice.database_scope_hash,
                    content_hash("destination_generation"), ActorIdentity("local", "operator", "Operator"),
                    datetime.now(UTC), str(uuid4()),
                )
                pairs = tuple(OdooCompanyMappingPair(*pair) for pair in ((9, 10), (3, 4), (7, 8)))
                mapping = OdooReviewedCompanyMapping(scope, binding, destination_choice, pairs)
                self.assertEqual(mapping.pairs, tuple(sorted(pairs)))
                self.assertEqual(mapping.content_hash, replace(mapping, pairs=tuple(reversed(pairs))).content_hash)
                self.assertNotIn("New North", repr(mapping))
                rechecked = destination.verify_company_transfer_choice(
                    destination.get_company_transfer_access(), (4, 8, 10),
                )
                mapping.require_current(scope, binding, rechecked)
                for bad_pairs in (pairs[:-1], (pairs[0], pairs[1], pairs[1]),
                                  (pairs[0], pairs[1], OdooCompanyMappingPair(7, 4)),
                                  (pairs[0], OdooCompanyMappingPair(3, 8), OdooCompanyMappingPair(7, 4)),
                                  (OdooCompanyMappingPair(9, 8), pairs[1], OdooCompanyMappingPair(7, 10))):
                    with self.assertRaises(OdooCompanyTransferScopeError):
                        replace(mapping, pairs=bad_pairs)
                with self.assertRaisesRegex(OdooCompanyTransferScopeError, "separate compatible"):
                    replace(mapping, destination_choice=source_choice,
                            destination_binding=replace(binding, scope_hash=source_choice.database_scope_hash))
                other_major = 20 if version == "19.0" else 19
                incompatible_choice = replace(
                    destination_choice,
                    discovery=replace(destination_choice.discovery, odoo_major=other_major),
                    selected=replace(destination_choice.selected, odoo_major=other_major),
                )
                with self.assertRaisesRegex(OdooCompanyTransferScopeError, "separate compatible"):
                    replace(mapping, destination_choice=incompatible_choice)
                source_branch = source.verify_company_transfer_choice(
                    source.get_company_transfer_access(), (9,),
                )
                destination_branch = destination.verify_company_transfer_choice(
                    destination.get_company_transfer_access(), (10,),
                )
                branch = OdooReviewedCompanyMapping(
                    replace(scope, choice=source_branch), binding, destination_branch,
                    (OdooCompanyMappingPair(9, 10),),
                )
                self.assertNotEqual(branch.content_hash, mapping.content_hash)
                with self.assertRaisesRegex(OdooCompanyTransferScopeError, "mapping changed"):
                    mapping.require_current(scope, replace(binding, generation_hash=content_hash("reset")), rechecked)
                with self.assertRaisesRegex(OdooCompanyTransferScopeError, "mapping changed"):
                    mapping.require_current(replace(scope, generation_hash=content_hash("source_reset")), binding, rechecked)
                changed_permission = replace(
                    rechecked,
                    discovery=replace(rechecked.discovery, identity=replace(
                        rechecked.discovery.identity, permission_hash=content_hash("new_permissions"),
                    )),
                    selected=replace(rechecked.selected, identity=replace(
                        rechecked.selected.identity, permission_hash=content_hash("new_permissions"),
                    )),
                )
                with self.assertRaisesRegex(OdooCompanyTransferScopeError, "mapping changed"):
                    mapping.require_current(scope, binding, changed_permission)

    def test_selected_hierarchy_drift_or_stale_presented_choices_are_rejected(self):
        connector, _ = self.connector(
            scoped_hierarchy=True, changed_selected_hierarchy=True,
        )
        discovery = connector.get_company_transfer_access()
        with self.assertRaisesRegex(ConnectorIncompleteResultError, "access changed"):
            connector.verify_company_transfer_choice(discovery, (7, 9))
        other, _ = self.connector(
            scoped_hierarchy=True, hierarchy=[
                _company_row(3, "Renamed North", None, 3),
                _company_row(7, "South", None, 7),
                _company_row(9, "North branch", 3, 3),
            ],
        )
        with self.assertRaisesRegex(ConnectorIncompleteResultError, "access changed"):
            other.verify_company_transfer_choice(discovery, (7, 9))

    def test_existing_single_company_context_hash_still_matches_the_probe(self):
        connector, _ = self.connector(context={"allowed_company_ids": [7]})
        identity = connector.probe_read_identity(("res.company",))
        self.assertEqual(
            identity.context_hash,
            OdooCompanySelection(identity.target_hash, 7, "South").context_hash,
        )
        # Prove the refactored helper retains the exact existing contract hash.
        previous_hash = "sha256:" + sha256(canonical_json_bytes({
            "contract_version": 4,
            "kind": "ODOO_AVAILABLE_COMPANY_SCOPE",
            "primary_company_id": 7,
            "allowed_company_ids": (7,),
        })).hexdigest()
        self.assertEqual(identity.context_hash, previous_hash)

    def test_discovery_never_silently_widens_a_saved_operation_context(self):
        connector, calls = self.connector(context={"allowed_company_ids": [3]})
        with self.assertRaisesRegex(ConnectorConfigurationError, "before specifying"):
            connector.get_company_transfer_access()
        self.assertEqual(calls, [])

    def test_incomplete_or_inconsistent_hierarchies_fail_closed(self):
        north = _company_row(3, "North", None, 3)
        south = _company_row(7, "South", None, 7)
        branch = _company_row(9, "North branch", 3, 3)
        for rows in (
            [north, branch],
            [north, south, branch, _company_row(10, "Outside", None, 10)],
            [north, south, north],
            [north, south, {**branch, "active": False}],
            [north, south, {**branch, "root_id": ["3", "North"]}],
            [north, south, _company_row(9, "Incorrect branch", 3, 7)],
            [_company_row(3, "Cycle A", 7, 99), _company_row(7, "Cycle B", 3, 99),
             _company_row(9, "Other", None, 9)],
        ):
            with self.subTest(rows=rows):
                connector, _ = self.connector(hierarchy=rows)
                with self.assertRaises(ConnectorIncompleteResultError):
                    connector.get_company_transfer_access()

    def test_unavailable_ancestor_blocks_only_the_affected_choice(self):
        connector, _ = self.connector(hierarchy=[
            _company_row(3, "North", None, 3),
            _company_row(7, "South", None, 7),
            _company_row(9, "Unavailable root branch", 99, 99),
        ])
        access = connector.get_company_transfer_access()
        self.assertEqual(access.choose_company_context((3, 7)), (3, 7))
        with self.assertRaisesRegex(OdooCompanyTransferScopeError, "Unavailable root branch"):
            access.choose_company_context((9,))

    def test_company_or_permission_drift_invalidates_discovery(self):
        for kwargs in (
            {"rechecked_companies": (3, 7)},
            {"changed_groups": True},
        ):
            with self.subTest(kwargs=kwargs):
                connector, _ = self.connector(**kwargs)
                with self.assertRaisesRegex(ConnectorIncompleteResultError, "changed during discovery"):
                    connector.get_company_transfer_access()

    def test_new_capability_needs_a_qualified_final_version(self):
        for version in ("19.0a1", "20.0a1", "saas-19.3", "21.0"):
            with self.subTest(version=version):
                connector, calls = self.connector(version=version)
                with self.assertRaises(ConnectorConfigurationError):
                    connector.get_company_transfer_access()
                self.assertEqual(len(calls), 1)

    def test_account_code_policy_requires_the_qualified_metadata_on_both_majors(self):
        code = FieldMetadata(
            name="code", type="char", label="Code", readonly=False,
            stored=False, company_dependent=False, exportable=True, searchable=True,
        )
        storage = replace(code, name="code_store", stored=True, company_dependent=True)
        membership = replace(
            code, name="company_ids", type="many2many", stored=True,
            relation="res.company",
        )
        for major in (19, 20):
            fields = {"code": code, "code_store": storage, "company_ids": membership}
            rule = qualify_account_code_context(major, fields)
            self.assertEqual(rule.odoo_major, major)
            self.assertEqual(rule.model, "account.account")
            self.assertEqual(rule.field, "code")
            self.assertEqual(rule.value_scope, OdooCompanyValueScope.ROOT_COMPANY)
            self.assertEqual(rule.membership_field, "company_ids")
            for changed in (
                {**fields, "code": replace(code, stored=True)},
                {**fields, "code": replace(code, readonly=True)},
                {**fields, "code_store": replace(storage, company_dependent=False)},
                {**fields, "company_ids": replace(membership, relation="res.partner")},
                {"code": code, "company_ids": membership},
            ):
                with self.assertRaises(OdooCompanyTransferScopeError):
                    qualify_account_code_context(major, changed)

    def test_account_root_codes_require_every_membership_and_consistent_roots(self):
        for version in ("19.0", "20.0"):
            with self.subTest(version=version):
                connector, _ = self.connector(version=version)
                access = connector.get_company_transfer_access()
                self.assertEqual(
                    require_reviewed_account_root_codes(
                        access, selected_company_ids=(3, 7, 9),
                        member_company_ids=(3, 7, 9),
                        codes_by_company={3: "400000", 7: "411000", 9: "400000"},
                    ),
                    (OdooAccountRootCode(3, "400000"), OdooAccountRootCode(7, "411000")),
                )
                for codes in (
                    {3: "400000"},
                    {3: "400000", 7: None},
                    {3: "400000", 7: ""},
                    {3: "400000", 7: " 411000"},
                    {3: "400000", 7: "x" * 65},
                    {3: "400000", 7: "411000", 9: "400000"},
                ):
                    with self.assertRaises(OdooCompanyTransferScopeError):
                        require_reviewed_account_root_codes(
                            access, selected_company_ids=(3, 7, 9),
                            member_company_ids=(3, 7), codes_by_company=codes,
                        )
                with self.assertRaisesRegex(OdooCompanyTransferScopeError, "same root"):
                    require_reviewed_account_root_codes(
                        access, selected_company_ids=(3, 7, 9),
                        member_company_ids=(3, 9),
                        codes_by_company={3: "400000", 9: "410000"},
                    )
                with self.assertRaises(OdooCompanyTransferScopeError):
                    require_reviewed_account_root_codes(
                        access, selected_company_ids=(3,), member_company_ids=(3, 7),
                        codes_by_company={3: "400000", 7: "411000"},
                    )


if __name__ == "__main__":
    unittest.main()
