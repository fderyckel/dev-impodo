from __future__ import annotations

import json
import unittest
from collections import Counter
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import patch

from impodo.adapters.odoo.connectors import Json2ReadConnector
from impodo.adapters.protected_evidence.credential_vault import MemorySecretStore
from impodo.application.run.odoo_requirements import (
    OdooCheckRelationshipRequirement,
    OdooCheckSupportingRequirement,
)
from impodo.application.supporting_lookup_service import SupportingLookupService
from impodo.application.workspace.mapping.categorical_coverage import SourceKeyProjection
from impodo.domain.execution.planner import (
    PreflightRequirementPlan,
    ReferenceReadRequirement,
)
from impodo.domain.mapping.contracts import (
    CategoricalCoveragePolicy,
    DatasetMapping,
    IdentityComponentMapping,
    ReferenceKeyMapping,
    RelationshipMapping,
    RelationshipResolver,
    ResolverOrigin,
)
from impodo.domain.odoo.contracts import (
    MetadataRequest,
    MetadataSnapshot,
    RecordRequest,
    RecordSnapshot,
)
from impodo.domain.schema.governance import BusinessKeyDefinition
from impodo.domain.shared.access import LOCAL_ACTOR, CapabilityAuthorizationPolicy
from impodo.domain.shared.models import (
    FieldMetadata,
    ModelMetadata,
    OdooReadIdentity,
    TargetFingerprint,
    TargetRecord,
    target_identity_hash,
)
from impodo.domain.workspace.contracts import (
    OdooSchemaCatalog,
    SchemaField,
    SchemaModel,
    SchemaOrigin,
)
from impodo.domain.workspace.errors import WorkspaceError
from impodo.domain.workspace.reference_keys import (
    StandardReferenceFieldContract,
    reference_policy_hash,
)
from impodo.domain.workspace.supporting_lookups import SupportingLookupSnapshot
from impodo.domain.workspace.workbench import OdooConnectionMode, WorkspaceState
from impodo.web.composition.target_readers import (
    _capture_mapping_supporting_values,
    _capture_recipe_supporting_values,
    _ensure_targeted_supporting_read_complete,
    _open_schema_read_session,
    _PreparedSupportingLookup,
    _read_readiness_snapshots,
    _read_supporting_lookup_snapshots,
    _relationship_value_choices,
)
from impodo.web.target_credentials import (
    TargetCredentialRole,
    store_target_credential,
)

HASH = "sha256:" + "1" * 64


class Json2SchemaReadSessionTests(unittest.TestCase):
    def test_one_connector_reuses_its_fingerprint_for_deltas_and_final_identity(
        self,
    ) -> None:
        workspace_state = WorkspaceState(
            workspace_id="linked-data",
            name="Linked data",
            source_system="ODOO",
            odoo_connection_mode=OdooConnectionMode.REMOTE,
            odoo_base_url="https://odoo.example.test",
            odoo_database="migration",
            intended_models=("x.parent",),
        )
        calls: list[tuple[str, dict | None]] = []
        connectors: list[Json2ReadConnector] = []
        model_ids = {"x.parent": 41, "x.child": 42}

        def transport(url, _headers, body, _timeout, _method):
            payload = json.loads(body) if body else None
            calls.append((url, payload))
            if url.endswith("/web/version"):
                return 200, {"version": "20.0"}
            if url.endswith("/json/2/ir.model/search_read"):
                if payload["domain"][0][0] == "model":
                    model = payload["domain"][0][2][0]
                    return 200, [{"id": model_ids[model], "model": model}]
                return 200, [{"id": identifier, "model": model, "name": model,
                    "abstract": False, "transient": False, "modules": "base", "state": "base"}
                    for model, identifier in model_ids.items()]
            if url.endswith("/json/2/ir.model.constraint/search_read"):
                return 200, []
            if url.endswith("/fields_get"):
                return 200, {
                    "name": {
                        "string": "Name",
                        "type": "char",
                        "required": False,
                        "readonly": False,
                    }
                }
            if url.endswith("/json/2/res.users/context_get"):
                return 200, {"uid": 17}
            if url.endswith("/json/2/res.users/search_read"):
                return 200, [
                    {
                        "id": 17,
                        "login": "reader@example.test",
                        "company_id": [3, "Migration"],
                        "group_ids": [8],
                        "share": False,
                    }
                ]
            if url.endswith("/json/2/res.company/search_read"):
                return 200, [{"id": 3}]
            if url.endswith("/has_access"):
                return 200, True
            self.fail(f"unexpected URL: {url}")

        def connector_factory(config):
            connector = Json2ReadConnector(
                config,
                transport=transport,
                now=lambda: datetime(2026, 10, 12, tzinfo=UTC),
            )
            connectors.append(connector)
            return connector

        with patch(
            "impodo.web.composition.target_readers.Json2ReadConnector",
            side_effect=connector_factory,
        ):
            session = _open_schema_read_session(
                workspace_state,
                "request-local-secret",
            )
            first = session.read_models(("x.parent",))
            second = session.read_models(("x.child",))
            identity = session.verify_identity(("x.parent", "x.child"))
            catalogue = session.read_model_catalog()
            catalogue_identity = session.verify_identity(("ir.model",))

        self.assertEqual(len(connectors), 1)
        self.assertIs(first.fingerprint, second.fingerprint)
        self.assertIs(first.fingerprint, catalogue.fingerprint)
        self.assertEqual(catalogue_identity.principal_hash, identity.principal_hash)
        self.assertEqual(catalogue_identity.context_hash, identity.context_hash)
        self.assertEqual(catalogue_identity.readable_models, ("ir.model",))
        self.assertEqual(len(catalogue.records["ir.model"]), 2)
        self.assertEqual(identity.observed_at, first.fingerprint.snapshot_timestamp)
        self.assertEqual(
            [url for url, _payload in calls if url.endswith("/web/version")],
            ["https://odoo.example.test/web/version"],
        )
        self.assertEqual(
            [
                url.split("/json/2/", 1)[1].split("/fields_get", 1)[0]
                for url, _payload in calls
                if url.endswith("/fields_get")
            ],
            ["x.parent", "x.child"],
        )
        self.assertEqual(
            len(
                [
                    url
                    for url, _payload in calls
                    if url.endswith("/json/2/res.users/context_get")
                ]
            ),
            2,
        )
        self.assertEqual(
            identity.readable_models,
            ("x.child", "x.parent"),
        )


