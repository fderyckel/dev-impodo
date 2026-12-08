"""Authorized publication and reading of protected Odoo provenance."""

from __future__ import annotations

import base64
import os
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol
from uuid import uuid4

from impodo.application.shared.secrets import SecretStore, SecretStoreError
from impodo.application.workspace.access import WorkspaceAccessService
from impodo.domain.shared.access import Actor, Capability
from impodo.domain.shared.models import canonical_json_bytes
from impodo.domain.workspace.errors import WorkspaceError
from impodo.domain.workspace.workbench import (
    SourceMode,
    WorkspaceState,
)

from ..domain.odoo_capture import OdooCaptureSelection
from ..domain.odoo_provenance import (
    OdooCaptureManifest,
    OdooCaptureOriginHeader,
    OdooOriginBatch,
    OdooProvenanceBinding,
)
from .protected_evidence_codecs import (
    OdooComparisonCodec,
    OdooProvenanceCodec,
)


class OdooProvenanceStore(Protocol):
    """Protected repository port kept separate from portable source storage."""

    def get_current(self, workspace_id: str) -> OdooCaptureManifest | None: ...

    def get_currents(
        self,
        workspace_id: str,
    ) -> tuple[OdooCaptureManifest, ...]: ...

    def history(
        self, workspace_id: str, *, limit: int | None = None,
    ) -> tuple[OdooCaptureManifest, ...]: ...

    def read_encrypted(
        self,
        workspace_id: str,
        manifest: OdooCaptureManifest,
    ) -> bytes: ...

    def invalidate_current(
        self,
        workspace_id: str,
        *,
        reason: str,
        actor: Actor,
    ) -> bool: ...

    def purge_expired_history(
        self,
        workspace_id: str,
        *,
        now: datetime,
        actor: Actor,
    ) -> int: ...


class OdooCaptureSelectionReader(Protocol):
    def get_current_odoo_capture_selection(
        self,
        workspace_id: str,
    ) -> OdooCaptureSelection | None: ...

    def get_current_odoo_capture_selections(
        self,
        workspace_id: str,
    ) -> tuple[OdooCaptureSelection, ...]: ...


class OdooProvenanceWorkspaceReader(Protocol):
    """Load the workspace facts required by protected provenance policy."""

    def get(self, workspace_id: str) -> WorkspaceState: ...


@dataclass(frozen=True, slots=True)
class OdooCaptureProvenanceCandidate:
    """Encrypted bounded origins and the complete manifest awaiting promotion."""

    manifest: OdooCaptureManifest
    encrypted_bytes: bytes


@dataclass(frozen=True, slots=True)
class ProtectedOdooComparisonCandidate:
    """One encrypted comparison ready for immutable report publication."""

    encrypted_bytes: bytes
    logical_hash: str
    artifact_hash: str


