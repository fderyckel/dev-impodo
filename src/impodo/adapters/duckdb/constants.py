"""Shared DuckDB schema and write-batch settings."""

from impodo.domain.shared.schema import (
    WORKSPACE_SCHEMA_BASELINE_VERSION as SCHEMA_BASELINE_VERSION,
)
from impodo.domain.shared.schema import (
    WORKSPACE_SCHEMA_GENERATION as SCHEMA_GENERATION,
)
from impodo.domain.shared.schema import (
    WORKSPACE_SCHEMA_VERSION as SCHEMA_VERSION,
)

__all__ = (
    "SCHEMA_BASELINE_VERSION",
    "SCHEMA_GENERATION",
    "SCHEMA_VERSION",
)

# This build upgrades older versions within this generation before repository
# access. A different generation remains an incompatible semantic contract.
PREFLIGHT_ROW_BATCH_SIZE = 1_000
STAGING_ROW_BATCH_SIZE = 1_000
QUALITY_ROW_BATCH_SIZE = 1_000
TRANSFORMATION_IMPACT_ROW_BATCH_SIZE = 1_000
NORMALIZATION_ROW_BATCH_SIZE = 1_000
DUCKDB_JSON_BATCH_MAX_BYTES = 16 * 1024 * 1024
DUCKDB_CANONICAL_JSON_BATCH_MAX_BYTES = 2 * 1024 * 1024
RESOLUTION_ROW_BATCH_SIZE = 1_000
PREPARATION_SESSION_ROW_BATCH_SIZE = 5_000
DUCKDB_MEMORY_LIMIT = "1GB"
