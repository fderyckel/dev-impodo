---
audience: developer
kind: reference
status: current
---

# Python code map

Use this map to trace a browser action from its route to the application
service and the code that stores evidence or calls Odoo. Python paths are
relative to [`src/impodo`](../../src/impodo). The
[code organization guide](code-organization.md) explains where new code
belongs.

## Start at the browser action

| Action | Browser entry | Application owner |
| --- | --- | --- |
| Create or open a Project | `web/routers/migration_projects.py` | `MigrationProjectAuthoringService` creates the Authoring context. `application/project/service.py` reads Projects. |
| Select and accept source data | `web/routers/sources.py` and `derived_entities.py` | `SourceWorkspaceService` handles source choices. `OdooSourceCaptureService` assesses an Odoo source, and `OdooCapturePublicationService` publishes the capture. `DataVersionSourcePackageService` accepts the source package. |
| Capture the target schema and confirm matching rules | `web/routers/target.py` and `schema.py` | `SchemaWorkspaceService` governs the captured schema. `domain/workspace/business_keys.py` supplies matching-rule defaults. |
| Match data | `web/routers/mapping.py` and the focused review routers | `MappingWorkspaceService` saves and validates mapping decisions. `MatchingOrderService` derives advice and runs the explicit read-only matching check. |
| Prepare data and review quality | `web/routers/preparation.py` and `quality.py` | `PreparationService` transforms the selected source data. `QualityService` applies quality rules to the prepared result. |
| Compare with Odoo and review changes | `web/routers/summary.py` and `preflight.py` | `PreflightService` binds current preparation, target reads, and decisions to a comparison. |
| Load and verify changes | `web/routers/execution.py` | `ExecutionService` runs the confirmed schedule. `ReconciliationService` verifies the result. |
| Load an Odoo-to-Odoo transfer | `web/routers/transfer_load.py` | `TransferExecutionService` compiles the transfer from reviewed source and destination evidence. `ExecutionService` loads it and handles recovery. |
| Save and restore clean Odoo data | `web/routers/saved_odoo_data.py` | `SavedOdooDataService` owns capture configurations and retained data versions. `web/composition/saved_odoo_restore.py` checks a fresh destination and applies field policies through the transfer engine. `OdooSavedDataArchiveService` governs portable download and import. `application/odoo_saved_data_retention.py` projects references and admits explicit retirement of isolated older versions without deleting the payload. |
| Continue or inspect a completed load | `web/routers/history.py`, `continuation.py`, and `corrections.py` | `application/continuation_publication.py` retains the next cycle's full target index. `application/correction_workflow.py` coordinates the review. `application/correction_execution.py` uses exact protected record IDs and the scoped Odoo writer and reconciliation services. |
| Save a Recipe | `web/routers/migration_projects.py` | `RecipePublicationService` checks eligibility and publishes the revision. `RecipeCompiler` compiles portable rules from the selected source contracts and current workspace evidence. |
| Set up and run an integrated Test | `web/routers/integrated_runs.py` and `run_fresh_data.py` | `MigrationRunPlanningService` plans and activates the run. `RecipeApplicationService` builds fresh mapping evidence for each application. |
| Qualify an integrated Test | `web/routers/cutover_plans.py` | `CutoverPlanService` checks the exact plan revision and each application's evidence. |
| Run Production with current data | `web/routers/production_runs.py` and `run_fresh_data.py` | `ProductionCutoverService` starts setup, resumes activation, and checks execution authority. `MigrationRunPlanningService` reviews and activates the run. |

The [developer workflow pages](../developer/workflow/) give the routes, entry
conditions, evidence, and tests for each stage. The authenticated `/concepts`
route renders the static `ConceptHelp` registry. Contextual help uses that same
registry.

## Project, source data, and Recipe ownership

`MigrationProjectAuthoringService.create` creates the Project, its draft
Authoring Data version, an Authoring run, and a workspace.
`WorkspaceStateService.provision_migration_workspace` initializes the
workbench under that workspace ID. The
[`MigrationFoundationRepository`](../../src/impodo/adapters/duckdb/migration_foundation_repository.py)
stores the registry records. Deterministic child operation IDs let creation
resume after an interruption.

