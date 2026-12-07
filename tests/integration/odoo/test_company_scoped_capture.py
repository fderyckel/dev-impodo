"""Exercise real local draft ownership and model-neutral bounded JSON-2 capture."""

from __future__ import annotations

import json
import unittest
from datetime import date
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from impodo.adapters.duckdb.migration_foundation_database import (
    MigrationFoundationDatabase,
)
from impodo.adapters.duckdb.migration_foundation_repository import (
    MigrationFoundationRepository,
)
from impodo.adapters.duckdb.odoo_database_binding_repository import (
    DuckDbOdooDatabaseBindingRepository,
)
from impodo.adapters.duckdb.request_timing import collect_duckdb_request_timings
from impodo.adapters.odoo.company_scoped_capture import Json2CompanyScopedCapture
from impodo.adapters.odoo.connectors import Json2Config, Json2ReadConnector
from impodo.adapters.protected_evidence.credential_vault import MemorySecretStore
from impodo.adapters.protected_odoo_source_company_scope import (
    ProtectedOdooSourceCompanyScopeStore,
)
from impodo.adapters.protected_project_evidence_store import (
    ProtectedProjectEvidenceStore,
)
from impodo.application.data_version.company_scoped_capture import (
    CompanyScopedCaptureService,
)
from impodo.application.data_version.odoo_company_scope import (
    DataVersionOdooCompanyScopeService,
)
from impodo.application.data_version.service import DataVersionService
from impodo.application.data_version.source_packages import (
    DataVersionSourcePackage,
    DataVersionSourcePackageService,
    SourcePackageOrigin,
    SourcePackageState,
)
from impodo.application.odoo_database_binding_service import OdooDatabaseBindingService
from impodo.application.project.service import MigrationProjectService
from impodo.application.run.service import MigrationRunService
from impodo.application.workspace.access import WorkspaceAccessService
from impodo.application.workspace.service import MigrationWorkspaceService
from impodo.domain.odoo.company_scoped_capture import OdooCompanyCaptureSelection
from impodo.domain.odoo.company_transfer import (
    OdooCompanyTransferScopeError,
    OdooCompanyValueScope,
)
from impodo.domain.odoo_database_binding import (
    OdooDatabaseBinding,
    OdooDatabaseBindingRole,
)
from impodo.domain.odoo_source_capture import (
    OdooSourceCaptureCancelled,
    OdooSourceCaptureConfigurationError,
    OdooSourceCaptureConsistencyError,
    OdooSourceCaptureLimitError,
)
from impodo.domain.project.foundation import MigrationConflictError, utc_now
from impodo.domain.shared.access import LOCAL_ACTOR, CapabilityAuthorizationPolicy
from impodo.web.composition.page_reads import run_local_operation_sync
from tests.support.database_probe import count_duckdb_statements

ACCOUNT_SELECTION = OdooCompanyCaptureSelection(
    "account.account", ("name", "active", "account_type", "code")
)