class RemoteReadinessCredentialTests(unittest.TestCase):
    def setUp(self) -> None:
        self.store = MemorySecretStore()
        self.workspace_state = WorkspaceState(
            workspace_id="project-1",
            name="Production customers",
            source_system="CSV",
            odoo_connection_mode=OdooConnectionMode.REMOTE,
            odoo_base_url="https://production.example.test",
            odoo_database="production",
            intended_models=("res.partner",),
        )
        self.first = store_target_credential(
            self.store,
            self.workspace_state,
            TargetCredentialRole.READ,
            "first-secret",
            persistent=False,
        )
        self.target_hash = target_identity_hash(
            connection_mode=self.workspace_state.odoo_connection_mode.value,
            base_url=self.workspace_state.odoo_base_url,
            database=self.workspace_state.odoo_database,
        )
        self.schema = SimpleNamespace(
            models=(
                SimpleNamespace(
                    name="res.partner",
                    fields=(
                        SimpleNamespace(
                            name="country_id",
                            type="many2one",
                            relation="res.country",
                        ),
                    ),
                ),
            ),
            odoo_version="19.0",
            read_credential_binding_hash=self.first.binding_hash,
            read_principal_hash="sha256:" + "2" * 64,
            read_permission_hash="sha256:" + "3" * 64,
            read_context_hash="sha256:" + "4" * 64,
            connection_target_hash=self.target_hash,
        )
        self.probe_calls: list[tuple[str, tuple[str, ...]]] = []
        self.reader_calls = 0

    @staticmethod
    def _requirements(
        metadata_requests=(),
        record_requests=(),
        reference_requirements=(),
    ):
        return PreflightRequirementPlan(
            metadata_requests=tuple(metadata_requests),
            record_requests=tuple(record_requests),
            reference_requirements=tuple(reference_requirements),
            source_record_count=0,
        )

    def _context(
        self,
        *,
        permission_hash: str | None = None,
        supporting_reference: SupportingLookupSnapshot | None = None,
    ):
        def probe(_project, secret, models):
            normalized = tuple(sorted(models))
            self.probe_calls.append((secret, normalized))
            return OdooReadIdentity(
                target_hash=self.target_hash,
                principal_hash=self.schema.read_principal_hash,
                permission_hash=(
                    permission_hash or self.schema.read_permission_hash
                ),
                context_hash=self.schema.read_context_hash,
                readable_models=normalized,
                observed_at="2026-08-19T00:00:00Z",
            )

        def reader(_project, _metadata, _records):
            self.reader_calls += 1
            return "metadata", "records"

        return SimpleNamespace(
            preflight_read_workers=1,
            secret_store=self.store,
            target_credential_workspace=(
                lambda _workspace_id, **_kwargs: self.workspace_state
            ),
            queries=SimpleNamespace(
                get_odoo_schema_catalog=lambda _project_id: self.schema
            ),
            read_identity_probe=probe,
            readiness_reader=reader,
            supporting_lookups=SimpleNamespace(
                current_preflight_reference=(
                    lambda _workspace_id, **_kwargs: supporting_reference
                )
            ),
            actor=LOCAL_ACTOR,
        )

    def test_rotated_generation_is_probed_but_cannot_reuse_schema(self) -> None:
        store_target_credential(
            self.store,
            self.workspace_state,
            TargetCredentialRole.READ,
            "rotated-secret",
            persistent=False,
        )
        context = self._context()

        with self.assertRaisesRegex(WorkspaceError, "read key.*changed"):
            _read_readiness_snapshots(
                context,
                self.workspace_state,
                self._requirements(),
                actor=LOCAL_ACTOR,
            )

        self.assertEqual(
            self.probe_calls,
            [("rotated-secret", ("res.partner",))],
        )
        self.assertEqual(self.reader_calls, 0)

    def test_acl_change_blocks_comparison_before_target_records(self) -> None:
        context = self._context(permission_hash="sha256:" + "9" * 64)

        with self.assertRaisesRegex(WorkspaceError, "permissions.*changed"):
            _read_readiness_snapshots(
                context,
                self.workspace_state,
                self._requirements(),
                actor=LOCAL_ACTOR,
            )

        self.assertEqual(self.reader_calls, 0)

    def test_comparison_reads_reviewed_linked_model_outside_primary_schema(
        self,
    ) -> None:
        context = self._context()
        metadata_requests = (
            MetadataRequest(model="res.country", fields=("code",)),
        )
        record_requests = (
            RecordRequest(
                model="res.country",
                fields=("code",),
                domain=(["code", "in", ["FR"]],),
            ),
        )

        result = _read_readiness_snapshots(
            context,
            self.workspace_state,
            self._requirements(
                metadata_requests,
                record_requests,
                (
                    ReferenceReadRequirement(
                        parent_model="res.partner",
                        relationship_field="country_id",
                        relationship_type="many2one",
                        relation_model="res.country",
                        key_fields=("code",),
                        scope_fields=(),
                        requested_fields=("code",),
                    ),
                ),
            ),
            actor=LOCAL_ACTOR,
        )

        self.assertEqual(result, ("metadata", "records"))
        self.assertEqual(
            self.probe_calls,
            [
                ("first-secret", ("res.partner",)),
                ("first-secret", ("res.country",)),
            ],
        )
        self.assertEqual(self.reader_calls, 1)

    def test_comparison_reads_generic_target_bound_supporting_model(self) -> None:
        relation_model = "x.external.reference"
        self.schema.models = (
            SimpleNamespace(
                name="res.partner",
                fields=(
                    SimpleNamespace(
                        name="external_reference_id",
                        type="many2one",
                        relation=relation_model,
                    ),
                ),
            ),
        )
        supporting_reference = SupportingLookupSnapshot.capture(
            workspace_id=self.workspace_state.workspace_id,
            relation_model=relation_model,
            key_fields=("external_code",),
            scope_fields=(),
            display_field="display_name",
            field_contracts=(
                StandardReferenceFieldContract(
                    "display_name", "char", False, False
                ),
                StandardReferenceFieldContract(
                    "external_code", "char", True, False
                ),
            ),
            target_hash=self.target_hash,
            read_credential_binding_hash=self.first.binding_hash,
            read_principal_hash=self.schema.read_principal_hash,
            read_permission_hash="sha256:" + "8" * 64,
            read_context_hash=self.schema.read_context_hash,
            captured_at=datetime(2026, 8, 21, tzinfo=UTC),
            captured_by="test:operator",
            choices=(),
            ambiguous_values=(),
        )
        context = self._context(supporting_reference=supporting_reference)
        fingerprint = TargetFingerprint(
            target_hash=self.target_hash,
            connection_mode="REMOTE",
            database="production",
            odoo_version="19.0",
            snapshot_timestamp="2026-08-21T00:00:00Z",
        )

        def reader(_project, _metadata, _records):
            self.reader_calls += 1
            return (
                MetadataSnapshot(
                    fingerprint=fingerprint,
                    models={
                        relation_model: ModelMetadata(
                            model=relation_model,
                            description="External reference",
                            fields={
                                "external_code": FieldMetadata(
                                    "external_code",
                                    "char",
                                    required=True,
                                ),
                            },
                        )
                    },
                ),
                RecordSnapshot(
                    fingerprint=fingerprint,
                    records={relation_model: ()},
                    requested_fields={relation_model: ("external_code",)},
                ),
            )

        context.readiness_reader = reader
        metadata_requests = (
            MetadataRequest(model=relation_model, fields=("external_code",)),
        )
        record_requests = (
            RecordRequest(
                model=relation_model,
                fields=("external_code",),
                domain=(["external_code", "in", ["A"]],),
            ),
        )

        metadata, _records = _read_readiness_snapshots(
            context,
            self.workspace_state,
            self._requirements(
                metadata_requests,
                record_requests,
                (
                    ReferenceReadRequirement(
                        parent_model="res.partner",
                        relationship_field="external_reference_id",
                        relationship_type="many2one",
                        relation_model=relation_model,
                        key_fields=("external_code",),
                        scope_fields=(),
                        requested_fields=("external_code",),
                    ),
                ),
            ),
            actor=LOCAL_ACTOR,
        )

        self.assertIn(relation_model, metadata.models)
        self.assertEqual(len(metadata.reference_evidence), 1)
        self.assertEqual(
            metadata.reference_evidence[0].snapshot_id,
            supporting_reference.snapshot_id,
        )
        self.assertEqual(
            metadata.reference_evidence[0].snapshot_content_hash,
            supporting_reference.content_hash,
        )
        self.assertEqual(
            self.probe_calls,
            [
                ("first-secret", ("res.partner",)),
                ("first-secret", (relation_model,)),
            ],
        )
        self.assertEqual(self.reader_calls, 1)

    def test_replacement_key_reads_live_linked_units_with_saved_field_contract(self) -> None:
        relation_model = "uom.uom"
        self.schema.models = (
            SimpleNamespace(
                name="product.template",
                fields=(SimpleNamespace(name="uom_id", type="many2one", relation=relation_model),),
            ),
        )
        new_key = store_target_credential(
            self.store, self.workspace_state, TargetCredentialRole.READ,
            "replacement-secret", persistent=False,
        )
        # The comparison command has already checked and rebound the primary schema.
        self.schema.read_credential_binding_hash = new_key.binding_hash
        metadata_request = MetadataRequest(model=relation_model, fields=("name",))
        record_request = RecordRequest(
            model=relation_model, fields=("name",), domain=(["name", "in", ["Unit"]],),
        )
        reference = ReferenceReadRequirement(
            parent_model="product.template", relationship_field="uom_id",
            relationship_type="many2one", relation_model=relation_model,
            key_fields=("name",), scope_fields=(), requested_fields=("name",),
        )
        for major in (19, 20):
            with self.subTest(major=major):
                self.probe_calls.clear()
                self.schema.odoo_version = f"{major}.0"
                policy = reference_policy_hash(major)
                saved_contract = SupportingLookupSnapshot.capture(
                    workspace_id=self.workspace_state.workspace_id,
                    relation_model=relation_model, key_fields=("name",), scope_fields=(),
                    display_field="name",
                    field_contracts=(StandardReferenceFieldContract("name", "char", True, False),),
                    target_hash=self.target_hash,
                    read_credential_binding_hash=self.first.binding_hash,
                    read_principal_hash=self.schema.read_principal_hash,
                    read_permission_hash=self.schema.read_permission_hash,
                    read_context_hash=self.schema.read_context_hash,
                    captured_at=datetime(2026, 8, 21, tzinfo=UTC),
                    captured_by="test:operator",
                    choices=(), ambiguous_values=(), reference_policy_hash=policy,
                )
                requirements = PreflightRequirementPlan(
                    metadata_requests=(metadata_request,), record_requests=(record_request,),
                    reference_requirements=(reference,), source_record_count=1,
                    reference_policy_hash=policy,
                )
                context = self._context()
                context.readiness_reader = None
                context.supporting_lookups = SupportingLookupService(
                    SimpleNamespace(
                        list_current_for_model=lambda *_, snapshot=saved_contract: (snapshot,)
                    ),
                    CapabilityAuthorizationPolicy(),
                )
                fingerprint = TargetFingerprint(
                    target_hash=self.target_hash, connection_mode="REMOTE", database="production",
                    odoo_version=f"{major}.0", snapshot_timestamp="2026-08-22T00:00:00Z",
                )
                live_model = ModelMetadata(
                    model=relation_model, description="Unit of Measure",
                    fields={"name": FieldMetadata("name", "char", "Name", required=True)},
                )
                live_metadata = MetadataSnapshot(
                    fingerprint=fingerprint, models={relation_model: live_model},
                )
                live_records = RecordSnapshot(
                    fingerprint=fingerprint, records={relation_model: (TargetRecord(relation_model, 4, {"name": "Unit"}),)},
                    requested_fields={relation_model: ("name",)},
                )
                with patch("impodo.web.composition.target_readers.Json2ReadConnector") as connector:
                    remote = connector.return_value
                    remote.get_model_metadata.return_value = live_metadata
                    remote.get_records.return_value = live_records
                    remote.check_company_references.side_effect = lambda metadata, _records: metadata
                    metadata, records = _read_readiness_snapshots(
                        context, self.workspace_state, requirements, actor=LOCAL_ACTOR,
                    )
                    self.assertIs(records, live_records)
                    self.assertEqual(metadata.reference_evidence[0].snapshot_id, saved_contract.snapshot_id)
                    self.assertEqual(connector.call_args.args[0].api_key, "replacement-secret")
                    remote.get_model_metadata.assert_called_once_with((metadata_request,))
                    remote.get_records.assert_called_once_with(
                        (record_request,), max_workers=1,
                    )
                    self.assertEqual(self.probe_calls, [
                        ("replacement-secret", ("product.template",)),
                        ("replacement-secret", (relation_model,)),
                    ])

                    # A previous-key contract does not authorize reading a changed field.
                    remote.get_records.reset_mock()
                    remote.get_model_metadata.return_value = replace(
                        live_metadata,
                        models={relation_model: replace(
                            live_model, fields={"name": FieldMetadata("name", "integer", "Name")},
                        )},
                    )
                    with self.assertRaisesRegex(WorkspaceError, "fields changed"):
                        _read_readiness_snapshots(
                            context, self.workspace_state, requirements, actor=LOCAL_ACTOR,
                        )
                    remote.get_records.assert_not_called()

    def test_comparison_rejects_unreviewed_model_outside_primary_schema(
        self,
    ) -> None:
        context = self._context()

        with self.assertRaisesRegex(WorkspaceError, "governed read policy"):
            _read_readiness_snapshots(
                context,
                self.workspace_state,
                self._requirements(
                    (MetadataRequest(model="res.users", fields=("login",)),),
                ),
                actor=LOCAL_ACTOR,
            )

        self.assertEqual(self.probe_calls, [])
        self.assertEqual(self.reader_calls, 0)

    def test_comparison_rejects_unreviewed_field_on_linked_model(self) -> None:
        context = self._context()

        with self.assertRaisesRegex(WorkspaceError, "governed read policy"):
            _read_readiness_snapshots(
                context,
                self.workspace_state,
                self._requirements(
                    (
                        MetadataRequest(
                            model="res.country",
                            fields=("vat_label",),
                        ),
                    ),
                    reference_requirements=(
                        ReferenceReadRequirement(
                            parent_model="res.partner",
                            relationship_field="country_id",
                            relationship_type="many2one",
                            relation_model="res.country",
                            key_fields=("code",),
                            scope_fields=(),
                            requested_fields=("code",),
                        ),
                    ),
                ),
                actor=LOCAL_ACTOR,
            )

        self.assertEqual(self.probe_calls, [])
        self.assertEqual(self.reader_calls, 0)

    def test_comparison_rejects_incompatible_captured_reference_metadata(
        self,
    ) -> None:
        self.schema.models = (
            *self.schema.models,
            SimpleNamespace(
                name="res.country",
                fields=(
                    SimpleNamespace(
                        name="code",
                        type="char",
                        required=True,
                        readonly=True,
                        relation=None,
                    ),
                ),
            ),
        )
        context = self._context()

        with self.assertRaisesRegex(WorkspaceError, "governed read policy"):
            _read_readiness_snapshots(
                context,
                self.workspace_state,
                self._requirements(
                    (MetadataRequest(model="res.country", fields=("code",)),),
                    (
                        RecordRequest(
                            model="res.country",
                            fields=("code",),
                            domain=(["code", "in", ["FR"]],),
                        ),
                    ),
                    (
                        ReferenceReadRequirement(
                            parent_model="res.partner",
                            relationship_field="country_id",
                            relationship_type="many2one",
                            relation_model="res.country",
                            key_fields=("code",),
                            scope_fields=(),
                            requested_fields=("code",),
                        ),
                    ),
                ),
                actor=LOCAL_ACTOR,
            )

        self.assertEqual(self.probe_calls, [])
        self.assertEqual(self.reader_calls, 0)

    def test_remote_supporting_lookup_reads_inferred_model_outside_schema(
        self,
    ) -> None:
        context = self._context(permission_hash="sha256:" + "8" * 64)
        context.readiness_reader = None
        fingerprint = TargetFingerprint(
            target_hash=self.target_hash,
            connection_mode="REMOTE",
            database="production",
            odoo_version="19.0",
            snapshot_timestamp="2026-08-21T00:00:00Z",
        )

        class FakeConnector:
            def __init__(self):
                self.metadata_requests = ()
                self.record_requests = ()

            def get_model_metadata(self, requests, *, include_create_defaults=False):
                self.metadata_requests = tuple(requests)
                return MetadataSnapshot(
                    fingerprint=fingerprint,
                    models={
                        "res.country": ModelMetadata(
                            model="res.country",
                            description="Country",
                            fields={
                                "code": FieldMetadata("code", "char"),
                                "name": FieldMetadata("name", "char"),
                            },
                        )
                    },
                )

            def get_records(self, requests):
                self.record_requests = tuple(requests)
                return RecordSnapshot(
                    fingerprint=fingerprint,
                    records={"res.country": ()},
                    requested_fields={"res.country": ("code", "name")},
                )

        connector = FakeConnector()
        with patch(
            "impodo.web.composition.target_readers.Json2ReadConnector",
            return_value=connector,
        ):
            _metadata, _records, access = _read_supporting_lookup_snapshots(
                context,
                self.workspace_state,
                self.schema,
                actor=LOCAL_ACTOR,
                relation_model="res.country",
                requested_fields=("code", "name"),
            )

        self.assertEqual(
            self.probe_calls,
            [("first-secret", ("res.country",))],
        )
        self.assertEqual(connector.metadata_requests[0].model, "res.country")
        self.assertEqual(connector.metadata_requests[0].fields, ("code", "name"))
        self.assertEqual(connector.record_requests[0].model, "res.country")
        self.assertEqual(connector.record_requests[0].limit, 2001)
        self.assertEqual(access.permission_hash, "sha256:" + "8" * 64)

    def test_supporting_lookup_identifies_access_mismatch_before_reading_records(self) -> None:
        context = self._context()
        context.readiness_reader = None
        identity = context.read_identity_probe(
            self.workspace_state, self.first.secret, ("res.country",)
        )
        for changes, message in (
            ({"target_hash": "sha256:" + "5" * 64}, "Odoo destination"),
            ({"principal_hash": "sha256:" + "6" * 64}, "Odoo read user"),
            ({"context_hash": "sha256:" + "7" * 64}, "Odoo company access context"),
            ({"readable_models": ()}, "cannot read every linked model"),
        ):
            with self.subTest(changes=changes), patch(
                "impodo.web.composition.target_readers.Json2ReadConnector"
            ) as connector:
                context.read_identity_probe = lambda *_args, changes=changes: replace(
                    identity, **changes
                )
                with self.assertRaisesRegex(WorkspaceError, message) as raised:
                    _read_supporting_lookup_snapshots(
                        context,
                        self.workspace_state,
                        self.schema,
                        actor=LOCAL_ACTOR,
                        relation_model="res.country",
                        requested_fields=("code", "name"),
                    )
                self.assertIn("Odoo data again", str(raised.exception))
                connector.assert_not_called()


