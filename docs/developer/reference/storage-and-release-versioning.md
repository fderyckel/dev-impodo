---
audience: developer
document_type: reference
status: current
---

# Storage and release versioning

The first-project baseline dated 31 October 2026 assumes that no earlier data
projects need an upgrade. New installations create the complete current schema.
The application continues its existing release numbering.

## Version owners

| Version | Authority | Maintenance rule |
| --- | --- | --- |
| Application release | [`pyproject.toml`](../../../pyproject.toml), currently `26.11.1` | Use `YY.MM.W` for the maintainer-selected weekly slot and create the matching `v<version>` Git tag when releasing. Synchronize the package entry in `uv.lock` with uv after changing the release version. |
| Release bundle | [`scripts/internal_release.py`](../../../scripts/internal_release.py) | Keep the application version, Git revision, artifact hashes, and validation evidence together in the immutable manifest. |
| Workspace engine | [`domain/shared/schema.py`](../../../src/impodo/domain/shared/schema.py) | Baseline version 1 in generation `impodo-workspace-engine-2026-10-31-workspace-owned`. Version 9 records which validation each mapping revision currently uses. |
| Project registry | [`schema/migration_registry.py`](../../../src/impodo/adapters/duckdb/schema/migration_registry.py) | Baseline version 1 in generation `impodo-migration-registry-2026-10-31-project-root`; current version 12 binds one local read-holder proof to the complete exact claim group, including an adjacent comparison pair. Version 11 introduced singleton archive holder proofs; version 10 added metadata-only retired-evidence review receipts. |
| Data version store | [`schema/data_version_store.py`](../../../src/impodo/adapters/duckdb/schema/data_version_store.py) | Start at version 1 in generation `impodo-data-version-store-2026-10-31-project-owned`. |
| Workspace reference store | [`schema/migration_workspace_store.py`](../../../src/impodo/adapters/duckdb/schema/migration_workspace_store.py) | Start at version 1 in generation `impodo-migration-workspace-2026-10-31-reference-only`. |
| PostgreSQL control schema | [`control_schema.py`](../../../src/impodo/adapters/postgresql/control_schema.py) and [`migrations.py`](../../../src/impodo/adapters/postgresql/migrations.py) | Start at version 1 in generation `impodo-control-2026-10-31`, with one checksummed initial migration. |
| Portable evidence and worker contracts | The owning domain or application module | Keep their current explicit contract versions. These identify serialized meaning and hash inputs, independently of storage layout and release numbering. |

The baseline DuckDB upgrade registries started empty, and new databases have empty
`schema_migration` ledgers. Unsupported generations, future versions, malformed
schemas, and missing upgrade paths are rejected without changing stored data.
The application no longer resets or archives abandoned development layouts.

The workspace upgrade to version 9 preserves the validation each mapping
revision would have displayed before the upgrade. Earlier receipts did not
record the exact validation and access used for a check. Those receipts keep
their saved outcome, and the operator can run **Check matches** to record a
fresh binding. The [workspace upgrade tests](../../../tests/integration/duckdb/test_forward_upgrades.py)
cover tied validation timestamps and reopening an upgraded workspace.

Early version 2 registries contain saved Odoo data without the restore-profile
table. Later version 2 registries already contain that table and may have saved
destination choices. The version 3 upgrade adds the table only when it is
missing and preserves every existing business row. Both variants must pass the
same exact final schema validation before the transaction commits. Any other
missing table, unexpected table, or changed column layout rejects the upgrade
and rolls back its table, version, and migration-ledger changes.
The [registry upgrade tests](../../../tests/integration/duckdb/test_registry_restore_profile_upgrade.py)
check row preservation and rollback. The [saved-project startup tests](../../../tests/integration/web/test_saved_project_startup.py)
also reopen the application and the project's saved files after the upgrade.

Registry version 4 adds durable saved Odoo capture recovery, version 5 adds
database generation authority, and version 6 adds saved Odoo version retirement
records. Version 7 adds company transfer group identities, draft owners and
immutable revisions. The group draft registry stores local ownership, evidence
digests and authenticated artifact pointers; protected record values remain in
the encrypted Project evidence store. A persisted draft is not a group or child
approval and cannot authorize transfers. The [version 7 upgrade test](../../../tests/integration/duckdb/test_company_group_draft_upgrade.py)
checks the additive upgrade and preservation of prior identities.
Version 8 adds protected group child-draft ownership. Version 9 records
individual saved-version uses before a reader materializes protected data.
Readers release the claims explicitly; interrupted claims continue to protect
the exact version from retirement. The
[registry tests](../../../tests/integration/duckdb/test_odoo_saved_data_repository.py)
check the upgrade, independent readers and competing retirement transactions.
Version 10 also retains exact reviewed metadata inventories for isolated
retired singleton captures. It preserves version 9 claims and records no
deletion authority, storage release or reclaimable space.

## Change storage after this baseline

For a DuckDB structural change, increment only the affected store's version,
update its fresh initializer and exact validator, and register a
`ForwardSchemaUpgrade` keyed by the previous version. Keep the generation and
baseline version stable. The shared runner resolves the complete upgrade path
before writing, applies it in one transaction, records each step, and validates
the final shape before committing. Keep local operations within their existing
bounded connection scopes.

For PostgreSQL, append an immutable migration with the next consecutive
version, explicit statements, and a checked-in checksum. Update the schema
contract in that migration and increment the current version in
`control_schema.py`. Never edit an applied migration or derive its contract
parameters from a mutable current-version constant. The migrator retains its
transaction-level advisory lock, checksum validation, and rollback behavior.

Cover fresh creation, repeated opens, upgrades with saved records, failure
rollback, and rejection of unknown contracts. Run focused behavioral tests and
the complete [repository gate](python-code-quality.md) before delivery.

A structural upgrade must not reinterpret hash-bound source packages, Recipes,
approvals, or execution evidence. Change a portable contract deliberately and
preserve its accepted meaning through an explicit supported decoder or an
immutable successor revision.

## Maintain repository scripts

[`scripts/README.md`](../../../scripts/README.md) groups the retained tools by
purpose. Quality gates, release builders, reproducible screenshot capture,
fictional fixture generation, and qualification runners remain useful for new
projects. Remove a script when its responsibility is retired, together with its
callers, tests, and documentation. A date or an old phase name alone does not
make a current verification tool obsolete.
