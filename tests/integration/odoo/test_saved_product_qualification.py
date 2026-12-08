"""Fences for the optional native offline saved-Product qualification."""

from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from impodo.adapters.duckdb.odoo_saved_data_archive import OdooSavedDataArchiveBackend
from impodo.adapters.duckdb.odoo_saved_data_archive_payload import (
    OdooArchiveRestoreChoices,
)
from impodo.adapters.odoo.connectors import Json2Config
from impodo.application.destination_matching_service import _restore_create_defaults
from impodo.application.schema_workspace_service import _schema_field_from_metadata
from impodo.application.transfer_execution_service import _create_field_intent
from impodo.application.workspace.execution.write_values import row_values
from impodo.domain.execution.odoo_scope import execution_api_scope
from impodo.domain.execution_snapshot import FieldIntent
from impodo.domain.odoo.contracts import MetadataSnapshot
from impodo.domain.odoo_restore import compile_odoo_restore
from impodo.domain.odoo_saved_data import (
    SavedOdooDataDefinition,
    SavedOdooRestoreProfile,
)
from impodo.domain.preparation.source import SourceRow
from impodo.domain.serialization import canonical_json
from impodo.domain.shared.models import FieldMetadata, ModelMetadata, TargetFingerprint
from impodo.domain.workspace.contracts import SchemaModel
from impodo.domain.workspace.errors import WorkspaceError
from scripts.qualify_odoo_to_odoo_product import (
    FIXTURE_PREFIX,
    ProductFixture,
    QualificationTargets,
)
from scripts.qualify_saved_odoo_product import (
    SavedProductQualificationError,
    _offline_source,
    _portable_product_settings,
    _require_fixture_write,
    require_disposable_source_control,
    saved_failure_diagnostics,
)
from tests.application.workspace.execution.test_service import _snapshot
from tests.integration.odoo.test_product_qualification_matching_evidence import _plan


class SavedProductQualificationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory(prefix="trial.")
        self.addCleanup(self.temporary.cleanup)
        self.control = Path(self.temporary.name) / "source-control"
        self.control.mkdir()
        source = Json2Config("http://127.0.0.1:12345", "impodo_src_fixture", "fictional", "LOCAL")
        destination = Json2Config("http://127.0.0.1:12346", "impodo_dst_fixture", "fictional", "LOCAL")
        self.targets = QualificationTargets(
            source, replace(source, api_key="seed"), destination, "20.0", "20.0", 1, 1,
        )

    def test_only_fresh_supervised_disposable_local_endpoints_are_admitted(self):
        require_disposable_source_control(self.targets, self.control)
        for target in (
            replace(self.targets, source=replace(self.targets.source, database="working")),
            replace(self.targets, destination=replace(self.targets.destination, database="working")),
            replace(self.targets, source=Json2Config(
                "https://source.example.test", "impodo_src_fixture", "fictional", "REMOTE",
            )),
            replace(self.targets, destination=replace(self.targets.destination, base_url="http://[::1]:12346")),
        ):
            with self.subTest(target=target.source.connection_mode), self.assertRaises(SavedProductQualificationError):
                require_disposable_source_control(target, self.control)
        (self.control / "offline.request").touch()
        with self.assertRaises(SavedProductQualificationError):
            require_disposable_source_control(self.targets, self.control)

    def test_source_must_be_unreachable_during_restore_and_restarted_on_error(self):
        with (
            patch("scripts.qualify_saved_odoo_product._request") as request,
            patch("scripts.qualify_saved_odoo_product._source_reachable", side_effect=(False, False, True)),
            _offline_source(self.control, self.targets.source.base_url),
        ):
            pass
        self.assertEqual([call.args[1] for call in request.call_args_list], ["offline", "online"])
        with (
            patch("scripts.qualify_saved_odoo_product._request") as request,
            patch("scripts.qualify_saved_odoo_product._source_reachable", side_effect=(False, True)),
            self.assertRaisesRegex(RuntimeError, "fictional failure"),
            _offline_source(self.control, self.targets.source.base_url),
        ):
            raise RuntimeError("fictional failure")
        self.assertEqual([call.args[1] for call in request.call_args_list], ["offline", "online"])
        with (
            patch("scripts.qualify_saved_odoo_product._request") as request,
            patch("scripts.qualify_saved_odoo_product._source_reachable", side_effect=(True, True)),
            self.assertRaisesRegex(SavedProductQualificationError, "remained reachable"),
            _offline_source(self.control, self.targets.source.base_url),
        ):
            self.fail("A live source must never enter the offline restore")
        self.assertEqual([call.args[1] for call in request.call_args_list], ["offline", "online"])

    def test_saved_failure_codes_never_include_unknown_exception_values(self):
        for detail, expected in (
            ("Saved Odoo archive hierarchy scope is invalid", "ARCHIVE_HIERARCHY_SCOPE_INVALID"),
            ("The saved archive relationship evidence is missing or changed", "ARCHIVE_RELATIONSHIP_EVIDENCE_MISMATCH"),
            ("Saved restore hierarchy records must use the reviewed existing-only policy.", "RESTORE_HIERARCHY_POLICY_INVALID"),
            ("unclassified confidential value", "UNCLASSIFIED_FAILURE"),
        ):
            with self.subTest(expected=expected):
                report = saved_failure_diagnostics(WorkspaceError(detail))
                self.assertEqual(report, {"code": expected, "frames": []})

    def test_saved_profile_roundtrips_through_the_actual_archive_exporter(self):
        """The native run used a shorthand default rejected at archive export."""
        matched = _plan(available=True)
        product, unit = matched.model_matches
        matched = replace(
            matched,
            model_matches=(
                replace(product, scope_fields=("uom_id",), scope_dataset_ids=(unit.dataset_id,)),
                unit,
            ),
        )
        settings = _portable_product_settings(matched)
        self.assertEqual(settings, {
            "keys": {"product.template": ["name"], "uom.uom": ["name"]},
            "scopes": {"product.template": ["uom_id"]},
            "rules": {},
            "defaults": {"product.template": {"type": {"provider": "odoo_default", "value": None}}},
        })
        now = datetime.now(UTC)
        profile = SavedOdooRestoreProfile(
            str(uuid4()), str(uuid4()), str(uuid4()), "Fictional destination", 1,
            self.targets.destination.connection_mode, self.targets.destination.base_url,
            self.targets.destination.database, "Fictional company", None,
            canonical_json(settings), now, now,
        )
        # Exercise the same backend export validation used by the live runner.
        # With no aliases, the backend neither reads evidence nor needs local I/O.
        backend = Mock(spec=OdooSavedDataArchiveBackend, identity_aliases=Mock())
        definition = Mock(spec=SavedOdooDataDefinition)
        portable = OdooSavedDataArchiveBackend._export_profile(backend, definition, profile)
        imported = OdooArchiveRestoreChoices.from_dict(portable.to_dict())
        self.assertEqual(imported.settings_json, profile.settings_json)
        self.assertEqual(portable.to_dict()["settings"], settings)
        backend.identity_aliases.read_rules.assert_not_called()

        failed_live_settings = {
            "keys": settings["keys"],
            "rules": {},
            "defaults": {"product.template": {"type": {"provider": "odoo_default"}}},
        }
        for shorthand in (failed_live_settings, {**failed_live_settings, "scopes": {}}):
            with self.subTest(scopes="scopes" in shorthand), self.assertRaisesRegex(WorkspaceError, "archive metadata is invalid"):
                OdooSavedDataArchiveBackend._export_profile(
                    backend, definition,
                    replace(profile, settings_json=canonical_json(shorthand)),
                )
        # Missing scopes alone are accepted and normalized, which would fail
        # the runner's strict comparison of its settings after archive import.
        unscoped = {**failed_live_settings, "defaults": settings["defaults"]}
        portable = OdooSavedDataArchiveBackend._export_profile(
            backend, definition, replace(profile, settings_json=canonical_json(unscoped)),
        )
        self.assertEqual(portable.to_dict()["settings"], {**unscoped, "scopes": {}})
        self.assertNotEqual(portable.settings_json, canonical_json(unscoped))

    def test_guard_allows_only_exact_synthetic_product_write_and_repeat_update(self):
        reference = FIXTURE_PREFIX + uuid4().hex
        fixture = ProductFixture(reference, f"Fictional Product {reference}", 1, 2, 3, 4)
        base = _snapshot()
        product = next(row for row in base.rows if row.target_model == "product.template")
        fields = (
            FieldIntent(field="default_code", action="SET_VALUE", value=fixture.reference),
            FieldIntent(field="name", action="SET_VALUE", value=fixture.name),
        )
        row = replace(product, business_identity=(fixture.reference,), business_scope=(), fields=fields, disposition="CREATE")
        snapshot = replace(base, rows=(row,), counts={"CREATE": 1, "UPDATE": 0})
        _require_fixture_write(snapshot, target_hash=snapshot.target_hash, fixture=fixture, operation="CREATE")
        updated = replace(snapshot, rows=(replace(row, disposition="UPDATE"),), counts={"CREATE": 0, "UPDATE": 1})
        _require_fixture_write(updated, target_hash=updated.target_hash, fixture=fixture, operation="UPDATE")
        for bad in (
            None,
            replace(snapshot, target_hash="different"),
            replace(snapshot, rows=(replace(row, target_model="product.category"),)),
            replace(snapshot, rows=(replace(row, business_identity=("another",)),)),
            replace(snapshot, rows=(replace(row, business_scope=(11,)),)),
            replace(snapshot, rows=(replace(row, fields=()),)),
            replace(snapshot, rows=(row, row), counts={"CREATE": 2}),
            updated,
        ):
            with self.subTest(snapshot=bad is not None), self.assertRaises(SavedProductQualificationError):
                _require_fixture_write(bad, target_hash=snapshot.target_hash, fixture=fixture, operation="CREATE")

    def test_product_guard_distinguishes_compiled_native_defaults_from_actual_writes(self):
        """Stored required Odoo defaults can be read-back-only expectations."""
        reference = FIXTURE_PREFIX + uuid4().hex
        fixture = ProductFixture(reference, f"Fictional Product {reference}", 1, 2, 3, 4)
        base = _snapshot()
        qualified = {"stored": True, "exportable": True, "company_dependent": False, "related": False}
        fields = {
            "default_code": FieldMetadata("default_code", "char", **qualified),
            "name": FieldMetadata("name", "char", required=True, translated=True, **qualified),
            "type": FieldMetadata(
                "type", "selection", required=True, selection=(("consu", "Goods"),), **qualified,
            ),
            # Match the native Odoo 20 stored editable computed fields.
            "service_tracking": FieldMetadata(
                "service_tracking", "selection", required=True, computed=True,
                selection=(("no", "Nothing"),), **qualified,
            ),
            "base_unit_count": FieldMetadata(
                "base_unit_count", "float", required=True, computed=True,
                has_inverse=True, **qualified,
            ),
        }
        defaults = {"type": "consu", "service_tracking": "no", "base_unit_count": 0.0}
        source = SchemaModel("product.template", "Product", tuple(
            _schema_field_from_metadata(name, fields[name], None)
            for name in ("default_code", "name")
        ))
        destination = replace(source, fields=tuple(
            _schema_field_from_metadata(name, field, defaults)
            for name, field in fields.items()
        ))
        plan = compile_odoo_restore(
            source, destination, source_version="20.0", destination_version="20.0",
            captured_fields=("default_code", "name"), identity_fields=("default_code",),
        )
        self.assertTrue(plan.ready)
        self.assertEqual({provider.field_name for provider in plan.defaults}, set(defaults))
        metadata = MetadataSnapshot(
            TargetFingerprint(base.target_hash, "LOCAL", base.target_database, "20.0", datetime.now(UTC).isoformat()),
            {"product.template": ModelMetadata("product.template", "Product", fields)},
            create_defaults={"product.template": defaults},
        )
        pending, decisions, protected = _restore_create_defaults(
            SimpleNamespace(restore_plan=plan, model="product.template", model_label="Product", dataset_id=str(uuid4())),
            metadata, (), (), (),
        )
        self.assertFalse(pending)
        self.assertTrue(all(decision.provider_kind == "odoo_default" and decision.reviewed for decision in decisions))
        source_row = SourceRow(1, {"default_code": fixture.reference, "name": fixture.name})
        protected_by_key = {item.key: item for item in protected}
        expectations = tuple(_create_field_intent(
            decision, protected_by_key[decision.key], source_row,
        ) for decision in decisions)
        self.assertEqual({item.field for item in expectations}, set(defaults))
        self.assertTrue(all(item.action == "EXPECT_PROTECTED" for item in expectations))
        direct_fields = (
            FieldIntent("default_code", "SET_VALUE", fixture.reference),
            FieldIntent("name", "SET_VALUE", fixture.name),
        )
        product = next(row for row in base.rows if row.target_model == "product.template")
        row = replace(product, disposition="CREATE", business_identity=(fixture.reference,), business_scope=(), fields=(*direct_fields, *expectations))
        snapshot = replace(base, target_odoo_version="20.0", rows=(row,), counts={"CREATE": 1, "UPDATE": 0})
        # The former blanket field-membership check rejected these *actual*
        # compiled intents although no extra fields reach the native writer.
        self.assertTrue(any(item.field not in {"default_code", "name", "type", "categ_id", "company_id", "uom_id", "uom_ids"} for item in expectations))
        exact_scope = execution_api_scope(snapshot)
        self.assertEqual(exact_scope.write_fields("product.template"), {"default_code", "name"})
        self.assertTrue(set(defaults) <= exact_scope.read_fields("product.template"))
        for imports in (False, True):
            with self.subTest(imports=imports):
                self.assertEqual(row_values(
                    row, {}, {}, {}, {}, Mock(), import_relations=imports,
                ), {"default_code": fixture.reference, "name": fixture.name})
        _require_fixture_write(
            snapshot, target_hash=snapshot.target_hash, fixture=fixture,
            operation="CREATE", scope=exact_scope,
        )
        digest = expectations[0].protected_value_hash
        rejected = (
            (FieldIntent("base_unit_count", "SET_VALUE", 0.0), "write_fields"),
            (FieldIntent("service_tracking", "SET_PROTECTED", protected_value_hash=digest), "write_fields"),
            (FieldIntent("x_private_unknown_field", "EXPECT_PROTECTED", protected_value_hash=digest), "expectations"),
            (FieldIntent("base_unit_count", "EXPECT_PROTECTED", value=0.0, protected_value_hash=digest), "expectations"),
            (FieldIntent("name", "SET_NULL"), "name_value"),
        )
        for intent, reason in rejected:
            with self.subTest(reason=reason):
                bad = replace(snapshot, rows=(replace(row, fields=(*direct_fields, intent)),))
                with self.assertRaises(SavedProductQualificationError) as error:
                    _require_fixture_write(bad, target_hash=bad.target_hash, fixture=fixture, operation="CREATE")
                report = saved_failure_diagnostics(error.exception)
                self.assertEqual(report["code"], "RESTORE_PRODUCT_TARGET_GUARD")
                self.assertIn(reason, report["failed_checks"])
                self.assertNotIn("x_private_unknown_field", canonical_json(report))
                self.assertNotIn(fixture.reference, canonical_json(report))
        with self.assertRaises(SavedProductQualificationError) as error:
            _require_fixture_write(
                replace(snapshot, rows=(replace(row, fields=direct_fields),)),
                target_hash=snapshot.target_hash, fixture=fixture, operation="CREATE", scope=exact_scope,
            )
        self.assertIn("api_scope", saved_failure_diagnostics(error.exception)["failed_checks"])