class RecipeSupportingValueBatchTests(unittest.TestCase):
    def test_empty_mapping_support_preserves_schema_guards_without_database_reads(self):
        context = SimpleNamespace()
        for major in (19, 20, 21):
            schema = SimpleNamespace(
                origin=SchemaOrigin.LIVE_API, odoo_version=f"{major}.0", models=(),
            )
            with patch("impodo.web.composition.target_readers.run_local_operation_sync") as operation:
                if major == 21:
                    with self.assertRaisesRegex(WorkspaceError, "supported Odoo version"):
                        _capture_mapping_supporting_values(context, "workspace", schema, (), actor=LOCAL_ACTOR)
                else:
                    self.assertIsNone(_capture_mapping_supporting_values(
                        context, "workspace", schema, (), actor=LOCAL_ACTOR,
                    ))
                operation.assert_not_called()
        with self.assertRaisesRegex(WorkspaceError, "live Odoo details"):
            _capture_mapping_supporting_values(
                context, "workspace",
                SimpleNamespace(origin=None, odoo_version="20.0", models=()),
                (), actor=LOCAL_ACTOR,
            )

    def test_targeted_support_rejects_a_truncated_duplicate_chunk(self) -> None:
        prepared = _PreparedSupportingLookup(
            relation_model="product.product",
            key_fields=("default_code",),
            scope_fields=(),
            display_field="default_code",
            requested_fields=("default_code",),
            targeted_values=(("ITEM-1",),),
        )
        records = tuple(
            TargetRecord(
                "product.product",
                index,
                {"default_code": "ITEM-1"},
            )
            for index in range(1, 502)
        )

        with self.assertRaisesRegex(
            WorkspaceError,
            "too many duplicate destination matches",
        ):
            _ensure_targeted_supporting_read_complete(prepared, records)

    def test_several_recipe_relationships_use_one_bounded_reader_call(self) -> None:
        workspace = WorkspaceState(
            workspace_id="recipe-setup",
            name="Recipe setup",
            source_system="CSV",
            odoo_connection_mode=OdooConnectionMode.REMOTE,
            odoo_base_url="https://test.example.test",
            odoo_database="test",
            intended_models=(
                "res.country",
                "res.currency",
                "res.partner",
            ),
        )
        target_hash = target_identity_hash(
            connection_mode="REMOTE",
            base_url=workspace.odoo_base_url,
            database=workspace.odoo_database,
        )

        def field(name, field_type="char", *, relation=None, required=False):
            return SchemaField(
                name=name,
                label=name.replace("_", " ").title(),
                type=field_type,
                required=required,
                readonly=False,
                relation=relation,
                relation_field=None,
                selection=(),
            )

        schema = OdooSchemaCatalog(
            workspace_id=workspace.workspace_id,
            policy_hash=HASH,
            captured_at=datetime.now(UTC),
            captured_by="Data manager",
            connection_mode="REMOTE",
            database="test",
            odoo_version="19.0",
            models=(
                SchemaModel(
                    "res.partner",
                    "Contacts",
                    (
                        field(
                            "country_id",
                            "many2one",
                            relation="res.country",
                        ),
                        field(
                            "currency_id",
                            "many2one",
                            relation="res.currency",
                        ),
                    ),
                ),
                SchemaModel(
                    "res.country",
                    "Countries",
                    (field("code", required=True), field("name", required=True)),
                ),
                SchemaModel(
                    "res.currency",
                    "Currencies",
                    (field("name", required=True),),
                ),
            ),
            content_hash=HASH,
            origin=SchemaOrigin.LIVE_API,
            read_credential_binding_hash="credential",
            read_principal_hash="principal",
            read_permission_hash="permission",
            read_context_hash="context",
            connection_target_hash=target_hash,
        )
        fingerprint = TargetFingerprint(
            target_hash=target_hash,
            connection_mode="REMOTE",
            database="test",
            odoo_version="19.0",
            snapshot_timestamp="2026-08-25T00:00:00Z",
        )
        calls = []

        def reader(_workspace, metadata_requests, record_requests):
            calls.append((tuple(metadata_requests), tuple(record_requests)))
            return (
                MetadataSnapshot(
                    fingerprint=fingerprint,
                    models={
                        "res.country": ModelMetadata(
                            "res.country",
                            "Countries",
                            {
                                "code": FieldMetadata(
                                    "code", "char", required=True
                                ),
                                "name": FieldMetadata(
                                    "name", "char", required=True
                                ),
                            },
                        ),
                        "res.currency": ModelMetadata(
                            "res.currency",
                            "Currencies",
                            {
                                "name": FieldMetadata(
                                    "name", "char", required=True
                                )
                            },
                        ),
                    },
                ),
                RecordSnapshot(
                    fingerprint=fingerprint,
                    records={
                        "res.country": (
                            TargetRecord(
                                "res.country",
                                21,
                                {"code": "FR", "name": "France"},
                            ),
                        ),
                        "res.currency": (
                            TargetRecord(
                                "res.currency",
                                1,
                                {"name": "EUR"},
                            ),
                        ),
                    },
                    requested_fields={
                        request.model: request.fields
                        for request in record_requests
                    },
                ),
            )

        captures = []

        def capture(_workspace_id, **values):
            captures.append(values)
            return SimpleNamespace(**values)

        context = SimpleNamespace(
            actor=SimpleNamespace(),
            readiness_reader=reader,
            supporting_lookups=SimpleNamespace(capture=capture),
        )
        requirements = tuple(
            OdooCheckSupportingRequirement(
                model_name=model_name,
                key_fields=(key_field,),
                scope_fields=(),
                relationships=(
                    OdooCheckRelationshipRequirement(
                        parent_model="res.partner",
                        relationship_field=relationship_field,
                        relationship_type="many2one",
                    ),
                ),
                recipe_names=("Customers",),
            )
            for model_name, key_field, relationship_field in (
                ("res.country", "code", "country_id"),
                ("res.currency", "name", "currency_id"),
            )
        )

        stored = _capture_recipe_supporting_values(
            context,
            workspace,
            schema,
            requirements,
            actor=LOCAL_ACTOR,
        )

        self.assertEqual(len(calls), 1)
        metadata_requests, record_requests = calls[0]
        self.assertEqual(
            tuple(request.model for request in metadata_requests),
            ("res.country", "res.currency"),
        )
        self.assertTrue(all(request.limit == 2_001 for request in record_requests))
        self.assertEqual(len(stored), 2)
        self.assertEqual(len(captures), 2)
        self.assertEqual(
            {item["relation_model"] for item in captures},
            {"res.country", "res.currency"},
        )

    def test_file_mapping_captures_bom_and_product_support_in_one_narrow_read(
        self,
    ) -> None:
        workspace = WorkspaceState(
            workspace_id="bom-file-mapping",
            name="BOM file mapping",
            source_system="XLSX",
            odoo_connection_mode=OdooConnectionMode.REMOTE,
            odoo_base_url="https://test.example.test",
            odoo_database="test",
            intended_models=("mrp.bom.line", "mrp.routing.workcenter"),
        )
        target_hash = target_identity_hash(
            connection_mode="REMOTE",
            base_url=workspace.odoo_base_url,
            database=workspace.odoo_database,
        )

        def field(name, field_type="char", *, relation=None, required=False):
            return SchemaField(
                name=name,
                label=name.replace("_", " ").title(),
                type=field_type,
                required=required,
                readonly=False,
                relation=relation,
                relation_field=None,
                selection=(),
            )

        schema = OdooSchemaCatalog(
            workspace_id=workspace.workspace_id,
            policy_hash=HASH,
            captured_at=datetime.now(UTC),
            captured_by="Data manager",
            connection_mode="REMOTE",
            database="test",
            odoo_version="19.0",
            models=(
                SchemaModel(
                    "mrp.routing.workcenter",
                    "Operations",
                    (
                        field("name", required=True),
                        field(
                            "bom_id",
                            "many2one",
                            relation="mrp.bom",
                            required=True,
                        ),
                    ),
                ),
                SchemaModel(
                    "mrp.bom.line",
                    "BOM Lines",
                    (
                        field("sequence", "integer", required=True),
                        field(
                            "bom_id",
                            "many2one",
                            relation="mrp.bom",
                            required=True,
                        ),
                        field(
                            "product_id",
                            "many2one",
                            relation="product.product",
                            required=True,
                        ),
                    ),
                ),
            ),
            content_hash=HASH,
            origin=SchemaOrigin.LIVE_API,
            read_credential_binding_hash="credential",
            read_principal_hash="principal",
            read_permission_hash="permission",
            read_context_hash="context",
            connection_target_hash=target_hash,
        )
        bom_resolver = lambda source: RelationshipResolver(
            origin=ResolverOrigin.TARGET_CATALOG,
            model="mrp.bom",
            key_mappings=(ReferenceKeyMapping(source, "code"),),
        )
        datasets = (
            DatasetMapping(
                dataset_id="operations",
                target_model="mrp.routing.workcenter",
                source_identity_column_keys=("operation", "operation_bom"),
                target_identity=(
                    IdentityComponentMapping(("operation",), ("name",)),
                ),
                target_scope=(
                    IdentityComponentMapping(
                        ("operation_bom",),
                        ("bom_id",),
                        resolver=bom_resolver("operation_bom"),
                    ),
                ),
            ),
            DatasetMapping(
                dataset_id="lines",
                target_model="mrp.bom.line",
                source_identity_column_keys=("line", "line_bom"),
                target_identity=(
                    IdentityComponentMapping(
                        ("line",),
                        ("sequence",),
                        value_type="integer",
                    ),
                ),
                target_scope=(
                    IdentityComponentMapping(
                        ("line_bom",),
                        ("bom_id",),
                        resolver=bom_resolver("line_bom"),
                    ),
                ),
                relationships=(
                    RelationshipMapping(
                        target_field="product_id",
                        kind="many2one",
                        source_column_keys=("item",),
                        resolver=RelationshipResolver(
                            origin=ResolverOrigin.TARGET_CATALOG,
                            model="product.product",
                            key_mappings=(
                                ReferenceKeyMapping("item", "default_code"),
                            ),
                        ),
                        categorical_policy=(
                            CategoricalCoveragePolicy.EXACT_BUSINESS_KEY
                        ),
                    ),
                ),
            ),
        )
        source_values = {
            ("operations", ("operation_bom",)): (("BOM-A",),),
            ("lines", ("line_bom", "item")): (
                ("BOM-A", "ITEM-1"), ("BOM-B", "ITEM-2"),
            ),
        }
        fingerprint = TargetFingerprint(
            target_hash=target_hash,
            connection_mode="REMOTE",
            database="test",
            odoo_version="19.0",
            snapshot_timestamp="2026-10-12T00:00:00Z",
        )
        calls = []

        def reader(_workspace, metadata_requests, record_requests):
            calls.append((tuple(metadata_requests), tuple(record_requests)))
            return (
                MetadataSnapshot(
                    fingerprint=fingerprint,
                    models={
                        "mrp.bom": ModelMetadata(
                            "mrp.bom",
                            "Bills of Materials",
                            {"code": FieldMetadata("code", "char")},
                        ),
                        "product.product": ModelMetadata(
                            "product.product",
                            "Product Variants",
                            {
                                "default_code": FieldMetadata(
                                    "default_code", "char"
                                )
                            },
                        ),
                    },
                ),
                RecordSnapshot(
                    fingerprint=fingerprint,
                    records={
                        "mrp.bom": (
                            TargetRecord("mrp.bom", 10, {"code": "BOM-A"}),
                            TargetRecord("mrp.bom", 11, {"code": "BOM-B"}),
                        ),
                        "product.product": (
                            TargetRecord(
                                "product.product",
                                20,
                                {"default_code": "ITEM-1"},
                            ),
                            TargetRecord(
                                "product.product",
                                21,
                                {"default_code": "ITEM-2"},
                            ),
                        ),
                    },
                    requested_fields={
                        request.model: request.fields
                        for request in record_requests
                    },
                ),
            )

        def included_source_keys(_workspace, projections, source_datasets):
            self.assertEqual(source_datasets, datasets)
            self.assertCountEqual(
                [(identity[0], columns) for identity, columns in projections.items()],
                list(source_values),
            )
            return {
                identity: SourceKeyProjection(
                    Counter(source_values[(identity[0], columns)]),
                    {column: column for column in columns},
                )
                for identity, columns in projections.items()
            }

        captures = []
        context = SimpleNamespace(
            actor=SimpleNamespace(),
            readiness_reader=reader,
            categorical_coverage=SimpleNamespace(
                source_key_projection_counts=included_source_keys
            ),
            supporting_lookups=SimpleNamespace(
                capture=lambda _workspace, **values: (
                    captures.append(values) or SimpleNamespace(**values)
                )
            ),
        )

        publish = _capture_mapping_supporting_values(
            context,
            workspace,
            schema,
            datasets,
            actor=LOCAL_ACTOR,
        )

        self.assertEqual(captures, [])
        self.assertEqual(len(calls), 1)
        self.assertIsNotNone(publish)
        stored = publish()
        self.assertEqual(len(calls), 1)
        metadata_requests, record_requests = calls[0]
        self.assertEqual(
            tuple(request.model for request in metadata_requests),
            ("mrp.bom", "product.product"),
        )
        self.assertEqual(len(record_requests), 2)
        self.assertEqual(
            {request.model: request.domain for request in record_requests},
            {
                "mrp.bom": (("code", "in", ("BOM-A", "BOM-B")),),
                "product.product": (
                    ("default_code", "in", ("ITEM-1", "ITEM-2")),
                ),
            },
        )
        self.assertEqual(len(stored), 2)
        self.assertEqual(len(captures), 2)
        self.assertEqual(
            {item["relation_model"] for item in captures},
            {"mrp.bom", "product.product"},
        )
        self.assertEqual(
            tuple(model.name for model in schema.models),
            ("mrp.routing.workcenter", "mrp.bom.line"),
        )
        self.assertEqual(
            workspace.intended_models,
            ("mrp.bom.line", "mrp.routing.workcenter"),
        )


