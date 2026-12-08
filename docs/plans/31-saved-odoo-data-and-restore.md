---
audience: developer
document_type: plan
status: partially-implemented
---

# Save clean Odoo data and restore it after a database reset

This plan preserves selected clean Odoo data so that a data manager can restore
it after a test database reset without repeating the original AX migration.
The agreed product model has two levels: a reusable capture configuration and
the dated data versions captured with it. One **Update saved data** action
refreshes all configured data. One **Restore all** action restores a selected
version into a chosen compatible database.

The first implementation was completed on 12 November 2026. The current
[user guide](../user/guides/saved-odoo-data.md) and
[developer workflow](../developer/workflow/02-odoo-data.md#saved-odoo-data-and-repeat-restoration)
own its operating instructions, source ownership, and verification boundaries.
The first version is complete within the delivered scope below. The broader
accepted design remains partially implemented and separately qualified.

The [shared transfer and restore checklist](32-odoo-transfer-and-restore-checklist.md)
owns the remaining work and its evidence. The existing
[shared load workflow](../developer/workflow/06-load-into-odoo.md#odoo-to-odoo-transfer-boundary-in-stage-6)
owns the current capture, portable identity, matching, dependency and execution
engine. This plan owns reusable capture configurations, dated data versions,
restore policies, reset admission, archives and retention. Shared engine
changes need acceptance coverage through both ordinary transfer and saved-data
restoration.

Current restoration admits matching contract 18 and review contract 9 only.
Retired transfer evidence requires fresh destination checks and a rebuilt,
approved review. This preserves the retained data version and does not add a
compatibility reader for an obsolete runtime format.

The remaining design sections record the complete accepted target. Future-tense
requirements in those sections must be checked against the shared checklist
before being treated as another implementation task.

## Delivered scope and qualification

Each capture configuration binds one source database and one explicit source
company. Preserve additional companies with separate configurations. One
**Update saved data** action captures all configured models for that set, and
one explicitly confirmed **Restore all** action checks and restores its selected
version. Saved destination profiles retain field policies and reviewed defaults.
Encrypted package download and independent-installation import preserve source
data with new local ownership and keys.

The current encrypted package can also include saved destination profiles and
protected identity-alias rules. An independent import creates new local profile
identities and encrypts the imported rules with the receiving installation's
keys. The data manager can exclude saved destinations when downloading a source
package. Credentials and previous destination approvals are never transferred.
The imported choices still require fresh destination checks and approval.

The [independent-installation regression](../../tests/integration/web/test_aliased_saved_restore_flow.py)
passed on 7 December 2026 with controlled Odoo 19 and Odoo 20 local and remote
transports. Each case imported a captured package without source access,
restored through its imported reference aliases, independently read back the
intended records and links, and repeated the restore without duplicate creates.
The [joined generation and recovery regression](../../tests/integration/web/test_saved_restore_generation_recovery.py)
now uses actual persisted local stores and reconstructed application services
in all four Odoo 19/20 local/remote controlled cases. It interrupts a native
fictional write after its commit and before receipt, resumes the same journal
with its original credential envelope, independently verifies no duplicate
write, declares same-endpoint replacement with reused numeric IDs, and fences
old approval/operation replays before Odoo. A fresh restore preserves the
unrelated reused record. The source remains unavailable throughout restore.
The internal [lost-session recovery check](../../src/impodo/web/composition/transfer_recovery_review.py)
now prepares a replacement key without committing it, fences the original
approval, snapshot, journal and generation, compares fresh exact metadata
and read/write identity, and classifies actual recovery read-back. Its
[regression](../../tests/integration/web/test_transfer_recovery_reauthorization_review.py)
passes both majors and modes, including changed relationship metadata,
stale revisions and declared reset rejection. The existing strict resume
check is unchanged. An explicit [replacement-key confirmation and resume](../../src/impodo/web/composition/transfer_recovery_session.py)
now binds the original journal, approval, generation, actor and revision;
controlled Odoo 19/20 LOCAL/REMOTE tests verify recovery without duplicate
writes and with no retained DuckDB owner during native calls. The comparable
19 LOCAL worker reduced physical opens from 239 to 89, schema checks from
187 to 87 and SQL statements from 1,356 to 986. Live ORM qualification and
source rebind after actual database recreation remain separate.

The delivered field surface remains bounded by the qualified capture policy.
Company-dependent property fields, translations, binary content and attachments
are excluded. A required relationship needs an admitted provider; an arbitrary
numeric default cannot supply it. Destination-only records and extra children
are preserved. There is no record deletion or whole-restore rollback.

Controlled tests cover Odoo 19 and final Odoo 20 with local and remote source
and destination fixtures, initial and repeated captures, checked restoration,
required defaults, independent-installation archives, and durable source
projection. Those results do not qualify every live ORM inverse or establish a
complete Chart of Accounts backup. Hosted platform and live round-trip
qualification remain separate.

Fresh browser screenshots were blocked by the host's browser execution and
native-access restrictions. The user guide uses a genuine existing source-setup
illustration, and the new capture script is retained for later visual review.

## Operator goal and two levels

An operator cleans accounting configuration in fictional `odoo-dev` for
Companies A and B. The operator saves a separate capture configuration for each
company and preserves its associated data. Before the next reset,
**Update saved data** captures the latest clean records for the selected set.
After the reset, **Restore all** loads a selected saved version into `odoo-test`,
using the remembered destination choices.

| Level | Contains | Main action |
| --- | --- | --- |
| Capture configuration | Source database and company, main models, fields, record filters, archived-record choices, related models, and relationship scope. | **Save configuration changes** creates a new configuration revision. |
| Saved data | Immutable records and relationships captured with one exact configuration revision, together with completeness and capture evidence. | **Update saved data** creates the next complete data version. |

A configuration can have several saved versions. Editing it does not alter
earlier versions. A failed refresh does not replace the last complete version.
Reading pages or reopening a project does not start a capture or an Odoo write.

Destination restore choices are remembered operational settings. They do not
introduce another level that the operator must author to capture data. A
restore run records the destination, selected data version, exact field
policies, checks, writes, and verification for one execution.

## Scope and recommended defaults

The first usable delivery must provide capture, refresh, offline restoration,
dependency handling, per-field policies, and verified repeat restoration. A
capture screen without an end-to-end restoration is an intermediate result.

| Decision | Recommended first-delivery behavior |
| --- | --- |
| Supported versions | Support Odoo 19 to Odoo 19 and final Odoo 20 to final Odoo 20. Check the actual destination schema and installed capabilities. |
| Source scope | Bind each configuration to an exact source connection and an explicit company selection. Keep `odoo-dev` and `odoo-test` configurations distinct. |
| Destination scope | Allow an explicitly chosen compatible destination and company mapping. Remember choices separately for each destination context. |
| Fields | Offer **All restorable fields** and explicit selection with exclusions. Explain every non-restorable field in a coverage report. |
| Default restore values | Use saved values for captured writable business fields. Preserve fields absent from the saved version on existing records. |
| Destination-only records | Keep them. Generic record deletion and database reset are outside the first delivery. |
| Refresh | Perform a complete bounded recapture of the selected scope. Incremental capture is deferred. |
| Retention | Keep saved versions until deliberate deletion. A successful load does not remove its reusable source. |
| Package portability | Provide a protected download and import contract that can work on another installation without the original source or its API key. |
| Attachments and technical history | Exclude attachments, binary content, chatter, and audit history from the initial coverage unless a qualified capability explicitly supports them. Show exclusions. |
| Execution | Preflight the complete selected scope before writing. Use dependency order, durable journals, and read-back. Do not promise a transaction spanning the entire restore. |

These are proposed defaults, not additional questions blocking preparation of
the implementation. A request to delete destination records requires its own
model-scoped design because deleting a record is not a field policy.

## Capture configuration and relationship coverage

Use captured schema metadata and the verified Odoo major to compile a reusable
configuration. Reuse shared compatibility and reference-policy functions.
Do not assume a relationship from its label or use an Odoo 19 alias as a
version-neutral default. The engine must work for unrelated business models
and eligible custom fields as well as accounting.

Every configuration revision must identify:

1. The source connection, supported major, explicit company scope, and language
   context where translatable values are admitted.
2. The selected main models, bounded record filters, and archived-record choice.
3. The field selection mode, explicit exclusions, and the resolved field list
   used for each capture. **All restorable fields** evaluates current metadata
   on each refresh; earlier versions retain their own resolved lists.
4. The approved relationship graph and how records enter each related model.
5. Portable identities, parent scopes, deterministic child ordering, and the
   evidence needed to reconstruct relationships on another database.
6. Capability coverage, prerequisite setup, unresolved exceptions, and resource
   limits. Exceeding a limit blocks completeness rather than truncating data.

| Relationship choice | Capture and restore meaning |
| --- | --- |
| Preserve referenced records | Include the records actually reached through approved relationships and their full approved restorable values. |
| Preserve a whole selected population | Include every record within that model's explicit filters and company scope. |
| Preserve owned children | Capture child records, parent links, portable identity, and ordering needed to reconstruct the selected business object. |
| Reuse destination setup | Capture portable reference meaning and check destination prerequisites; do not silently create or update protected setup. |
| Let Odoo generate values | Preserve the admitted inputs and verify generated behavior where qualified. |
| Exclude related data | Record the exclusion and reject any configuration whose required restoration dependencies remain uncovered. |

Following a link must not automatically capture unrelated transactions or the
entire related model. Automatically admitted new scalar fields can enter an
**All restorable fields** refresh. Newly discovered relationship edges require
a saved scope rule or one consolidated scope decision before expanding data.

Minimum creation of a related record's identity and required fields is not a
complete configuration backup. Use it only where the operator deliberately
chooses that narrower meaning. A preservation claim must account for all
selected restorable values and dependencies.

Classify each field as restored, generated, a destination prerequisite,
explicitly excluded, or unsupported. Ineligible fields must remain visible in
coverage. In particular, qualify company-dependent values, translatable
values, inverse-backed editable projections, decimal values, and shared
records before claiming a model's clean configuration is fully preserved.

## Company and database identities

Separate the source's provenance from the destination's current record
identities. Keep numeric Odoo IDs in protected instance-bound evidence. Never
interpret a source ID as a destination ID. Prefer valid stable external
identifiers and approved unique business keys; provide an explicit portable
identity policy when those are insufficient.

The same company name in two databases does not establish the same company.
Require a reviewed company mapping. Capture company-dependent values in their
actual company context and restore them in the mapped context. Capture shared
records once while preserving approved company membership. Do not narrow a
shared record to whichever company happens to be active.

A reset may preserve the server address and database name. The existing
connector's connection identity does not prove whether the underlying database
was recreated. The dedicated restore entry must establish fresh destination
schema, access, company, and matching evidence. Use a trusted generation marker
where available. Otherwise require an explicit recreated-database declaration
and a fresh run; never claim automatic generation detection from the URL or
from a database UUID alone.

Remember portable restore choices across resets, but bind approvals, runtime
crosswalks, write receipts, and recovery journals to the current target
generation or declared fresh binding. An interrupted run from the previous
database must not resume against its replacement. Preserve the ordinary
Odoo-source transfer guard against accidentally writing to its live source.

A known source reset also requires an explicit reviewed source rebind before
refreshing the preferred version. Establish new provenance and identity
meaning; reused numeric IDs must not associate new source records with the
previous database. A refresh from the recreated empty source must not silently
replace the preferred clean version. Capture review must distinguish a
legitimate empty selection from missing access or a changed source binding.

## Complete refresh and immutable publication

**Update saved data** is one resumable operation over the complete selected
scope. It reads source Odoo only. It does not change the source to manufacture
identifiers, or write to a restore destination.

1. Capture the configuration revision, source access, schema, company context,
   and current version pointers in a bounded local operation.
2. Close local database owners. Count and discover the bounded dependency
   population with grouped remote reads. Deduplicate shared records and cycles.
3. Stream each selected model and its protected relationship evidence to
   temporary artifacts. Preserve explicit nulls, false values, zeros, and
   ordering independently of portable identity.
4. Recheck membership and available change evidence across the complete scope.
   Report the capture start and finish times. Ordinary paginated API reads are
   not a transactionally simultaneous database snapshot. Reject detected drift;
   require a quiet capture window when stronger consistency is necessary or
   change evidence is insufficient for the promised completeness.
5. Recheck configuration, lifecycle, authorization, source bindings, and
   integrity before publication. Publish the complete manifest set and advance
   the latest complete pointer atomically through the owning repositories.
6. Show added, changed, and removed records relative to the previous version
   where stable identity permits comparison. Preserve both immutable versions.
   An unavailable identity comparison must remain explicit.

Failed or cancelled refreshes retain the previous complete version and expose
an actionable failure. Retrying the same operation must not create duplicate
versions. Configuration changes during capture reject stale publication.
Cleanup removes unreferenced temporary artifacts through explicit ownership.

## Destination compatibility and field policies

A restore uses the data version's captured fields, not today's capture
configuration. A remembered destination profile supplies the operator's bulk
choices. The plan pins the exact profile revision and snapshot version.

| Destination condition | Required behavior |
| --- | --- |
| New optional field | Omit it on updates; use a checked Odoo default or an approved provider on creates. |
| New required field | Use a validated default, fixed value, or reusable rule. Block creation when none can supply a valid value. |
| Removed saved field | Offer a remembered skip policy and list the excluded values. Preserve them in the original data version. |
| Renamed field | Require one explicit replacement mapping. Do not infer a rename from labels alone. |
| Changed field type, selection, or related model | Validate a qualified conversion or require an explicit mapping or exclusion. Do not silently coerce incompatible values. |
| Field became read-only or generated | Reclassify it through the current write policy and explain the resulting coverage. |
| Missing model or module | Resolve the prerequisite before writing any dependent scope. |
| Missing identity or essential relationship | Require a new approved resolution strategy; a general skip policy cannot bypass it. |

| Policy for a captured field | Existing record | Missing record |
| --- | --- | --- |
| Use saved value | Write the captured value when different. An admitted explicit empty value can clear the field. | Use the captured value, subject to creation requirements. |
| Keep destination value | Omit the field from the update. | Use the saved creation value or an approved default/provider. |
| Fill only when empty | Write only when the destination value is empty under the field's semantics. False and zero are meaningful values. | Use the saved creation value or an approved provider. |

Provide bulk presets for all fields and per-field exceptions. Distinguish a
field absent from a snapshot from a field captured with an empty value. Keep
identity matching separate from ordinary overwrite policies. A changed identity
value needs an explicit rename or rebinding strategy.

For Many2one fields, resolve the saved portable reference in the destination.
For Many2many fields, offer exact saved membership, keep destination membership,
or add missing saved links. Exact replacement must report removed links,
including a saved empty membership. It does not delete related records.
For **Fill only when empty**, a collection is empty only when it has no members.
Owned-child reconstruction must preserve parent scope and legitimate repeated
business values; it must not delete extra children without a separate approved
policy. When such extra children prevent an exact result, report the difference.

The same consolidated screen must present schema exceptions and field policies
for all selected models. It must not require a fresh mapping journey per model
or per record. Save resolved choices for the destination context.

## Restore all and verification

**Restore all** starts one job for all included models. The operator sees the
destination and company mapping beside the action. If saved policies cover
the current destination, that action can run checks and then execute within
its explicit authorization. Unresolved changes return to the consolidated
review before any writes. A page GET never starts restoration.

The job must first prove that every source identity resolves to zero or one
eligible destination record. It creates missing admitted records, reuses
unchanged records, and updates existing records under the field policies.
Ambiguous keys block; choosing the first name match is forbidden.

If several selected populations contain the same shared record, compile one
write intent. Identical values may coalesce. Contradictory values, company
mappings, or policies require a decision before execution. Do not use an
implicit last-selected-set-wins rule.

Compile and preflight the complete dependency graph before the first write.
Create prerequisites first and link records afterward when valid. A required
creation cycle that cannot be satisfied by an admitted Odoo operation blocks
the plan; do not invent placeholder business records.

Use the existing admitted write capability, deterministic dependency waves,
durable execution journal, uncertain-outcome handling, and independent
read-back. Recheck stale evidence before writes. Pause on material concurrent
changes or uncertain outcomes rather than replaying blind writes. Recovery
must work after restarting Impodo without the original source being reachable.

The result distinguishes verified writes, unchanged records, kept destination
values, excluded fields, unmet expectations, and unresolved outcomes. A run
with explicit exclusions may complete with exclusions; it must not claim to
have fully restored fields that no longer exist. Verification compares the
effective policy result, so **Keep destination value** is not misreported as a
failed overwrite. There is no whole-restore rollback guarantee.

## Persistence, export, and retention

Keep reusable configuration revisions separate from actual immutable source
data. Prefer a project-owned capture definition, existing DataVersion source
ownership, and new run/workspace instances for restoration. Resolve the exact
integration with current Odoo-source lifecycle states before adding stores;
do not duplicate source-data ownership or weaken immutable evidence.

Reuse Recipe compilation components where suitable, but do not add data rows,
credentials, or target receipts to Recipes. Current Odoo-source Recipe
publication is unsupported and cannot be treated as this feature's storage.

A downloadable package needs a versioned manifest, configuration revision,
model datasets, portable references, field coverage, integrity hashes, and
protected provenance where necessary. Exclude API keys and previous write
authorization. Define bounded import validation, encryption, key transfer or
recovery, and schema evolution before claiming portability. Copying the current
encrypted workspace files is insufficient when their keys belong to another
installation. Tampering or incomplete artifacts must fail before admission.

Use existing authorization boundaries for viewing, capturing, exporting,
restoring, and deleting sensitive data. The saved-data retention policy must
protect restore points from ordinary successful-load cleanup and inactivity
expiry. Show which saved versions and referenced runs a deliberate deletion
would affect. Continue enforcing storage budgets with a visible resolution
instead of silently deleting the last usable version.

## Reconciled implementation boundary

| Responsibility | Delivered behavior | Remaining boundary |
| --- | --- | --- |
| Capture configuration and refresh | [Saved-data service](../../src/impodo/application/odoo_saved_data_service.py) creates configuration revisions and publishes complete immutable versions with durable retry evidence. The [comparison service](../../src/impodo/application/odoo_saved_data_comparison.py) compares added, changed, removed and unchanged records between adjacent versions within the same reviewed source generation, configuration and read scope. | Comparisons outside that identity boundary remain explicitly unavailable. Live reset and source-rebind acceptance remain open. |
| Immutable ownership and portability | [Saved workspaces](../../src/impodo/application/odoo_saved_data_workspaces.py) project retained source data into fresh runs. The current encrypted package can include destination profiles and protected reference aliases, and the receiving installation assigns new local ownership and keys. The controlled source-off import, restore, read-back and repeat pass on both majors and both connection modes. | Controlled joined preserved-credential restart/reset coverage passed. Explicit replacement-key review, confirmation and receipt-bound same-journal resume passed controlled cases. Complete remaining conflicting target scopes and live ORM behavior. |
| Capture eligibility | The qualified capture policy exposes excluded coverage and supports admitted fields. | Company-dependent properties, translations, binary content and attachments remain excluded capability extensions. The first version does not establish a complete Chart of Accounts backup. |
| Destination policies | [Restore compilation](../../src/impodo/domain/odoo_restore.py) and [restore composition](../../src/impodo/web/composition/saved_odoo_restore.py) apply field policies, schema decisions and effective verification through the shared transfer engine. Profiles retain one admitted direct existing-parent matching scope and protected single or ordered two/three-component text/selection aliases for unscoped existing-only references, including Company A to Company B. | Broader parent/company identities, scoped/hierarchical aliases, unsupported composite field types, and group alias expansion remain unsupported. The matching-scope parent must currently be unscoped and uniquely present in the destination. Live qualification remains separate. |
| Database reset and recovery | Restores use fresh workspaces, destination evidence and journals. Retained data can be opened without source access. | A local restore operation identity does not prove database generation. Qualify explicit reset declaration, stale-journal rejection, reused numeric IDs and source rebind at the same endpoint. |
| Retention | Complete saved versions are pinned against ordinary expiry and successful-load cleanup. Retained versions currently block project deletion. The [retention view](../../src/impodo/application/odoo_saved_data_retention.py) discloses the retained evidence size and references. The confirmed browser retirement command atomically fences an expressly selected older version after checking its exact revision, hash, and isolated closed capture lineage. The immutable retirement receipt preserves the original version number and keeps the payload cleanup-pinned. | A separately confirmed closure is available for a verified unused internal refresh capture; retirement rechecks availability afterward. Durable reader/worker claims now fence retirement and close. A recorded dry-run cleanup plan verifies exact retired evidence and references but does not release claims, unpin or unlink evidence. Registry v12 permits explicitly verified local saved-data read recovery using the exact original OS lock, with atomic adjacent comparison pairs and ordinary restore materialization held until durable run references. Older unproved claims, broader worker fences, protected cleanup and recoverable storage-budget resolution remain open. The latest complete restore point cannot retire through this bounded command. |
| Operator and release qualification | Controlled route and application tests cover both majors and local/remote fixtures. | Complete fresh browser visual review, live ORM round trips, joined restart/recovery cases and applicable platform/performance evidence. |

Use the shared checklist for priorities and exit conditions. Preserve the
first version's working behavior while completing these requirements.

### Bounded retirement admission and browser confirmation — 7 December 2026

The [retirement registry](../../src/impodo/adapters/duckdb/saved_odoo_version_retirement.py)
uses a forward schema upgrade and one registry transaction. A retired version
cannot be opened for a new restore, exported, reused by a capture retry, or
made the source of a new Data version, run or workspace. A comparison with a
retired immediate predecessor is unavailable; it does not silently compare to
a different capture. The latest version stays usable, and the next capture
continues from its monotonically increasing number.

The bounded command accepts only an older independently owned version, with
its originating workspace closed and no running, incomplete, or additional
runs, other workspaces, current source configuration, other saved references,
child Data versions, restore binding or destination credential reference.
A rejected command leaves that version retained. Existing registry evidence
and source bytes remain present and protected; ordinary cleanup cannot
reclaim the payload. A replay of the exact authorized retirement returns the
original immutable receipt, rather than allocating another revision.

The **Retention details** page now shows exact blockers and an explicit
**Retire saved version** confirmation for eligible already-closed captures.
The browser route rechecks the configuration revision, selected version hash,
actor and active saved action without silently closing a workspace. Controlled
route tests cover both Odoo majors and local/remote configuration modes.
An older unused internal refresh capture can now be explicitly closed through
a separate browser confirmation. The command verifies capture-operation and
workspace lineage, frozen parent, current and historical source references,
workspace and workbench revisions, pending project operations and active
workspace jobs. Its registry mutation shares the ordinary workspace lifecycle
CAS and event, and retains the saved version and every capture artifact.
Retirement requires a separate fresh confirmation. Registry v9 now records
durable exact reader/worker claims across archive, comparison and restore
preparation; active claims fence retirement and closure, without elapsed-time
expiry. Registry v10 introduces a [dry-run cleanup plan](../../src/impodo/application/odoo_saved_cleanup.py)
for an explicitly retired version, rechecking exact immutable ownership and
artifact metadata. It does not read or remove source rows, report reclaimable
bytes, silently release an interrupted worker, or unpin evidence. Registry v11 added local archive-read holder proof. Registry v12
extends the same contract to ordinary and group comparisons and ordinary
restore materialization. All exact claims enter the registry before the
protected read; one holder covers the complete comparison pair and the
restore holder remains until the durable restore binding. Recovery requires
the original unchanged file identity, exclusive lock and complete exact
claim group, then records release and actor for each claim. Existing claims
without holder evidence remain pinned. General DataVersion artifact readers
outside these saved-data operations still need an authoritative exclusion
proof for physical cleanup. Protected unlink and storage reclaim remain open.

On 8 December, the controlled registry claim/retirement/upgrade suite passed
11 tests and 6 subtests. The [group archive service](../../src/impodo/application/odoo_saved_company_archive.py)
uses the existing encrypted codec and exact retained company capture under an
archive claim. Both majors and modes passed the controlled group archive and
shared package tests (11 tests, 25 subtests); export stays within 7 database
opens/checks and 69 SQL statements, and independent offline verification has
zero local database or Odoo calls. It grants no live generation or restore
authority. The [retained group archive importer](../../src/impodo/adapters/duckdb/odoo_saved_company_archive_import.py)
now re-encrypts verified members under an independently authorized receiving
Project and immutable import receipt, with no borrowed source generation or
credential. The controlled four-case matrix verifies exact replay, reopening
without the original package, zero source RPC, and a shared project deletion
reservation that fences concurrent filesystem staging. Reopen uses one database
open and one SQL statement. It does not create a live accepted DataVersion or
restore authorization. The offline typed source projection now reuses the
same logical/context row accumulator as live group capture, with a distinct
receiving archive receipt and historical source evidence. All four combined
major/mode cases verify exact typed row equality, stale/denied/tampered checks,
and 2 database opens and 2 SQL statements, without source RPC. Actual
receiver-owned archived DataVersion acceptance now publishes an independently
authenticated frozen source under the receiving Project. The registry reserves
the creation intent and inserts the DataVersion atomically; a concurrent
unrelated Project revision can advance without stranding that source. The
real application composition uses the existing group projection, saved-data
registry and protected artifact publisher. The four-mode composition test
includes source-key deletion, group retention, protected export, independent
import and accepted receiver-owned row verification, without source calls.
A dedicated deterministic archive restore coordinator can now reserve its
run/workspace atomically, replay after interruption and concurrent Project
changes, and retain the exact historical source without a SOURCE database
binding. Controlled four-mode acceptance/reopen tests and the composed browser
retain, export, independent import and replay pass (including rejected wrong
password). The saved-data group action can start a new reviewed source
capture through the shared restart service, append only a compatible accepted
successor, and compare the adjacent versions without contacting the old source.
Destination restore admission for archive origin remains separate from live
source admission.

The first live Odoo 20 LOCAL saved Product round-trip trial on 8 December
completed the ordinary transfer and saved capture. The archive exporter
correctly rejected the runner's incomplete portable default decision
(`odoo_default` lacked the required null value); the runner also omitted the
explicit scopes object. Both fixture databases were cleaned up. The runner
now uses the full closed profile shape, with a real exporter regression;
the second live run of the corrected candidate (application build
`sha256:3ce173ae8be83e5005b890e988aa100cb9a8080fd31956518e0362c80eba1873`)
again verified the ordinary transfer, repeat match, read-only source and saved
capture, then stopped at the explicit `archive_export` stage with
`WorkspaceError` before the source was stopped or an archive imported. Both
disposable databases were cleaned up. The four-model capture/export
reproduction isolates the incompatibility: a governed hierarchical identity
retains both its self-parent and additional external scope, whereas the
archive/profile restore validator accepted only one scope. A generic shared
hierarchy scope contract must preserve both components or reject an unsupported
shape; dropping the second scope is not a fix. The next native Product candidate
(`sha256:4674753005f2a381d1b1a4df49c62a114cd417517797fcd08b8792f9a6bf4262`)
successfully exported, independently imported and physically stopped the
original source; it failed at the destination schema check because the
destination projection deliberately clears source UI model choices. The
corrected restore uses the exact captured dataset models, including empty
and linked providers, for both identity and schema. It moves the existing
local projection read, without another database call. A strict controlled
native-reader regression verifies that exact model-set admission and
source-off repeat. Native offline destination write/read-back still requires
the next live check. The exporter now streams complete
origin packets from one shared manifest lookup, checking the exact manifest
before encoding each model, including empty datasets; missing evidence prevents
publication. The matching/restore batch API reuses the same decoder. A measured equivalent
four-model (including empty Company) LOCAL export compared the former
per-model origin lookup to the streamed implementation: manifest queries
5→2, SQL statements 124→112, physical opens and schema inspections 6 in
both, zero lock retries. All nine decrypted archive member hashes matched
exactly. This is controlled call-count evidence, not a latency or platform
speedup claim.

## Original implementation sequence

The sequence below records the original design order. Several steps are now
delivered; it must not be used as a fresh list of unfinished tasks. The shared
checklist owns the next increments.

1. Define domain contracts and acceptance fixtures for configuration revisions,
   immutable data versions, company mappings, field coverage, restore policies,
   target binding, and portable packages. Resolve ownership with DataVersion
   and MigrationRun before persistence changes.
2. Add configuration and version persistence with optimistic revision checks,
   idempotent operations, retention, authorization, and forward schema upgrades.
3. Extend generic capture capabilities and dependency planning. Qualify actual
   CoA field coverage, shared company membership, code mappings, taxes and owned
   supporting lines. Include an unrelated model to prove the engine is generic.
4. Implement complete refresh jobs, consistency assessment, atomic publication,
   failure cleanup, and comparison with the previous immutable version.
5. Implement destination compilation and the consolidated policy review. Cover
   schema evolution, new required fields, stable matching, and shared records.
6. Integrate one restore job with existing execution, fresh target bindings,
   independent read-back, repeat-run idempotency, and recovery without source
   access. Finish protected package download/import and key portability.
7. Build the two-level browser journey using existing colours, CSS, components,
   and navigation conventions. Add **Update saved data**, **Restore all**,
   version history, and one progress/result view. Show only actionable exceptions.
8. Complete the release gates and controlled round-trip acceptance. Update the
   owning current documentation, contracts, workflow registry, code map, and
   authenticated fictional screenshots only as implementation becomes current.

These are implementation steps toward one usable feature. Do not advertise
partial storage or UI work as a working configuration backup.

## Performance and concurrency requirements

Stream hash-checked columnar snapshots. Group source reads and dependency
frontiers by model, company context, and bounded ID sets. Deduplicate reference
lookups and apply narrow fields and predicates. Use set-based DuckDB validation
for identity, comparisons, and relationship coverage. Do not introduce one
Odoo or DuckDB call per record, or materialize every model as Python objects.

Use one bounded synchronous local operation for each admission, projection,
or publication phase. Close local database owners before remote calls, awaits,
streaming, or job dispatch. Never cache connections across requests. Derive
physical connection, schema inspection, SQL, and remote call budgets from
fixtures. Exercise failed saves and retries as well as page reads. Report
controlled measurements separately from live performance evidence.

Concurrent captures must not overwrite one another's latest pointers or mix
configuration revisions. Concurrent restore runs with overlapping target
scope require admission checks and current-state revalidation. Preserve
unknown outcomes and require reconciliation before conflicting new writes.

## Acceptance and verification

The decisive test captures a clean selected configuration, removes access to
the original source, restores into a disposable compatible database, verifies
the selected business values and relationships, and repeats the restore with
zero duplicate creations. Repeat the test after a reset at the same endpoint
and database name. Old journals and numeric IDs must not enter the new run.

| Scenario | Required evidence |
| --- | --- |
| Configuration and data separation | Edits create configuration revisions; refresh creates data versions; old versions retain their exact resolved fields and data. |
| Complete refresh | All configured models and dependencies publish together; failure, cancellation, drift, and concurrent edits preserve the previous complete version. |
| Database separation | Independent dev/test sources and destination choices cannot share stale evidence; deliberate same-major cross-database restore works. |
| Company scope | Per-company values, shared records, membership, identical labels in different scopes, and unauthorized companies behave correctly. |
| Existing destination data | Field overwrite, keep, fill-empty, explicit blanks, false, zero, unchanged records, and missing creates produce their effective expected results. |
| Relationships | Many2one resolution, exact and additive Many2many membership, empty collections, owned children, repeated child values, cycles, and inaccessible dependencies are covered. |
| Schema evolution | Added, removed, renamed, incompatible, required, read-only, and missing-model cases get the defined bulk decisions and do not silently lose coverage. |
| Identity and overlaps | Missing keys, ambiguous keys, rename attempts, shared-record duplicates, and conflicting captured values cannot silently select or overwrite a peer. |
| Offline portability | Export/import works on another installation with supported key recovery; missing source access, tampering, missing artifacts, and resource-limit breaches are covered. |
| Retention and recovery | Restart, interrupted writes, lost replies, stale generations, explicit deletion, and successful-load cleanup retain the correct restore points and execution meaning. |
| Operator journey | First configuration, repeat refresh, rejected refresh, destination exceptions, one restore action, progress, completion, and return after restart are browser-tested. |

Run focused domain, application, DuckDB, adapter, browser-route, and UI tests.
Cover both Odoo majors and local and remote connectors separately. Preserve
file authoring, ordinary Odoo transfer, and Recipe-run behavior where shared
code changes. Record genuine live round-trip evidence independently for each
major; a fixture result is not live qualification.

Run the Python quality command after Python edits, the documentation checks
after documentation edits, and the complete repository gate before handing
off any implementation. Follow the current main-only integration and fixed
candidate rules. Keep hosted workflows manual and do not dispatch them without
an explicit request. Portable, performance, Linux-server, and Windows evidence
remain necessary where applicable for release qualification. Preserve the
running Impodo session and coordinate an approved restart only when needed.