The Data version owns the source files, parsing choices, datasets, and frozen
snapshots. `LocalArtifactStore` writes source artifacts under
`artifacts/dv/<data_version_id>`, and
`DataVersionOwnedSourceRepository` keeps the source records in the Data
version store. When the source is accepted, `WorkspaceSourceProjectionService`
stores the selected dataset IDs and snapshot hashes in `workspace.duckdb`.
`WorkspaceMappingSourceProjection` gives the mapping editor and Recipe compiler
those source contracts. The contained `workspace-engine.duckdb` stores current
working evidence.

`WorkspaceAccessService` and `WorkspaceAccessMiddleware` resolve and authorize
the workspace against its Project before opening child evidence.
`WorkspaceOwnerViewService` reads the owners and target binding through one
registry connection. The source details stay in the Data version store.

Recipe publication saves an authenticated payload through
`RecipeRepository`. The registry transaction creates the Recipe and its first
revision or appends a successor with an optimistic revision check. A stored
operation intent lets a retry return the same result. See the
[Project lifecycle](../developer/contracts/project-lifecycle.md) and
[Recipe lifecycle](../developer/contracts/recipe-lifecycle.md) contracts.

## Saved Odoo data and repeat restoration

`domain/odoo_saved_data.py` separates capture definitions, immutable data-version
references, destination profiles, restore generations and capture operations.
`application/odoo_saved_data_ports.py` declares registry persistence.
`adapters/duckdb/odoo_saved_data_repository.py` stores those identities without
copying source rows into the registry.

`application/odoo_saved_data_service.py` checks source context, compiles capture
choices and publishes complete saved versions. Its progress owner is
`application/odoo_saved_data_jobs.py`. The source access boundary lives in
`web/composition/saved_odoo_data.py`.

`application/odoo_saved_data_workspaces.py` creates successor captures and
independent restore workspaces. The checked immutable-cache adapter is
`adapters/duckdb/odoo_saved_data_projection.py`. Source company selection is
stored separately by `adapters/duckdb/odoo_saved_source_company.py` and its
`schema/odoo_saved_source_company.py` companion.

`domain/odoo_restore.py` compiles schema coverage, scalar and relationship
policies and effective row results. `web/composition/saved_odoo_restore.py`
applies them through destination matching, transfer order, review, preflight,
execution and read-back. It keeps the ordinary transfer path's identity and
authorization boundaries.

The transfer runtime admits matching contract 18 and review contract 9 only.
Their domain readers reject retired formats with instructions to check the
destination again, rebuild the review and approve it. Original source data is
preserved; retired transfer evidence is not interpreted by compatibility readers.
`adapters/duckdb/serialization.py` recognizes a retired version envelope and
projects the affected transfer evidence away with a transient
`transfer_evidence_recovery_step`. A GET preserves stored source and journal
facts. The shared page notice directs a fresh check/review and outcome
inspection; `ExecutionService` independently requires complete current transfer
authority before execute or resume. A retained preflight receipt is insufficient.

`application/destination_matching_service.py` owns both entry points' direct
existing-parent scope. `destination_match_scope_candidates` offers admitted
captured relationships; `domain/workspace/portable_identity.py` translates
protected parent origins into portable business references and scoped keys.
Saved profiles retain the selected scope under `settings_json.scopes`.
`application/transfer_execution_service.py` uses the existing execution dataset
scope and row business-scope contracts. This slice requires one selected,
unscoped parent already matched uniquely at the destination. Broader scope
shapes remain outside this implementation.

`domain/workspace/transfer_identity_aliases.py` derives reviewed destination
keys for generic, unscoped, single-key reference datasets that cannot write.
`application/transfer_identity_alias_ports.py` declares their protected store;
`adapters/protected_destination_identity_aliases.py` encrypts per-read evidence
and separately owned reusable rules. Matching/review/profile control facts are
hashes and counts. Execution keeps original source identities and effective
mapped business identities and references.

`web/composition/identity_aliases.py` authorizes protected replay before source
or target I/O. `web/presenters/identity_alias_forms.py` bounds editable drafts.
`domain/odoo_saved_data.py` binds reusable rules to source and destination
meaning for both the saved-restore composition and package portability. The
composition revalidates them for each fresh run. This supports explicit company
name/code mapping and an aliased existing parent of a scoped child. It does not
add writes to reference records or admit composite/scoped alias datasets.

`application/odoo_saved_data_archive.py` authorizes portable exports and imports.
`adapters/odoo_saved_data_package.py` owns the authenticated encrypted container.
The DuckDB archive backend selects exact retained members;
`odoo_saved_data_archive_payload.py` validates semantic coverage, and
`odoo_saved_data_archive_import.py` gives imported data new local ownership and
encryption keys. Optional portable destination profiles and protected alias
rules receive new local owners and encryption bindings; prior credential
references and destination write approval are not transported.