class FictionalAccountsOdoo:
    """Independent record fixture: shared, equal-code distinct, and archived."""

    def __init__(self, version, mode):
        self.version = version
        self.model = "account.account"
        self.config = Json2Config(
            base_url="http://127.0.0.1:18069"
            if mode == "LOCAL"
            else "https://fictional.example.test",
            database="fictional",
            api_key="fictional-reader",
            connection_mode=mode,
            retries=0,
        )
        self.calls = []
        self.value_reads = {}
        self.failure = ""
        self.on_value = None
        self.companies = (3, 7, 9)
        self.records = (
            (
                101,
                "Trade receivables",
                "asset_receivable",
                True,
                (3, 7),
                {3: "400000", 7: "411000", 9: "400000"},
            ),
            (
                102,
                "Office expenses",
                "expense",
                True,
                (3, 99),
                {3: "600100", 9: "600100"},
            ),
            (103, "Office expenses", "expense", False, (7,), {7: "600100"}),
            (104, "Incomplete account", "expense", True, (7,), {7: False}),
        )

    def read_transport(self, url, _headers, body, _timeout, _method):
        payload = json.loads(body) if body else {}
        self.calls.append((url, payload))
        return 200, self._dispatch(url, payload)

    def raw_transport(self, url, headers, body, timeout, method, max_bytes):
        status, payload = self.read_transport(url, headers, body, timeout, method)
        result = json.dumps(payload).encode()
        self.assert_bound(len(result), max_bytes)
        return status, result

    @staticmethod
    def assert_bound(size, maximum):
        if size > maximum:
            raise AssertionError("Fixture exceeded requested bytes")

    def _dispatch(self, url, payload):
        if url.endswith("/web/version"):
            return {"version": self.version}
        if url.endswith("/res.users/context_get"):
            return {"uid": 17}
        if url.endswith("/res.users/search_read"):
            return [
                {
                    "id": 17,
                    "login": "reader@example.test",
                    "company_id": [3, "North"],
                    "group_ids": [4],
                    "share": False,
                }
            ]
        if url.endswith("/res.company/search_read"):
            if payload["fields"] == ["id"]:
                return [{"id": item} for item in self.companies]
            rows = [
                {
                    "id": 3,
                    "name": "North",
                    "active": True,
                    "parent_id": False,
                    "root_id": [3, "North"],
                },
                {
                    "id": 7,
                    "name": "South",
                    "active": True,
                    "parent_id": False,
                    "root_id": [7, "South"],
                },
                {
                    "id": 9,
                    "name": "Branch",
                    "active": True,
                    "parent_id": [3, "North"],
                    "root_id": [3, "North"],
                },
            ]
            requested = payload["domain"][0][2]
            return [row for row in rows if row["id"] in requested]
        if url.endswith("/has_access"):
            return True
        if url.endswith(f"/{self.model}/fields_get"):
            return self._metadata()
        if url.endswith(f"/{self.model}/search_count") or url.endswith(
            f"/{self.model}/search_read"
        ):
            return self._accounts(url, payload)
        raise AssertionError("Unexpected endpoint in Accounts capture")

    def _metadata(self):
        def field(kind, **changes):
            return {
                "type": kind,
                "store": True,
                "readonly": False,
                "company_dependent": False,
                "exportable": True,
                "searchable": True,
                **changes,
            }

        return {
            "account_type": field(
                "selection",
                selection=[["asset_receivable", "Receivable"], ["expense", "Expense"]],
            ),
            "active": field("boolean"),
            "code": field("char", store=False),
            "code_store": field("char", company_dependent=self.failure != "schema"),
            "company_ids": field("many2many", relation="res.company"),
            "name": field("char", translate=True),
            "write_date": field("datetime", readonly=True),
        }

    def _accounts(self, url, payload):
        context = tuple(payload["context"]["allowed_company_ids"])
        if payload["context"]["active_test"] is not False:
            raise AssertionError("Do not exclude archived accounts")
        wide = len(context) > 1
        rows = []
        is_values = url.endswith("search_read") and payload["fields"] != ["id"]
        if is_values:
            self.value_reads[context] = self.value_reads.get(context, 0) + 1
            if self.on_value is not None:
                self.on_value()
        for identifier, name, kind, active, members, codes in self.records:
            if not any(company in codes for company in context):
                continue
            visible_members = [
                member
                for member in members
                if member in context or (wide and member == 99)
            ]
            code = codes.get(context[0], False)
            if self.failure == "root" and context == (9,) and identifier == 101:
                code = "999999"
            if (
                self.failure == "drift"
                and context == (7,)
                and self.value_reads.get(context, 0) > 1
            ):
                code = "888888"
            if self.failure == "membership" and context == (7,) and identifier == 101:
                visible_members = []
            if self.failure == "shared" and context == (7,) and identifier == 101:
                name = "Changed shared name"
            row = {
                "id": identifier,
                "write_date": "2026-10-01 10:00:00",
                "name": name,
                "account_type": kind,
                "active": active,
                "code": code,
                "company_ids": visible_members,
            }
            for field, operator, value in payload["domain"]:
                if field != "id":
                    raise AssertionError("Unexpected account filter")
                if (operator == ">" and identifier <= value) or (
                    operator == "<=" and identifier > value
                ):
                    break
            else:
                rows.append(row)
        if url.endswith("search_count"):
            return (
                payload["limit"]
                if self.failure == "limit"
                else min(len(rows), payload["limit"])
            )
        rows.sort(key=lambda row: row["id"], reverse=payload["order"] == "id desc")
        return [
            {key: row[key] for key in payload["fields"]}
            for row in rows[: payload["limit"]]
        ]

    def choose(self, ids):
        reader = Json2ReadConnector(self.config, transport=self.read_transport)
        discovery = reader.get_company_transfer_access()
        return reader.verify_company_transfer_choice(discovery, ids)

    def gateway(self):
        return Json2CompanyScopedCapture(
            self.config,
            read_transport=self.read_transport,
            capture_transport=self.raw_transport,
        )


