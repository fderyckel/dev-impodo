"""Store append-only metadata-only saved-evidence cleanup reviews."""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import datetime

import duckdb

from impodo.domain.odoo_saved_cleanup import (
    SavedOdooCleanupArtifact,
    SavedOdooCleanupPlan,
    SavedOdooCleanupPreview,
    SavedOdooRetiredCleanupContext,
)
from impodo.domain.project.foundation import MigrationFoundationError
from impodo.domain.serialization import canonical_json
from impodo.domain.shared.access import ActorIdentity


def cleanup_plan_for_operation(
    connection: duckdb.DuckDBPyConnection, operation_id: str,
) -> SavedOdooCleanupPlan | None:
    """Reopen one exact immutable receipt, never interpreting it as authority."""
    row = connection.execute(
        """SELECT operation_id, project_id, saved_data_id, version_number,
                  data_version_id, plan_json, content_hash
           FROM saved_odoo_cleanup_plan WHERE operation_id = ?""",
        [operation_id],
    ).fetchone()
    if row is None:
        return None
    try:
        payload = json.loads(str(row[5]))
        preview = payload["preview"]
        context = preview["context"]
        context["manifest_hashes"] = tuple(tuple(item) for item in context["manifest_hashes"])
        context["row_counts"] = tuple(tuple(item) for item in context["row_counts"])
        context["reference_counts"] = tuple(context["reference_counts"])
        plan = SavedOdooCleanupPlan(
            operation_id=payload["operation_id"],
            preview=SavedOdooCleanupPreview(
                context=SavedOdooRetiredCleanupContext(**context),
                artifacts=tuple(SavedOdooCleanupArtifact(**item) for item in preview["artifacts"]),
            ),
            actor=ActorIdentity(**payload["actor"]),
            recorded_at=datetime.fromisoformat(payload["recorded_at"]),
        )
        owner = plan.preview.context
        if (
            (plan.operation_id, owner.project_id, owner.saved_data_id,
             owner.version_number, owner.data_version_id) != row[:5]
            or plan.content_hash != row[6]
            or canonical_json(asdict(plan)) != str(row[5])
        ):
            raise ValueError("Cleanup review evidence changed")
        return plan
    except (ValueError, TypeError, KeyError, AttributeError) as error:
        raise MigrationFoundationError("Saved cleanup review evidence is invalid") from error


def insert_cleanup_plan(
    connection: duckdb.DuckDBPyConnection, plan: SavedOdooCleanupPlan,
) -> None:
    """Record a reviewed set of references without changing any retention state."""
    context = plan.preview.context
    connection.execute(
        "INSERT INTO saved_odoo_cleanup_plan VALUES (?, ?, ?, ?, ?, ?, ?)",
        [plan.operation_id, context.project_id, context.saved_data_id,
         context.version_number, context.data_version_id,
         canonical_json(asdict(plan)), plan.content_hash],
    )