`application/odoo_saved_data_comparison.py` checks stable source identity and
coverage for adjacent retained versions. Its DuckDB adapter compares typed
snapshot rows and protected relationship changes within one reviewed generation.
`application/odoo_saved_data_retention.py` projects the authorized version's
recorded evidence size and bounded registry references, separately admits
closure of unused internal refresh captures, and admits logical retirement
without releasing evidence; neither read-only view changes saved data or
execution authority.
The local saved-data archive readers, comparisons, restore materialization and explicit recovery command share
`application/odoo_saved_archive_use.py`. The filesystem adapter
`adapters/saved_odoo_archive_locks.py` holds the original local lock until the
exact protected read ends. The DuckDB adapter stores the corresponding
immutable holder proof, complete claim membership and audited recovery receipts. Recovery never uses a
timeout or an in-memory job list to release protection.

The [developer Odoo workflow](../developer/workflow/02-odoo-data.md#saved-odoo-data-and-repeat-restoration)
owns route, retention, consistency, compatibility and verification details.

## Mapping, preparation, and review

| Code to find | Where to start |
| --- | --- |
| Odoo data substeps | `web/presenters/schema_journey.py` selects the panel from saved evidence and allowlisted view parameters. `schema.py` supplies the forms, and `navigation.py` shows the same location in the sidebar. |
| Mapping rules and their row and columnar implementations | `domain/mapping` defines portable rules. `domain/mapping/scalar_values.py` evaluates a row, and `domain/compiler/columnar_transformation.py` and `adapters/polars_transformation.py` compile and run columnar transformations. |
| Deliberately unmapped source columns | `domain/mapping/column_exclusions.py` checks source dependencies without reading rows. `DatasetMapping.excluded_source_column_keys` carries the saved choices through mapping, Recipe, and workbook evidence. |
| Match data pages and save recovery | `web/presenters/mapping_view.py` builds the page. `web/presenters/mapping_journey.py` resolves task locations. `adapters/duckdb/mapping_repository.py` commits the mutation receipt with the change. |
| Duplicate identities, relationship issues, and required values | Start in `application/workspace/mapping` with `identity_group_review.py`, `relationship_choice_review.py`, `duplicate_rows.py`, and `required_values.py`. The protected identity and relationship reviews page indexed results from the current check. |
| Saved supporting choices and refreshed Odoo selection values | `application/supporting_mapping_guard.py` checks saved file-source choices. `SupportingReviewService` rechecks access after key renewal. `web/selection_choices.py` verifies a narrow metadata refresh before `adapters/duckdb/selection_choices.py` publishes it in the mapping transaction. |
| Exact joins and reusable lookup lists | `application/workspace/derived_entities.py` reviews and saves joins. `application/workspace/preparation/grouped_exact_join_preparation.py::reviewed_exact_join_output` resolves reviewed standalone joins and groups for source reads and preparation. `adapters/duckdb/grouped_exact_join_source.py` reads verified snapshots and produces bounded join pages. `adapters/duckdb/lookup_preparation_source.py` normalizes distinct lookup values and retains their source row membership. |
| Existing hierarchy parents | `domain/hierarchy.py` defines portable prefix and company rules. `application/hierarchy_parent_lookup.py` browses bounded full-path choices and rechecks selected paths exactly. `web/composition/hierarchy_parents.py` separates local capture and publication from Odoo company and parent reads; `target_readers.py::hierarchy_parent_connector` constructs the remote adapter. The mapping compiler and preflight engine preserve the reuse-only boundary. |
| Preparation publication and recovery | `application/workspace/preparation` owns transformation and quality decisions. `preparation_session_repository.py` holds the DuckDB publication boundary. `application/workspace/preparation/recovery.py` checks existing publication evidence so a completed job can be restored without spawning another worker. |
| Prepared quality readers | `application/workspace/preparation/prepared_quality_ports.py` declares independent contracts for indexed facts and accounting, ordinary relationships, identity groups, and encoded publication batches. `prepared_quality_projection.py` names index results and checks their counts and fact-column shapes without materializing disk-backed finding pages. `bounded_quality.py` consumes these contracts and retains individual fact validation. |
| Canonical projection read context | `adapters/duckdb/prepared_projection_read_context.py` checks native dataset metadata and ordinal ranges for one canonical read. `preparation_stored_run_reader.py` reuses that context across value batches and retains per-materialization artifact byte verification. |
| Quality finding storage | `application/workspace/preparation/quality_finding_store.py` defines temporary collection and bounded replay contracts. `adapters/duckdb/preparation_quality_spill.py` stores evaluation collections in a private disposable SQLite file. `PreparationService` closes it after quality publication and normalization or any failure. `quality_repository.py` publishes all findings in deterministic byte-bounded pages within the existing DuckDB transaction. |
| Preparation threads and diagnostic evidence | `application/shared/preparation_runtime.py` applies and verifies the child-only Polars thread limit. `web/composition/preparation_performance.py` observes the supervisor-owned attempt and samples process resources. `web/preparation_performance_diagnostics.py` sanitizes that evidence, and `web/performance_bundle.py` builds its bounded diagnostic ZIP members. `scripts/benchmark_preparation_workers.py` compares fixed first and repeat preparations across thread settings. |
| Diagnostic cost attribution | `application/shared/io_performance.py` measures existing artifact operations. `application/shared/worker_startup.py` collects source-worker startup intervals. `application/workspace/preparation/fallback_performance.py` records predicted and observed dataset routes. `web/diagnostic_costs.py` measures recorder overhead in memory, and `web/performance_attribution.py` sanitizes the exported costs. |
| Bounded numeric checking | `adapters/duckdb/preparation_numeric_precision.py` streams numeric cells through the authoritative predicate and inserts failure batches. `domain/preparation/quality_budget.py` bounds explicitly retained evidence and individual working records, and `application/shared/numeric_performance.py` observes actual work without retaining values. |
| Independent field uniqueness | `domain/preparation/field_uniqueness.py` identifies repeated prepared scalar values across tables for the same Odoo model. `domain/preparation/unique_targets.py` checks captured Odoo owners and permits an update to retain its own value. `domain/execution/planner.py` batches the required value lookups. |
| Review counts and affected rows | `adapters/duckdb/quality_repository.py` pages the preparation cause index. `quality_review_details.py` resolves the requested rows from saved lineage and prepared data. `preflight_repository.py` publishes comparison decisions and the compact review together. |
| Final review substeps | `web/presenters/final_review_journey.py` resolves presentation-only step and view parameters. `summary.py` renders the active responsibility, and `navigation.py` keeps its sidebar location separate from evidence-derived readiness. |
| Business expectations | `BusinessIntentService` saves the expectations. `application/workspace/execution/business_review.py` reviews them against the comparison. The execution journal retains the exact approval for recovery. |
| Final review workbook | `domain/preflight/mapping_summary.py` describes the verified rules. `domain/preflight/omission_findings.py` projects saved field omissions before original planning; `comparison_fields.py` validates comparison issues and exact coverage bindings. `adapters/artifacts/reporting.py` renders the workbook from the bound evidence. |
| Original file inputs | `domain/preflight/original_values.py` defines physical coordinates and complete occurrence authorizations. `relationship_inputs.py` and `scalar_inputs.py` provide conservative metadata proofs. `application/workspace/review/original_values.py` binds saved input reads and physical contributors to immutable snapshots; `adapters/artifacts/review_original_values.py` validates complete cohorts and reads bounded projections. |
| Combined-table original lineage | `domain/preflight/physical_lineage.py` indexes verified column origins and saved physical row contributors. `CanonicalLineage.field_input_keys` records actual scalar reads during preparation; native and Python reconstruction preserve that optional proof. |
| Failed linked values in checked rows | `domain/preflight/reference_review.py` joins exact prepared references to structured failed resolutions before publication. `domain/preflight/reports.py` retains those private details in bounded readiness rows. |
| Correction worklist before load readiness | `application/workspace/review/attention_export.py` captures current saved findings. `domain/preflight/attention_projection.py` supplies their shared correction advice, and `adapters/artifacts/attention_workbook.py` writes complete Excel sheets. `web/routers/attention_export.py` serves the download and its counts. |

For a remote file-source comparison,
[`target_readers.py`](../../src/impodo/web/composition/target_readers.py) builds
bounded requests for linked records outside the primary schema.
`SupportingLookupService.current_preflight_reference` can supply a field
contract saved under the previous read key for the same target, reader,
company context, and policy. The remote reader verifies the current key
against the saved schema and checks linked-model access and live metadata
before fetching records.

`web/routers/execution.py` reloads the full confirmed schedule before starting a
load. `adapters/duckdb/execution_repository.py` records the in-flight batch
before the Odoo call. After an uncertain result,
`application/workspace/execution/reconciliation.py` obtains exact read-back;
`domain/execution/recovery.py` classifies that evidence before the application
authorizes and records resumption. `domain/execution/load_control.py` governs stopping
and continuation after known rejections.
For an interrupted Odoo transfer with a lost key,
`web/composition/transfer_recovery_review.py` repeats the checked evidence on
explicit confirmation. The shared execution service validates that receipt
and the exact original journal before recording recovery.

`ExecutionService` resolves current workspace, approval, target and credential
bindings. `domain/execution/identity.py` and `odoo_scope.py` supply shared
portable keys and exact API scope. `domain/execution/validation.py` returns
structured snapshot issues. The application `preview.py`, `review_queries.py`
and `review_models.py` own full and saved review projections.

`application/workspace/execution/writer.py` orders the scheduled writes.
`journal.py` persists before-call and after-call receipts; `identity_resolution.py`
and `write_values.py` resolve reviewed identities and payloads;
`relationship_completion.py` completes deferred and generated relationships.
The operation-owned accumulator in `progress.py` publishes compact counters
after durable transitions. `job_projection.py` turns those counters into browser
job state without scanning the journal on each publication.

`domain/execution/operator_errors.py` owns bounded private explanations and
submitted values. `adapters/duckdb/execution_operator_errors.py` stores their
hashed transport receipts beside the journal, through `ExecutionRepository`.
`ExecutionService.operator_error` authorizes private reads before the execution
router renders `workspace_load_error.html`. Routine diagnostics retain only
availability and validated attribution. The operator can explicitly include
one selected rejection in a diagnostic ZIP from that page. The diagnostic
route checks the same workspace authority and exports only the saved message
and submitted values for that selection.

`application/workspace/execution/load_observation.py` carries a load attempt
through the worker, journal, and transport. `web/load_diagnostics.py` and
`web/load_diagnostic_bundle.py` build support explanations from the recorded
event and terminal histories without reopening the database or calling Odoo.
`web/load_performance.py` collects local database and resource costs through
the injected observation port. `web/runtime_diagnostics.py` owns the closed
runtime and machine-capacity schema used at capture and export.

`web/diagnostic_settings.py` captures Project-authorized saved settings for the
six workspace stages. It reads metadata through existing application readers
inside one local operation. `web/diagnostic_settings_schema.py` owns the closed
dataclass-field allowlist. Export retains source column names and mapping
choices while redacting business literals and formula contents. Current drafts,
confirmed mappings and explicitly bound earlier revisions remain distinct;
source rows and Odoo transport are outside this boundary.

## Integrated runs

1. `application/run/setup_service.py` and `web/routers/run_fresh_data.py` guide
   Test and Production through fresh data selection and typed answers.
   `application/run/odoo_requirements.py` reads the pinned Recipe revisions
   together and combines the Odoo models, fields, and relationship paths.
2. `application/run/test_activation.py` or `production_activation.py` checks
   the exact plan and provisions one workspace per Recipe application. The run
   owns the shared target schema and reference bundle.
   `RecipeApplicationService` builds each workspace's
   mapping from the pinned revision and its selected datasets.
3. `application/run/target_matches.py` reviews target values for an application.
   `web/run_commands.py` starts eligible work in dependency order.
   `web/run_review.py` builds the progress view from bounded registry reads
   and current job snapshots. The workspace retains detailed preparation,
   comparison, execution, and reconciliation evidence. Verified reconciliation
   unlocks dependent work.
4. `CutoverPlanService` reads the exact Test evidence through
   `WorkspaceIntegratedQualificationEvidenceReader`. `CutoverPlanRepository`
   persists protected qualification evidence for the exact plan revision.
5. `ProductionCutoverService` uses the selected qualification to create a fresh
   setup with the latest data and a different same-major target. It can resume
   incomplete local materialization. Before constructing the writer,
   `web/routers/execution.py` calls
   `ProductionCutoverService.assert_execution_authority` to verify the
   selected qualification, current plan revision, target, and credential
   identities.

The [integrated run](../developer/contracts/integrated-run-lifecycle.md),
[Cutover plan](../developer/contracts/cutover-plan-lifecycle.md), and
[Production run](../developer/contracts/production-run-lifecycle.md) contracts
describe which changes invalidate these bindings.

## Runtime and storage boundaries

- **Local browser.** `web/composition/local_app.py` selects DuckDB repositories,
  artifact stores, workspace access, and Odoo factories. `service_graph.py`
  builds application services from their ports. `odoo_source_graph.py` wires
  source capture, provenance, and publication. `application_graph.py` assembles
  the graph into `WebContext`, and `http_app.py` installs the browser routes.
  `web/app.py` keeps the existing local import entry point.
- **Local operation lifetime.** `web/composition/page_reads.py` runs synchronous
  page reads and local commands in worker threads. Keep DuckDB access within
  the callback and close it before Odoo calls or background work.
  `preparation_job_manager.py` starts the separate preparation worker, which
  opens its own workspace stores. See the
  [operation scope rules](code-organization.md#local-browser-database-operation-scopes).
- **DuckDB schema.** `adapters/duckdb/schema/forward_upgrades.py` checks the
  store identity and supported migration path. Each store applies consecutive
  upgrades and validates its schema in one transaction.
  `adapters/duckdb/registry_transaction.py` owns registry commit and rollback.
  Application ports expose atomic operations instead of passing connections
  across layers.
- **Odoo.** `domain/odoo/compatibility.py` defines the shared policy for Odoo 19
  and Odoo 20. `domain/odoo/field_capabilities.py` classifies editable scalar
  values for source capture and destination transfer from native metadata.
  `web/composition/target_readers.py` and `target_writers.py`
  select scoped adapters. The adapters batch reads by model and use separate
  write authority. `adapters/odoo/read_request_batches.py` partitions oversized
  read domains while preserving their conditions and result limits.
  `adapters/odoo/request_pacing.py` coordinates bounded process-local request
  admission, load spacing, and shared HTTP 429 cooldowns for checking, loading,
  and read-back. It retains timing state without retaining evidence,
  credentials, or database connections. `application/shared/remote_wait.py`
  publishes worker-local waiting progress and cancellation. Native writers
  obtain admission before the application journals a new in-flight batch.
  `application/workspace/execution/identity_lookups.py` resolves
  nested parent keys in groups and keeps numeric IDs within the target
  operation.
- **Linux server.** `web/composition/server_cli.py` selects the process role.
  `server_linux_web.py` serves health, login, account recovery, and bounded
  administration routes. `server_linux_migration.py` applies PostgreSQL
  migrations, and `server_linux_admin.py` runs first-operator bootstrap.
  The worker command refuses startup. See
  [security and infrastructure](security-and-infrastructure.md) for the
  runtime boundaries.
- **Server storage and access.** `adapters/secrets/linux_files.py` reads the
  protected file secrets. `adapters/postgresql` owns control-plane migrations,
  identity, sessions, catalogue, and coordination transactions.
  `application/shared/cross_store_coordinator.py` uses durable receipts to
  finalize operations and recover interruptions. See
  [server fact ownership](server-fact-ownership.md) for the division between
  PostgreSQL, DuckDB, and artifacts.

## Focused verification

| Boundary | Start with |
| --- | --- |
| Layers and imports | `tests/architecture/test_inventory.py` and `test_dependency_rules.py` |
| Project creation and source ownership | `tests/application/project/test_authoring.py` and `tests/application/data_version/test_source_packages.py` |
| Forward store upgrades | `tests/integration/duckdb/test_forward_upgrades.py` |
| Workspace access and bounded reads | `tests/integration/web/test_workspace_page_admission.py` |
| Preparation native threads and performance evidence | `tests/application/workspace/preparation/test_thread_runtime.py`, `tests/integration/web/test_preparation_performance_observation.py`, `tests/integration/web/test_preparation_performance_diagnostics.py`, and `tests/performance/test_preparation_worker_benchmark.py` |
| Remote comparison and linked reads | `tests/integration/odoo/test_target_readers.py` and `tests/domain/workspace/test_supporting_lookups.py` |
| Load evidence and correction | `tests/integration/web/test_load_diagnostics.py` and `test_correction_workflow.py` |
| Integrated run and qualification | `tests/application/run/test_integrated_recipe_runs.py` and `tests/application/cutover/test_qualification.py` |
| Production activation | `tests/application/run/test_production_rollout.py` and `tests/integration/web/test_production_readiness.py` |

The [scenario qualification runbook](../developer/runbooks/scenario-qualification.md)
maps the customer and manufacturing practice fixtures to their scripts,
independent expected results, and live-run requirements.
