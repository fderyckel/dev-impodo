from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
import json
import unittest
from unittest.mock import patch
from uuid import uuid4

from impodo.domain.odoo_capture import (
    MAX_ODOO_CAPTURE_DATASETS,
    MAX_ODOO_CAPTURE_ROOT_DATASETS,
    OdooCaptureContractError,
    OdooCaptureFilterPolicy,
    OdooCaptureRole,
    OdooCaptureSelection,
    odoo_column_stable_key,
    odoo_dataset_id,
    require_consistent_odoo_capture_selection_set,
)
from impodo.domain.odoo_source_policy import (
    CURRENT_ODOO_SOURCE_POLICY,
    ODOO_SOURCE_POLICY_HASH,
    ProductionWriteDisposition,
    ProtectedEvidenceEncryption,
    TargetInstanceAssurance,
    odoo_source_policy_hash,
)
from impodo.domain.source_binding import FileSourceBinding, SourceOriginKind
from impodo.domain.serialization import content_hash
from impodo.domain.workspace.contracts import (
    SourceDataset,
    SourceDatasetColumn,
    SourceSelection,
)


HASH = "sha256:" + "1" * 64


class OdooCaptureContractTests(unittest.TestCase):
    def test_file_binding_uses_the_current_discriminated_contract(self) -> None:
        selection = SourceSelection(
            selection_id=str(uuid4()),
            version=1,
            data_version_id=str(uuid4()),
            created_at=datetime.now(timezone.utc),
            created_by="Data Manager",
            datasets=(
                SourceDataset(
                    dataset_id=str(uuid4()),
                    name="customers",
                    source=FileSourceBinding(
                        file_id=str(uuid4()),
                        table_key="csv",
                        source_sha256="a" * 64,
                        catalog_hash=HASH,
                        encoding="utf-8",
                        delimiter=",",
                        header_row=1,
                    ),
                    row_count=1,
                    columns=(
                        SourceDatasetColumn(
                            ordinal=1,
                            source_name="Name",
                            stable_key="column:name",
                            candidate_type="string",
                        ),
                    ),
                ),
            ),
            content_hash=HASH,
        )
        binding = selection.datasets[0].source

        self.assertEqual(selection.origins, frozenset({SourceOriginKind.FILE}))
        self.assertEqual(binding.origin, SourceOriginKind.FILE)
        self.assertEqual(binding.source_sha256, "sha256:" + "a" * 64)
        payload = json.loads(selection.to_json())
        self.assertEqual(payload["datasets"][0]["source"]["origin"], "FILE")
        self.assertEqual(SourceSelection.from_json(selection.to_json()), selection)

        payload["datasets"][0]["file_id"] = "old-flat-file-field"
        with self.assertRaisesRegex(ValueError, "current contract"):
            SourceSelection.from_json(json.dumps(payload))

    def test_odoo_selection_is_deterministic_bounded_and_credential_free(self) -> None:
        selection = self._selection()

        restored = OdooCaptureSelection.from_json(selection.to_json())
        binding = restored.source_binding

        self.assertEqual(restored, selection)
        self.assertEqual(binding.origin, SourceOriginKind.ODOO)
        self.assertEqual(binding.capture_selection_hash, selection.content_hash)
        self.assertEqual(
            selection.policy_hash,
            ODOO_SOURCE_POLICY_HASH,
        )
        self.assertEqual(binding.policy_hash, selection.policy_hash)
        self.assertEqual(binding.source_evidence_hash, selection.content_hash)
        self.assertEqual(
            selection.dataset_id,
            odoo_dataset_id(selection.data_version_id, selection.model),
        )
        self.assertEqual(len(selection.column_stable_keys), 2)
        self.assertNotIn("credential", selection.to_json().casefold())
        self.assertNotIn('"id"', selection.to_json())
        self.assertEqual(
            odoo_dataset_id(selection.data_version_id, selection.model),
            odoo_dataset_id(selection.data_version_id, selection.model),
        )
        self.assertNotEqual(
            odoo_column_stable_key(selection.model, "name"),
            odoo_column_stable_key(selection.model, "active"),
        )

    def test_odoo_selection_rejects_widening_and_tampering(self) -> None:
        selection = self._selection()

        with self.assertRaises(OdooCaptureContractError):
            replace(selection, field_names=("id", "name"))
        with self.assertRaises(OdooCaptureContractError):
            replace(selection, max_rows=10_001)
        with self.assertRaisesRegex(OdooCaptureContractError, "batch size"):
            replace(selection, page_size=11)
        with self.assertRaises(OdooCaptureContractError):
            replace(selection, content_hash="sha256:" + "f" * 64)
        payload = json.loads(selection.to_json())
        payload["retired_field"] = "ignored-by-old-builds"
        with self.assertRaisesRegex(OdooCaptureContractError, "current contract"):
            OdooCaptureSelection.from_json(json.dumps(payload))
        with self.assertRaisesRegex(OdooCaptureContractError, "unrecognized source policy"):
            replace(selection, policy_hash="sha256:" + "9" * 64)

    def test_odoo_selection_accepts_the_three_bounded_batch_sizes(self) -> None:
        for page_size in (10, 100, 500):
            with self.subTest(page_size=page_size):
                selection = self._selection(page_size=page_size)
                self.assertEqual(selection.page_size, page_size)

    def test_wide_selection_round_trips_but_request_byte_limit_stays_closed(self) -> None:
        names = tuple(f"x_field_{index:03d}" for index in range(182))
        oversized = tuple(f"x_{index:03d}_" + "a" * 122 for index in range(600))
        for major in (19, 20):
            with self.subTest(major=major):
                selection = replace(
                    self._selection(), field_names=names,
                    policy_hash=odoo_source_policy_hash(major),
                    content_hash="", _calculate_content_hash=True,
                )
                self.assertEqual(
                    OdooCaptureSelection.from_json(selection.to_json()), selection,
                )
                with self.assertRaisesRegex(OdooCaptureContractError, "request size limit"):
                    replace(
                        selection, field_names=oversized,
                        content_hash="", _calculate_content_hash=True,
                    )
                with self.assertRaisesRegex(OdooCaptureContractError, "protected identity"):
                    replace(
                        selection, field_names=("id", *names),
                        content_hash="", _calculate_content_hash=True,
                    )

    def test_linked_only_selection_round_trips_without_source_ids(self) -> None:
        original = self._selection()
        linked = OdooCaptureSelection.create(
            selection_id=original.selection_id,
            version=original.version,
            data_version_id=original.data_version_id,
            dataset_name=original.dataset_name,
            model=original.model,
            field_names=original.field_names,
            capture_role=OdooCaptureRole.LINKED_ONLY,
            filter_policy=OdooCaptureFilterPolicy.ALL_MATCHING_RECORDS,
            max_rows=original.max_rows,
            page_size=original.page_size,
            connection_target_hash=original.connection_target_hash,
            schema_scope_hash=original.schema_scope_hash,
            read_principal_hash=original.read_principal_hash,
            read_permission_hash=original.read_permission_hash,
            context_hash=original.context_hash,
            created_at=original.created_at,
            created_by=original.created_by,
        )
        payload = linked.to_json()
        self.assertEqual(linked.contract_version, 6)
        self.assertEqual(OdooCaptureSelection.from_json(payload), linked)
        self.assertNotIn('"member_ids"', payload)
        with self.assertRaisesRegex(OdooCaptureContractError, "Linked-only"):
            replace(
                linked, filter_policy=OdooCaptureFilterPolicy.ACTIVE_RECORDS,
                content_hash="", _calculate_content_hash=True,
            )

    def test_current_policy_fails_closed_for_production_writes(self) -> None:
        policy = CURRENT_ODOO_SOURCE_POLICY

        self.assertEqual(policy.odoo_major_version, 19)
        self.assertEqual(policy.api, "JSON-2")
        self.assertEqual(
            policy.target_instance_assurance,
            TargetInstanceAssurance.CONNECTION_ONLY,
        )
        self.assertEqual(
            policy.production_write_disposition,
            ProductionWriteDisposition.PRODUCTION_WRITE_UNSUPPORTED,
        )
        self.assertEqual(
            policy.protected_evidence_encryption,
            ProtectedEvidenceEncryption.APPLICATION_LEVEL_REQUIRED,
        )
        self.assertGreater(policy.max_project_history_bytes, policy.max_snapshot_bytes)

    def test_new_selection_hashes_its_manifest_once(self) -> None:
        with patch(
            "impodo.domain.odoo_capture.content_hash",
            wraps=content_hash,
        ) as hash_manifest:
            selection = self._selection()

        self.assertRegex(selection.content_hash, r"^sha256:[0-9a-f]{64}$")
        self.assertEqual(hash_manifest.call_count, 1)

    def test_selection_set_consistency_check_does_not_hash(self) -> None:
        selection = self._selection()

        with patch("impodo.domain.odoo_capture.content_hash") as hash_content:
            ordered = require_consistent_odoo_capture_selection_set((selection,))

        self.assertEqual(ordered, (selection,))
        hash_content.assert_not_called()

    def test_selection_set_accepts_linked_support_beyond_the_root_limit(self) -> None:
        selections = self._selection_set(
            root_count=MAX_ODOO_CAPTURE_ROOT_DATASETS,
            linked_count=1,
        )

        ordered = require_consistent_odoo_capture_selection_set(selections)

        self.assertEqual(len(ordered), MAX_ODOO_CAPTURE_ROOT_DATASETS + 1)

    def test_selection_set_rejects_too_many_roots(self) -> None:
        selections = self._selection_set(
            root_count=MAX_ODOO_CAPTURE_ROOT_DATASETS + 1,
            linked_count=0,
        )

        with self.assertRaisesRegex(
            OdooCaptureContractError,
            "10-main-record-type limit",
        ):
            require_consistent_odoo_capture_selection_set(selections)

    def test_selection_set_rejects_too_many_total_record_types(self) -> None:
        selections = self._selection_set(
            root_count=1,
            linked_count=MAX_ODOO_CAPTURE_DATASETS,
        )

        with self.assertRaisesRegex(
            OdooCaptureContractError,
            "50-record-type total limit",
        ):
            require_consistent_odoo_capture_selection_set(selections)

    def _selection_set(
        self,
        *,
        root_count: int,
        linked_count: int,
    ) -> tuple[OdooCaptureSelection, ...]:
        base = self._selection()
        roles = (
            (OdooCaptureRole.ROOT,) * root_count
            + (OdooCaptureRole.LINKED_ONLY,) * linked_count
        )
        return tuple(
            OdooCaptureSelection.create(
                selection_id=str(uuid4()),
                version=1,
                data_version_id=base.data_version_id,
                dataset_name=f"odoo_model_{index:03d}",
                model=f"x.model_{index:03d}",
                field_names=("name",),
                capture_role=role,
                filter_policy=(
                    OdooCaptureFilterPolicy.ALL_MATCHING_RECORDS
                    if role is OdooCaptureRole.LINKED_ONLY
                    else OdooCaptureFilterPolicy.ACTIVE_RECORDS
                ),
                max_rows=base.max_rows,
                page_size=base.page_size,
                connection_target_hash=base.connection_target_hash,
                schema_scope_hash=base.schema_scope_hash,
                read_principal_hash=base.read_principal_hash,
                read_permission_hash=base.read_permission_hash,
                context_hash=base.context_hash,
                created_at=base.created_at,
                created_by=base.created_by,
            )
            for index, role in enumerate(roles)
        )

    @staticmethod
    def _selection(*, page_size: int = 500) -> OdooCaptureSelection:
        return OdooCaptureSelection.create(
            selection_id=str(uuid4()),
            version=1,
            data_version_id=str(uuid4()),
            dataset_name="odoo_contacts",
            model="res.partner",
            field_names=("active", "name"),
            filter_policy=OdooCaptureFilterPolicy.ACTIVE_RECORDS,
            max_rows=1_000,
            page_size=page_size,
            connection_target_hash=HASH,
            schema_scope_hash="sha256:" + "2" * 64,
            read_principal_hash="sha256:" + "3" * 64,
            read_permission_hash="sha256:" + "4" * 64,
            context_hash="sha256:" + "5" * 64,
            created_at=datetime.now(timezone.utc),
            created_by="Data Manager",
        )


if __name__ == "__main__":
    unittest.main()
