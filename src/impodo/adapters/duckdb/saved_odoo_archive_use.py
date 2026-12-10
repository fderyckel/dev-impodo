"""Persist complete saved-data read holder and explicit recovery receipts."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import datetime

import duckdb

from impodo.domain.odoo_saved_data_retention import (
    SavedOdooReadHolder,
    SavedOdooReadUseEvidence,
    SavedOdooReadUseRecovery,
    SavedOdooVersionUse,
    SavedOdooVersionUseKind,
    saved_read_batch_hash,
)
from impodo.domain.project.foundation import (
    MigrationConflictError,
    MigrationNotFoundError,
    utc_now,
)
from impodo.domain.serialization import canonical_json
from impodo.domain.shared.access import ActorIdentity

_READ_USE_SELECT = """SELECT u.use_id, u.project_id, u.saved_data_id,
 u.version_number, u.data_version_id, u.claim_json, u.content_hash, u.released_at,
 h.holder_id, h.claim_hash, h.holder_json, h.holder_hash, h.recovery_json, h.recovery_hash,
 h.batch_hash, v.workspace_id, v.data_version_id, v.content_hash
 FROM saved_odoo_version_use u
 JOIN saved_odoo_data_version v ON v.saved_data_id = u.saved_data_id
   AND v.version_number = u.version_number AND v.project_id = u.project_id
 LEFT JOIN saved_odoo_read_holder h ON h.use_id = u.use_id"""


@dataclass(frozen=True, slots=True)
class _RawUse:
    claim: SavedOdooVersionUse
    holder: SavedOdooReadHolder | None
    batch_hash: str | None
    released: datetime | None
    recovery_json: str | None
    recovery_hash: str | None


def _batch_evidence(claim: SavedOdooVersionUse, holder: SavedOdooReadHolder, claims: tuple[SavedOdooVersionUse, ...]) -> SavedOdooReadUseEvidence:
    return SavedOdooReadUseEvidence(claim, holder, tuple(item for item in claims if item.use_id != claim.use_id))


def insert_read_holder(
    connection: duckdb.DuckDBPyConnection,
    claims: tuple[SavedOdooVersionUse, ...],
    holder: SavedOdooReadHolder,
) -> None:
    """Bind the complete exact read group in the claim admission transaction."""
    evidence = _batch_evidence(claims[0], holder, claims)
    tuples = ", ".join("(?, ?)" for _ in claims)
    rows = connection.execute(
        f"""INSERT INTO saved_odoo_read_holder
           SELECT u.use_id, ?, u.content_hash, ?, ?, NULL, NULL, ?
             FROM saved_odoo_version_use u
             JOIN (VALUES {tuples}) expected(use_id, claim_hash)
               ON expected.use_id = u.use_id AND expected.claim_hash = u.content_hash
            WHERE u.released_at IS NULL
              AND NOT EXISTS (SELECT 1 FROM saved_odoo_read_holder WHERE holder_id = ?)
           RETURNING use_id""",
        [holder.holder_id, canonical_json(asdict(holder)), holder.content_hash, evidence.batch_hash,
         *(value for item in claims for value in (item.use_id, item.content_hash)), holder.holder_id],
    ).fetchall()
    if {str(row[0]) for row in rows} != {item.use_id for item in claims}:
        raise MigrationConflictError("The exact saved-data read group could not be bound to its holder")


def _decode_use(row: tuple[object, ...]) -> _RawUse:
    try:
        payload = json.loads(str(row[5]))
        claim = SavedOdooVersionUse(
            **{name: value for name, value in payload.items() if name not in {"actor", "acquired_at"}},
            actor=ActorIdentity(**payload["actor"]),
            acquired_at=datetime.fromisoformat(payload["acquired_at"]),
        )
        if (
            (claim.use_id, claim.project_id, claim.saved_data_id, claim.version_number, claim.data_version_id) != row[:5]
            or canonical_json(asdict(claim)) != str(row[5])
            or claim.content_hash != row[6]
            or (claim.workspace_id, claim.data_version_id, claim.version_hash) != row[15:]
        ):
            raise ValueError("Saved-data claim identity changed")
        holder = None
        if row[8] is not None:
            holder = SavedOdooReadHolder(**json.loads(str(row[10])))
            if (
                holder.holder_id != row[8] or claim.content_hash != row[9]
                or canonical_json(asdict(holder)) != str(row[10])
                or holder.content_hash != row[11] or row[14] is None
            ):
                raise ValueError("Saved-data holder proof changed")
        elif any(item is not None for item in row[9:15]):
            raise ValueError("Unproved saved-data claim has holder fields")
        return _RawUse(
            claim, holder, None if row[14] is None else str(row[14]),
            None if row[7] is None else datetime.fromisoformat(str(row[7])),
            None if row[12] is None else str(row[12]),
            None if row[13] is None else str(row[13]),
        )
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise MigrationConflictError("The exact saved-data read proof is unavailable") from error


def _decode_recovery(row: _RawUse, evidence: SavedOdooReadUseEvidence) -> SavedOdooReadUseRecovery | None:
    if row.recovery_json is None and row.recovery_hash is None:
        return None
    try:
        payload = json.loads(row.recovery_json or "")
        receipt = SavedOdooReadUseRecovery(
            use_id=payload["use_id"], evidence_hash=payload["evidence_hash"],
            actor=ActorIdentity(**payload["actor"]),
            recovered_at=datetime.fromisoformat(payload["recovered_at"]),
        )
        if (
            evidence.holder is None or row.released is None
            or receipt.use_id != row.claim.use_id
            or receipt.evidence_hash != evidence.content_hash
            or receipt.content_hash != row.recovery_hash
            or receipt.recovered_at != row.released
            or canonical_json(asdict(receipt)) != row.recovery_json
        ):
            raise ValueError("Saved-data recovery proof changed")
        return receipt
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise MigrationConflictError("The exact saved-data recovery receipt is unavailable") from error


def _bound_reads(connection: duckdb.DuckDBPyConnection, selected: tuple[_RawUse, ...]):
    holders = tuple(sorted({row.holder.holder_id for row in selected if row.holder is not None}))
    by_holder: dict[str, list[_RawUse]] = {}
    if holders:
        placeholders = ", ".join("?" for _ in holders)
        rows = connection.execute(
            _READ_USE_SELECT + f" WHERE h.holder_id IN ({placeholders}) LIMIT ?",
            [*holders, 2 * len(holders) + 1],
        ).fetchall()
        if len(rows) > 2 * len(holders):
            raise MigrationConflictError("Saved-data holder has excessive claim membership")
        for row in map(_decode_use, rows):
            if row.holder is None:
                raise MigrationConflictError("Saved-data holder is missing")
            by_holder.setdefault(row.holder.holder_id, []).append(row)
    result = []
    for row in selected:
        if row.holder is None:
            evidence = SavedOdooReadUseEvidence(row.claim, None)
            result.append((evidence, row.released, _decode_recovery(row, evidence)))
            continue
        group = by_holder.get(row.holder.holder_id, [])
        if row not in group or any(item.holder != row.holder for item in group):
            raise MigrationConflictError("Saved-data holder membership changed")
        claims = tuple(item.claim for item in group)
        evidence = _batch_evidence(row.claim, row.holder, claims)
        if any(item.batch_hash != evidence.batch_hash or item.released != row.released for item in group):
            raise MigrationConflictError("Saved-data read group is incomplete or partially released")
        receipts = tuple(_decode_recovery(item, _batch_evidence(item.claim, row.holder, claims)) for item in group)
        selected_receipt = receipts[group.index(row)]
        if any(
            (item is None) != (selected_receipt is None)
            or (item is not None and selected_receipt is not None and item.actor != selected_receipt.actor)
            for item in receipts
        ):
            raise MigrationConflictError("Saved-data read group recovery is incomplete")
        result.append((evidence, row.released, selected_receipt))
    return tuple(result)


def list_active_read_uses(
    connection: duckdb.DuckDBPyConnection, project_id: str, saved_data_id: str, version_number: int,
    *, limit: int, offset: int,
) -> tuple[SavedOdooReadUseEvidence, ...]:
    """Read bounded active claims and companion metadata in at most two queries."""
    rows = connection.execute(
        _READ_USE_SELECT + """ WHERE u.project_id = ? AND u.saved_data_id = ? AND u.version_number = ?
         AND u.released_at IS NULL ORDER BY u.use_id LIMIT ? OFFSET ?""",
        [project_id, saved_data_id, version_number, limit, offset],
    ).fetchall()
    return tuple(item[0] for item in _bound_reads(connection, tuple(map(_decode_use, rows))))


def read_use_evidence(
    connection: duckdb.DuckDBPyConnection, project_id: str, saved_data_id: str, version_number: int, use_id: str,
):
    """Read the exact selected claim, all companions and any recovery receipt."""
    row = connection.execute(
        _READ_USE_SELECT + " WHERE u.project_id = ? AND u.saved_data_id = ? AND u.version_number = ? AND u.use_id = ?",
        [project_id, saved_data_id, version_number, use_id],
    ).fetchone()
    if row is None:
        raise MigrationNotFoundError("The saved-data read was not found")
    return _bound_reads(connection, (_decode_use(row),))[0]


def comparison_release_guard(
    claim: SavedOdooVersionUse, claims: tuple[SavedOdooVersionUse, ...],
) -> tuple[str, list[object]]:
    """Fence the entire proven pair in the existing terminal UPDATE, not an extra read."""
    if claim.kind is not SavedOdooVersionUseKind.COMPARISON:
        return "", []
    complete_pair = (
        len(claims) == 2
        and abs(claims[0].version_number - claims[1].version_number) == 1
        and all(
            (item.project_id, item.saved_data_id, item.kind, item.actor, item.acquired_at)
            == (claim.project_id, claim.saved_data_id, claim.kind, claim.actor, claim.acquired_at)
            for item in claims
        )
    )
    members = " OR ".join("(m.use_id = ? AND m.claim_hash = ?)" for _ in claims)
    return f"""
        AND NOT EXISTS (
            SELECT 1 FROM saved_odoo_read_holder h
             WHERE h.use_id = ? AND (
                 NOT ? OR h.claim_hash != ? OR h.batch_hash != ?
                 OR (SELECT count(*) FROM saved_odoo_read_holder m
                      WHERE m.holder_id = h.holder_id) != ?
                 OR EXISTS (
                     SELECT 1 FROM saved_odoo_read_holder m
                      WHERE m.holder_id = h.holder_id AND (
                          m.batch_hash != h.batch_hash
                          OR m.holder_hash != h.holder_hash
                          OR m.holder_json != h.holder_json
                          OR NOT ({members})
                      )
                 )
             )
        )
    """, [
        claim.use_id, complete_pair, claim.content_hash,
        saved_read_batch_hash(tuple((item.use_id, item.content_hash) for item in claims)),
        len(claims),
        *(value for item in claims for value in (item.use_id, item.content_hash)),
    ]


def record_read_use_recovery(
    connection: duckdb.DuckDBPyConnection, evidence: SavedOdooReadUseEvidence, *, actor: ActorIdentity,
) -> SavedOdooReadUseRecovery:
    """Release and audit the whole exact read group while caller owns OS proof."""
    claim = evidence.claim
    current, released, previous = read_use_evidence(
        connection, claim.project_id, claim.saved_data_id, claim.version_number, claim.use_id,
    )
    if current != evidence or evidence.holder is None:
        raise MigrationConflictError("The saved-data holder proof changed")
    if previous is not None:
        if (previous.actor.issuer, previous.actor.subject_id) != (actor.issuer, actor.subject_id):
            raise MigrationConflictError("This recovery belongs to another authorized action")
        return previous
    if released is not None:
        raise MigrationConflictError("This saved-data read has already finished")
    now = max(utc_now(), claim.acquired_at)
    selected: SavedOdooReadUseRecovery | None = None
    for item in evidence.claims:
        exact = _batch_evidence(item, evidence.holder, evidence.claims)
        receipt = SavedOdooReadUseRecovery(item.use_id, exact.content_hash, actor, now)
        row = connection.execute(
            """UPDATE saved_odoo_version_use SET released_at = ?
               WHERE use_id = ? AND content_hash = ? AND released_at IS NULL RETURNING use_id""",
            [now.isoformat(), item.use_id, item.content_hash],
        ).fetchone()
        if row is None:
            raise MigrationConflictError("The saved-data read changed before recovery")
        stored = connection.execute(
            """UPDATE saved_odoo_read_holder SET recovery_json = ?, recovery_hash = ?
               WHERE use_id = ? AND holder_hash = ? AND batch_hash = ?
                 AND recovery_json IS NULL RETURNING use_id""",
            [canonical_json(asdict(receipt)), receipt.content_hash, item.use_id, evidence.holder.content_hash, evidence.batch_hash],
        ).fetchone()
        if stored is None:
            raise MigrationConflictError("The saved-data holder receipt changed before recovery")
        if item.use_id == claim.use_id:
            selected = receipt
    if selected is None:
        raise MigrationConflictError("The selected saved-data read is missing")
    return selected