class ScopedRelationshipChoiceTests(unittest.TestCase):
    def test_same_calendar_name_is_selectable_by_company(self) -> None:
        workspace = WorkspaceState(
            workspace_id="calendar-choices",
            name="Calendar choices",
            source_system="CSV",
            odoo_connection_mode=OdooConnectionMode.REMOTE,
            odoo_base_url="https://test.example.test",
            odoo_database="test",
            intended_models=("mrp.workcenter",),
        )
        target_hash = target_identity_hash(
            connection_mode="REMOTE",
            base_url=workspace.odoo_base_url,
            database=workspace.odoo_database,
        )
        relation = SchemaField(
            name="resource_calendar_id", label="Working Hours",
            type="many2one", required=False, readonly=False,
            relation="resource.calendar", relation_field=None, selection=(),
        )
        schema = OdooSchemaCatalog(
            workspace_id=workspace.workspace_id, policy_hash=HASH,
            captured_at=datetime.now(UTC), captured_by="Tester",
            connection_mode="REMOTE", database="test", odoo_version="19.0",
            models=(SchemaModel("mrp.workcenter", "Work Center", (relation,)),),
            content_hash=HASH, origin=SchemaOrigin.LIVE_API,
            read_credential_binding_hash="credential", read_principal_hash="principal",
            read_permission_hash="permission", read_context_hash="context",
            connection_target_hash=target_hash,
        )
        fingerprint = TargetFingerprint(
            target_hash=target_hash, connection_mode="REMOTE", database="test",
            odoo_version="19.0", snapshot_timestamp="2026-09-17T00:00:00Z",
        )
        metadata = MetadataSnapshot(
            fingerprint=fingerprint,
            models={"resource.calendar": ModelMetadata(
                "resource.calendar", "Working Hours", {
                    "name": FieldMetadata("name", "char", required=True),
                    "company_id": FieldMetadata(
                        "company_id", "many2one", relation="res.company",
                    ),
                },
            )},
        )
        records = RecordSnapshot(
            fingerprint=fingerprint,
            records={"resource.calendar": (
                TargetRecord("resource.calendar", 1, {
                    "name": "Standard 40 hours/week",
                    "company_id": [1, "United Caps"],
                }),
                TargetRecord("resource.calendar", 3, {
                    "name": "Standard 40 hours/week",
                    "company_id": [2, "United Caps Wiltz"],
                }),
            )},
            requested_fields={"resource.calendar": ("name", "company_id")},
        )
        captured = []
        context = SimpleNamespace(
            actor=LOCAL_ACTOR,
            supporting_lookups=SimpleNamespace(
                current=lambda *_args, **_kwargs: None,
                capture=lambda *_args, **kwargs: (
                    captured.append(kwargs) or SimpleNamespace(**kwargs)
                ),
            ),
        )
        access = SimpleNamespace(
            credential_binding_hash="credential", principal_hash="principal",
            permission_hash="permission", context_hash="context",
        )
        with patch(
            "impodo.web.composition.target_readers._read_supporting_lookup_snapshots",
            return_value=(metadata, records, access),
        ):
            choices, ambiguous, _checked_at, reused, suggestions = _relationship_value_choices(
                context, workspace, schema, "mrp.workcenter", relation,
                BusinessKeyDefinition(
                    key_id="calendar-within-company", model="resource.calendar",
                    key_fields=("name",), scope_fields=("company_id",),
                ),
                actor=LOCAL_ACTOR,
            )
        self.assertFalse(reused)
        self.assertEqual(ambiguous, ())
        self.assertEqual(suggestions, {})
        self.assertEqual(len(choices), 2)
        self.assertEqual(
            {tuple(json.loads(item["value"])) for item in choices},
            {
                ("Standard 40 hours/week", "United Caps"),
                ("Standard 40 hours/week", "United Caps Wiltz"),
            },
        )
        self.assertTrue(any("United Caps Wiltz" in item["label"] for item in choices))
        self.assertEqual(captured[0]["scope_fields"], ("company_id",))


if __name__ == "__main__":
    unittest.main()