class FictionalOtherModelOdoo(FictionalAccountsOdoo):
    """The same JSON-2 transport with a different model and field contract."""

    def __init__(self, version, mode, *, model, fields, rows):
        super().__init__(version, mode)
        self.model = model
        self.fields = fields
        self.rows = rows

    def _metadata(self):
        return self.fields

    def _accounts(self, url, payload):
        context = tuple(payload["context"]["allowed_company_ids"])
        if payload["context"]["active_test"] is not False:
            raise AssertionError("The generic reader must preserve archived records")
        rows = self.rows[context]
        if url.endswith("search_read") and payload["fields"] != ["id"]:
            self.value_reads[context] = self.value_reads.get(context, 0) + 1
        rows = [
            row
            for row in rows
            if all(
                (operator == ">" and row["id"] > value)
                or (operator == "<=" and row["id"] <= value)
                for field, operator, value in payload["domain"]
            )
        ]
        if url.endswith("search_count"):
            return min(len(rows), payload["limit"])
        rows = sorted(
            rows, key=lambda row: row["id"], reverse=payload["order"] == "id desc"
        )
        return [
            {key: row[key] for key in payload["fields"]}
            for row in rows[: payload["limit"]]
        ]


def _field(kind, **changes):
    return {
        "type": kind,
        "store": True,
        "readonly": False,
        "company_dependent": False,
        "exportable": True,
        "searchable": True,
        **changes,
    }


def _row(identifier, **values):
    return {"id": identifier, "write_date": "2026-10-01 10:00:00", **values}


def _partner_fixture(version, mode):
    shared = _row(
        101,
        name="Shared customer",
        birthday="2000-01-15",
        company_id=False,
        country_id=[10, "A"],
    )
    north = _row(
        102,
        name="North customer",
        birthday=False,
        company_id=[3, "North"],
        country_id=[10, "A"],
    )
    south = _row(
        103,
        name="South customer",
        birthday=False,
        company_id=[7, "South"],
        country_id=[20, "B"],
    )
    return FictionalOtherModelOdoo(
        version,
        mode,
        model="res.partner",
        fields={
            "name": _field("char"),
            "birthday": _field("date"),
            "company_id": _field("many2one", relation="res.company"),
            "country_id": _field("many2one", relation="res.country"),
            "write_date": _field("datetime", readonly=True),
        },
        rows={
            (3, 7, 9): [shared, north, south],
            (3,): [shared, north],
            (7,): [shared, south],
            (9,): [shared, north],
        },
    )


def _global_fixture(version, mode):
    # A model with no company membership and an editable context projection.
    # Equal physical IDs and root hierarchy must not imply equal context values.
    def item(value):
        return _row(101, name="Shared record", factor=1.25, contextual_value=value)

    return FictionalOtherModelOdoo(
        version,
        mode,
        model="x_custom.measure",
        fields={
            "name": _field("char"),
            "factor": _field("float"),
            "contextual_value": _field("char", store=False),
            "write_date": _field("datetime", readonly=True),
        },
        rows={
            (3, 7, 9): [item("North")],
            (3,): [item("North")],
            (7,): [item(False)],
            (9,): [item("Branch")],
        },
    )


