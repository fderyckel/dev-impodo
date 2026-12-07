---
audience: developer
document_type: plan
status: partially-implemented
---

# Complete Odoo transfer and saved-data restoration

## Purpose and ownership

A data manager can move selected records between compatible Odoo databases or
preserve clean records and restore them after a test reset. These are two
operator journeys over one shared migration engine. For example, the same
parent-scoped matching rule must identify a line under the correct document
whether the source was captured immediately or imported from a saved package.

This checklist reconciles [ordinary Odoo transfer](05-odoo-to-odoo-migration.md)
and [saved Odoo data and restoration](31-saved-odoo-data-and-restore.md), updated
on 2026-12-07. It owns their shared completion tracking, rather than creating a
third engine or changing the [cross-plan priority](00-remaining-work.md).

| Owning plan | Responsibility |
| --- | --- |
| Plan 05 | Shared source capture, portable identities, dependency planning, destination matching, create-field checks, execution, read-back and generic transfer qualification. |
| Plan 31 | Reusable capture configurations, immutable saved versions, remembered restore policies, reset admission, source rebind, protected packages and retention. |
| Plan 36 | Company selection and company-specific source evidence, reviewed destination company mappings, and coordinated review, execution and recovery across several companies. It reuses the shared engine and database generation authority. |
| Both entry points | Acceptance coverage when a shared capability changes. File authoring and Recipe runs also retain regression coverage when their shared components are affected. |

The implementation and accepted contracts remain authoritative. A test fixture
establishes its controlled boundary; it does not establish live ORM behavior,
Windows performance or release qualification. Record implementation, controlled
coverage and live evidence separately. Keep failed, interrupted and unavailable
checks visible. Update an item only after its owning behavior is verified.

The transfer admits matching contract 18 and review contract 9 only. Reject
retired checks/reviews with actionable fresh-check and review-approval guidance.
Preserve the original source data and do not retain obsolete readers or a
parallel old design. Odoo 19, Odoo 20 and currently used storage routes remain
active requirements.

## Implemented baseline

The following capabilities should be reused. Their remaining breadth and
qualification work belongs to the next section.

