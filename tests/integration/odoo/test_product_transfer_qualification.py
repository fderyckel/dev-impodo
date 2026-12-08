"""Exercise the live Product runner's admission and exact synthetic boundary."""

from __future__ import annotations

import json
import unittest
from dataclasses import replace
from datetime import UTC, datetime
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from impodo.adapters.odoo.connectors import Json2Config
from impodo.domain.odoo.company import OdooCompanySelection
from impodo.domain.odoo.contracts import (
    ConnectorConfigurationError,
    ConnectorTransportError,
)
from impodo.domain.serialization import content_hash
from impodo.domain.shared.models import TargetRecord, target_identity_hash
from impodo.domain.workspace.contracts import OdooSchemaCatalog, SchemaOrigin
from impodo.domain.workspace.workbench import SourceMode, WorkspaceState
from scripts import qualify_odoo_to_odoo_product as qualification


class ProductTransferQualificationSafetyTests(unittest.TestCase):
    def test_native_shared_root_category_uses_exact_null_parent_and_company(self):
        source = Mock()
        destination = Mock()
        source_root = TargetRecord("product.category", 3, {
            "name": "Fictional Category", "parent_id": False, "company_id": False,
        })
        destination_root = TargetRecord("product.category", 9, dict(source_root.values))
        with patch.object(
            qualification, "_read_records", side_effect=[(source_root,), (source_root,), (destination_root,)],
        ) as reads:
            self.assertEqual(qualification._shared_root_category(source, destination), (3, 9))
        self.assertEqual(reads.call_args_list[0].kwargs["domain"], (("parent_id", "=", False), ("company_id", "=", False)))
        self.assertEqual(reads.call_args_list[2].kwargs["domain"], (("name", "=", "Fictional Category"), ("parent_id", "=", False), ("company_id", "=", False)))

        duplicate = TargetRecord("product.category", 10, dict(destination_root.values))
        with (
            patch.object(qualification, "_read_records", side_effect=[(source_root,), (source_root,), (destination_root, duplicate)]),
            self.assertRaisesRegex(qualification.QualificationError, "No unique shared root"),
        ):
            qualification._shared_root_category(source, destination)

    def test_native_root_uom_requires_unique_active_equal_reference_units(self):
        source = Mock()
        destination = Mock()
        origin = TargetRecord("uom.uom", 3, {
            "name": "Fictional Unit", "active": True, "relative_uom_id": False,
            "relative_factor": 1.0, "factor": 1.0,
        })
        target = TargetRecord("uom.uom", 9, dict(origin.values))
        with patch.object(
            qualification, "_read_records", side_effect=[(origin,), (origin,), (target,)],
        ) as reads:
            self.assertEqual(qualification._shared_root_uom(source, destination), (3, 9))
        self.assertEqual(
            reads.call_args_list[0].kwargs["domain"],
            (("active", "=", True), ("relative_uom_id", "=", False)),
        )
        for read in reads.call_args_list[1:]:
            self.assertEqual(read.args[2], qualification.ROOT_UOM_FIELDS)
            self.assertEqual(read.kwargs["domain"], (("name", "=", "Fictional Unit"),))
        for incompatible in (
            {"relative_factor": 2.0},
            {"factor": 2.0},
            {"relative_uom_id": [8, "Another Unit"]},
            {"relative_factor": True},
            {"active": False},
        ):
            with self.subTest(incompatible=incompatible):
                changed = replace(target, values={**target.values, **incompatible})
                with (
                    patch.object(qualification, "_read_records", side_effect=[(origin,), (origin,), (changed,)]),
                    self.assertRaisesRegex(qualification.QualificationError, "No unique active native root"),
                ):
                    qualification._shared_root_uom(source, destination)
        missing = replace(target, values={key: value for key, value in target.values.items() if key != "relative_uom_id"})
        for records in ((missing,), (target, replace(target, odoo_id=10))):
            with (
                patch.object(qualification, "_read_records", side_effect=[(origin,), (origin,), records]),
                self.assertRaisesRegex(qualification.QualificationError, "No unique active native root"),
            ):
                qualification._shared_root_uom(source, destination)

    def test_product_fixture_explicitly_seeds_and_verifies_shared_company(self):
        fixture = self.fixture()
        self.assertIs(fixture.seed_values()["company_id"], False)
        for category, unit in (
            (fixture.source_category_id, fixture.source_uom_id),
            (fixture.destination_category_id, fixture.destination_uom_id),
        ):
            values = {
                "default_code": fixture.reference, "name": fixture.name,
                "categ_id": [category, "Category"], "uom_id": [unit, "Unit"],
                "product_variant_ids": [10], "attribute_line_ids": [], "company_id": False,
            }
            row = TargetRecord(qualification.PRODUCT_MODEL, 3, values)
            with patch.object(qualification, "_fixture_records", return_value=(row,)):
                qualification._require_fixture_shape(Mock(), fixture, 3, category, unit)
            for changed_values in (
                {**values, "company_id": [4, "Company"]},
                {key: value for key, value in values.items() if key != "company_id"},
            ):
                with (
                    patch.object(qualification, "_fixture_records", return_value=(replace(row, values=changed_values),)),
                    self.assertRaisesRegex(qualification.QualificationError, "intended shape"),
                ):
                    qualification._require_fixture_shape(Mock(), fixture, 3, category, unit)

    def fixture(self):
        reference = qualification.FIXTURE_PREFIX + "a" * 32
        return qualification.ProductFixture(
            reference,
            f"Fictional Product {reference}",
            3,
            4,
            5,
            6,
        )

    def arguments(self, major=19, source_mode="LOCAL", destination_mode="REMOTE"):
        def url(mode, port, label):
            return (
                f"http://127.0.0.1:{port}"
                if mode == "LOCAL"
                else f"https://{label}.example.test"
            )

        return SimpleNamespace(
            allow_write=True,
            odoo_major=major,
            source_base_url=url(source_mode, 18069, "source"),
            source_database="fictional-source",
            source_mode=source_mode,
            source_api_key_file=Mock(read_text=Mock(return_value="read-key")),
            source_seed_api_key_file=Mock(read_text=Mock(return_value="seed-key")),
            destination_base_url=url(destination_mode, 18070, "destination"),
            destination_database="fictional-destination",
            destination_mode=destination_mode,
            destination_api_key_file=Mock(read_text=Mock(return_value="transfer-key")),
        )

    def connector(self, config, version, *, company_count=1, company_id=3):
        return SimpleNamespace(
            get_target_fingerprint=lambda: SimpleNamespace(odoo_version=version),
            get_company_access=lambda: SimpleNamespace(
                choices=tuple(
                    SimpleNamespace(name="Fictional", company_id=company_id + i)
                    for i in range(company_count)
                ),
                default_company_name="Fictional",
            ),
        )

    def source_schema(self, targets, workspace):
        target_hash = target_identity_hash(
            connection_mode=targets.source.connection_mode,
            base_url=targets.source.base_url,
            database=targets.source.database,
        )
        read_context_hash = OdooCompanySelection(
            target_hash, targets.source_company_id, "Fictional company",
        ).context_hash
        return OdooSchemaCatalog(
            workspace_id=workspace.workspace_id,
            policy_hash=content_hash("fictional-policy"),
            captured_at=datetime.now(UTC), captured_by="Fictional reader",
            connection_mode=targets.source.connection_mode,
            database=targets.source.database, odoo_version=targets.source_version,
            models=(), content_hash=content_hash("fictional-schema"),
            origin=SchemaOrigin.LIVE_API,
            read_credential_binding_hash=content_hash("fictional-credential"),
            read_principal_hash=content_hash("fictional-principal"),
            read_permission_hash=content_hash("fictional-permission"),
            read_context_hash=read_context_hash,
            connection_target_hash=target_hash,
        )

    def test_ordinary_capture_scope_without_saved_company_rejects_live_scope_drift(self):
        for major, mode in product((19, 20), ("LOCAL", "REMOTE")):
            with self.subTest(major=major, mode=mode):
                args = self.arguments(major, mode)
                with patch.object(
                    qualification, "Json2ReadConnector",
                    side_effect=lambda config, expected=major: self.connector(config, f"{expected}.0"),
                ):
                    targets = qualification._qualification_targets(args)
                workspace = WorkspaceState("ordinary-workspace", "Fictional Product", "Odoo", source_mode=SourceMode.ODOO)
                self.assertIsNone(workspace.odoo_company)
                schema = self.source_schema(targets, workspace)
                self.assertIs(qualification._require_source_scope(schema, targets), schema)
                wider_context_hash = content_hash({
                    "contract_version": 4, "kind": "ODOO_AVAILABLE_COMPANY_SCOPE",
                    "primary_company_id": targets.source_company_id,
                    "allowed_company_ids": [targets.source_company_id, targets.source_company_id + 1],
                })
                for invalid in (
                    None,
                    replace(schema, origin=SchemaOrigin.LOCAL_MANUAL),
                    replace(schema, connection_target_hash=content_hash("different-target")),
                    replace(schema, read_context_hash=OdooCompanySelection(
                        schema.connection_target_hash, targets.source_company_id + 1, "Other company",
                    ).context_hash),
                    replace(schema, read_context_hash=wider_context_hash),
                    replace(schema, odoo_version=f"{major}.0+e"),
                ):
                    with self.assertRaisesRegex(qualification.QualificationError, "source scope or schema"):
                        qualification._require_source_scope(invalid, targets)

                fixture = self.fixture()
                reader = Mock()
                reader.get_target_fingerprint.return_value = SimpleNamespace(target_hash="target")
                context = Mock()
                context.queries.get.return_value = workspace
                context.workspace_states.update_target.return_value = workspace
                context.workspace_states.register.return_value = workspace
                context.queries.get_odoo_schema_catalog.side_effect = (
                    schema, replace(schema, read_context_hash=wider_context_hash),
                )
                app = Mock()
                app.state.context = context
                browser = Mock()
                browser.get.return_value.status_code = 303
                writer = Mock()
                writer.create_rows.return_value = (71,)
                supporting_models = (*qualification.SUPPORT_MODELS, "res.company") if major == 20 else qualification.SUPPORT_MODELS
                with (
                    TemporaryDirectory() as temp,
                    patch.object(qualification, "gettempdir", return_value=temp),
                    patch.object(qualification, "_qualification_targets", return_value=targets),
                    patch.object(qualification, "_new_fixture", return_value=fixture),
                    patch.object(qualification, "Json2ReadConnector", return_value=reader),
                    patch.object(qualification, "Json2WriteExecutor", return_value=writer),
                    patch.object(qualification, "_require_fixture_shape"),
                    patch.object(qualification, "_fixture_records", return_value=()),
                    patch.object(qualification, "_cleanup") as cleanup,
                    patch.object(qualification, "create_local_app", return_value=app),
                    patch.object(qualification, "resolve_local_actor"),
                    patch.object(qualification, "ProjectWorkspaceBuilder") as builder,
                    patch.object(qualification, "TestClient", return_value=browser),
                    patch.object(qualification, "_csrf", return_value="fictional"),
                    patch.object(qualification, "stop_context"),
                    patch.object(qualification, "check_source_connection") as connection,
                    patch.object(qualification, "propose_related_odoo_data", return_value=tuple(
                        SimpleNamespace(relation_model=model, handling="reuse") for model in supporting_models
                    )),
                    patch.object(qualification, "related_model_can_be_selected", return_value=True),
                    patch.object(qualification, "_post") as post,
                ):
                    builder.return_value.create.return_value = workspace
                    result = qualification.qualify(args)
                self.assertEqual(result["phase"], "relationship_review")
                self.assertEqual(result["status"], "FAILED")
                self.assertIs(result["source_connection_reviewed"], True)
                connection.assert_called_once_with(
                    browser, "fictional", context, workspace.workspace_id, targets.source,
                )
                self.assertIn("source scope or schema", result["error_detail"])
                self.assertEqual(context.queries.get_odoo_schema_catalog.call_count, 2)
                self.assertEqual(post.call_args.args[2], f"/workspaces/{workspace.workspace_id}/sources/odoo-related-data")
                cleanup.assert_called_once_with(targets.source_seed, fixture, 71)
                writer.create_rows.assert_called_once_with(qualification.PRODUCT_MODEL, (fixture.seed_values(),))

    def test_write_authorization_precedes_credentials_and_remote_calls(self):
        args = self.arguments()
        args.allow_write = False
        with (
            patch.object(qualification, "Json2ReadConnector") as connector,
            self.assertRaisesRegex(qualification.QualificationError, "allow-write"),
        ):
            qualification.qualify(args)
        connector.assert_not_called()
        args.source_api_key_file.read_text.assert_not_called()
        args.source_seed_api_key_file.read_text.assert_not_called()
        args.destination_api_key_file.read_text.assert_not_called()

    def test_all_same_major_modes_use_exact_separate_credentials_and_context(self):
        for major, source_mode, destination_mode in product(
            (19, 20), ("LOCAL", "REMOTE"), ("LOCAL", "REMOTE")
        ):
            with self.subTest(
                major=major, source=source_mode, destination=destination_mode
            ):
                args = self.arguments(major, source_mode, destination_mode)
                with patch.object(
                    qualification,
                    "Json2ReadConnector",
                    side_effect=lambda config, expected=major: self.connector(
                        config, f"{expected}.0+e"
                    ),
                ):
                    targets = qualification._qualification_targets(args)
                self.assertEqual(targets.source.connection_mode, source_mode)
                self.assertEqual(targets.destination.connection_mode, destination_mode)
                self.assertEqual(targets.source.api_key, "read-key")
                self.assertEqual(targets.source_seed.api_key, "seed-key")
                self.assertEqual(targets.destination.api_key, "transfer-key")
                for config in (
                    targets.source,
                    targets.source_seed,
                    targets.destination,
                ):
                    self.assertEqual(config.context["allowed_company_ids"], [3])
                    self.assertIs(config.context["active_test"], False)
                    self.assertEqual(config.retries, 0)

    def test_mismatched_major_prerelease_or_saas_is_rejected_before_seeding(self):
        for major, version in (
            (19, "20.0"),
            (20, "19.0"),
            (20, "20.0a1"),
            (19, "saas-19.3"),
            (19, "19.0rc1"),
        ):
            with self.subTest(major=major, version=version):
                args = self.arguments(major)
                with (
                    patch.object(
                        qualification,
                        "Json2ReadConnector",
                        side_effect=lambda config, reported=version: self.connector(
                            config, reported
                        ),
                    ),
                    patch.object(qualification, "Json2WriteExecutor") as writer,
                    self.assertRaisesRegex(
                        qualification.QualificationError, "requested final"
                    ),
                ):
                    qualification.qualify(args)
                writer.assert_not_called()

    def test_distinct_canonical_database_and_valid_connection_modes_are_required(self):
        args = self.arguments(20, "REMOTE", "REMOTE")
        args.destination_base_url = "https://SOURCE.example.test:443/"
        args.destination_database = args.source_database
        with (
            patch.object(qualification, "Json2ReadConnector") as reader,
            self.assertRaisesRegex(qualification.QualificationError, "distinct"),
        ):
            qualification.qualify(args)
        reader.assert_not_called()
        for mode, url in (
            ("LOCAL", "https://fictional.example.test"),
            ("REMOTE", "http://127.0.0.1:18069"),
        ):
            args = self.arguments()
            args.source_mode = mode
            args.source_base_url = url
            with self.assertRaises(ConnectorConfigurationError):
                qualification.qualify(args)

    def test_source_reader_and_seed_credential_require_same_single_company(self):
        for seed_company, seed_count in ((4, 1), (3, 2)):
            args = self.arguments()
            with (
                patch.object(
                    qualification,
                    "Json2ReadConnector",
                    side_effect=lambda config, company=seed_company, count=seed_count: (
                        self.connector(
                            config,
                            "19.0",
                            company_id=company if config.api_key == "seed-key" else 3,
                            company_count=count if config.api_key == "seed-key" else 1,
                        )
                    ),
                ),
                patch.object(qualification, "Json2WriteExecutor") as writer,
                self.assertRaises(qualification.QualificationError),
            ):
                qualification.qualify(args)
            writer.assert_not_called()

    def test_cleanup_rejects_foreign_partial_or_duplicate_fixture_before_unlink(self):
        fixture = self.fixture()
        owned = TargetRecord(
            qualification.PRODUCT_MODEL,
            71,
            {
                "default_code": fixture.reference,
                "name": fixture.name,
            },
        )
        for rows in (
            (
                TargetRecord(
                    qualification.PRODUCT_MODEL,
                    72,
                    {
                        "default_code": fixture.reference,
                        "name": "Existing unrelated Product",
                    },
                ),
            ),
            (
                TargetRecord(
                    qualification.PRODUCT_MODEL,
                    72,
                    {
                        "default_code": False,
                        "name": fixture.name,
                    },
                ),
            ),
            (owned, TargetRecord(owned.model, 72, owned.values)),
        ):
            with (
                patch.object(qualification, "_read_records", return_value=rows),
                patch.object(qualification, "Json2WriteExecutor") as writer,
                self.assertRaisesRegex(qualification.QualificationError, "namespace"),
            ):
                qualification._cleanup(
                    Json2Config("https://fictional.example.test", "fictional", "key"),
                    fixture,
                )
            writer.assert_not_called()

    def test_cleanup_rechecks_exact_namespace_after_lost_unlink_reply(self):
        fixture = self.fixture()
        owned = TargetRecord(
            qualification.PRODUCT_MODEL,
            71,
            {
                "default_code": fixture.reference,
                "name": fixture.name,
            },
        )
        writer = Mock()
        writer.transport.side_effect = ConnectorTransportError(
            "Lost fictional unlink reply"
        )
        config = Json2Config(
            "http://127.0.0.1:18069",
            "fictional",
            "key",
            connection_mode="LOCAL",
            context={"allowed_company_ids": [3], "active_test": False},
        )
        with (
            patch.object(
                qualification, "_read_records", side_effect=[(owned,), ()]
            ) as reads,
            patch.object(qualification, "Json2WriteExecutor", return_value=writer),
        ):
            qualification._cleanup(config, fixture, expected_id=71)
        writer.transport.assert_called_once()
        self.assertEqual(
            json.loads(writer.transport.call_args.args[2]),
            {
                "ids": [71],
                "context": {"allowed_company_ids": [3], "active_test": False},
            },
        )
        self.assertEqual(reads.call_count, 2)
        self.assertEqual(
            reads.call_args.kwargs["domain"],
            (
                "|",
                ("default_code", "=", fixture.reference),
                ("name", "=", fixture.name),
            ),
        )

    def test_only_exact_product_create_is_eligible_for_live_submission(self):
        fixture = self.fixture()
        row = SimpleNamespace(
            disposition="CREATE",
            target_model=qualification.PRODUCT_MODEL,
            business_identity=(fixture.reference,),
            business_scope=(),
            fields=(
                SimpleNamespace(
                    field="default_code", value=fixture.reference, action="SET_VALUE"
                ),
                SimpleNamespace(field="name", value=fixture.name, action="SET_VALUE"),
            ),
        )
        snapshot = SimpleNamespace(target_hash="target", write_count=1, rows=(row,))
        qualification._require_exact_create(snapshot, fixture, "target")
        for changed in (
            {"disposition": "UPDATE"},
            {"target_model": "product.category"},
            {"business_identity": ("unowned",)},
            {"business_scope": (3,)},
            {"fields": ()},
        ):
            with (
                self.subTest(changed=changed),
                self.assertRaises(qualification.QualificationError),
            ):
                wrong = SimpleNamespace(**(vars(row) | changed))
                qualification._require_exact_create(
                    SimpleNamespace(target_hash="target", write_count=1, rows=(wrong,)),
                    fixture,
                    "target",
                )
        with self.assertRaises(qualification.QualificationError):
            qualification._require_exact_create(snapshot, fixture, "different")

    def test_abort_after_source_seed_cleans_source_without_unlinking_destination(self):
        args = self.arguments(20)
        with patch.object(
            qualification,
            "Json2ReadConnector",
            side_effect=lambda config: self.connector(config, "20.0"),
        ):
            targets = qualification._qualification_targets(args)
        fixture = self.fixture()
        destination_reader = Mock()
        destination_reader.get_target_fingerprint.return_value = SimpleNamespace(
            target_hash="target"
        )
        writer = Mock()
        writer.create_rows.side_effect = ConnectorTransportError(
            "Lost synthetic seed reply"
        )
        with (
            TemporaryDirectory() as temp,
            patch.object(qualification, "gettempdir", return_value=temp),
            patch.object(qualification, "_qualification_targets", return_value=targets),
            patch.object(qualification, "_new_fixture", return_value=fixture),
            patch.object(
                qualification, "Json2ReadConnector", return_value=destination_reader
            ),
            patch.object(qualification, "Json2WriteExecutor", return_value=writer),
            patch.object(qualification, "_fixture_records", return_value=()),
            patch.object(qualification, "_cleanup") as cleanup,
            patch.object(qualification, "create_local_app") as app,
        ):
            result = qualification.qualify(args)
            self.assertEqual(list((Path(temp) / "impodo-trials").iterdir()), [])
        app.assert_not_called()
        cleanup.assert_called_once_with(targets.source_seed, fixture, None)
        self.assertEqual(result["phase"], "source_seed")
        self.assertEqual(result["status"], "FAILED")
        self.assertIs(result["source_cleanup_verified"], True)
        self.assertIs(result["destination_cleanup_verified"], True)