class OdooProvenanceService:
    """Enforce authorization, encryption-key isolation, and retention."""

    def __init__(
        self,
        workspaces: OdooProvenanceWorkspaceReader,
        selections: OdooCaptureSelectionReader,
        provenance: OdooProvenanceStore,
        secrets: SecretStore,
        authorization: WorkspaceAccessService,
        provenance_codec: OdooProvenanceCodec,
        comparison_codec: OdooComparisonCodec,
        *, retained_data_version: Callable[[str], bool] | None = None,
    ) -> None:
        self._workspaces = workspaces
        self._selections = selections
        self._provenance = provenance
        self._secrets = secrets
        self._authorization = authorization
        self._provenance_codec = provenance_codec
        self._comparison_codec = comparison_codec
        self.retained_data_version = retained_data_version

    def prepare_capture_origins(
        self,
        workspace_id: str,
        *,
        actor: Actor,
        header: OdooCaptureOriginHeader,
        batches: Iterable[OdooOriginBatch],
        row_count: int,
        data_logical_hash: str,
        data_sha256: str,
        data_storage_key: str,
        data_size_bytes: int,
        capture_started_at: datetime,
        capture_finished_at: datetime,
        selection: OdooCaptureSelection | None = None,
    ) -> OdooCaptureProvenanceCandidate:
        """Encode origins once and return a candidate for atomic publication."""

        context = self._authorization.require(
            actor,
            Capability.PROTECTED_EVIDENCE_MANAGE,
            workspace_id=workspace_id,
        )
        workspace = self._workspaces.get(workspace_id)
        self._require_odoo_workspace(workspace)
        current_selections = self._current_selections(workspace_id)
        selected = selection
        if selected is None:
            if len(current_selections) != 1:
                raise WorkspaceError(
                    "Choose the Odoo dataset for protected provenance"
                )
            selected = current_selections[0]
        if not any(
            item.model == selected.model
            and item.content_hash == selected.content_hash
            for item in current_selections
        ):
            raise WorkspaceError("Current Odoo capture selection is missing")
        if row_count < 0 or row_count > selected.max_rows:
            raise WorkspaceError("Odoo capture row count exceeds its selection")
        if capture_started_at.tzinfo is None or capture_finished_at.tzinfo is None:
            raise WorkspaceError("Odoo capture times must be timezone-aware")
        if capture_finished_at < capture_started_at:
            raise WorkspaceError("Odoo capture time range is invalid")

        # Derive the bounded dataset/field identities once per manifest. They
        # are never evaluated inside the origin batch encoder.
        dataset_id = selected.dataset_id
        column_stable_keys = selected.column_stable_keys
        manifest_id = str(uuid4())
        binding = OdooProvenanceBinding(
            manifest_id=manifest_id,
            data_version_id=context.data_version_id,
            selection_hash=selected.content_hash,
            dataset_id=dataset_id,
            model=selected.model,
            connection_target_hash=selected.connection_target_hash,
            schema_scope_hash=selected.schema_scope_hash,
            read_principal_hash=selected.read_principal_hash,
            context_hash=selected.context_hash,
        )
        key = self._data_version_key(context.data_version_id, create=True)
        encoded = self._provenance_codec.encode_capture(
            binding=binding,
            header=header,
            batches=batches,
            key=key,
        )
        if encoded.row_count != row_count:
            raise WorkspaceError("Odoo origin and values row counts differ")
        retention_until = capture_finished_at.astimezone(UTC) + timedelta(
            days=workspace.retention_days
        )
        storage_key = f"captures/{encoded.artifact_hash.removeprefix('sha256:')}.iprv"
        manifest = OdooCaptureManifest.create(
            manifest_id=manifest_id,
            selection=selected,
            dataset_id=dataset_id,
            column_stable_keys=column_stable_keys,
            row_count=row_count,
            data_logical_hash=data_logical_hash,
            data_sha256=data_sha256,
            data_storage_key=data_storage_key,
            data_size_bytes=data_size_bytes,
            provenance_logical_hash=encoded.logical_hash,
            provenance_sha256=encoded.artifact_hash,
            provenance_storage_key=storage_key,
            provenance_size_bytes=len(encoded.encrypted_bytes),
            capture_started_at=capture_started_at,
            capture_finished_at=capture_finished_at,
            retention_until=retention_until,
            created_by=(f"{actor.identity.issuer}:{actor.identity.subject_id}"),
        )
        return OdooCaptureProvenanceCandidate(
            manifest=manifest,
            encrypted_bytes=encoded.encrypted_bytes,
        )

    def current_manifest(
        self,
        workspace_id: str,
        *,
        actor: Actor,
        dataset_id: str | None = None,
    ) -> OdooCaptureManifest | None:
        self._authorization.require(
            actor,
            Capability.PROTECTED_EVIDENCE_READ,
            workspace_id=workspace_id,
        )
        manifests = self._provenance.get_currents(workspace_id)
        if dataset_id is not None:
            return next(
                (item for item in manifests if item.dataset_id == dataset_id),
                None,
            )
        return manifests[0] if manifests else None

    def current_manifests(
        self,
        workspace_id: str,
        *,
        actor: Actor,
    ) -> tuple[OdooCaptureManifest, ...]:
        self._authorization.require(
            actor,
            Capability.PROTECTED_EVIDENCE_READ,
            workspace_id=workspace_id,
        )
        return self._provenance.get_currents(workspace_id)

    def history(
        self,
        workspace_id: str,
        *,
        actor: Actor,
        limit: int | None = None,
    ) -> tuple[OdooCaptureManifest, ...]:
        self._authorization.require(
            actor,
            Capability.PROTECTED_EVIDENCE_READ,
            workspace_id=workspace_id,
        )
        return (
            self._provenance.history(workspace_id)
            if limit is None
            else self._provenance.history(workspace_id, limit=limit)
        )

    def read_current_origins(
        self,
        workspace_id: str,
        *,
        actor: Actor,
        now: datetime | None = None,
        dataset_id: str | None = None,
    ) -> tuple[OdooCaptureOriginHeader, tuple[OdooOriginBatch, ...]] | None:
        """Decrypt an authorized, unexpired current sidecar with bounded output."""

        context = self._authorization.require(
            actor,
            Capability.PROTECTED_EVIDENCE_READ,
            workspace_id=workspace_id,
        )
        manifests = self._provenance.get_currents(workspace_id)
        manifest = (
            next(
                (item for item in manifests if item.dataset_id == dataset_id),
                None,
            )
            if dataset_id is not None
            else (manifests[0] if manifests else None)
        )
        if manifest is None:
            return None
        return self._decode_current_origin(workspace_id, manifest, context.data_version_id, now=now)

    def read_current_origins_by_dataset(
        self, workspace_id: str, *, actor: Actor, dataset_ids: Iterable[str],
        now: datetime | None = None,
    ) -> dict[str, tuple[OdooOriginBatch, ...]]:
        """Read requested current manifests once, preserving every sidecar check."""
        return {
            manifest.dataset_id: packet[1]
            for manifest, packet in self.iter_current_origin_packets_by_dataset(
                workspace_id, actor=actor, dataset_ids=dataset_ids, now=now,
            )
        }

    def iter_current_origin_packets_by_dataset(
        self, workspace_id: str, *, actor: Actor, dataset_ids: Iterable[str],
        now: datetime | None = None,
    ) -> Iterator[tuple[OdooCaptureManifest, tuple[OdooCaptureOriginHeader, tuple[OdooOriginBatch, ...]]]]:
        """Read exact authenticated headers and batches in one manifest lookup.

        Archive export needs the complete provenance packet, including empty
        datasets. Return one packet at a time in manifest order to preserve the
        bounded memory contract. Missing requested datasets remain absent.
        """
        context = self._authorization.require(
            actor, Capability.PROTECTED_EVIDENCE_READ, workspace_id=workspace_id,
        )
        requested = set(dataset_ids)
        observed_at = now or datetime.now(UTC)
        manifests = self._provenance.get_currents(workspace_id)
        # Admission and manifest lookup are eager; only decoding is streamed.
        return (
            (manifest, self._decode_current_origin(
                workspace_id, manifest, context.data_version_id, now=observed_at,
            ))
            for manifest in manifests
            if manifest.dataset_id in requested
        )

    def _decode_current_origin(
        self, workspace_id: str, manifest: OdooCaptureManifest, data_version_id: str,
        *, now: datetime | None,
    ) -> tuple[OdooCaptureOriginHeader, tuple[OdooOriginBatch, ...]]:
        """Keep retention, binding, integrity and key checks common to both reads."""
        current_time = now or datetime.now(UTC)
        if current_time.tzinfo is None:
            raise WorkspaceError("Odoo retention time must be timezone-aware")
        if manifest.retention_until <= current_time and not (
            self.retained_data_version is not None
            and self.retained_data_version(data_version_id)
        ):
            raise WorkspaceError("Protected Odoo provenance has expired")
        encrypted = self._provenance.read_encrypted(workspace_id, manifest)
        return self._provenance_codec.decode_capture(
            binding=manifest.provenance_binding,
            encrypted_bytes=encrypted,
            expected_logical_hash=manifest.provenance_logical_hash,
            expected_artifact_hash=manifest.provenance_sha256,
            expected_row_count=manifest.row_count,
            key=self._data_version_key(data_version_id, create=False),
        )

    def _current_selections(
        self,
        workspace_id: str,
    ) -> tuple[OdooCaptureSelection, ...]:
        reader = getattr(
            self._selections,
            "get_current_odoo_capture_selections",
            None,
        )
        if reader is not None:
            return tuple(reader(workspace_id))
        current = self._selections.get_current_odoo_capture_selection(workspace_id)
        return (current,) if current is not None else ()

    def protect_comparison(
        self,
        workspace_id: str,
        run_id: str,
        capture_manifest_hash: str,
        plaintext: bytes,
        *,
        actor: Actor,
    ) -> ProtectedOdooComparisonCandidate:
        """Encrypt one comparison under its workspace, capture, and run binding."""

        self._authorization.require(
            actor,
            Capability.PROTECTED_EVIDENCE_MANAGE,
            workspace_id=workspace_id,
        )
        workspace = self._workspaces.get(workspace_id)
        self._require_odoo_workspace(workspace)
        manifest = self._provenance.get_current(workspace_id)
        if manifest is None or manifest.content_hash != capture_manifest_hash:
            raise WorkspaceError(
                "The protected Odoo capture changed before comparison publication"
            )
        encoded = self._comparison_codec.encode_comparison(
            plaintext,
            authenticated_binding=_comparison_binding(
                workspace_id,
                run_id,
                capture_manifest_hash,
            ),
            key=self._workspace_key(workspace_id, create=True),
        )
        return ProtectedOdooComparisonCandidate(
            encrypted_bytes=encoded.encrypted_bytes,
            logical_hash=encoded.logical_hash,
            artifact_hash=encoded.artifact_hash,
        )

    def open_comparison(
        self,
        workspace_id: str,
        run_id: str,
        capture_manifest_hash: str,
        encrypted_bytes: bytes,
        *,
        expected_logical_hash: str,
        expected_artifact_hash: str,
        actor: Actor,
    ) -> bytes:
        """Authorize and decrypt one current protected comparison artifact."""

        self._authorization.require(
            actor,
            Capability.PROTECTED_EVIDENCE_READ,
            workspace_id=workspace_id,
        )
        manifest = self._provenance.get_current(workspace_id)
        if manifest is None or manifest.content_hash != capture_manifest_hash:
            raise WorkspaceError(
                "The protected Odoo comparison no longer matches the current capture"
            )
        return self._comparison_codec.decode_comparison(
            encrypted_bytes,
            authenticated_binding=_comparison_binding(
                workspace_id,
                run_id,
                capture_manifest_hash,
            ),
            expected_logical_hash=expected_logical_hash,
            expected_artifact_hash=expected_artifact_hash,
            key=self._workspace_key(workspace_id, create=False),
        )

    def invalidate_current(
        self,
        workspace_id: str,
        *,
        actor: Actor,
        reason: str,
    ) -> bool:
        self._authorization.require(
            actor,
            Capability.PROTECTED_EVIDENCE_MANAGE,
            workspace_id=workspace_id,
        )
        return self._provenance.invalidate_current(
            workspace_id,
            reason=reason,
            actor=actor,
        )

    def enforce_retention(
        self,
        workspace_id: str,
        *,
        actor: Actor,
        now: datetime | None = None,
    ) -> int:
        """Preserve saved sources and purge only unretained expired history."""

        context = self._authorization.require(
            actor,
            Capability.PROTECTED_EVIDENCE_MANAGE,
            workspace_id=workspace_id,
        )
        current_time = now or datetime.now(UTC)
        if current_time.tzinfo is None:
            raise WorkspaceError("Odoo retention time must be timezone-aware")
        if (
            self.retained_data_version is not None
            and self.retained_data_version(context.data_version_id)
        ):
            return 0
        current = self._provenance.get_current(workspace_id)
        if current is not None and current.retention_until <= current_time:
            self._provenance.invalidate_current(
                workspace_id,
                reason="RETENTION_EXPIRED",
                actor=actor,
            )
        return self._provenance.purge_expired_history(
            workspace_id,
            now=current_time,
            actor=actor,
        )

    def delete_recipe_workspace_key(self, workspace_id: str, *, actor: Actor) -> None:
        """Remove Recipe keys only when saved data no longer depends on them."""

        context = self._authorization.require(
            actor,
            Capability.RECIPE_DELETE,
            workspace_id=workspace_id,
        )
        if (
            self.retained_data_version is not None
            and self.retained_data_version(context.data_version_id)
        ):
            raise WorkspaceError(
                "Saved Odoo data still uses this source. Keep its encryption keys "
                "until the saved versions are deliberately removed."
            )
        self._secrets.delete(_workspace_key_id(workspace_id))
        self._secrets.delete(_data_version_key_id(context.data_version_id))

    def _data_version_key(self, data_version_id: str, *, create: bool) -> bytes:
        return self._evidence_key(_data_version_key_id(data_version_id), create=create)

    def _workspace_key(self, workspace_id: str, *, create: bool) -> bytes:
        return self._evidence_key(_workspace_key_id(workspace_id), create=create)

    def _evidence_key(self, key_id: str, *, create: bool) -> bytes:
        encoded = self._secrets.get(key_id)
        if encoded is None:
            if not create:
                raise SecretStoreError("Protected Odoo evidence key is missing")
            key = os.urandom(32)
            encoded = base64.urlsafe_b64encode(key).decode("ascii")
            self._secrets.set(key_id, encoded, persistent=True)
            return key
        try:
            key = base64.b64decode(
                encoded.encode("ascii"), altchars=b"-_", validate=True
            )
        except (ValueError, UnicodeError) as error:
            raise SecretStoreError("Protected Odoo evidence key is invalid") from error
        if len(key) != 32:
            raise SecretStoreError("Protected Odoo evidence key is invalid")
        return key

    @staticmethod
    def _require_odoo_workspace(workspace: WorkspaceState) -> None:
        if workspace.source_mode is not SourceMode.ODOO:
            raise WorkspaceError("Protected Odoo provenance requires an Odoo source")


def _data_version_key_id(data_version_id: str) -> str:
    return f"data-version:{data_version_id}:protected:origin-v2"


def _workspace_key_id(workspace_id: str) -> str:
    return f"workspace:{workspace_id}:protected:comparison-v2"


def _comparison_binding(
    workspace_id: str,
    run_id: str,
    capture_manifest_hash: str,
) -> bytes:
    return canonical_json_bytes(
        {
            "capture_manifest_hash": capture_manifest_hash,
            "contract": "odoo-pinned-comparison-v1",
            "workspace_id": workspace_id,
            "run_id": run_id,
        }
    )
