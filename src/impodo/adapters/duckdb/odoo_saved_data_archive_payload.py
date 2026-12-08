"""Validate the closed semantic payload inside a password-protected archive."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from impodo.application.data_version.source_snapshots import (
    validate_snapshot_for_dataset,
)
from impodo.application.destination_matching_service import (
    destination_match_scope_candidates,
)
from impodo.application.odoo_saved_restore_identity import (
    resolve_saved_restore_identity,
)
from impodo.domain.odoo.company import OdooCompanySelection
from impodo.domain.odoo.compatibility import OdooOperation, assess_odoo_operation
from impodo.domain.odoo_capture import OdooCaptureFilterClause, OdooCaptureSelection
from impodo.domain.odoo_provenance import (
    OdooCaptureManifest,
    OdooCaptureOriginHeader,
    OdooOriginBatch,
    OdooRelationshipOriginColumn,
)
from impodo.domain.odoo_relationship_scope import OdooRelationshipScope
from impodo.domain.odoo_restore import RestoreFieldRule
from impodo.domain.odoo_saved_company_data import SavedOdooCompanySetWorkflowError
from impodo.domain.odoo_saved_data import (
    MAX_SAVED_ODOO_CONFIG_BYTES,
    SAVED_ODOO_COMPANY_SET_KIND,
    RetiredSavedOdooArchiveError,
    canonical_saved_odoo_config,
)
from impodo.domain.odoo_source_capture import validate_odoo_capture_selection_reference
from impodo.domain.project.foundation import required_text
from impodo.domain.run.setup import OdooConnectionMode, validate_odoo_base_url
from impodo.domain.serialization import canonical_json, content_hash
from impodo.domain.shared.models import target_identity_hash
from impodo.domain.source_binding import OdooSourceBinding
from impodo.domain.source_snapshot import SourceSnapshot
from impodo.domain.workspace.contracts import (
    WORKSPACE_EVIDENCE_IDENTITY_CONTRACT_VERSION,
    OdooSchemaCatalog,
    SourceSelection,
)
from impodo.domain.workspace.errors import WorkspaceError
from impodo.domain.workspace.transfer_identity_aliases import (
    DestinationIdentityAliasRule,
)

ARCHIVE_METADATA_VERSION = 2
MAX_ARCHIVE_METADATA_BYTES = 8 * 1024 * 1024
MAX_ARCHIVE_PROFILES = 100


@dataclass(frozen=True, slots=True)
class OdooArchiveDataset:
    """Carry one validated capture and the verified transport members."""

    selection: OdooCaptureSelection
    snapshot: SourceSnapshot
    manifest: OdooCaptureManifest
    filters: tuple[OdooCaptureFilterClause, ...]
    header: OdooCaptureOriginHeader
    origins: tuple[OdooOriginBatch, ...]
    data_member: str
    path: Path


@dataclass(frozen=True, slots=True)
class OdooArchiveRestoreChoices:
    """Carry portable choices without a credential, approval or old profile ID."""

    label: str
    connection_mode: str
    base_url: str
    database: str
    company_name: str
    settings_json: str
    aliases: tuple[DestinationIdentityAliasRule, ...]

    def to_dict(self) -> dict[str, object]:
        """Transport raw rules only inside the encrypted package."""
        return {
            "label": self.label,
            "connection_mode": self.connection_mode,
            "base_url": self.base_url,
            "database": self.database,
            "company_name": self.company_name,
            "settings": json.loads(self.settings_json),
            "aliases": [rule.to_dict() for rule in self.aliases],
        }

    @classmethod
    def from_dict(cls, value: object) -> OdooArchiveRestoreChoices:
        """Require closed, portable settings before admitting imported owners."""
        item = _object(
            value,
            {
                "label",
                "connection_mode",
                "base_url",
                "database",
                "company_name",
                "settings",
                "aliases",
            },
        )
        mode = OdooConnectionMode(item["connection_mode"])
        settings = _object(item["settings"], {"keys", "scopes", "rules", "defaults"})
        encoded = canonical_saved_odoo_config(canonical_json(settings))
        _validate_restore_settings(settings)
        raw_aliases = _list(item["aliases"])
        if len(raw_aliases) > 100 or (
            raw_aliases
            and len(encoded.encode("utf-8")) > MAX_SAVED_ODOO_CONFIG_BYTES - 384
        ):
            raise WorkspaceError(
                "Saved Odoo archive reference mapping metadata exceeds its size limit"
            )
        aliases = tuple(
            DestinationIdentityAliasRule.from_dict(raw) for raw in raw_aliases
        )
        if (
            aliases != tuple(sorted(aliases, key=lambda rule: rule.model))
            or len({rule.model for rule in aliases}) != len(aliases)
            or any(
                tuple(settings["keys"].get(rule.model, ())) != rule.key_fields
                or settings["scopes"].get(rule.model)
                for rule in aliases
            )
        ):
            raise WorkspaceError(
                "Saved Odoo archive reference mappings do not match their identifiers"
            )
        return cls(
            required_text(item["label"], "label", maximum=300),
            mode.value,
            validate_odoo_base_url(item["base_url"], mode),
            required_text(item["database"], "database", maximum=300),
            required_text(item["company_name"], "company_name", maximum=300),
            encoded,
            aliases,
        )


def _validate_restore_settings(settings: dict[str, Any]) -> None:
    """Validate only the bounded settings the shared restore compiler consumes."""
    for kind in ("keys", "scopes", "rules", "defaults"):
        data = settings[kind]
        if (
            not isinstance(data, dict)
            or len(data) > 100
            or any(not isinstance(model, str) or not model.strip() for model in data)
        ):
            raise WorkspaceError("Saved Odoo archive restore settings are invalid")
    for kind, maximum in (("keys", 3), ("scopes", 2)):
        for fields in settings[kind].values():
            names = _list(fields)
            if (
                len(names) > maximum
                or any(not isinstance(name, str) or not name.strip() for name in names)
                or len(set(names)) != len(names)
            ):
                raise WorkspaceError("Saved Odoo archive matching fields are invalid")
    for fields in settings["rules"].values():
        rules = tuple(RestoreFieldRule.from_dict(raw) for raw in _list(fields))
        if len({rule.source_field for rule in rules}) != len(rules):
            raise WorkspaceError("Saved Odoo archive field policies are ambiguous")
    for fields in settings["defaults"].values():
        if not isinstance(fields, dict):
            raise WorkspaceError("Saved Odoo archive required values are invalid")
        for field, raw in fields.items():
            default = _object(raw, {"provider", "value"})
            provider, value = default["provider"], default["value"]
            if (
                not isinstance(field, str)
                or not field.strip()
                or (provider == "odoo_default" and value is not None)
                or (
                    provider == "fixed_value"
                    and type(value) not in {str, bool, int, float}
                )
                or provider not in {"odoo_default", "fixed_value"}
            ):
                raise WorkspaceError("Saved Odoo archive required values are invalid")


@dataclass(frozen=True, slots=True)
class OdooArchivePayload:
    """Keep historical source provenance separate from new local ownership."""

    label: str
    all_fields: bool
    source_system: str
    source_mode: OdooConnectionMode
    source_url: str
    source_database: str
    company: OdooCompanySelection
    schema: OdooSchemaCatalog
    scope: OdooRelationshipScope | None
    source_selection: SourceSelection
    datasets: tuple[OdooArchiveDataset, ...]
    restore_profiles: tuple[OdooArchiveRestoreChoices, ...]


def encode_origins(
    header: OdooCaptureOriginHeader, batches: tuple[OdooOriginBatch, ...]
) -> bytes:
    """Serialize origin columns only for an encrypted transport member."""
    return canonical_json(
        {
            "high_water_id": header.high_water_id,
            "batches": [
                {
                    "first_row_ordinal": batch.first_row_ordinal,
                    "odoo_ids": batch.odoo_ids,
                    "write_dates": [
                        value.isoformat() if value is not None else None
                        for value in batch.write_dates
                    ],
                    "relationships": [
                        {
                            "field_name": field.field_name,
                            "kind": field.kind,
                            "relation_model": field.relation_model,
                            "values": field.values,
                        }
                        for field in batch.relationships
                    ],
                }
                for batch in batches
            ],
        }
    ).encode("utf-8")


def decode_origins(
    path: Path, row_count: int
) -> tuple[OdooCaptureOriginHeader, tuple[OdooOriginBatch, ...]]:
    """Check bounded domain columns and complete row coverage after decryption."""
    payload = _object(
        json.loads(path.read_bytes(), object_pairs_hook=_unique),
        {"high_water_id", "batches"},
    )
    header = OdooCaptureOriginHeader(payload["high_water_id"])
    batches = []
    expected_ordinal = 1
    previous_id = 0
    for raw in _list(payload["batches"]):
        item = _object(
            raw, {"first_row_ordinal", "odoo_ids", "write_dates", "relationships"}
        )
        relationships = []
        for raw_field in _list(item["relationships"]):
            field = _object(
                raw_field, {"field_name", "kind", "relation_model", "values"}
            )
            relationships.append(
                OdooRelationshipOriginColumn(
                    field["field_name"],
                    field["kind"],
                    field["relation_model"],
                    tuple(tuple(values) for values in _list(field["values"])),
                )
            )
        batch = OdooOriginBatch(
            item["first_row_ordinal"],
            tuple(_list(item["odoo_ids"])),
            tuple(
                datetime.fromisoformat(value) if value is not None else None
                for value in _list(item["write_dates"])
            ),
            tuple(relationships),
        )
        if (
            batch.first_row_ordinal != expected_ordinal
            or batch.odoo_ids[0] <= previous_id
            or batch.odoo_ids[-1] > header.high_water_id
        ):
            raise WorkspaceError("Saved Odoo origin row coverage is inconsistent")
        expected_ordinal += batch.row_count
        previous_id = batch.odoo_ids[-1]
        batches.append(batch)
    if expected_ordinal - 1 != row_count:
        raise WorkspaceError("Saved Odoo origins do not cover the captured rows")
    return header, tuple(batches)


def decode_payload(
    metadata: bytes, member_paths: dict[str, Path]
) -> OdooArchivePayload:
    """Validate all semantic model coverage before creating imported owners."""
    if len(metadata) > MAX_ARCHIVE_METADATA_BYTES:
        raise WorkspaceError("Saved Odoo metadata exceeds its supported size")
    raw_metadata = json.loads(metadata, object_pairs_hook=_unique)
    if (
        isinstance(raw_metadata, dict)
        and raw_metadata.get("capture_kind") == SAVED_ODOO_COMPANY_SET_KIND
    ):
        raise SavedOdooCompanySetWorkflowError()
    if (
        not isinstance(raw_metadata, dict)
        or type(raw_metadata.get("format_version")) is not int
        or raw_metadata.get("format_version") != ARCHIVE_METADATA_VERSION
    ):
        raise RetiredSavedOdooArchiveError()
    payload = _object(
        raw_metadata,
        {
            "format_version",
            "label",
            "all_fields",
            "source_system",
            "source_mode",
            "source_url",
            "source_database",
            "company",
            "schema",
            "scope",
            "source_selection",
            "datasets",
            "restore_profiles",
        },
    )
    if type(payload["all_fields"]) is not bool:
        raise WorkspaceError("Saved Odoo archive metadata version is invalid")
    schema = OdooSchemaCatalog.from_json(payload["schema"])
    company = OdooCompanySelection.from_json(payload["company"])
    source = SourceSelection.from_json(payload["source_selection"])
    scope = (
        OdooRelationshipScope.from_json(payload["scope"])
        if payload["scope"] is not None
        else None
    )
    source_mode = OdooConnectionMode(payload["source_mode"])
    source_url = validate_odoo_base_url(payload["source_url"], source_mode)
    source_target = target_identity_hash(
        connection_mode=source_mode.value,
        base_url=source_url,
        database=payload["source_database"],
    )
    if (
        not assess_odoo_operation(
            schema.odoo_version, OdooOperation.CAPTURE_SOURCE
        ).allowed
        or schema.pending_refresh is not None
        or company.target_hash != schema.connection_target_hash
        or source_target != schema.connection_target_hash
        or schema.read_context_hash != company.context_hash
    ):
        raise WorkspaceError("Saved Odoo archive source or company evidence differs")
    rows = _list(payload["datasets"])
    if not rows or len(rows) > 100:
        raise WorkspaceError("Saved Odoo archive model coverage is invalid")
    datasets = []
    expected_members = {"metadata/source.json"}
    source_by_id = {item.dataset_id: item for item in source.datasets}
    expected_hash = content_hash(
        {
            "contract_version": WORKSPACE_EVIDENCE_IDENTITY_CONTRACT_VERSION,
            "data_version_id": source.data_version_id,
            "version": source.version,
            "datasets": [item.to_dict() for item in source.datasets],
        }
    )
    if expected_hash != source.content_hash or len(source_by_id) != len(
        source.datasets
    ):
        raise WorkspaceError("Saved Odoo source selection integrity differs")
    for raw in rows:
        item = _object(
            raw,
            {
                "selection",
                "snapshot",
                "manifest",
                "filters",
                "data_member",
                "origin_member",
            },
        )
        capture = OdooCaptureSelection.from_json(item["selection"])
        snapshot = SourceSnapshot.from_json(item["snapshot"])
        manifest = OdooCaptureManifest.from_json(item["manifest"])
        validate_odoo_capture_selection_reference(capture, schema)
        dataset = source_by_id.get(capture.dataset_id)
        if dataset is None:
            raise WorkspaceError("Saved Odoo archive has an unselected dataset")
        validate_snapshot_for_dataset(source, dataset, snapshot)
        if (
            capture.data_version_id != source.data_version_id
            or not manifest.binds_selection(capture)
            or manifest.data_version_id != source.data_version_id
            or dataset.source != capture.source_binding
            or manifest.data_sha256 != snapshot.parquet_sha256
            or manifest.data_logical_hash != snapshot.data_logical_hash
            or manifest.row_count != snapshot.row_count
        ):
            raise WorkspaceError("Saved Odoo archive model evidence differs")
        filters = tuple(
            OdooCaptureFilterClause.from_dict(value) for value in _list(item["filters"])
        )
        if bool(filters) != bool(
            capture.filter_clauses or capture.protected_filter_artifact_hash
        ) or (capture.filter_clauses and filters != capture.filter_clauses):
            raise WorkspaceError("Saved Odoo archive filter evidence is incomplete")
        for name in (item["data_member"], item["origin_member"]):
            if (
                not isinstance(name, str)
                or name not in member_paths
                or name in expected_members
            ):
                raise WorkspaceError("Saved Odoo archive artifacts are incomplete")
            expected_members.add(name)
        header, origins = decode_origins(
            member_paths[item["origin_member"]], manifest.row_count
        )
        datasets.append(
            OdooArchiveDataset(
                capture,
                snapshot,
                manifest,
                filters,
                header,
                origins,
                item["data_member"],
                member_paths[item["data_member"]],
            )
        )
    if (
        set(member_paths) != expected_members
        or len({item.selection.model for item in datasets}) != len(datasets)
        or {item.selection.model for item in datasets}
        != {item.name for item in schema.models}
        or {item.selection.dataset_id for item in datasets} != set(source_by_id)
    ):
        raise WorkspaceError("Saved Odoo archive has unexpected or missing models")
    _relationships(tuple(datasets))
    raw_profiles = _list(payload["restore_profiles"])
    if len(raw_profiles) > MAX_ARCHIVE_PROFILES:
        raise WorkspaceError("Saved Odoo archive exceeds its destination profile limit")
    restore_profiles = tuple(
        OdooArchiveRestoreChoices.from_dict(item) for item in raw_profiles
    )
    validate_profile_identity_scopes(restore_profiles, schema, source, scope)
    if (
        not isinstance(payload["label"], str)
        or not payload["label"].strip()
        or len(payload["label"]) > 300
        or not isinstance(payload["source_system"], str)
        or not payload["source_system"].strip()
        or len(payload["source_system"]) > 200
    ):
        raise WorkspaceError("Saved Odoo archive labels are invalid")
    return OdooArchivePayload(
        payload["label"],
        payload["all_fields"],
        payload["source_system"],
        source_mode,
        source_url,
        payload["source_database"],
        company,
        schema,
        scope,
        source,
        tuple(datasets),
        restore_profiles,
    )


def validate_profile_identity_scopes(
    profiles: tuple[OdooArchiveRestoreChoices, ...],
    schema: OdooSchemaCatalog,
    source: SourceSelection,
    scope: OdooRelationshipScope | None,
) -> None:
    """Validate the explicitly qualified hierarchy and native integer scopes."""
    candidates = None
    models = {model.name: model for model in schema.models}
    datasets = {
        dataset.source.model: dataset for dataset in source.datasets
        if isinstance(dataset.source, OdooSourceBinding)
    }
    for profile in profiles:
        settings = json.loads(profile.settings_json)
        for model_name in sorted(set(settings["keys"]) | set(settings["scopes"])):
            keys = tuple(settings["keys"].get(model_name, ()))
            raw_scopes = tuple(settings["scopes"].get(model_name, ()))
            model = models.get(model_name)
            fields = {field.name: field for field in model.fields} if model is not None else {}
            first_key = fields.get(keys[0]) if keys else None
            integer_key = first_key is not None and first_key.type == "integer"
            if len(raw_scopes) < 2 and not integer_key:
                continue
            label = "scoped integer" if integer_key else "hierarchy"
            dataset = datasets.get(model_name)
            if model is None or dataset is None:
                raise WorkspaceError(f"Saved Odoo archive {label} scope is unavailable")
            if candidates is None:
                candidates = destination_match_scope_candidates(source, schema, scope)
            identity = resolve_saved_restore_identity(
                model, odoo_version=schema.odoo_version,
                supplied_keys=keys, supplied_scopes=raw_scopes,
                scope_candidates=dict(candidates.get(dataset.dataset_id, ())),
            )
            if (
                identity.problem is not None
                or not keys
                or not set(keys).issubset(column.source_name for column in dataset.columns)
            ):
                raise WorkspaceError(f"Saved Odoo archive {label} scope is invalid")
            if integer_key and len(raw_scopes) == 1:
                parent = fields[raw_scopes[0]].relation
                if parent != model_name and (
                    scope is None or parent not in scope.reference_models
                    or model_name in scope.reference_models
                    or settings["scopes"].get(parent, ())
                    or any(rule.model in {model_name, parent} for rule in profile.aliases)
                ):
                    raise WorkspaceError("Saved Odoo archive scoped integer matching requires an unscoped existing-only parent without identity aliases")


def _relationships(datasets: tuple[OdooArchiveDataset, ...]) -> None:
    ids = {
        item.selection.model: {
            identifier for batch in item.origins for identifier in batch.odoo_ids
        }
        for item in datasets
    }
    for item in datasets:
        for batch in item.origins:
            for field in batch.relationships:
                available = ids.get(field.relation_model, set())
                if any(
                    identifier not in available
                    for values in field.values
                    for identifier in values
                ):
                    raise WorkspaceError(
                        "Saved Odoo archive relationship coverage is incomplete"
                    )


def _object(value: object, expected: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != expected:
        raise WorkspaceError("Saved Odoo archive metadata is invalid")
    return value


def _list(value: object) -> list[Any]:
    if not isinstance(value, list):
        raise WorkspaceError("Saved Odoo archive collection is invalid")
    return value


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise WorkspaceError("Saved Odoo archive contains duplicate metadata")
        result[key] = value
    return result