| Capability | Implementation and controlled evidence | Recorded live evidence and boundary |
| --- | --- | --- |
| Bounded immutable source capture | [Capture publication tests](../../tests/application/data_version/test_odoo_capture_publication.py) exercise complete publication and rejection of incomplete selected links. [Capture policy](../../src/impodo/domain/odoo_source_policy.py) retains the 10,000-row limit per model. | The recorded Contact trials establish selected scenarios, not every model, field surface or dependency graph. |
| Exact destination matching in batches | [Destination matching](../../src/impodo/application/destination_matching_service.py) uses at most 500 exact keys per request and a 501-result truncation sentinel. The [matching tests](../../tests/application/workspace/test_destination_matching.py) cover 1,205 identities split into 500, 500 and 205. | The former 1,000-total-key restriction is obsolete. The interactive 1,000-choice value control is separate. End-to-end measurements at the current source boundary remain required. |
| Direct existing-parent scope | **Match within** carries one captured writable stored Many2one to a selected unscoped parent through matching, review and the existing execution scope. [Backend tests](../../tests/application/workspace/test_scoped_odoo_transfer.py) cover Odoo 19/20 with local/remote metadata; [route tests](../../tests/integration/web/test_transfer_matching_scope_choices.py) cover ordinary choices and saved profiles. [Saved-policy tests](../../tests/application/workspace/test_scoped_saved_odoo_transfer.py) also exercise fresh preflight, compilation and independent reconciliation with wrong-parent detection. | Controlled existing-parent evidence only. Broader relational scope, actual scoped writes and a complete browser saved-restore round trip, live ORM behavior, fresh visual capture and latency qualification remain pending. |
| Explicit reference aliases | **Use different destination values** maps one included scalar source key to a unique existing target key on an unscoped `reference_only` or `reuse_only` dataset. [Ordinary transfer](../../tests/application/workspace/test_aliased_odoo_transfer.py), [saved transfer and native account company membership](../../tests/application/workspace/test_aliased_saved_odoo_transfer.py), [encrypted evidence](../../tests/integration/protected_evidence/test_destination_identity_aliases.py), [ordinary forms](../../tests/integration/web/test_destination_identity_alias_routes.py), [saved forms](../../tests/integration/web/test_saved_identity_alias_choices.py) and [protected load replay](../../tests/integration/web/test_aliased_transfer_load.py) cover the bounded capability. | Initial capability implemented with controlled Odoo 19/20 evidence. Composite/scoped alias datasets remain unsupported. The current encrypted package can transfer saved profiles and rules with new local ownership and keys. Live ORM, visual and platform qualification remain pending. |
| Required create-field providers | Shared matching and [transfer compilation tests](../../tests/application/workspace/test_transfer_execution.py) cover reviewed defaults, fixed values, source fields and governed existing or incoming references. Create-only providers do not update reused rows. | The Odoo 19 Contact vertical covered its exact reviewed defaults. It does not qualify every create hook or generated record. |
| Journalled execution, read-back and recovery | [Execution](../../src/impodo/application/transfer_execution_service.py) compiles approved rows into the shared writer and recovery contracts. [Preflight tests](../../tests/application/workspace/test_transfer_preflight.py) cover fresh read-only checks. | The [load workflow](../developer/workflow/06-load-into-odoo.md) records Odoo 19 Contact relationship qualification and Odoo 20 scalar Contact qualification on 2026-10-31 in both LOCAL-to-REMOTE and REMOTE-to-LOCAL directions, including accepted-batch interruption, durable reopen and original-journal recovery. |
| Database reset declaration and reviewed replacement source | `OdooDatabaseBindingService.declare_recreated` in the [database binding service](../../src/impodo/application/odoo_database_binding_service.py) advances the reviewed generation for the Organization. `SavedOdooDataService.rebind_source` in the [saved-data service](../../src/impodo/application/odoo_saved_data_service.py) requires a fresh reviewed source workspace and preserves retained versions. The [generation fence tests](../../tests/application/test_odoo_database_fences.py), [source rebind tests](../../tests/application/test_saved_odoo_source_rebind.py) and [database binding route tests](../../tests/integration/web/test_odoo_database_bindings.py) cover rejected stale authority and reviewed reset and rebind using controlled fixtures. | An authorized declaration records the operator's knowledge of a reset. It does not automatically detect an undeclared physical database replacement. The real same-endpoint reset and joined recovery acceptance remain open. |
| Saved configurations, versions and field policies | [Saved registry tests](../../tests/integration/duckdb/test_odoo_saved_data_repository.py), [restore policy tests](../../tests/domain/test_odoo_restore.py) and [shared transfer tests](../../tests/application/workspace/test_saved_odoo_transfer.py) cover immutable versions, profiles, overwrite/keep/fill policies and effective verification. | The [saved-data workflow](../developer/workflow/02-odoo-data.md#saved-odoo-data-and-repeat-restoration) records controlled Odoo 19/20 and local/remote fixture coverage. It does not claim a complete configuration backup or live ORM qualification. |
| Offline projection, repeat refresh and protected packages | [Source projection](../../tests/integration/web/test_saved_odoo_workspace_projection.py), [refresh lifecycle](../../tests/integration/web/test_saved_odoo_data_refresh_lifecycle.py), [archive lifecycle](../../tests/integration/web/test_saved_odoo_archive_lifecycle.py) and [restore flow](../../tests/integration/web/test_saved_odoo_restore_flow.py) tests cover the admitted operations. [Assembled alias restoration](../../tests/integration/web/test_aliased_saved_restore_flow.py) also captures two models into Parquet/protected origins, retains encrypted profile rules, disables source access and verifies two restores in each of four Odoo 19/20 local/remote cases. | The eight verified fixture restores keep target IDs stable without duplicate creates; repeats may reassert writes. The 7 December 2026 controlled independent-installation import joins new local ownership and keys to a source-off restore, read-back and repeat on both majors and modes. Joined reset and interrupted-restart recovery remain open. |
| Retained restore points | Saved versions are pinned against ordinary expiry and successful-load cleanup. The [registry tests](../../tests/integration/duckdb/test_odoo_saved_data_repository.py) deliberately block project deletion while saved data remains. The bounded confirmed retirement command preserves version numbers and fences new use of isolated older closed captures. | The retention view discloses exact blockers and offers confirmed retirement when eligible. Qualified closure of open hidden captures, broader reference handling, protected cleanup and storage-budget resolution remain open; retirement retains the payload. |

## Remaining work in delivery order

This order applies within the shared ordinary transfer and restore work. Plan
36 follows its own package sequence and reuses these capabilities. Each item must carry its exact
candidate, commands, workload, environment and outcome when verification is
recorded. Missing tests and unimplemented behavior are different findings.

All shared capabilities are model-agnostic. A named Odoo model is a
qualification example, not an implementation boundary. Derive portable
identity and dependency behavior from checked metadata and reviewed rules,
and verify the same path with an unrelated or custom model on both majors.
Model-specific native requirements belong in qualified capability contracts,
not separate matching, compilation, execution or recovery branches.

| Order and item | Owner | Current state | Completion action |
| --- | --- | --- | --- |
| 1. Match records within their parent or company. | Plan 05; verify both journeys. | Partially implemented: direct existing-parent scope and generic recursive identities with complete protected ancestry and an optional explicitly blank external scope. Ordinary create-only transfer admits missing hierarchy parents and children in hard row dependency order; existing rows stay unchanged. The separate explicit ordinary all-existing hierarchy choice now qualifies scalar-only updates while preserving identity, scope and links. Native Categories and custom models use the shared matching, compiler, writer and reconciliation. | Qualify live and saved-restore acceptance, nonblank external scopes, mixed existing/new and relationship changes, and broader inbound references. Retain ambiguity checks and legitimate repeated business values. |
| 2. Map source companies to destination companies explicitly. | Plan 05 engine; Plan 31 saved choices. | Bounded initial capability implemented: explicit single-scalar aliases for unscoped existing-only references. Source Company A can use existing Company B without Company writes; unrelated model, scoped-child parent and Many2many regressions use the same engine. Choosing the operating company alone still supplies no mapping. | Close live and joined reset/restart restoration qualification. Preserve exact source/target/access and no-collapse checks. Composite/scoped aliases require a separately reviewed extension. |
| 3. Qualify reset admission and source rebind. | Plan 31, with shared recovery regression. | Implemented in commit `90723299` and covered by controlled tests. An authorized operator can declare a database recreated, superseding the prior generation, and review the replacement source before rebinding. The capture, read, write and recovery paths enforce current generation authority. | Recreate real disposable databases at the same endpoint and database name, deliberately reuse numeric IDs, and prove that declared reset prevents old approvals and journals from authorizing work. Reopen the saved restoration and verify reviewed source rebind before refresh on both majors. |
| 4. Qualify Product and BOM transfer breadth. | Plan 05; reuse scenarios in Plan 31. | Shared file/prepared-data execution has Product/BOM evidence. The synthetic single-variant Product qualification runner admits both majors with controlled admission and cleanup coverage, including the Odoo 20 shared Category identity. Complete live Odoo-source Product/BOM transfer and multi-model recovery remain unqualified. | Run the bounded Product scenario on each major. Exercise variants generated by Odoo, lines, operations, required dependencies, empty and partly populated destinations, rejected writes, lost replies and repeated runs. Include an unrelated model to prove generic behavior. Unsupported workflows must block before writes. |
| 5. Complete destination-choice portability and joined recovery. | Plan 31. | The current encrypted package optionally includes saved destination profiles and protected reference rules. An independent installation imports them with new local ownership and keys, without credentials or previous approvals. Controlled import, source-off restore, read-back and repeat pass on both majors and modes. | Qualify joined interrupted-restart recovery, same-endpoint reset, conflicting target scope across saved configurations and live ORM behavior. |
| 6. Finish saved-version management. | Plan 31. | The read-only comparison reports added, changed, removed and unchanged records for adjacent captures with the same reviewed source generation, configuration and read scope. It reports unavailable comparisons outside that boundary. Retention details disclose reference counts, affected runs and recorded evidence bytes. The confirmed browser command durably retires an isolated older closed version, preserving its number, payload and the latest usable version. | Qualify explicit close-and-retire admission for open internal captures and broader reference review; implement recoverable protected cleanup and storage-budget resolution. Retention details and retirement receipts do not establish reclaimable disk space. Never silently delete the last usable version. |
| 7. Finish capture and rule-reuse decisions. | Plan 05; Plan 31 consumes capture choices. | The browser supports exact, set and date-range filters, with up to eight distinct fields combined using AND. The current policy and protected selection-bound artifact govern all clauses. Controlled Odoo 19/20 local and remote tests cover typed values, exact JSON-2 predicates, keep/replace/remove and rejected forms. | Qualify the browser-rendered editor on an authorized host. Verify ordinary ad hoc transfer reuse before adding another settings store. Preserve separate source data, reusable rules and destination approvals. |
| 8. Close visual, live and platform qualification. | Both plans, within existing release ownership. | Fresh saved-data screenshots, broader live ORM cases, realistic multi-model measurements and applicable platform evidence remain pending. | Run authenticated fictional browser journeys, independent same-major live trials and controlled Python 3.12 measurements. Retain separate macOS and real Windows evidence. Run the complete repository gate and applicable portable, Linux-server and Windows qualification before the corresponding delivery or release claim. |

The first engineering increment admits direct existing-parent scope. Its
controlled checks do not complete item 1's broader relational contract or live
qualification. Item 2's bounded initial reference-alias capability is implemented;
its remaining qualification stays explicit. Keep each remaining item open until
its complete affected contract and focused tests pass.

The bounded hierarchy capability uses generic nested and nullable scope
resolution for native and custom models, including inbound references. The
[create-only hierarchy regression](../../tests/application/workspace/test_hierarchy_create_transfer.py)
now covers missing parents, compound keys, unrelated dependent records, both
Odoo majors, both connection modes, repetition and interruption recovery.
The [existing-hierarchy update regression](../../tests/application/workspace/test_hierarchy_update_transfer.py)
now qualifies the explicit ordinary all-existing scalar-only update choice
on both majors and modes, including exact scoped target identity, repeat and
interrupted recovery. Item 1 remains open for nonblank external scopes,
mixed existing/new hierarchical populations, relationship changes, broader
inbound reference coverage, live qualification and saved-restore reuse.
Extend the shared contract rather than introducing a model-specific path.

### Delivered first company-mapping increment and qualification boundary

The bounded implementation lets a data manager explicitly match a source
company to a differently named existing destination company. It uses a generic
alias for a record identified by one scalar field in an unscoped
`reference_only` or `reuse_only` dataset. The same engine admits unrelated
reference models and a scoped child's existing parent. It rejects missing or
ambiguous targets, unavailable source choices and mappings that merge distinct
source records, including collisions with an unmapped key. Frozen source
identities remain unchanged; aliased reference records receive no writes.

Raw rules are encrypted. Public matching/review/profile alias facts retain
bindings, counts and protected references. Authorized execution data retains
source identities and effective mapped business identities and references;
this is not a promise that all execution artifacts omit business values.
Numeric Odoo IDs remain protected or runtime values.

The current encrypted package optionally transfers saved destination profiles
and protected alias rules. The importer allocates new local profile and rule
identities and uses the receiving installation's encryption keys. It excludes
credentials and previous approvals. The [joined independent-installation tests](../../tests/integration/web/test_aliased_saved_restore_flow.py)
cover import, fresh destination checks, source-off restore, independent
read-back and a repeat without duplicate creates on both majors and modes.

Controlled Odoo 19/20 cases cover ordinary and saved transfer, changed-rule
preflight rejection, compilation, independent read-back, interrupted recovery
and fresh local keys/generations. Native account `company_ids` compile to
Company B's reviewed destination binding while source Company A and Company
records remain unchanged. A live ORM round trip, joined reset and interrupted-restart recovery, fresh
visual captures and platform measurements are still required for their respective qualification claims. No row limit or
concurrency default changes with this capability.

The [saved-version comparisons](../../tests/integration/web/test_saved_odoo_version_comparison.py) and [capture-filter regressions](../../tests/integration/web/test_odoo_capture_filter_choices.py) record controlled coverage on both supported majors and connection modes. The comparison uses protected source IDs only within the same database generation, not as portable identities for another database.

## Shared acceptance sequence

Use one small fictional multi-model source with two parents that share a child
key and two companies that share a business label. Include an admitted
unrelated model. Capture explicit false, zero and empty values. Keep ordinary
business values and row ordering separate from the portable identity.

1. Capture the reviewed source scope without writes. Confirm complete model
   and relationship coverage, bounded reads and atomic publication.
2. Transfer into an empty and a partly populated compatible destination.
   Resolve parents and companies by reviewed portable evidence. Prove unique,
   missing and ambiguous matches, exact existing-row reuse and dependency order.
3. Save and export the same data. Import it into an independent installation
   with new local keys and identities. Disable the original source access.
4. Restore through remembered field policies and current destination checks.
   Independently verify intended values, links, kept values and explicit
   exclusions. Preserve destination-only records and extra children.
5. Repeat the transfer and restore. Assert zero duplicate creations and stable
   relationships. Recheck source, schema, company, policy and target drift.
6. Interrupt after an accepted write or lose its reply. Reopen durable state
   and recover the original journal and exact execution snapshot without
   contacting the source. Stop conflicting writes until the outcome is known.
7. Reset the destination while retaining its address and database name. Reuse
   some numeric IDs deliberately. Start a reviewed fresh restoration and prove
   that the old journal and approval cannot authorize work in the new database.
8. Recreate the source. Require reviewed rebind before refresh. Retain the
   preferred clean version when a refresh is empty or its provenance is unclear.

Record Odoo 19 and final Odoo 20 independently. Cover affected local and remote
source and destination access combinations. When a shared component also serves
file authoring or Recipe runs, retain focused coverage of those callers. A
single major, connector mode or entry point does not establish the others.

## Measurement and evidence rules

Measure the exact capture, destination check, restore, repeat and recovery
states used for correctness. Retain end-to-end and phase duration, CPU time,
sampled memory, Odoo requests, DuckDB connections, SQL and schema checks, lock
retries, bytes read and requested/effective concurrency where applicable.
Distinguish first and repeat runs. Repeat controlled concurrency measurements
at least three times on the same host and workload, changing one setting at a
time. Measure diagnostic overhead separately.

Keep local database work inside bounded synchronous operations. Close owners
before remote calls or job dispatch. Use grouped remote reads and columnar
source artifacts, with evidence-based request and SQL budgets. Do not add a
connection or lookup per record, or a cross-request connection cache.

Keep user diagnostic observations outside Git under the existing performance
history rules. Record missing measurements as unavailable. Compare builds
only when machine, workload, runtime and configuration establish comparability.
A macOS fixture or simulated Windows branch does not qualify Windows latency.
This checklist raises no row limit or concurrency default.

## Excluded and separately governed scope

- Cross-major transfer, whole-database upgrade and Odoo-source Production
  remain outside the admitted transfer lifecycle.
- Company-dependent property fields, translations, binary content and
  attachments are excluded from the delivered saved capture surface. Supporting
  them requires separately qualified capability extensions. The label
  **All restorable fields** does not imply support for those values.
- Arbitrary business actions and generated-record side effects require an
  admitted operation contract. The current `state` metadata guard does not
  detect every workflow.
- Restoration does not delete destination-only records or extra children and
  does not promise rollback of the complete job. Deliberate saved-version
  removal concerns retained Impodo data, not deletion of Odoo records.
- Live writes, remote deployment, hosted jobs and release publication retain
  their existing explicit authorization and qualification requirements. Keep
  hosted workflows manual; do not dispatch them to complete this checklist
  without a separate request.