class CompanyScopedCaptureTests(unittest.TestCase):
    def fixture(
        self,
        *,
        version="20.0",
        mode="REMOTE",
        ids=(3, 7, 9),
        fake_factory=FictionalAccountsOdoo,
    ):
        root = Path(self.enterContext(TemporaryDirectory()))
        database = MigrationFoundationDatabase(root)
        repository = MigrationFoundationRepository(database)
        authorization = CapabilityAuthorizationPolicy()
        projects = MigrationProjectService(repository, authorization)
        version_service = DataVersionService(repository, authorization)
        runs = MigrationRunService(repository, authorization)
        workspaces = MigrationWorkspaceService(repository, authorization)
        packages = DataVersionSourcePackageService(repository, authorization)
        project = projects.create(
            actor=LOCAL_ACTOR,
            display_name="Fictional chart transfer",
            migration_purpose="Transfer accounts",
            source_system_identity="Fictional Odoo",
        )
        data = version_service.create(
            project.project_id,
            actor=LOCAL_ACTOR,
            expected_workspace_revision=project.optimistic_revision,
            purpose="AUTHORING",
            label="Accounts",
        )
        project = projects.get(project.project_id, actor=LOCAL_ACTOR)
        run = runs.create(
            project.project_id,
            actor=LOCAL_ACTOR,
            expected_workspace_revision=project.optimistic_revision,
            data_version_id=data.data_version_id,
            purpose="AUTHORING",
            label="Accounts",
        )
        project = projects.get(project.project_id, actor=LOCAL_ACTOR)
        workspace = workspaces.create(
            project.project_id,
            actor=LOCAL_ACTOR,
            expected_workspace_revision=project.optimistic_revision,
            data_version_id=data.data_version_id,
            migration_run_id=run.migration_run_id,
            display_name="Accounts",
        )
        packages.replace_draft(
            DataVersionSourcePackage(
                data_version_id=data.data_version_id,
                project_id=project.project_id,
                revision=1,
                origin=SourcePackageOrigin.ODOO,
                state=SourcePackageState.DRAFT,
                files=(),
                catalogs=(),
                configurations=(),
                datasets=(),
                updated_at=utc_now(),
            ),
            actor=LOCAL_ACTOR,
            expected_package_revision=None,
        )
        fake = fake_factory(version, mode)
        choice = fake.choose(ids)
        access = WorkspaceAccessService(repository, authorization)
        ledger = DuckDbOdooDatabaseBindingRepository(database)
        binding_service = OdooDatabaseBindingService(
            access, authorization, ledger, review_admission=lambda *_: None
        )
        generation = ledger.current(
            "fictional-organization", choice.database_scope_hash
        )
        binding = ledger.bind(
            OdooDatabaseBinding(
                workspace.workspace_id,
                project.project_id,
                generation.organization_id,
                OdooDatabaseBindingRole.SOURCE,
                generation.scope_hash,
                generation.generation_hash,
                LOCAL_ACTOR.identity,
                utc_now(),
                str(uuid4()),
            ),
            expected_generation_hash=generation.generation_hash,
        )
        scope_service = DataVersionOdooCompanyScopeService(
            packages,
            access,
            binding_service,
            ProtectedOdooSourceCompanyScopeStore(
                ProtectedProjectEvidenceStore(root, MemorySecretStore())
            ),
            local_operation=run_local_operation_sync,
        )
        draft = scope_service.save(
            binding, choice, actor=LOCAL_ACTOR, expected_package_revision=1
        )
        return (
            fake,
            scope_service,
            CompanyScopedCaptureService(scope_service),
            binding,
            repository,
            draft,
        )

    def test_accounts_capture_distinct_records_and_context_observations_on_both_versions(
        self,
    ):
        for version, mode in product(("19.0", "20.0"), ("LOCAL", "REMOTE")):
            with self.subTest(version=version, mode=mode):
                fake, _, service, binding, repository, draft = self.fixture(
                    version=version, mode=mode
                )
                gateway = fake.gateway()
                with (
                    count_duckdb_statements() as sql,
                    collect_duckdb_request_timings() as timings,
                ):
                    plan = service.prepare(
                        binding,
                        gateway,
                        selection=ACCOUNT_SELECTION,
                        actor=LOCAL_ACTOR,
                        expected_package_revision=draft.revision,
                    )
                self.assertLessEqual(timings.connection_count, 6)
                self.assertLessEqual(timings.schema_check_count, 6)
                self.assertLessEqual(len(sql), 85)
                self.assertEqual(fake.value_reads, {})
                start = len(fake.calls)
                with (
                    count_duckdb_statements() as sql,
                    collect_duckdb_request_timings() as timings,
                ):
                    result = service.capture(binding, gateway, plan, actor=LOCAL_ACTOR)
                self.assertLessEqual(timings.connection_count, 6)
                self.assertLessEqual(timings.schema_check_count, 6)
                self.assertLessEqual(len(sql), 85)
                self.assertEqual(result.row_count, 4)
                self.assertEqual(result.context_row_counts, (4, 2, 3, 2))
                self.assertEqual(result.observation_count, 11)
                self.assertFalse(result.global_membership_complete)
                self.assertEqual(
                    [item.record_id for item in result.records], [101, 102, 103, 104]
                )
                shared, north, south, incomplete = result.records
                self.assertEqual(
                    dict(shared.broad_relationships)["company_ids"], (3, 7)
                )
                self.assertEqual(
                    [
                        (
                            item.company_id,
                            dict(item.values)["code"],
                            dict(item.relationships)["company_ids"],
                        )
                        for item in shared.observations
                    ],
                    [(3, "400000", (3,)), (7, "411000", (7,)), (9, "400000", ())],
                )
                self.assertEqual(
                    dict(north.broad_relationships)["company_ids"], (3, 99)
                )
                self.assertEqual(
                    dict(north.observations[0].values)["code"],
                    dict(south.observations[0].values)["code"],
                )
                self.assertFalse(dict(south.shared_values)["active"])
                self.assertIsNone(dict(incomplete.observations[0].values)["code"])
                self.assertEqual(
                    fake.value_reads, {(3, 7, 9): 2, (3,): 2, (7,): 2, (9,): 2}
                )
                account_calls = [
                    (url, body)
                    for url, body in fake.calls[start:]
                    if url.endswith(
                        (
                            "/account.account/search_count",
                            "/account.account/search_read",
                        )
                    )
                ]
                self.assertEqual(
                    [
                        body["context"]["allowed_company_ids"]
                        for _, body in account_calls[:4]
                    ],
                    [[3, 7, 9], [3], [7], [9]],
                )
                self.assertTrue(
                    all(url.endswith("search_count") for url, _ in account_calls[:4])
                )
                self.assertTrue(
                    all(
                        "code_store" not in body.get("fields", [])
                        for _, body in account_calls
                    )
                )
                self.assertEqual(
                    repository.get_source_package(draft.data_version_id), draft
                )

    def test_same_engine_handles_many2one_membership_and_no_membership_on_both_majors(
        self,
    ):
        for version, mode, factory in product(
            ("19.0", "20.0"),
            ("LOCAL", "REMOTE"),
            (_partner_fixture, _global_fixture),
        ):
            with self.subTest(version=version, mode=mode, model=factory.__name__):
                fake, _, service, binding, repository, draft = self.fixture(
                    version=version,
                    mode=mode,
                    fake_factory=factory,
                )
                if factory is _partner_fixture:
                    selection = OdooCompanyCaptureSelection(
                        fake.model,
                        ("name", "birthday"),
                        ("country_id",),
                    )
                else:
                    selection = OdooCompanyCaptureSelection(
                        fake.model,
                        ("name", "factor", "contextual_value"),
                    )
                gateway = fake.gateway()
                plan = service.prepare(
                    binding,
                    gateway,
                    selection=selection,
                    actor=LOCAL_ACTOR,
                    expected_package_revision=draft.revision,
                )
                result = service.capture(binding, gateway, plan, actor=LOCAL_ACTOR)
                self.assertEqual(result.model, fake.model)
                self.assertEqual(
                    repository.get_source_package(draft.data_version_id), draft
                )
                if factory is _partner_fixture:
                    self.assertEqual(result.membership_field, "company_id")
                    self.assertEqual(result.context_row_counts, (3, 2, 2, 2))
                    self.assertEqual(
                        [record.record_id for record in result.records], [101, 102, 103]
                    )
                    shared, north, south = result.records
                    self.assertEqual(
                        dict(shared.shared_values)["birthday"], date(2000, 1, 15)
                    )
                    self.assertEqual(dict(shared.broad_relationships)["company_id"], ())
                    self.assertEqual(
                        dict(north.broad_relationships)["company_id"], (3,)
                    )
                    self.assertEqual(
                        dict(south.broad_relationships)["company_id"], (7,)
                    )
                    self.assertEqual(
                        dict(south.observations[0].relationships)["country_id"], (20,)
                    )
                    self.assertIn("res.country", plan.spec.readable_models)
                else:
                    self.assertIsNone(result.membership_field)
                    self.assertEqual(result.row_count, 1)
                    self.assertEqual(result.context_row_counts, (1, 1, 1, 1))
                    (record,) = result.records
                    self.assertEqual(record.broad_relationships, ())
                    self.assertEqual(dict(record.shared_values)["factor"], 1.25)
                    self.assertEqual(
                        [
                            dict(observation.values)["contextual_value"]
                            for observation in record.observations
                        ],
                        ["North", None, "Branch"],
                    )
                    self.assertEqual(
                        plan.spec.scoped_fields[0].scope, OdooCompanyValueScope.COMPANY
                    )

    def test_model_can_capture_only_contextual_fields_without_name_or_active(self):
        fake, _, service, binding, _, draft = self.fixture(fake_factory=_global_fixture)
        gateway = fake.gateway()
        selection = OdooCompanyCaptureSelection(fake.model, ("contextual_value",))
        plan = service.prepare(
            binding,
            gateway,
            selection=selection,
            actor=LOCAL_ACTOR,
            expected_package_revision=draft.revision,
        )
        result = service.capture(binding, gateway, plan, actor=LOCAL_ACTOR)
        self.assertEqual(result.row_count, 1)
        (record,) = result.records
        self.assertEqual(record.shared_values, ())
        self.assertEqual(
            [
                dict(observation.values)["contextual_value"]
                for observation in record.observations
            ],
            ["North", None, "Branch"],
        )

    def test_explicit_scope_rule_supports_custom_stored_values_and_nonownership_relations(
        self,
    ):
        fake, _, service, binding, _, draft = self.fixture(fake_factory=_global_fixture)
        gateway = fake.gateway()
        fake.fields["contextual_value"] = _field("char", store=True)
        fake.fields["reference_company"] = _field("many2one", relation="res.company")
        for rows in fake.rows.values():
            for row in rows:
                row["reference_company"] = [7, "Related company"]
        selection = OdooCompanyCaptureSelection(
            fake.model,
            ("name", "contextual_value"),
            ("reference_company",),
            company_scoped_fields=("contextual_value",),
            no_direct_membership=True,
        )
        plan = service.prepare(
            binding,
            gateway,
            selection=selection,
            actor=LOCAL_ACTOR,
            expected_package_revision=draft.revision,
        )
        result = service.capture(binding, gateway, plan, actor=LOCAL_ACTOR)
        self.assertIsNone(result.membership_field)
        self.assertEqual(
            [
                dict(observation.values)["contextual_value"]
                for observation in result.records[0].observations
            ],
            ["North", None, "Branch"],
        )
        self.assertEqual(
            dict(result.records[0].broad_relationships)["reference_company"], (7,)
        )

    def test_nonconventional_membership_uses_explicit_metadata_rule_and_ambiguity_blocks(
        self,
    ):
        fake, _, service, binding, _, draft = self.fixture(
            fake_factory=_partner_fixture
        )
        gateway = fake.gateway()
        fake.fields["owner_company"] = fake.fields.pop("company_id")
        for rows in fake.rows.values():
            for row in rows:
                if "company_id" in row:
                    row["owner_company"] = row.pop("company_id")
        with self.assertRaisesRegex(
            OdooSourceCaptureConfigurationError, "no qualified membership rule"
        ):
            service.prepare(
                binding,
                gateway,
                selection=OdooCompanyCaptureSelection(fake.model, ("name",)),
                actor=LOCAL_ACTOR,
                expected_package_revision=draft.revision,
            )
        selection = OdooCompanyCaptureSelection(
            fake.model, ("name",), membership_field="owner_company"
        )
        plan = service.prepare(
            binding,
            gateway,
            selection=selection,
            actor=LOCAL_ACTOR,
            expected_package_revision=draft.revision,
        )
        result = service.capture(binding, gateway, plan, actor=LOCAL_ACTOR)
        self.assertEqual(result.membership_field, "owner_company")
        self.assertEqual(
            dict(result.records[1].broad_relationships)["owner_company"], (3,)
        )
        fake.fields["company_id"] = _field("many2one", relation="res.company")
        fake.fields["company_ids"] = _field("many2many", relation="res.company")
        with self.assertRaisesRegex(
            OdooSourceCaptureConfigurationError, "multiple company membership"
        ):
            service.prepare(
                binding,
                gateway,
                selection=OdooCompanyCaptureSelection(fake.model, ("name",)),
                actor=LOCAL_ACTOR,
                expected_package_revision=draft.revision,
            )

    def test_one_company_does_not_repeat_an_identical_context(self):
        fake, _, service, binding, _, draft = self.fixture(ids=(7,))
        gateway = fake.gateway()
        plan = service.prepare(
            binding,
            gateway,
            selection=ACCOUNT_SELECTION,
            actor=LOCAL_ACTOR,
            expected_package_revision=draft.revision,
        )
        result = service.capture(binding, gateway, plan, actor=LOCAL_ACTOR)
        self.assertEqual(result.context_row_counts, (3,))
        self.assertEqual(fake.value_reads, {(7,): 2})
        self.assertEqual(
            [record.record_id for record in result.records], [101, 103, 104]
        )

    def test_branch_only_keeps_visibility_distinct_from_direct_membership(self):
        fake, _, service, binding, _, draft = self.fixture(ids=(9,))
        gateway = fake.gateway()
        plan = service.prepare(
            binding,
            gateway,
            selection=ACCOUNT_SELECTION,
            actor=LOCAL_ACTOR,
            expected_package_revision=draft.revision,
        )
        result = service.capture(binding, gateway, plan, actor=LOCAL_ACTOR)
        self.assertEqual(result.context_row_counts, (2,))
        self.assertFalse(result.global_membership_complete)
        self.assertEqual(
            [
                dict(account.broad_relationships)["company_ids"]
                for account in result.records
            ],
            [(), ()],
        )
        self.assertEqual(
            [
                dict(account.observations[0].values)["code"]
                for account in result.records
            ],
            ["400000", "600100"],
        )

    def test_multi_page_capture_reaches_the_shared_observation_limit_without_duplication(
        self,
    ):
        fake, _, service, binding, repository, draft = self.fixture()
        fake.records = tuple(
            (
                identifier,
                f"Fictional Account {identifier}",
                "expense",
                True,
                (3, 7),
                {
                    3: f"{identifier:06d}",
                    7: f"{identifier + 4000:06d}",
                    9: f"{identifier:06d}",
                },
            )
            for identifier in range(1, 2501)
        )
        gateway = fake.gateway()
        plan = service.prepare(
            binding,
            gateway,
            selection=ACCOUNT_SELECTION,
            actor=LOCAL_ACTOR,
            expected_package_revision=draft.revision,
        )
        result = service.capture(binding, gateway, plan, actor=LOCAL_ACTOR)
        self.assertEqual(result.row_count, 2500)
        self.assertEqual(result.context_row_counts, (2500,) * 4)
        self.assertEqual(result.observation_count, 10000)
        self.assertEqual(result.context_high_water_ids, (2500,) * 4)
        self.assertEqual(
            [record.record_id for record in result.records], list(range(1, 2501))
        )
        self.assertEqual(
            fake.value_reads, {(3, 7, 9): 10, (3,): 10, (7,): 10, (9,): 10}
        )
        fake.records += (
            (2501, "Beyond limit", "expense", True, (3,), {3: "999999", 9: "999999"}),
        )
        fake.value_reads.clear()
        with self.assertRaises(OdooSourceCaptureLimitError):
            service.capture(binding, gateway, plan, actor=LOCAL_ACTOR)
        self.assertEqual(fake.value_reads, {})
        self.assertEqual(repository.get_source_package(draft.data_version_id), draft)

    def test_conflicts_and_missing_metadata_do_not_publish_any_capture(self):
        fake, _, service, binding, repository, draft = self.fixture()
        gateway = fake.gateway()
        plan = service.prepare(
            binding,
            gateway,
            selection=ACCOUNT_SELECTION,
            actor=LOCAL_ACTOR,
            expected_package_revision=draft.revision,
        )
        for failure, error in (
            ("limit", OdooSourceCaptureLimitError),
            ("schema", OdooCompanyTransferScopeError),
            ("root", OdooSourceCaptureConsistencyError),
            ("membership", OdooSourceCaptureConsistencyError),
            ("shared", OdooSourceCaptureConsistencyError),
            ("drift", OdooSourceCaptureConsistencyError),
        ):
            with self.subTest(failure=failure):
                fake.failure = failure
                fake.value_reads.clear()
                with self.assertRaises(error):
                    service.capture(binding, gateway, plan, actor=LOCAL_ACTOR)
                if failure in ("limit", "schema"):
                    self.assertEqual(fake.value_reads, {})
                self.assertEqual(
                    repository.get_source_package(draft.data_version_id), draft
                )

    def test_stale_saved_choice_and_cancellation_stop_before_remote_reads(self):
        fake, scopes, service, binding, _, draft = self.fixture()
        gateway = fake.gateway()
        plan = service.prepare(
            binding,
            gateway,
            selection=ACCOUNT_SELECTION,
            actor=LOCAL_ACTOR,
            expected_package_revision=draft.revision,
        )
        before = len(fake.calls)
        with self.assertRaises(OdooSourceCaptureCancelled):
            service.capture(
                binding, gateway, plan, actor=LOCAL_ACTOR, cancellation=lambda: True
            )
        self.assertEqual(len(fake.calls), before)
        scopes.save(
            binding,
            fake.choose((7,)),
            actor=LOCAL_ACTOR,
            expected_package_revision=draft.revision,
        )
        before = len(fake.calls)
        with self.assertRaises(MigrationConflictError):
            service.capture(binding, gateway, plan, actor=LOCAL_ACTOR)
        self.assertEqual(len(fake.calls), before)

    def test_changed_local_scope_during_reads_discards_result(self):
        fake, scopes, service, binding, repository, draft = self.fixture()
        gateway = fake.gateway()
        plan = service.prepare(
            binding,
            gateway,
            selection=ACCOUNT_SELECTION,
            actor=LOCAL_ACTOR,
            expected_package_revision=draft.revision,
        )
        replacement = fake.choose((7,))

        def change():
            fake.on_value = None
            scopes.save(
                binding,
                replacement,
                actor=LOCAL_ACTOR,
                expected_package_revision=draft.revision,
            )

        fake.on_value = change
        with self.assertRaises(MigrationConflictError):
            service.capture(binding, gateway, plan, actor=LOCAL_ACTOR)
        current = repository.get_source_package(draft.data_version_id)
        self.assertEqual(current.revision, draft.revision + 1)
        self.assertEqual(current.datasets, ())


if __name__ == "__main__":
    unittest.main()
