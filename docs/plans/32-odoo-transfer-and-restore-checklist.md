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

This checklist reconciles the existing [ordinary Odoo transfer engine](../developer/workflow/06-load-into-odoo.md#odoo-to-odoo-transfer-boundary-in-stage-6)
with [saved Odoo data and restoration](31-saved-odoo-data-and-restore.md) and
[multi-company transfer](36-multi-company-odoo-transfer.md). It owns their shared
completion tracking, rather than creating a
third engine or changing the [cross-plan priority](00-remaining-work.md).

| Owning plan | Responsibility |
| --- | --- |
| Shared transfer engine | Current source capture, portable identity, dependency planning, destination matching, create-field review, execution and read-back contracts. Retain regression coverage when these shared responsibilities change. |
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
| Direct existing-parent scope | **Match within** carries one captured writable stored Many2one to a selected unscoped parent through matching, review and the existing execution scope. [Backend tests](../../tests/application/workspace/test_scoped_odoo_transfer.py) cover Odoo 19/20 with local/remote metadata; [route tests](../../tests/integration/web/test_transfer_matching_scope_choices.py) cover ordinary choices and saved profiles. [Saved-policy tests](../../tests/application/workspace/test_scoped_saved_odoo_transfer.py) also exercise fresh preflight, compilation and independent reconciliation with wrong-parent detection. | Ordinary exact typed integer and incoming-parent scoped writes now have controlled both-major/mode evidence. Saved typed-integer scopes also admit child creates/updates under reference-only existing parents; the broader saved/group identity policy, native ORM behavior and latency qualification remain pending. |
| Explicit reference aliases | **Use different destination values** maps one included scalar source key to a unique existing target key on an unscoped `reference_only` or `reuse_only` dataset. [Ordinary transfer](../../tests/application/workspace/test_aliased_odoo_transfer.py), [saved transfer and native account company membership](../../tests/application/workspace/test_aliased_saved_odoo_transfer.py), [encrypted evidence](../../tests/integration/protected_evidence/test_destination_identity_aliases.py), [ordinary forms](../../tests/integration/web/test_destination_identity_alias_routes.py), [saved forms](../../tests/integration/web/test_saved_identity_alias_choices.py) and [protected load replay](../../tests/integration/web/test_aliased_transfer_load.py) cover the bounded capability. | Initial capability implemented with controlled Odoo 19/20 evidence. Composite/scoped alias datasets remain unsupported. The current encrypted package can transfer saved profiles and rules with new local ownership and keys. Live ORM, visual and platform qualification remain pending. |
| Required create-field providers | Shared matching and [transfer compilation tests](../../tests/application/workspace/test_transfer_execution.py) cover reviewed defaults, fixed values, source fields and governed existing or incoming references. Create-only providers do not update reused rows. | The Odoo 19 Contact vertical covered its exact reviewed defaults. It does not qualify every create hook or generated record. |
| Journalled execution, read-back and recovery | [Execution](../../src/impodo/application/transfer_execution_service.py) compiles approved rows into the shared writer and recovery contracts. [Preflight tests](../../tests/application/workspace/test_transfer_preflight.py) cover fresh read-only checks. | The [load workflow](../developer/workflow/06-load-into-odoo.md) records Odoo 19 Contact relationship qualification and Odoo 20 scalar Contact qualification on 2026-10-31 in both LOCAL-to-REMOTE and REMOTE-to-LOCAL directions, including accepted-batch interruption, durable reopen and original-journal recovery. |
| Database reset declaration and reviewed replacement source | `OdooDatabaseBindingService.declare_recreated` in the [database binding service](../../src/impodo/application/odoo_database_binding_service.py) advances the reviewed generation for the Organization. `SavedOdooDataService.rebind_source` in the [saved-data service](../../src/impodo/application/odoo_saved_data_service.py) requires a fresh reviewed source workspace and preserves retained versions. The [generation fence tests](../../tests/application/test_odoo_database_fences.py), [source rebind tests](../../tests/application/test_saved_odoo_source_rebind.py) and [database binding route tests](../../tests/integration/web/test_odoo_database_bindings.py) cover rejected stale authority and reviewed reset and rebind using controlled fixtures. | An authorized declaration records the operator's knowledge of a reset. It does not automatically detect an undeclared physical database replacement. The real same-endpoint reset and joined recovery acceptance remain open. |
| Saved configurations, versions and field policies | [Saved registry tests](../../tests/integration/duckdb/test_odoo_saved_data_repository.py), [restore policy tests](../../tests/domain/test_odoo_restore.py) and [shared transfer tests](../../tests/application/workspace/test_saved_odoo_transfer.py) cover immutable versions, profiles, overwrite/keep/fill policies and effective verification. | The [saved-data workflow](../developer/workflow/02-odoo-data.md#saved-odoo-data-and-repeat-restoration) records controlled Odoo 19/20 and local/remote fixture coverage. It does not claim a complete configuration backup or live ORM qualification. |
| Offline projection, repeat refresh and protected packages | [Source projection](../../tests/integration/web/test_saved_odoo_workspace_projection.py), [refresh lifecycle](../../tests/integration/web/test_saved_odoo_data_refresh_lifecycle.py), [archive lifecycle](../../tests/integration/web/test_saved_odoo_archive_lifecycle.py) and [restore flow](../../tests/integration/web/test_saved_odoo_restore_flow.py) tests cover the admitted operations. [Assembled alias restoration](../../tests/integration/web/test_aliased_saved_restore_flow.py) also captures two models into Parquet/protected origins, retains encrypted profile rules, disables source access and verifies two restores in each of four Odoo 19/20 local/remote cases. | The eight verified fixture restores keep target IDs stable without duplicate creates; repeats may reassert writes. The 7 December 2026 controlled independent-installation import joins new local ownership and keys to a source-off restore, read-back and repeat on both majors and modes. Controlled joined reset and interrupted-restart recovery pass; real native reset and independent live restoration remain open. |
| Retained restore points | Saved versions are pinned against ordinary expiry and successful-load cleanup. The [registry tests](../../tests/integration/duckdb/test_odoo_saved_data_repository.py) deliberately block project deletion while saved data remains. The bounded confirmed retirement command preserves version numbers and fences new use of isolated older closed captures. | The retention view discloses exact blockers and offers confirmed retirement when eligible. An unused internal refresh capture can be explicitly closed before separately confirming retirement. Durable exact worker/read claims now fence retirement and closure, and a recorded retired-only cleanup plan verifies ownership and metadata. Interrupted-claim recovery, protected unlink and storage-budget resolution remain open; retirement retains the payload. |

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
| 1. Match records within their parent or company. | Shared transfer engine; Plans 31 and 36 consume it. | Partially implemented: direct existing-parent scope and generic recursive identities with complete protected ancestry and an optional explicitly blank external scope. Ordinary create-only transfer admits missing hierarchy parents and children in hard row dependency order; existing rows stay unchanged. The separate explicit ordinary all-existing hierarchy choice qualifies scalar-only updates while preserving identity, scope and links, including qualified populated external scopes with uniquely existing unscoped providers. The explicit ordinary mixed create-and-update policy admits missing and existing records with no external scope or an entirely blank external scope, preserving existing identities and relationships. Native Categories and custom models use the shared matching, compiler, writer and reconciliation. Saved restoration also admits existing-only parent-first hierarchies with the optional external scope entirely blank. A bounded generic extension admits populated external scopes when the hierarchy and provider are both reference-only, uniquely matched and carry no restore plans; guarded matching coverage passes both majors. The independent-archive fixtures cover two exact scope components, populated existing-only reference scopes and repeat restoration. Saved direct integer identity now admits reviewed child creates and updates under an exact unscoped existing-only parent, with no aliases; neither incoming nor writable parent is admitted. | Qualify the saved hierarchy natively; creation with populated external scope, mixed blank/populated scope and hierarchy relationship changes remain outside the implemented policies. Retain ambiguity checks and legitimate repeated business values. Group hierarchy writes and saved hierarchy writes are distinct, still unqualified extensions. |
| 2. Map source companies to destination companies explicitly. | Shared engine; Plans 31 and 36. | Bounded capability implemented: explicit single-scalar and ordered two/three-component text/selection aliases for unscoped existing-only references. Source Company A can use existing Company B without Company writes; unrelated model, scoped-child parent and Many2many regressions use the same engine. Controlled composite saved profiles, independent encrypted import and repeat restore pass. Choosing the operating company alone still supplies no mapping. Plan 36 now has reviewed group capture, collective company mapping, durable selection and a persisted matching DRAFT, plus protected compilation, read-only preflight and approval for existing unscoped non-aliased scalar rows. | Complete the group browser review-to-execution/recovery journey and independently qualify the native authority. Preserve exact source/target/access and no-collapse checks. Scoped/hierarchical aliases, unsupported composite field types and group alias expansion require separately reviewed extensions. |
| 3. Qualify reset admission and source rebind. | Plan 31, with shared recovery regression. | Implemented in commit `90723299` and covered by controlled tests. An authorized operator can declare a database recreated, superseding the prior generation, and review the replacement source before rebinding. The capture, read, write and recovery paths enforce current generation authority. | Recreate real disposable databases at the same endpoint and database name, deliberately reuse numeric IDs, and prove that declared reset prevents old approvals and journals from authorizing work. Reopen the saved restoration and verify reviewed source rebind before refresh on both majors. |
| 4. Qualify Product and BOM transfer breadth. | Shared qualification; Plan 31 consumes the scenarios. | Shared file/prepared-data execution has Product/BOM evidence. The synthetic single-variant Product qualification runner admits both majors with controlled admission and cleanup coverage, including the Odoo 20 shared Category identity. The 8 December native LOCAL-to-LOCAL Odoo 20 Product, missing Category and BOM-plus-line scenarios passed. The latter two each verified two writes, zero fallout/unknown and zero repeat creates; source, supporting records and fixture cleanup were verified. | The bounded existing-parent saved BOM-line identity path now has controlled native-shaped and unrelated-model compiler/execution evidence. Use these verified scenarios for native saved-restore and company-group extensions; further cross-platform and Odoo 19 native coverage belongs to the [scenario lifecycle](08-end-to-end-trial-and-scenario-qualification.md), not a retired delivery harness. Unsupported workflows must block before writes. |
| 5. Complete destination-choice portability and joined recovery. | Plan 31. | The current encrypted package optionally includes saved destination profiles and protected reference rules. An independent installation imports them with new local ownership and keys, without credentials or previous approvals. Controlled import, source-off restore, read-back and repeat pass on both majors and modes. | Controlled joined restart with the original credential envelope and same-endpoint reset now pass. Replacement-key confirmation and receipt-bound same-journal resume pass controlled tests on both majors/modes. Complete the native source-off archive round-trip, any remaining conflicting target-scope cases, and group archive destination admission; receiver-owned group source acceptance is separate from a grant to restore. |
| 6. Finish saved-version management. | Plan 31. | The read-only comparison reports added, changed, removed and unchanged records for adjacent captures with the same reviewed source generation, configuration and read scope. It reports unavailable comparisons outside that boundary. Retention details disclose reference counts, affected runs and recorded evidence bytes. Retained group sources now support atomic append-only refresh and adjacent comparison, and independent encrypted export and receiving-project retention. The confirmed browser command durably retires an isolated older closed version, preserving its number, payload and the latest usable version. | Explicit unused internal capture closure is implemented through a separate confirmation with lineage, revision and active/pending-work guards. Durable reader/worker claims now fence retirement, and exact retired-only cleanup plans are recorded without deleting bytes. Qualify interrupted claim recovery and broader reference review; implement recoverable protected cleanup and storage-budget resolution. Retention details and retirement receipts do not establish reclaimable disk space. Never silently delete the last usable version. |
| 7. Finish capture and rule-reuse decisions. | Plans 31 and 36 consume capture choices. | The browser supports exact, set and date-range filters, with up to eight distinct fields combined using AND. The current policy and protected selection-bound artifact govern all clauses. Controlled Odoo 19/20 local and remote tests cover typed values, exact JSON-2 predicates, keep/replace/remove and rejected forms. | Qualify the browser-rendered editor on an authorized host. Verify ordinary ad hoc transfer reuse before adding another settings store. Preserve separate source data, reusable rules and destination approvals. |
| 8. Close visual, live and platform qualification. | Both plans, within existing release ownership. | A fresh authenticated fictional Odoo 19 saved-data browser page at 1280×720 verified the saved set, restore controls, explicit confirmation and desktop layout against the combined 8 December candidate. Group and filter visual states, broader live ORM cases, realistic multi-model measurements and applicable platform evidence remain pending. | Run authenticated fictional browser journeys, independent same-major live trials and controlled Python 3.12 measurements. Retain separate macOS and real Windows evidence. Run the complete repository gate and applicable portable, Linux-server and Windows qualification before the corresponding delivery or release claim. |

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
interrupted recovery. The
[mixed hierarchy regression](../../tests/application/workspace/test_hierarchy_upsert_transfer.py)
covers both majors and both modes, absent/blank external scope, mixed update
and create population, current preflight, repeated execution without duplicate
creates and recovery before and after each write. Both existing-role scalar
updates and newly created rows preserve the reviewed portable identity;
existing links are not updated. The
[saved hierarchy archive and restore regression](../../tests/integration/web/test_saved_hierarchy_archive_flow.py)
uses the ordinary shared matching and compiler for an existing reference
hierarchy with parent-first scope and an explicitly blank external scope,
four-model Product and unrelated recursive schemas, independent import, source
offline and repeat on both majors and modes. The new populated-scope
extension shares that existing-only matcher and compiler. On both majors,
controlled matching performs one provider projection and one grouped remote
read per check. Explicit restore admission, reference-only owner and provider,
no provider aliases, complete populated scope and governed native blank
requirements remain mandatory; blocked cases make no Odoo request. The
source-off populated-scope archive round-trip passed all four major/mode
cases: three initial cases and the corrected strict-schema Odoo 20 LOCAL
case, including duplicate-provider rejection before writer creation. Both
hierarchy branches and provider records remain unchanged, and repeated
restoration targets the same exact scoped record.
The [saved direct scoped integer regression](../../tests/application/workspace/test_saved_scoped_integer_transfer.py)
qualifies a native-shaped BOM line and an unrelated model, both majors and
both connection modes, under one reviewed existing-only unscoped parent;
the integer key and relationship remain the identity. Explicit zero, negative
and positive integers survive matching and compilation without text
coercion. The shared journalled writer updates an existing child and creates
the missing child in a different existing parent, independently verifies
typed scope, detects wrong-parent read-back and repeats with zero creates.
The shared profile validator runs on both encrypted archive export/import
and rejects invalid/unscoped integer choices or a writable or aliased
parent; the matcher and compiler independently enforce the runtime authority.
No incoming parent or group typed-integer write policy is admitted.
Combined saved/ordinary scoped, incoming-parent and persisted integer
regression runs passed 20 tests and 180 subtests; focused saved typed
integer coverage passed 4 tests and 39 subtests. One raw typed source
projection and one provider projection per check feed two grouped reads
(parent then scoped children), not a per-row read.
The [persisted saved archive flow](../../tests/integration/web/test_saved_hierarchy_archive_flow.py)
also passes two representative actual Parquet / encrypted-package / independent
import / source-off restore and repeat fixtures: native-shaped BOM line on
Odoo 20 LOCAL and unrelated custom line on Odoo 19 REMOTE. Both preserve the
two existing parents and supporting records, update one line, create one
line under the other parent using the same integer key, and repeat without
duplicate creation. The same two subtests passed the pre-v11 frozen candidate
`sha256:cce52c38b46c75bfcf02506d4f27abe084b1e352d69e196d932dbe0e102c8c2d`
and the current tree after the later archive-holder FK correction. These
are controlled transport fixtures; actual native saved BOM restoration and
incoming-parent saved restoration remain unqualified.
On 8 December candidate build
`sha256:4674753005f2a381d1b1a4df49c62a114cd417517797fcd08b8792f9a6bf4262`
passed the ordinary native Product transfer, saved capture, encrypted export,
independent import and physical source shutdown; it stopped in the fresh
destination schema check because the destination projection intentionally
cleared the source model selection. The corrected composition derives the
exact captured dataset-model set from the same bounded frozen source read,
including reference and empty datasets, and supplies that set to the current
identity and metadata readers. No broader model discovery is admitted. A
native rerun is required before recording saved restoration as verified.
The next native candidate
`sha256:d849e40e14c943c24180b9204a88fad7e8cd40072ca48b51eac74bec1d3aa9b8`
passed destination checking and reached the first-restore writer guard;
the guard reported a synthetic fixture boundary discrepancy and rejected
the native write. Source and destination cleanup both passed. No saved
native write verification is inferred from that run.
Item 1 remains open for populated-scope creates, heterogeneous blank/populated
scope, hierarchy relationship updates, broader inbound reference coverage and
saved/group hierarchy write policies. Extend the shared contract rather than
introducing a model-specific path.

### Delivered first company-mapping increment and qualification boundary

The bounded [composite identity alias regression](../../tests/application/workspace/test_composite_aliased_transfer.py)
adds ordered two/three text or selection components on unscoped existing-only
references; existing scalar aliases remain active. The same identity
resolver batches exact tuples, preserves complete components and source
origins, and rejects ambiguity, collapse, changed key order or incomplete
values. [Independent saved import/restore](../../tests/integration/web/test_aliased_saved_restore_flow.py)
qualifies the encrypted composite rules, new local ownership and two
repeated restores on both majors and modes. Scoped/group aliases remain
fenced, and no live or platform verification is asserted.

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
records remain unchanged. The [joined persisted reset/restart regression](../../tests/integration/web/test_saved_restore_generation_recovery.py)
uses controlled transports on both majors and modes, resumes the original
journal with the preserved credential envelope, and proves fresh reset
admission and old replay rejection. Live ORM round trips, fresh visual captures and platform measurements remain
required for their respective qualification claims. No row limit or
concurrency default changes with this capability.

The [saved-version comparisons](../../tests/integration/web/test_saved_odoo_version_comparison.py) and [capture-filter regressions](../../tests/integration/web/test_odoo_capture_filter_choices.py) record controlled coverage on both supported majors and connection modes. The comparison uses protected source IDs only within the same database generation, not as portable identities for another database.

## Coordinated closure with Plans 31 and 36

Plan 32 is a checklist over the two entry points, not a third implementation.
Close an item only when its applicable production admission, controlled
regression and qualification evidence agree. This records the current
controlled boundary; Plans 31 and 36 own their detailed stage evidence and
remaining implementation.

| Shared gate | Current controlled evidence | Still needed |
| --- | --- | --- |
| Source and destination group workflow | [Source route](../../tests/integration/web/test_company_source_routes.py), [destination mapping route](../../tests/integration/web/test_company_destination_routes.py) and [persisted matching route](../../tests/integration/web/test_company_group_matching_routes.py) retain exact review and protect accepted capture. | Complete browser approval, execution and recovery without an ordinary workspace bypass. |
| Group compilation and writes | [Child compilation](../../tests/integration/odoo/test_company_group_child_service.py), [read-only preflight](../../tests/integration/odoo/test_company_group_preflight.py) and [approval](../../tests/integration/odoo/test_company_group_approval.py) cover both major/mode configurations. The [execution fixture](../../tests/integration/odoo/test_company_group_execution.py) exercises the native adapter through the shared journal and read-back for bounded existing unscoped scalar rows, including a lost reply; these are controlled transports, not live ORM writes. | Qualify the integrated browser and native run, and admit or explicitly reject other write populations. Shared Account membership is not provably complete under ordinary company-scoped read authority; [the indistinguishable-membership fixture](../../tests/integration/odoo/test_company_account_native_readback.py) must remain fail-closed. |
| Retained group archive | [Retention](../../tests/integration/odoo/test_company_saved_capture_retention.py), [comparison](../../tests/integration/odoo/test_company_saved_capture_comparison.py), [encrypted archive](../../tests/integration/odoo/test_company_saved_capture_archive.py), [independent receiving-project retention](../../tests/integration/odoo/test_company_saved_archive_import.py) and [receiver-owned source acceptance](../../tests/integration/odoo/test_company_archive_source_acceptance.py) verify immutable evidence, offline publication and replay, including concurrent receiving-project revision changes. | Connect exact receiving authority to destination mapping and restore; keep historical source evidence distinct from a current live database binding. |
| Ordinary offline portability | The source-off hierarchy fixture and existing composite-alias and reset/recovery suites cover both Odoo majors and modes. [Replacement-key checks](../../tests/integration/web/test_transfer_recovery_key_check_route.py) retain the original journal and reject stale generation. | Real same-endpoint reset and source rebind, native saved restoration, and the joined acceptance sequence below. |
| Retention and resource use | [Registry](../../tests/integration/duckdb/test_odoo_saved_data_repository.py) and [browser retention](../../tests/integration/web/test_saved_odoo_version_retention.py) cover exact claims, retirement and dry-run cleanup. The ordinary archive origin-streaming change recorded by Plan 31 reduces manifest queries from 5 to 2 and SQL statements from 124 to 112 on the same controlled four-model export; opens and schema inspections stay at six, lock retries zero and decrypted member hashes identical. | Interrupted durable claim recovery, explicit protected cleanup and realistic end-to-end measurements; no disk-space or platform-latency claim. |

Recorded 8 December native Odoo 20 LOCAL Product, Product with missing Category,
and BOM plus line qualify their ordinary transfer scenarios only. Native
Odoo 19 Product/BOM and broader group delivery remain separate, not inferred
from controlled Odoo 19/20 fixtures. The combined candidate,
`sha256:6d4ad947881bc4dbc764776a28afcda02ec817dcd8438f48dc4f0ea50ef2eb9d`,
also passed an authenticated 1280×720 desktop visual check for the fictional
saved Odoo 19 page, with saved set, restore controls and explicit checkbox.
This had no live Odoo access and does not qualify the group/filter browser
states or real Windows/Linux performance.
Public release qualification remains under the scenario/platform gates; it
must not be silently conflated with development or controlled verification.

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

- The maintainer chose native-only Odoo on 8 December 2026. Plan 36 blocks
  shared Account changes where complete membership or root-impact evidence
  cannot be proved by the native interfaces; no add-on or permission
  broadening is planned. Supported native scenarios still require explicit
  qualification.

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
