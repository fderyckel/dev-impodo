---
audience: developer
stage: match
status: current
---

# Match data

The checked-page partial `_odoo_validation_coverage.html` distinguishes captured
field and choice metadata from unchecked server VAT, Python and database
constraints. It adds no scan, database owner, remote call or inference of a
target rule profile. Authoring links to the current table's existing **Rows to
use** editor; its checked population and confirmation remain authoritative.
Recipe runs explain that changing a fixed selection needs a revised rule and
fresh reviewed run. The controlled browser regression is
[`test_mapping_constraint_coverage.py`](../../../tests/integration/web/test_mapping_constraint_coverage.py)
for Odoo 19 and Odoo 20 in local and remote modes. The isolated screenshot is
reproduced by `capture_mapping_coverage` in
[`capture_load_controls.py`](../../../scripts/capture_load_controls.py).

## Responsibility

Match data builds a portable mapping definition from frozen source datasets to
the governed Odoo schema. It owns recoverable drafts, immutable revisions,
semantic validation, exact submission, and an optional transformation-impact
preview with optional review decisions. It owns guided source-row inclusion,
checked row-decision evidence, bounded review, and exact confirmation before
submission when a rule excludes rows. It also projects one checked revision
and its validation result into a portable matching review workbook. For a
bounded file source, that workbook may re-evaluate the exact frozen rows in
memory to show non-authoritative proposed values and changed-cell lineage.

It does not publish prepared evidence, perform the final target comparison, or
write to Odoo.

## Independent field uniqueness

The visible **Must be unique** checkbox in each supported scalar field saves
`ScalarFieldMapping.must_be_unique` in mapping contract v27. The mapping hash
therefore changes when the rule changes, invalidating preparation and comparison
through the existing evidence bindings. Semantic validation rejects readonly,
unsearchable, company-dependent and unsupported field types. Odoo-default and
check-only providers cannot establish a prepared value and reject this rule.
Protected Odoo correction mappings also reject it: their comparison may read
only captured record IDs and approved fields, so it cannot establish uniqueness
against other records. Their field editor does not offer the checkbox.
Reference-only tables also reject the setting; the rule belongs to a table
that creates or updates records.

The browser compiler carries the choice into `FieldSpec.must_be_unique` under
compiled plan v6, compiler v7. Recipe publication records the enabled flag under
mapping Recipe contract v6, and fresh application rebinds it with the source
column. Recipe change review and the Final review workbook describe the rule.

[`field_uniqueness.py`](../../../src/impodo/domain/preparation/field_uniqueness.py)
groups exact prepared values by Odoo model and field across incoming tables,
independently of row identifiers and matching keys. Empty and whitespace-only
values are ignored. Decimal scale does not distinguish equal numeric values.
Stage 4 retains `SOURCE_FIELD_NOT_UNIQUE` for every repeated member with a
blocking policy, its field and its source location. The indexed preparation
route streams canonical rows twice and keeps counts in the existing temporary
quality store. It does not retain complete duplicate groups in Python or add
DuckDB owners per row. The materialized evaluator uses the same predicate.

The preflight planner adds sorted, deduplicated, bounded value lookups alongside
identity lookups. It preserves profile target domains and the normal selected
Odoo access context. The engine checks incoming uniqueness again and indexes
captured Odoo values once per model and field. It allows only the uniquely
matched record to retain its own value. Another owner produces
`TARGET_FIELD_NOT_UNIQUE`, including when that owner has an incoming update
which would later free the value. This conservative rule avoids depending on
write order or transient database constraint behavior. Incomplete snapshots
remain errors; access-hidden records are outside the checked coverage.

Focused coverage is in
[`test_field_uniqueness.py`](../../../tests/domain/preparation/test_field_uniqueness.py),
the [stored quality test](../../../tests/integration/duckdb/test_field_uniqueness_quality.py),
the [Recipe test](../../../tests/domain/recipe/test_field_uniqueness.py), and
the [mapping form round trips](../../../tests/integration/web/test_mapping_form_roundtrip.py).
Saved enabled rules remain visible when refreshed field metadata no longer
supports them, so the operator can explicitly clear the rule before checking
again. The affected-records cause page combines access admission and rendering
inside `run_workspace_page_read`; it releases its local owners before returning.
The [cause-page regression](../../../tests/integration/web/test_hierarchy_causes.py)
retains its 63-statement budget and requires at most four physical database
owners for the fictional BoM workload, including access checks and source labels.
Controlled preflight cases cover Odoo 19 and 20 with local and remote snapshot
bindings. The [transport regressions](../../../tests/integration/odoo/test_field_uniqueness_reads.py)
exercise the generated local shell and JSON-2 queries for both majors, including
archived records and the remote company context. These controlled cases do not
establish live target qualification.

## Four-step browser journey

The authoring sidebar exposes **Choose company**, **Match tables**, **Check and
resolve**, and **Confirm matches**. The existing `/mapping` page accepts the
display-only `step` and `task` query parameters.
[`resolve_mapping_journey`](../../../src/impodo/web/presenters/mapping_journey.py)
accepts only known locations. Missing locations start at the company choice
when it is required, or at the table editor after a company is chosen. These
locations add no database reads and do not establish completion or authorization.

`mapping-journey.js` shows one step and one active table task. The table tasks
cover rows, record identity, scalar values, and linked values. Hidden controls
remain in the mapping form so a partial display cannot remove a saved choice.
The table picker displays compact links above the editor. Its cards separate
the active-table outline from saved setup status: neutral **To do** or
**In progress**, green **Ready to check**, and red **Needs attention**.
`matching_table_progress` in `web/presenters/required_values.py` combines the
existing identity-readiness predicate with required-value coverage from loaded
evidence. Current validation errors, formula issues, and confirmed dependency
cycles take precedence. The save response returns the same status projection
inside the existing local operation. Browser edits clear the active card's
saved readiness; a committed save updates the cards when it covers the latest
edits. Switching cards uses the existing save-before-navigation path.
When new source choices or refreshed schema evidence make a working draft
stale, the save handler preserves hidden choices from the same saved revision
that the page displays. It compares posted decisions against that baseline and
checks the edited mapping against current evidence before submission. Row
confirmation still requires a current definition. The
[source-choice recovery tests](../../../tests/integration/web/test_mapping_source_choice_recovery.py)
exercise the real Company correction form with an inactive table's checked
Odoo default, reject altered hidden decisions and stale row confirmation, and
prepare the corrected rows for both Odoo versions and access modes.
The field grid presents the Odoo field, its value provider, and the preview in
three columns. Value conversion and cleanup stay under **Prepare values**.
The catalogue's **More field options** disclosure owns filtering and Odoo-field
refresh; each field's **Support options** owns comparison and requiredness.
Scalar and linked-field blank policies appear under **Blank source values**
outside the support disclosure. Their control names, saved values, and defaults
are unchanged, including when field catalogues are replaced during a search.
The dataset template initially shows the existing-record policy only in
`create` mode and the changed-field explanation only in `upsert` mode.
`mapping-target-mode.js` updates these disclosures when the operator changes
mode. It keeps hidden controls enabled and retains the entered create-only
choice when the operator switches back. The form parser continues to accept
`on_existing` only in create mode; update payloads still contain only material
field differences. These display changes add no local database or Odoo calls.
The existing page-read and mutation operation scopes remain unchanged.
Save-and-continue uses the normal mutation receipt and advances only after
the save is committed. It advances through the active table's available tasks,
then visits the remaining tables even when newly saved relationships change
the recommended order. Per-tab traversal hints guide those visits; they create
no saved matching evidence and establish no completion or approval. The
identity-only recommendation remains a separate shortcut. New edits made
during a save keep the form dirty and cancel automatic continuation.

After **Check matches**, the form and JSON responses identify the same
decision. Invalid mappings open **Check and resolve** at the blocker list.
Exclusions awaiting confirmation or a row rule that cannot be confirmed open
**Checked source rows**. Other valid mappings open **Confirm matches**,
including a recheck with an already confirmed row selection. The browser focuses
the first available correction, row-review decision, warning acknowledgement
or confirmation control. The operator still submits the exact checked
revision and confirms any required warnings and row selections.

The check step owns the expanded blocker list. Detailed health reports and
optional review tools use disclosures; correction links reveal their owning
table task. Required-field and Odoo-default groups also offer **Match this
field**, which opens the exact scalar or relationship field when the data
manager chooses to supply a value instead. The confirm step owns row-selection
confirmation and warning acknowledgement. Merely opening it does not unlock
Prepare data.

The fixture regressions are
[`test_mapping_journey.py`](../../../tests/integration/web/test_mapping_journey.py)
and
[`test_mapping_journey_mutations.py`](../../../tests/integration/web/test_mapping_journey_mutations.py).
They cover Odoo 19 and 20, local and remote targets, unchanged form controls,
safe locations, exact save/check/confirmation boundaries, and invalid-check
recovery. The [JavaScript journey tests](../../../tests/e2e/mapping-journey.test.cjs)
exercise task visibility, save continuation and check destinations.
The [browser recovery tests](../../../tests/e2e/mapping-save-recovery.test.cjs)
exercise recovery while the form contains newer edits. The
[check timeout tests](../../../tests/e2e/mapping-check-timeout.test.cjs)
exercise the 15-second deadline with a delayed response and an interrupted
response body. Recovery reads the operation receipt in both cases.

Formula corrections use the red **Go to issue** action in a full-width footer
row. The existing formula validator controls issue visibility and check
availability. The presentation-only
[`mapping-check-actions.js`](../../../src/impodo/web/static/mapping-check-actions.js)
keeps **Review confirmation** in its supporting role after an edit or while
formula checking is pending. A fresh, current checked page restores its next
action. Existing modules continue to own validation, saving, focus, navigation,
and confirmation. The
[check-action browser tests](../../../tests/e2e/test_mapping_check_actions.py)
cover saved and edited states, formula correction, pending and interrupted
quick checks, draft reload, and the full match check for both Odoo majors and
access modes. Set `IMPODO_CHECK_ACTION_SCREENSHOTS` to a temporary trial
directory and run that module with Playwright to capture
`11x-stage3-formula-recovery.png` and the desktop and narrow Check and resolve
views in `check-formula-1440.png` and `check-formula-390.png`.

The shared [button-role coordinator](../../../src/impodo/web/static/button-roles.js)
limits the next-action highlight to a visible `data-next-scope` recovery group.
**Check save outcome** and **Reload saved version** own that highlight while
their groups are visible; **Copy my edits** remains a supporting action.
An open dialog takes precedence. While the outcome check is disabled and
running, the group has no red action. Hiding recovery restores the current
matching action. These attributes and the right alignment change presentation;
the save, receipt, copy, reload, and continuation handlers retain their behaviour.
The [recovery action browser tests](../../../tests/e2e/test_mapping_recovery_actions.py)
exercise interrupted responses, failed receipt reads, newer edits, conflicts,
copying, reload, and continuation for both Odoo majors and access modes.
Set `IMPODO_MAPPING_RECOVERY_SCREENSHOTS` to a temporary trial directory and run
that module with Playwright to capture `mapping-recovery-1440.png` and
`mapping-recovery-390.png`. The desktop capture supplies
`11y-stage3-save-outcome.png`.

The authenticated browser walkthrough is
[`tests/e2e/test_mapping_journey.py`](../../../tests/e2e/test_mapping_journey.py).
Its
[`MappingJourneyFixture`](../../../tests/support/mapping_journey.py)
accepts two fictional CSV tables through the normal source workflow, captures
an Odoo schema through isolated read adapters, and starts Stage 3 without a
chosen company or mapping draft. The module defines Odoo 19 and 20 cases for
local and remote access. It walks company selection, every table task,
save-and-continue, a failed match check and its field correction, checked row
review, and exact confirmation. It checks the next controls in the viewport
after scrolling and layout settle. These are isolated application checks;
they use no operator workspace or live Odoo database.

Set `IMPODO_STAGE3_SCREENSHOT_DIR` to an operating-system temporary directory
to capture the seven walkthrough decision points and the saved formula-error
recovery. The Odoo 20 remote case
writes the images at 1440 by 1024 CSS pixels after the fonts and scroll position
settle. With a Playwright browser installed, use the checkout's pinned runner
from the repository root:

```sh
IMPODO_STAGE3_SCREENSHOT_DIR=/private/tmp/impodo-stage3-captures \
UV_CACHE_DIR=.uv-cache .tools/uv/uv run --frozen --group quality \
--with playwright --with httpx python -m unittest tests.e2e.test_mapping_journey
```

Inspect those images before copying them into `docs/images/user/`. A complete
browser matrix result must be recorded separately from the screenshot case.

The paired user page uses `11q-stage3-choose-company.png` through
`11w-stage3-confirm-matches.png` for the normal journey, and
`11x-stage3-formula-recovery.png` for a saved invalid formula.
[`test_mapping_supporting_recovery.py`](../../../tests/e2e/test_mapping_supporting_recovery.py)
also accepts `IMPODO_STAGE3_SCREENSHOT_DIR` and writes
`11o-related-data-recovery.png`. That separate fixture checks both Odoo majors,
retains unsaved matching choices after a failed related-choice save, and
retries the save before resuming the match check. Run it with the same
temporary screenshot directory:

```sh
IMPODO_STAGE3_SCREENSHOT_DIR=/private/tmp/impodo-stage3-captures \
UV_CACHE_DIR=.uv-cache .tools/uv/uv run --frozen --group quality \
--with playwright --with httpx python -m unittest tests.e2e.test_mapping_supporting_recovery
```

The browser also presents a recommended authoring order. Its initial result is
local-only, and rendering or saving the queue does not open an Odoo connection.
An explicit read-only check may refine that advice from current target records.
Both forms of advice are advisory: neither reorders the source selection,
mapping definition, Recipe, compiled plan, or execution snapshot. A custom
sequence is isolated, workspace-local presentation state rather than portable
mapping meaning.

## Company and business expectations

For file imports, **Choose company** presents **Company for this load** before
the table editor. **Use this company and continue** saves the explicit choice
and opens **Match tables**. `odoo_company.py` owns `/mapping/company/choices` and
`/mapping/company`; earlier `/target/company` routes remain compatible.
The Odoo-access and Stage 2 pages no longer present the selector. A Recipe
setup can reach the Stage 3 company control before application activation.
Odoo-to-Odoo destination matching presents the same selector after connection
verification, using the destination credential and independent company binding.
Changing that choice retires destination verification and requires another
connection check before matching.

Company controls use the shared action colours and right alignment.
[`mapping-company-actions.js`](../../../src/impodo/web/static/mapping-company-actions.js)
compares the selected company with the saved company supplied by the form.
Editing highlights **Use this company and continue**; restoring the saved
selection highlights **Continue to matching tables**. Optional company-specific
checks retain their supporting role. Forms keep their existing inputs, routes,
validation, and redirects. The
[company browser tests](../../../tests/e2e/test_odoo_company.py) cover both Odoo
majors and access modes, retries, unavailable choices, reversion, reload, and
preserved source and mapping evidence. Set `IMPODO_COMPANY_ACTION_SCREENSHOTS`
to a temporary trial directory to capture `11q-stage3-choose-company.png` at
1440 by 1024.

The company card renders before a choice exists. Its
`data-company-choice-required` attribute exposes that presentation state to
[`mapping.js`](../../../src/impodo/web/static/mapping.js). The position-restoration
code gives existing fragment targets priority over cached field positions.
With no explicit target, the company control receives focus whenever a company
choice is missing. This does not depend on the browser supplying a referrer.
After selection, the editor restores the saved field position on ordinary
returns. This affects scrolling and focus only; it adds no local
database reads or Odoo calls and does not change matching or authorization.
The [company-entry browser regression](../../../tests/e2e/test_mapping_company_entry.py)
checks Odoo 19 and 20, including local and remote targets with remembered field
positions and no referrer. It also covers confirming rules with no draft,
direct company anchors, and ordinary position restoration after selection.
Set `IMPODO_COMPANY_ENTRY_SCREENSHOT=docs/images/user/08-company-first-entry.png`
and run that browser module with Playwright to reproduce the fictional
1440 by 1024 first-entry capture.

`matching_company_refresh.py` owns `/mapping/company/refresh`. A bounded local
operation verifies authority, workspace revision, current schema and checking
credential. A worker then reads all selected models and probes identity through
one metadata session, with no retained DuckDB owner. A second local operation
rechecks those inputs before publishing `SchemaWorkspaceService.check_refresh`.
Company-only changes refresh defaults and context while retaining mapping rules.
The same checked refresh can adopt a new credential generation after verifying
the same principal, model permissions and fields. The repository compares the
previous generation before updating it; a partial default check cannot change
the credential binding. A changed principal or permission set still requires
review. The Stage 3 refresh action remains available after the company has
already been checked, so a re-entered key has a direct recovery path.

The ordinary **Check matches** command uses the same `prepare_matching_access`
and `check_matching_access` operations. Preparation shares the bounded local
operation that begins the mapping mutation. Only a stale key generation or
confirmed company context triggers a metadata read and identity probe. The
publication phase rechecks workspace revision, credential generation, schema
binding, company context and pending candidate before writing. Verified
unchanged access continues with the submitted field edits; real changes stop
for the existing schema review. An exact mutation replay skips this refresh.

The linked-value dialog at `/mapping/value-choices` uses the same operations
when the selected company differs from the saved field check. It verifies the
company before reading or reusing Odoo choices for either source-column or
constant matches. The [Unit dialog regression](../../../tests/integration/web/test_value_choice_company_refresh.py)
checks the first lookup and reopening on Odoo 19 and 20 with local and remote
access.

The `/mapping/linked-matching-fields` command uses the same access preparation
and refresh before discovering identifiers for a linked record. It validates
the requested relationship before contacting Odoo. Company and credential
changes reuse the saved selection; a pending schema review blocks discovery
and exposes **Review Odoo changes** beside the field. Remote reads run outside
the local operation scopes. The JSON response leaves unsaved form values in
place, and a failed request offers **Retry loading Odoo matching fields**.
The [company lookup regressions](../../../tests/integration/web/test_linked_matching_company.py)
cover both supported majors, local and remote readers, an unrelated custom
relationship, repeated reads, changed fields, rejected input and retry.
The [browser regression](../../../tests/e2e/test_linked_matching_company.py)
chooses the company after capturing fields, retries with unsaved identity
choices, and saves and reopens the resulting parent BoM lookup.

When a saved model catalogue exists, that refresh also reads the lightweight
`ir.model` choices and verifies their read access. The JSON-2 session reuses
one connector and target fingerprint for catalogue and field reads. Their
verified principal, target and company context must agree. The publication
phase checks that the saved catalogue has not changed, then publishes fresh
model choices before checking the fields in the same bounded local operation.
This prevents an old catalogue company binding from rejecting freshly checked
fields. No catalogue read is added when the saved field access is current.

The supporting-value capture groups local source-key collection and lookup
publication into separate `run_local_operation_sync` callbacks. Checking-key
ownership is read in another bounded local callback; every owner closes before
the Odoo calls. The controlled one-table Many2one check fell from 58 physical
opens and 12 schema checks to 30 and 8, with zero retries. Its regression
asserts those bounds, one schema refresh, retained edits and exact receipt
replay. Browser tests use **Check matches** directly, without the separate
refresh action. The company regression includes a saved model catalogue,
Many2one matching, retained edits and reader/key changes during refresh. The
browser regression repeats the check after reload and verifies that the
catalogue is not fetched again. These are isolated-fixture results, not a live
latency claim.

Changed fields or access keep the existing pending-schema review path.

File tables can select **Update existing records only**. The shared
`MappingTargetMode.UPDATE` preserves normal governed business-key matching,
scalar rules, relationships and company context. Creation-required coverage
and create defaults do not apply. Switching from a create-capable draft removes
create-default providers and field dispositions, including hidden scalar
providers retained by the partial form merge. Explicit field assignments remain
part of the update rule. `classify_matching_identity` blocks missing identities;
Final review emits `UPDATE_TARGET_NOT_FOUND` for a missing target and retains
the existing ambiguous-match result. Execution snapshot construction rejects a
create decision for a dataset that cannot create.
The [contract regressions](../../../tests/domain/mapping/test_update_only.py)
cover missing and ambiguous matches and rejection of forged create decisions.
The [mode-control tests](../../../tests/e2e/mapping-target-mode.test.cjs)
check first entry and switching modes while retaining unsaved choices.

Mapping contract v24 and compiled plan v3/compiler v4 carry this mode. Earlier
contracts remain readable with their historical serialized meaning and reject
update-only datasets. Recipe publication and application preserve `UPDATE`;
target assessment checks creation-only requirements only for models used by
create-capable tables. Business expectations expose update authority without
creation authority. The [update-only journey regression](../../../tests/integration/web/test_update_only_import.py)
covers accounts and an unrelated custom model, saving and reopening, preparation,
Recipe assessment, exact Active-field intentions, both Odoo majors and local
and remote access.

Supporting capture now plans its work before loading workspace state. A mapping
with no external resolvers returns without opening a supporting-data operation.
When supporting values are needed, workspace state and source keys share one
bounded local operation, which closes before Odoo I/O. In an isolated two-row
update fixture, Check matches fell from 18 to 14 physical opens, 14 to 11 schema
checks, and 196 to 166 SQL statements. Catalogue queries fell from 28 to 22;
both measurements had zero lock retries. Repeated checks used 180 versus 150
statements. The 685-row regression enforces the same connection and SQL limits.
These measurements use fictional data and mocked Odoo reads; live timing remains
unverified until an approved restart.

Reviewed list references use the same supporting capture path. The mapping
planner retains each `many2many` source separator, and the reader splits the
included source cells before translating and collecting distinct target keys.
For Account Tags, the reviewed name candidate makes existing tags available
without adding `account.account.tag` to the primary schema or write scope.
The [linked-field regressions](../../../tests/integration/web/test_linked_matching_fields.py)
cover saving, reopening, checking, preparation, Recipe evidence and final
comparison for both Odoo majors and local and remote access. Missing and
ambiguous tags remain blocking in Final review; incompatible returned metadata
cannot become supporting evidence.

Relational identity and scope components use the same explicit linked-field
discovery as ordinary Many2one mappings. The chooser derives its parent model
and relationship from the captured schema, and the shared form helper accepts
one source column and one direct text identifier for existing records only.
`IdentityComponentMapping.selected_matching_field` carries that intent through
supporting-data closure, grouped lookup capture, Recipe publication and Recipe
application. False markers are omitted from serialized mappings, preserving
historical evidence hashes. The existing metadata eligibility and exact-match
checks remain authoritative; choosing a field does not assert global uniqueness.

When a scalar matching field has no source column, validation names the Odoo
field and asks the operator to select its source column. The finding retains
the target field so recovery opens the relevant editor. This does not reject a
separate source row identifier that combines several columns. The
[identity message regression](../../../tests/domain/mapping/test_identity_validation_messages.py)
checks both supported Odoo majors.

The identity editor reuses the existing `linked-matching-fields` command and
the linked-value JavaScript loader. Regression fixtures compare the complete
SQL sequence, physical connections and schema checks before and after adding a
linked identity scope. They require identical discovery work, one grouped
record request for distinct source values, and no retained DuckDB owner at
Odoo-reader entry. Both Odoo majors, local and remote readers, and an unrelated
custom model exercise saving, reopening, preparation and Recipe rebinding.
The [identity field chooser tests](../../../tests/e2e/mapping-identity-matching-field.test.cjs)
also cover loading custom fields without linked-value controls, retaining the
current choice after a failed discovery, and rejecting an incoming-record
switch while an existing-record field is selected.

Related-data recovery stays inside Match data.
[`SupportingReviewRequiredError`](../../../src/impodo/domain/workspace/supporting_review.py)
classifies missing, stale, changed, and conflicting decisions without parsing
diagnostic sentences. Mapping receipts retain `SUPPORTING_REVIEW_REQUIRED` or
`SUPPORTING_MAPPING_CONFLICT`, including when the browser recovers a rejected
receipt after losing the original response. A missing inline recovery handler
retains the ordinary failure guidance.

`supporting_review.py` serves the authenticated, uncached
`GET /mapping/supporting-review` fragment inside one `run_page_read` scope.
The [review presenter](../../../src/impodo/web/presenters/supporting_review.py)
reuses the page's source, preparation, schema, and governance
inputs. The shared choice partial preserves the Odoo data controls and their
validation. The existing supporting-save endpoint also returns JSON for inline
review, retaining its capability, CSRF, binding, optimistic-version, and
idempotency checks. It saves inside one `run_local_operation` scope.
The inline form places **Confirm choices and check matches** above the choice
list and repeats it below. A blocked review opens the list so required controls
are available. Unchanged selections need no individual confirmation badges.

`mapping-supporting-review.js` replaces only the review fragment. After a
confirmed choice save, it submits the current mapping form through the normal
Check matches receipt flow. Rejected saves and network failures retain field
edits. A conflict names each affected field and offers **Review this field**.
`SupportingMappingConflict` carries the model, field and mapping dataset from
the existing domain check; the established diagnostic sentences remain unchanged.
The rejection response keeps those correction projections for unsaved browser
edits. The recovery fragment also reconstructs conflicts from the current saved
draft, so reopening the page retains the actual blocker. No extra Odoo read or
source-row scan is introduced.

For a conflict, the panel hides the supporting-choice confirmation form and the
bottom next-step summary names the fields instead of saying they were never
checked. The browser focuses the exact field, using the existing catalogue
loader when pagination hides it. Navigation to another table requires saving
unsaved edits first. The [conflict recovery regression](../../../tests/integration/web/test_supporting_conflict_recovery.py)
covers the rejected check, field link, preserved draft and successful retry for
Odoo 19 and 20 with local and remote access. The
[browser-control regressions](../../../tests/e2e/mapping-supporting-review.test.cjs)
exercise exact focus, hidden-page lookup and retention before table navigation.

The company-refresh
explanation requires matching current access evidence and a reconstruction of
the exact previous review binding; a later source change receives generic
guidance instead. A verified key-only renewal can revalidate unchanged choices.
[`SupportingReviewService.revalidate_access`](../../../src/impodo/application/supporting_review_service.py)
reconstructs their exact previous
binding from current source and preparation inputs. It requires unchanged
company, principal, permissions, fields, defaults, target, policy and matching
keys. Publication appends a review revision and `SUPPORTING_ACCESS_REVALIDATED`
audit in one transaction, preserving the mapping and prepared evidence pointers.
The original revision remains immutable. Other stale or conflicting decisions
still require explicit review. Recipe decisions remain owned by their Recipe.

The [isolated rich-page regression](../../../tests/integration/web/test_mapping_supporting_recovery.py)
measures eight connections and two schema
checks with and without the inline projection. Fragment reads and choice saves
are bounded at six connections and one schema check, with no lock retries.
These fixture results do not establish live latency. The [browser regression](../../../tests/e2e/test_mapping_supporting_recovery.py)
qualifies failed saves, retained edits, successful checks, and company conflicts
on Odoo 19 and 20. Reproduce its fictional 1440 by 1024 screenshot by setting
`IMPODO_RELATED_REVIEW_SCREENSHOT=docs/images/user/11o-related-data-recovery.png`
and running `tests.e2e.test_mapping_supporting_recovery` with Playwright.

One reviewed load uses one operating company. It never fills or substitutes
record `company_id`. Shared and parent-company reference eligibility stays
with the existing Odoo domain and compatibility checks. Recipe transforms and
business keys remain portable, while each new run confirms its own target
company and checks company-sensitive values. Literal company names in mapping
rules stay literal. Mixed-company files use existing row inclusion and separate
reviewed runs; the browser does not silently switch company per row.

[`matching_expectations.py`](../../../src/impodo/web/matching_expectations.py)
projects **What may this load change?** from the
page's already-loaded mapping, selection, schema, governance and validation.
`checked_business_intent_inputs` provides the same pure technical-scope check
used by [`BusinessIntentService`](../../../src/impodo/application/business_intent_service.py).
The page reads one latest intent revision;
an unchecked draft makes the editor unavailable until the matches are checked.
The form separates blank counts from zero and value-field limits from linked
operation limits for each write phase.

`routers/matching_expectations.py` saves the closed bounded form through
`BusinessIntentService.save`. It requires session, CSRF, verified `MAPPING_EDIT`,
the current scope binding, expected revision and a UUID operation identity.
Unknown models, widened effects and invalid ranges are rejected. Publication
and optional reassessment run within one synchronous local operation, off the
event loop. The [business intent contract](../contracts/business-intent.md)
owns atomic revision publication, assessment and journal approval. These
expectations govern conventional file imports, not destination-transfer authority.

`PreflightService.reassess_business_intent` now obtains the exact current
snapshot hash from its compact execution-review projection. It does not decode
the full snapshot. The existing saved aggregate supplies create/update counts
and field effects, so saving expectations performs no source, Parquet or Odoo
read. The retry fixture measures at most six physical connections across the
bounded command's owner/mode transitions, at most two schema checks and zero
lock retries. This is controlled structural evidence, not live latency evidence.

The same-project regression has 150 existing `x.chain` records and 4,753
`x.person` records to create. The browser form forbids chain writes; loading
writes only people, resolves their existing chain IDs and verifies all 4,903
records by read-back. A missing chain and a zero-create maximum block execution
before a journal or write. Separate tests cover stale forms, invalid counts,
company refresh, joined Recipe reuse under a fresh company and the 65,299-row
workspace with a second combined output.

Focused verification lives in
[`test_matching_expectations.py`](../../../tests/integration/web/test_matching_expectations.py),
[`test_odoo_company.py`](../../../tests/integration/web/test_odoo_company.py),
[`test_joined_recipe_preparation.py`](../../../tests/integration/web/test_joined_recipe_preparation.py)
and [`test_mixed_join_preparation.py`](../../../tests/integration/web/test_mixed_join_preparation.py).
The [authenticated browser checks](../../../tests/e2e/test_odoo_company.py)
also capture both Stage 3 screenshots:

```sh
IMPODO_COMPANY_SCREENSHOT=docs/images/user/08j-odoo-company-selection.png \
IMPODO_EXPECTATIONS_SCREENSHOT=docs/images/user/11i-mapping-business-expectations.png \
UV_CACHE_DIR=.uv-cache .tools/uv/uv run --frozen --group quality \
  --with playwright --with httpx python -m unittest tests.e2e.test_odoo_company
```

## Contextual user guidance

Source identity, Odoo identity, row inclusion, field values, and relationship
headings each link to a reviewed guide section. The shared
[guide-help contract](00-project-setup.md#data-manager-concept-and-guide-help)
owns the static destinations and template-placement checks.

## Entry conditions

A frozen source selection and captured Odoo schema are required. File-source
mappings also require current business-key governance. Pinned Odoo-source
mappings use protected capture identity and bind directly to the captured
schema hash. The editor binds every definition to the exact source-selection
and schema evidence.

## Implementation flow

`mapping.py` parses the browser form, requests bounded dynamic value choices,
saves drafts, promotes checked revisions, publishes transformation-impact
snapshots, records acknowledgements, and submits the exact valid revision.
For writable many2one and many2many fields, the relationship card separates a source value
from one constant existing Odoo record. The constant path captures an ordered
governed business key and scope without a source-column binding or numeric
Odoo ID. The `constant_relationship` value-choice request reuses the bounded
read-only relationship lookup and returns only portable values and labels.
For many2many, the chooser selects one existing record for the complete list.
The route accepts this shape only for `constant_relationship`, so it never
scans source values to populate that chooser. Reopening uses the saved
portable constant and the existing target-bound lookup cache.

For source values that link to one existing record outside the primary
capture, **Load Odoo matching fields** requests metadata for the related model
reached by that captured field. The command verifies the workspace actor,
target, and current read access. It returns labels and technical names for
eligible searchable text fields. Page rendering uses the saved field without
calling Odoo. During **Check matches**, Impodo validates the selected field
before making bounded reads for the distinct included source values. The rule
keeps the related model outside the write scope and can be rebound by a
Recipe. Previously saved relationship rules keep their keys.
The [linked field workflow tests](../../../tests/integration/web/test_linked_matching_fields.py)
cover a Product Template Internal Reference and a custom asset identifier on
both supported Odoo majors.

For any related model, the constant chooser sends an entered primary matching
value as `constant_value`. The server accepts it only for
`constant_relationship`, bounds its length, and uses the selected governed
key field to build an equality domain. Shared target readers preserve the
selected company and verified access for Odoo 19 and 20. The entered value is
never substituted into SQL or interpreted as a record ID. Empty values retain
bounded browsing. Missing and duplicate keys remain unselected, and an
oversized response still blocks proving uniqueness.

An exact result is returned to the chooser without replacing the full-model
supporting lookup cache. Full-catalogue cache reads and publications use bounded
`run_local_operation_sync` scopes that close before Odoo I/O. The narrow lookup
does not scan source rows or approve the eventual import; Check matches keeps
its existing evidence and validation responsibilities. The
[route regressions](../../../tests/integration/web/test_constant_record_lookup.py)
cover account codes and a custom model with a different key, both majors,
local and remote access, the browse limit, ambiguity, and cache isolation.
The [browser regression](../../../tests/e2e/test_constant_record_lookup.py)
checks typed values, selecting the parent, and saving the portable rule. Set
`IMPODO_PARENT_LOOKUP_SCREENSHOT=docs/images/user/11-parent-account-lookup.png`
and run `tests.e2e.test_constant_record_lookup` with Playwright to reproduce
the fictional 1440 by 1024 capture.

Company-dependent linked fields reuse the selected operation company. Their
constant cards show that company and distinguish the exact matching value from
the filter applied to choices already loaded. The version-qualified reference
policy offers account code and exact account name without inventing a
`company_id` scope on `account.account`. Account code is a candidate whose
uniqueness must still be proved in the selected company.

For these fields, `Json2ReadConnector.linked_lookup_domain` reads the current
parent field's `fields_get` domain before requesting records. The closed
`linked_value_domain` interpreter resolves only literals, list concatenation,
and `allowed_company_ids[0]`. It preserves Odoo's full company and field rule,
including the payable or receivable restriction. It rejects unsupported dynamic
expressions rather than evaluating them or reading an unrestricted list.
The fixed local shell implements the same closed interpreter and rolls back
after successful and rejected reads. Both transports check that matching and
filter fields exist before `search_read`. Supporting lookups do not request
creation defaults.

Field-filtered results remain ephemeral even when the operator loads a list.
They cannot satisfy another linked field's lookup or a complete-catalogue
request. Save progress retains the portable identifier; Check matches and
Recipe runs retain their separate evidence checks. The
[company-dependent route tests](../../../tests/integration/web/test_company_dependent_lookup.py)
cover both majors and access modes, bounded local database work, save and
reopen, cache isolation, and Recipe evidence. The
[transport tests](../../../tests/integration/odoo/test_linked_lookup_domains.py)
check the outbound domain, fields and row limit, including unrelated custom
models and rejection before record reads. The
[browser journey](../../../tests/e2e/test_company_dependent_lookup.py)
checks selecting and reopening a payable account. Its optional
`IMPODO_PAYABLE_LOOKUP_SCREENSHOT` path captures fictional data for visual
review when browser execution is available.
The [editor checks](../../../tests/e2e/mapping-constant-company.test.cjs) execute
the actual browser script without opening a socket. They cover exact code and
name controls, filtering loaded choices, selecting one value, and retrying a
failed check without losing the entered account.

The browser requires each key and scope value while the constant provider is
selected. A blank or whitespace-only value opens its enclosing cards and
receives a correction beside that input. The server also rejects incomplete
constant references before changing the working draft; its error identifies
the dataset, linked field, and missing components. Loading choices does not
select a record. A failed lookup clears the displayed choices while retaining
entered matching values. The remote supporting reader distinguishes target,
principal, company-context, and model-access mismatches before reading records.
These checks require the operator to check Odoo data again; they do not refresh
schema evidence or change mappings automatically.

Source-value matching also preserves a selected record's company. One source
choice can supply the ordered name and company components through an explicit
target-catalog value match. The resolver binds both fields to that source
column, while `source_column_keys` still names the one authored choice.
Preparation expands the reviewed portable choice into separate key and scope
values in both the Python evaluator and native Polars execution. Supporting
reads use the selected component tuples, and DuckDB projections and correction
intents retain the separate company column.

For a confirmed name within a self-referencing parent, the bounded existing
record lookup counts exact names before excluding rows with unusable scope.
It suggests the full portable choice only when one record has that name and
its parent can be selected. The dialog applies suggestions through the same
explicit value match as a manual choice. Lookup snapshot version 5 carries
these suggestions with the checked choices. Version 4 remains readable and
is refreshed once when the dialog needs suggestions.

The [Match values controller](../../../src/impodo/web/static/mapping-value-match.js)
opens the dialog once the field has the required inputs. A single status region
reports loading, a pending response after five seconds, and the result. The
browser stops waiting after 150 seconds. It keeps the current rows and draft
choices visible during refresh and retries the original action after a failure
or a saved read key. Request ownership guards the dialog from late responses
after closing or retrying. The stage-level save and check actions use their
existing recovery flow.

The [company filter](../../../src/impodo/web/static/mapping-value-match-company.js)
appears when the selected matching rule uses company and the available choices
contain at least two named companies. It narrows the displayed options while
keeping selected matches visible. The
[dialog browser regressions](../../../tests/e2e/test_value_match_visibility.py)
exercise the status, recovery, and filter transitions.

The normal mapping save repairs the earlier form's missing company rule only
when every saved selection belongs to the current target-bound name/company
lookup. A current unscoped choice that treats the encoded text as a literal
name prevents that repair. The save creates new mapping evidence and retires
downstream results through the existing mutation path; historical hashes and
reports retain their original meaning. The browser regression bounds database
connections and schema checks for the complete save command.
Lookup keys use the reference policy for the captured Odoo major version;
the Odoo 19 compatibility alias cannot identify Odoo 20 choices.

An already scoped source-value match remains editable when its cached lookup
expires or no longer includes a selected pair. **Save progress** preserves the
authored choice without treating it as proof of a current Odoo record.
**Check matches** reads fresh supporting values before semantic validation;
final comparison still rejects a missing or ambiguous name/company pair.
The save must not require the lookup that the check is about to refresh.
Constant existing-record providers retain their separate checked-choice rule.

Focused regressions are
[`test_scoped_relationship_matches.py`](../../../tests/integration/web/test_scoped_relationship_matches.py)
and [`test_scoped_value_matches.py`](../../../tests/integration/columnar/test_scoped_value_matches.py).

`MappingWorkspaceService` separates a mutable working draft from immutable
revision, validation, and submission evidence. Domain validation checks scalar
providers, conversions, identities, relationships, write scope, and coverage.
`TransformationImpactService` evaluates the checked rules against frozen source
values without changing source evidence.

`GET /workspaces/{workspace_id}/mapping/required-values` consolidates required
field decisions and cross-table coverage. The main editor adds only a link; it
does not compute the checklist or perform additional database reads.
[`RequiredValuesQuery`](../../../src/impodo/application/workspace/mapping/required_values_query.py)
is the injected, value-free query boundary. Local composition uses
`RequiredValuesQueryService` to authorize the Actor before loading source
selection, schema, governance, draft, revision, validation, and the optional
matching check in bulk. `MappingWorkspaceService.required_values` verifies
workspace ownership and recomputes live-check freshness.

[`project_required_values`](../../../src/impodo/application/workspace/mapping/required_values.py)
reuses `evaluate_create_field` and qualified create-hook inputs. It combines
captured requirements with unconditional mapping requirements and create-only
rules only when the table can create records. A confirmed omission retains its
default provider even when the captured field itself is optional. Source,
schema, governance, definition, and reference-policy bindings determine whether
saved validation is current. Field rules, identity proof, and required-parent
proof remain separate; no percentage or forecast create count can conceal a
missing identity or parent.

The projection contains field metadata, provider kinds, states, and generic
correction text. It omits literal values, default values, protected identifiers,
and raw validation messages, which can themselves contain private values.
[`required_values_view`](../../../src/impodo/web/presenters/required_values.py)
filters this metadata and builds correction links for at most 100 visible rows.
Exact `scalar_target` and `relation_target` filters make the destination contain
the field even when labels repeat beyond the first catalog page. A new search
clears exact focus. Unavailable fields lead to Odoo requirements; conflicting
read-only writes lead to existing grouped recovery.

The [route](../../../src/impodo/web/routers/required_values.py) performs its
projection query and render inside one `run_page_read` callback and sets
`Cache-Control: no-store`. It starts no validation, default capture, source scan,
or Odoo request. **Review checked defaults** links to the existing grouped
command; acceptance still runs one complete validation. No storage or portable
evidence version changes in this slice.

A Linux server composition must inject a verified worker-projection reader
through `build_web_context(required_values=...)`. The worker computes this
value-free projection. The server browser must not invoke the local raw-input
coordinator, open worker DuckDB, or acquire complete drafts, schema defaults,
or validation payloads. PostgreSQL receives only allowed bounded status,
counts, and receipt hashes. The injected-port route test forbids raw source,
draft, and schema reads. This is contract evidence, not a qualified Linux
deployment.

Controlled small and 1,000-field fixtures keep Match data at eight physical
connections and two schema checks before and after the change. The checklist
uses six connections, one schema check, and zero retries, independent of field
count. Its rendered page is limited to 100 fields. No connection is retained
across requests. Separate controlled runs measured the small/1,000-field editor
at 378/320 ms before and 249/240 ms after. Checklist requests measured 94/170 ms,
including 41/44 ms connecting and 4.5/4.4 ms checking schema. Host and cache
variation limit these fixture timings; they do not establish live latency gains.
Browser qualification covers keyboard navigation, exact field
links, clearing focus on a new search, filters, grouped-default recovery, and
a 390-pixel viewport. Run
[`tests.e2e.test_required_values`](../../../tests/e2e/test_required_values.py)
with Playwright and `IMPODO_REQUIRED_VALUES_SCREENSHOT_DIRECTORY=docs/images/user`
to reproduce the two fictional 1440 by 1024 screenshots.

`mapping_forms.py` strictly allowlists eight row-inclusion condition slots per
dataset. It constructs only the closed `RowInclusionPolicy` shape introduced
in mapping contract version 16;
inactive dataset editors preserve their existing policy, and `all_rows`
rejects a populated condition payload. `mapping-row-inclusion.js` controls
progressive disclosure only. Domain construction and semantic validation stay
authoritative when JavaScript is absent or bypassed.
The `not_in` text comparison accepts one to 500 distinct, comma-separated exact
values in one condition. Both the row review evaluator and the native Polars
preparation evaluator exclude matching values and fail closed on blank source
values. Semantic validation rejects empty entries, duplicates, and nontext
comparison types before a rule can be checked.

**Use only rows whose parent is included** stores the target field of a
direct incoming relationship in `RowInclusionPolicy`. Impodo binds the
child’s ordered source reference columns to the parent’s source identity
columns and projects only the keys and condition columns needed for row
admission. A chain uses the admitted rows at each step. Validation rejects
circular links and duplicate admitted parent identities. Match data and
Prepare data share the admission evaluator. Recipe applications bind the
same relationship to each delivery’s source columns and publish fresh row
counts for confirmation.

The [parent-rule tests](../../../tests/domain/mapping/test_included_parent_rows.py)
cover composite keys and dependency chains. The
[Match data integration tests](../../../tests/integration/web/test_included_parent_rows.py)
verify saved choices, review counts, and preparation on Odoo 19 and 20 in both
local and remote modes.

After a semantically valid **Check matches**, `RowInclusionReviewService`
uses the bounded direct reader, the reviewed-join reader, or the bounded
browser staging oracle according to the accepted source shape. It publishes
one immutable review
whose identity binds physical and effective source selections, mapping,
schema, derived plan, and evaluator version. The report reconciles every
governed dataset as included, excluded, or cannot-evaluate before the current
pointer changes. `GET /workspaces/{workspace_id}/mapping/rows-to-use` returns
at most 100 protected decisions per request with server-side dataset, outcome,
value, and cursor filters. It performs no Odoo read and cannot mutate mapping
meaning.

For unchanged direct selections,
[`direct_row_inclusion_review`](../../../src/impodo/application/workspace/mapping/bounded_direct_review.py) supports up to
100,000 physical source rows across the selection. It verifies complete frozen
snapshot bindings, then uses `open_source_snapshot_batches` to project only
the row-rule columns and their typed tags from Parquet through the
[source snapshot reader](../../../src/impodo/application/data_version/source_snapshots.py).
Source ordinals,
artifact hashes, full physical-schema validation and exact row counts remain
required. The shared admission evaluator preserves included-parent rules,
comparison errors and deterministic review hashes. Transformation-effect
reviews keep their separate 50,000-row qualification.

The [direct-review regression](../../../tests/integration/artifacts/test_direct_row_review.py)
publishes 54,191 decisions with one retained
DuckDB owner, one schema validation and 55 bulk inserts. It covers preview,
paging, confirmation, retry, stale inputs and publication rollback. The
[100,000-row performance check](../../../tests/performance/test_direct_row_review_scale.py)
verifies that review and bounded session preparation
produce the same counts; these are isolated-fixture checks, not live timings.

Reviewed exact-join outputs use
[`bounded_join_review.py`](../../../src/impodo/application/workspace/mapping/bounded_join_review.py)
for both row admission and rule-effects review. It shares
[`iter_bounded_preparation_source_batches`](../../../src/impodo/application/workspace/preparation/grouped_exact_join_preparation.py)
with preparation, including workspace ownership, source hashes, current
snapshot manifests, and exact saved join-review bindings. The reader fetches
logical output in 1,000-row batches. Row admission projects only condition
columns; rule effects project mapping dependencies and retain the full field
surface when a formula needs it. Neither action creates a canonical session
or contacts Odoo.

The existing 50,000-row bounded-review envelope applies to logical output rows,
so a join with more than 25,000 physical input rows can still be reviewed.
Unqualified source shapes retain the materialized evaluator's physical-row
guard. Both routes use the same row-condition evaluator, deterministic output
ordinals, review values, and evidence identities. Rule-effect details stream
to the existing atomic snapshot writer. The
[joined-review regressions](../../../tests/integration/artifacts/test_joined_row_inclusion.py)
cover a 65,299-input-row join with 4,753 logical rows, parity with the small-data
oracle, bounded reads, failed publication, and Odoo 19/20 frozen snapshots.

If a current review excludes rows, `CONFIRM_ROWS` records approval for the
exact snapshot, mapping hash, and source-selection hash. The confirmation and
mapping mutation receipt commit in one DuckDB transaction. Zero included rows
or any cannot-evaluate decision blocks confirmation. A review with no excluded
rows needs no redundant click. `MappingWorkspaceService.submit_current`
requires this exact current evidence for every `matching_rows` policy before
it can create `MappingSubmission`. Normal mapping version conflicts, CSRF,
same-origin checks, project-scoped capabilities, and receipt recovery apply to
the new action.

`MatchingOrderService` combines confirmed dependencies from saved incoming
resolvers and source-preparation links with preliminary, unambiguous hints from
the captured Odoo schema. The shared pure component algorithm places supporting
datasets before their consumers and groups cycles. `mapping_view.py` applies
that order only to copied browser views, assigns a separate `display_position`,
and retains each original `index` for form names and URLs. The editor uses the
displayed queue to choose the next table. Saving progress uses the saved
relationships to identify cycles for the table status cards. Both operations
use local evidence.

`MatchingOrderPreference` stores the custom dataset permutation or an empty
permutation when the workspace follows the recommendation. It also records
the effective source-selection hash, an optimistic version, update time, and
stable actor identity. `MatchingOrderRepository` owns its singleton
workspace-engine row and audit events. The repository checks the same effective
mapping source projection used by Stage 3, so derived-table changes cannot bind
a preference to the wrong table set. Saving and resetting this row have no
semantic invalidation callbacks.

`MatchingOrderService.prepare_live_check` accepts only the current saved
working draft and constructs one immutable `PreflightRequirementPlan` before
any connector call. The same plan owns early direct identity proof and table
ordering; Stage 3 does not add a second Odoo comparison or connector path.

Identity health distinguishes an incomplete source identifier or target
identity mapping from a saved rule awaiting its first check. A failed check's
safe message appears beside **Check saved identities**, including separate
guidance for a rejected read key, missing read access, and an unavailable Odoo
connection. The previous evidence remains unchanged. The
[failure-message route tests](../../../tests/integration/web/test_disconnection_messages.py)
cover the rendered recovery action and preservation of the saved mapping.
The [generated-hierarchy identity tests](../../../tests/integration/web/test_hierarchy_identity_reads.py)
exercise source identity and parent-value reads for both Odoo majors in LOCAL
and REMOTE workspaces.

For each saved file-source dataset, the service first requires the exact
confirmed governance key and scope. A direct component maps one frozen source
column to one Odoo `char`, `text`, `selection`, `integer`, `date`, or
`datetime` field. The same check can prove governed Many2one identity or scope
components recursively. Every node must use a confirmed related-model business
key and an unambiguous saved dataset identity shape. The planner flattens only
the scalar leaves for bounded dotted domains, merges every model and field into
the existing requirement plan, and rebuilds nested protected symbolic keys in
memory before owner classification. Numeric relation IDs remain local to that
in-memory join.

Recursion is capped at five related-key levels and rejects cycles before any
source or Odoo read. Distinct leaf keys retain the 50,000-value evidence cap.
The source projection applies the saved `RowInclusionPolicy` and the existing
row-aligned projection cache, so the result describes the rows the Recipe
would process without adding a source-row or relation-row request loop. A
missing or ambiguous shape, unsupported field, unavailable frozen snapshot,
pinned Odoo selection, or changed Odoo field contract produces an explicit
aggregate-only not-checkable result; no path reduces it to an unscoped name.

`classify_matching_identity` counts blank source rows, repeated source groups
and rows, exact target keys, ambiguous target keys, new candidates, existing
matches, and blocked rows. It applies `upsert`, `create` plus `on_existing`,
and `reference` semantics. It does not claim update versus unchanged because
this early plan reads identity fields only. Records hidden from the current
read user are outside the observed target snapshot; presentation therefore
states the visibility boundary instead of classifying them as inaccessible.

The same prepared check simulates saved Many2one and Many2many field mappings
whose related key and scope use direct scalar fields. A source-backed
Many2one can also use the same recursive governed key tree as dataset identity
proof. `TARGET_CATALOG`, `DATASET`, and `TARGET_THEN_DATASET` retain their
existing precedence. Constant existing-record providers and Many2many fields
remain on the direct-key path.

`CategoricalCoverageService.source_included_key_tuples` applies the owner
dataset's `RowInclusionPolicy`; incoming candidate keys use the related
dataset's policy. The application counts source-row occurrences but sends only
distinct scalar leaves to Odoo. It rebuilds the nested portable token in
memory before passing one-component protected keys to
`classify_relationship_health`.

`relationship_health.py` owns the pure classification. It keeps exact target,
exact incoming, missing, ambiguous, case-only, incomplete compound-key, and
blank outcomes separate. Target-first classification stops on an exact,
ambiguous, or case-only Odoo candidate before considering incoming fallback.
Required blanks contribute to `blocked_count`; optional blanks do not. The
order service projects checked incoming results back to the conservative
`MatchingOrderRelationshipResult`, so the business-facing diagnosis and the
authoring-order hint share evidence without sharing responsibilities.

Target read requests are grouped by related model, ordered governed key and
scope leaves, and field types. Keys are deduplicated across identity and
relationship probes, then chunked by `MAX_KEYS_PER_RECORD_REQUEST`. Text leaves
use bounded `=ilike` candidate reads so the classifier can distinguish an
exact nested token from a case-only near match. A dataset-only node performs
no target-record read for that node. Metadata requests remain merged by model,
and the row-aligned source projection cache reuses identity evidence when the
relationship needs a subset of the same columns. There is no source-row or
relation-row request loop. More than 50,000 distinct source or incoming keys at
one node produces an explicit aggregate-only not-checkable result.

One2many remains owned by the child's inverse Many2one. The simulator records
`ONE2MANY_INVERSE_REQUIRED`, and the presenter links to the selected child
dataset and inverse field when that route is available. A missing incoming
dataset, unconfirmed nested rule, ambiguous saved identity shape, cycle,
depth-limit breach, unsupported field, unavailable source snapshot, or changed
Odoo field contract is reported as not checkable instead of being guessed.
Many2many and constant-provider nested keys remain outside this recursive
Many2one slice.

`POST /workspaces/{workspace_id}/mapping/order/check` requires the
authenticated workspace session, same-origin form policy, CSRF,
`MAPPING_EDIT`, and a target-bound `READ` credential. It can never resolve a
write credential. Admission checks for an active attempt before reading source
keys. For a new attempt, preparation and `MatchingOrderService.reserve_live_check`
share one synchronous local operation. After its database owners close,
`MatchingOrderService.start_live_check` dispatches the worker. The worker
closes its progress-write scope before calling `_read_readiness_snapshots`.
Reopening Stage 3 observes the active attempt. `GET
/workspaces/{workspace_id}/mapping/order/check/{check_id}` returns only bounded
progress and aggregate outcome counts. A process restart retires an orphaned
active attempt as failed and leaves the previous published result current.

The worker binds metadata and record snapshots, rejects an incomplete
projection, and compares the planned field semantics and target fingerprint
with the Stage 2 catalog before classifying values. Only complete unique target
coverage removes a conservative incoming dependency. Mixed, incoming,
missing, ambiguous, schema-changed, and unchecked outcomes retain it. Exact
source identity and relationship keys and target records are serialized only
into the protected workspace snapshot row. At publication,
`MatchingOrderRepository` also validates and normalizes unresolved relational
identity choices into
`matching_order_protected_identity_choice` in the same transaction. The
indexed rows bind to the check ID and retain the dataset, owner field,
related model and fields, symbolic key, cause, and target/incoming counts. The
public `MatchingOrderCheck`
contains `MatchingIdentityResult` and `RelationshipHealthResult` aggregates,
order-only relationship aggregates, hashes, and the proposed dataset order
without key values or numeric Odoo IDs.

`GET /workspaces/{workspace_id}/mapping/identity-choices` requires
`PROTECTED_EVIDENCE_READ`. `MatchingOrderService.identity_choice_review_page`
first rechecks the source, schema, governance, draft, target, credential,
principal, permission, and context bindings, then asks the repository for at
most 100 current rows. Dataset, owner-field, cause, and ordinal predicates are
allowlisted; cursor paging decodes only the selected rows and never parses the
complete protected snapshot. The route performs its reads and render inside
one page-read operation, makes no Odoo call, sets `Cache-Control: no-store`,
and does not mutate mapping meaning.

The same route accepts `kind=duplicates` with `repeated_source` or
`ambiguous_identity_target`. Explicit check publication reuses
`MatchingIdentityKeyIndex` for both classification and group construction.
[`identity_duplicate_choices`](../../../src/impodo/application/workspace/mapping/identity_group_review.py)
retains complete normalized key and scope semantics, including recursive
business-key leaves. Repeated-source groups list included source positions;
observed-target groups list the affected included source positions and numbered
target matches. The target match positions contain no numeric Odoo identifiers.
They describe only keys observed by the existing bounded read plan.

The protected index adds the group hash, member origin and position, and source
match count. Publication validates complete membership and agreement with the
aggregate group and affected-row counts before making the check current. It
inserts bounded 1,000-row JSON batches in the existing transaction. Paging uses
the indexed check, group, cause, dataset, and ordinal predicates, with no source
rescan or complete protected-snapshot decode. Group links carry the exact check
ID and reject a newer publication rather than silently switching populations.

The public check adds only `identity_review_version=1`. Its default-zero decoder
preserves earlier serialized meaning; an older check needs a fresh explicit
publication for duplicate review. Workspace-engine version 2 adds these index
columns and their lookup index through the 1→2 forward upgrade. It does not
rewrite protected snapshots, mappings, Recipes, preparation, or approvals.
The existing preparation duplicate-resolution service remains authoritative.

[`duplicate_rows.py`](../../../src/impodo/web/routers/duplicate_rows.py) serves
`GET /workspaces/{workspace_id}/mapping/duplicate-rows` for the protected
comparison dialog. [`DuplicateRowReview`](../../../src/impodo/application/workspace/mapping/duplicate_rows.py)
first requires mapping-edit and protected-evidence access, then validates the
exact current identity check through `MatchingOrderService`. It reads frozen
source rule and identifier columns in the checked included order, then reads
complete values only for the at most 100 displayed duplicate
members with their complete source values. The normal page projection does not
read these values. The endpoint sets `Cache-Control: no-store` and performs no
Odoo calls. Restricted data and fixed Recipe applications retain their manual
or revised-Recipe correction paths.

`POST` to the same endpoint accepts `preview` or `apply`. Preview accepts only
members from the submitted current page. It builds or extends an exact text
`not_in` condition on one nonblank, unique source identifier. It preserves
existing conditions and list values, and evaluates the proposed rule against
the current included rows to prove that it removes exactly the selected rows.
That exclusion column may differ from the saved source matching identifier.
If the matching identifier repeats, the review derives at most eight candidate
columns from the displayed source values, then verifies their uniqueness and
completeness across the full included population in one narrow read. It keeps
the saved source identity, target identity and relationship choices unchanged.
The operator's checkbox choices drive the exclusion without another identifier
choice. A missing safe candidate produces an explanation while preserving the
selected rows. The browser keeps blocking explanations visible when a checkbox
changes.
An empty resulting population, an outdated check, parent or any-condition
rules, unrepresentable identifiers, or an exhausted condition limit block the
addition. Preview compares parent matching keys before and after the selection.
Keeping another included copy of the same parent key preserves its links.
Preview counts current direct incoming parent references to keys that disappear and lists
other incoming dependencies whose row effects need separate review. It does
not silently cascade exclusions.

Apply recomputes the preview and verifies its hash, which binds the check,
mapping, Data version, selected positions, exclusion column, and relationship effects. It uses
the existing mapping mutation receipt and optimistic draft version to save
only the reviewed table's policy through `MappingWorkspaceService`. A replay
returns the committed result without adding another rule or draft version.
Source-readiness, authorization, preview and persistence remain inside one
bounded local operation. After that scope closes, the browser starts the
existing saved-identity check in a separate request. A failed check start leaves
the saved exclusion visible and retryable. The ordinary checked row-selection
confirmation still gates continuation. No mapping contract or Recipe compiler
representation changes.

The dialog preserves selections after preview or transport failures and
refuses to overwrite unsaved form edits. Browser qualification covers keyboard
entry, highlighting, preview retry, actual persistence, automatic identity
checking, reopening, and a 390-pixel viewport. The isolated integration fixture
covers Odoo 19 and 20 with local and remote access. Run
`tests.e2e.test_duplicate_row_exclusions` with Playwright and
`IMPODO_DUPLICATE_ROWS_SCREENSHOT_DIRECTORY=docs/images/user` to reproduce the
1440 by 1024 comparison screenshot. These tests use fictional Odoo reads and
make no live-target compatibility or latency claim.
Focused coverage lives in the [exclusion integration tests](../../../tests/integration/web/test_duplicate_row_exclusions.py)
and [duplicate dialog journey](../../../tests/e2e/test_duplicate_row_exclusions.py).

The isolated 105-member route fixture uses at most six physical connections,
four schema checks, and zero lock retries. The schema counter covers two
reference-store owners, the Data version store, and the workspace engine.
It proves page navigation after the
complete snapshot blob becomes undecodable, and after source-key reads are
disabled. Browser qualification covers keyboard activation, group paging,
preserved check identity, and a 390-pixel viewport. Run
`tests.e2e.test_identity_group_review` with Playwright and
`IMPODO_IDENTITY_GROUP_SCREENSHOT_DIRECTORY=docs/images/user` to reproduce the
two 1440 by 1024 screenshots. These are controlled checks, not live latency
claims.

Focused evidence includes [normalized and scoped membership tests](../../../tests/application/workspace/mapping/test_identity_group_review.py),
[transactional upgrade tests](../../../tests/integration/duckdb/test_identity_group_upgrade.py),
and [authenticated browser qualification](../../../tests/e2e/test_identity_group_review.py).

The application port is deployment-neutral. The local adapter owns the DuckDB
projection. A Linux/shared-server adapter must page an equivalent verified,
bounded protected projection after worker receipt publication; a server web
process must not open worker-held DuckDB evidence. Aggregate cards and
navigation remain value-free in both deployments.

`GET /workspaces/{workspace_id}/mapping/relationship-choices` provides the
separate **Review unresolved choices** action for saved relationship fields.
**Change matching rule** remains a correction action. The application service
requires `PROTECTED_EVIDENCE_READ` before reading the check, verifies its exact
receipt and current input bindings, then delegates one bounded query. The route
uses `run_page_read` for all local reads and rendering, sets `Cache-Control:
no-store`, and performs no source scan, Odoo call, or mutation.

The existing relationship classifier emits protected failure facts from the
same lookup branches that produce health counts. Publication retains missing,
ambiguous, case-only, incomplete, and required-blank choices with their owner
field, resolver origin, complete key and scope, and affected-row counts. It
supports the existing three origins, direct-key Many2many members and fixed
references, and recursive source-backed Many2one keys. Target ambiguity or a
case-only match still prevents incoming fallback. Optional blanks remain valid.

The source reduction distinguishes choice occurrences from affected source
rows. Repeated identical list members count once per row. When two distinct
members translate to the same key, the accepted occurrence count is preserved
while the affected-row count counts that source row once. Incomplete compound
keys retain the supplied scope and mark absent components explicitly. Complete
and incomplete distinct-key collections retain the existing bounded ceiling.

The protected `matching_order_protected_relationship_choice` index publishes
in the check's existing transaction, using bounded 1,000-row JSON batches.
Publication rejects missing or duplicate detail, inconsistent metadata, and
totals that disagree with health counts before changing the current pointer.
Dataset, field, cause, and ordinal predicates return at most 100 JSON rows;
paging never decodes the full protected snapshot. The additive
`relationship_review_version=1` marker requires a fresh explicit check for old
evidence. Workspace-engine version 3 adds the empty index through the 2→3
transactional upgrade and preserves existing evidence bytes.

The real 111-choice fixture passes forward and backward paging with the full
snapshot made undecodable and source reads disabled. It uses six physical
connections, one schema check, and zero retries, matching the existing protected
identity-review path. Controlled first/second-page timings were approximately
99/92 ms, including 40/39 ms connecting and 4.5/4.5 ms checking schema. These
are isolated fixture measurements, not live deployment claims. The server port
must consume a verified worker projection; it must not reopen worker DuckDB or
copy protected choice values into PostgreSQL.

Run [`tests.e2e.test_relationship_choice_review`](../../../tests/e2e/test_relationship_choice_review.py)
with Playwright and
`IMPODO_RELATIONSHIP_CHOICE_SCREENSHOT_DIRECTORY=docs/images/user` to reproduce
the two fictional 1440 by 1024 screenshots. Browser qualification covers
keyboard activation, paging, filters, exact receipts, and a 390-pixel viewport.
Focused [classification tests](../../../tests/application/workspace/mapping/test_relationship_choice_review.py),
[route and publication tests](../../../tests/integration/web/test_relationship_choice_review.py),
and [upgrade rollback tests](../../../tests/integration/duckdb/test_relationship_choice_upgrade.py)
cover the remaining contracts. No live Odoo or Linux qualification is implied.

The
[identity-health presenter](../../../src/impodo/web/presenters/identity_health.py)
projects those results into **Suggested**, **Chosen - not tested**, **Tested on
current data**, **Tested - needs attention**, and **Needs refresh** states.
The
[relationship-health presenter](../../../src/impodo/web/presenters/relationship_health.py)
projects each saved relationship into **Chosen - not tested**, **Ready**,
**Needs attention**, or **Needs refresh** and supplies the owner-field and
incoming-table correction routes.
The
[matching-health issue presenter](../../../src/impodo/web/presenters/matching_health_issues.py)
adapts only current aggregate identity and relationship results to the shared
`WorkflowIssueProjection`. Checked blockers become **Must fix**; explicit
not-checkable results become **Review**. It reuses the correction routes from
the health presenters and does not store another issue record.
`mapping_view.py` remains the page orchestrator and does not duplicate the
identity or relationship classification rules.

`WorkspaceNavigationRepository` exposes only two scalar Stage 3 issue counts.
It accepts the current matching check only while its source, schema,
governance, working draft, target, read credential, principal, permission, and
context bindings still match. This predicate runs inside the repository's
existing single navigation transaction. It decodes one aggregate-only check,
never the protected key snapshot, and never contacts Odoo. The local adapter
does not imply that a server page may open worker-held DuckDB state; a shared
server composition must advance an equivalent bounded PostgreSQL projection
only after verifying the worker receipt.

Publication is transactional and succeeds as current only when source
selection, schema, governance, target/read identities, and working-draft
version and hash still match the captured inputs. Otherwise the attempt becomes
stale without replacing the previous current check. Rendering re-evaluates the
same bindings and labels the result **Current**, **Partial**, or **Needs
refresh**. **Apply recommendation** is a separate optimistic preference write;
the check never moves a custom order or the active editor by itself.

`POST /workspaces/{workspace_id}/mapping/order` requires the authenticated
workspace session, same-origin form policy, CSRF, and `MAPPING_EDIT`. It accepts
only a complete current dataset-ID permutation. Server-recognized **Move up**
and **Move down** actions change one position, while `mapping-order.js` adds
pointer dragging over the same hidden permutation. A stale expected version
returns HTTP 409 and renders the latest saved preference. Reset advances the
version and clears the permutation, so a later custom sequence cannot reuse an
earlier version. Applying a suggestion verifies the displayed check ID. A failed
retry shows its own message alongside the last completed result. Form returns
preserve the active table and task. Terminal polling defers reload during an
edit, save or reorder.

On a changed source projection, rendering reconciles the preference without a
hidden write: retain present IDs in their saved relative order, remove absent
IDs, and append new IDs in current recommendation order. The UI marks this
adjustment. A custom dependency inversion remains allowed and receives an
amber explanation. **Save and match next table** follows the displayed queue.
The execution dependency planner determines load order.

Every browser mutation carries one UUID operation identity bound to the exact
non-secret form meaning, submitted working-draft version, submitted mapping
revision, and actor. `MappingRepository` first reserves a durable `PENDING`
`MappingMutationReceipt`. Most draft, revision, validation, and submission
writes change it to `COMMITTED` with the resulting versions and content
identity in the same DuckDB transaction. A valid **Check matches** command
that limits source rows keeps the receipt `PENDING` after it saves the mapping
revision. `RowInclusionReviewRepository` publishes the complete current row
review and changes that receipt to `COMMITTED` with the review snapshot hash
in one transaction. It first verifies that the same operation, checked
revision and draft still own the result. A newer check therefore prevents
the older one from replacing its row review. The browser cannot mistake a saved mapping
revision for a completed row check. An invalid check or a check without a row
rule commits its receipt in the transaction that publishes validation. A handled
rejection records `REJECTED`. An interrupted process can leave a `PENDING`
receipt, so the browser must read the outcome before offering another action.
Impodo rejects an operation ID reused with different command inputs.

The `/mapping/save` route checks source readiness before decoding the form.
For a file source, it reads the source mode and frozen selection identity.
For an Odoo source, it also checks the schema and the current capture plans.
If the workspace uses a Recipe's projected datasets, the check verifies their
shared selection identity when the workspace has no local selection.
The result page uses the same check. Reading full navigation remains a
separate operation for pages that display progress across stages.

After receiving the size-limited request body, one local operation checks source
readiness, decodes the form, reserves or replays the receipt, prepares datasets, applies the local command and reads
its receipt or rejection. Each repository transaction still commits or rolls
back independently. **Check matches** verifies the frozen Data version
package when it resolves the mapping selection. For a new check, access
preparation reuses that package after verifying its project and Data version
ownership. It reads the current workspace, target, company and reader.
A replay returns the saved outcome before access preparation.

**Check matches** and default refreshes close their local database connections
before checking Odoo access or capturing supporting values. A new local
publication callback rechecks edit authority before applying the result.
For **Check matches**, `MappingWorkspaceService.check_definition` reads the
current source selection, Odoo schema and matching rules once in that phase.
It checks those inputs against the ones used before the Odoo call. The
publication phase also verifies the selected target, reader and company
against the access used for the check. A changed company or credential can
invalidate the check even when the captured schema is unchanged. The same
fresh mapping inputs feed validation. Optimistic draft and revision checks
still reject concurrent edits.

When several physical tables supply linked values, the check reads the
mapping selection, physical selection and snapshot manifests once for those
tables. It verifies each Parquet file, applies the saved row rules and
keeps distinct combinations of the columns needed to prepare each lookup.
Joined tables still use their reviewed projection. Each new check reads the
current Odoo values again. After Odoo returns, the same local operation
saves the verified linked choices and validates the mapping. Each save
commits independently. A later mapping conflict preserves the saved choices
and follows the usual receipt recovery path. The [linked check regression](../../../tests/integration/web/test_mapping_linked_check.py)
removes a target value between checks and verifies the second result.

When validation checks categorical values in physical tables, it reads the
frozen source selection and snapshot list once for the collection. It verifies
each table's Parquet file against its manifest and uses that same manifest
when recording coverage. A later check reads the source metadata again.

The [command performance tests](../../../tests/integration/web/test_mapping_command_performance.py)
bound complete save, replay, stale-save, check and confirmation requests for
both Odoo majors and access modes. They count physical opens, schema checks
and SQL, and verify that local work runs off the event loop and owners close
before remote helpers. The [command recovery tests](../../../tests/integration/web/test_mapping_command_recovery.py)
preserve concurrent edits, rejected receipts and a committed default decision
when a later check conflicts.

If row evaluation fails after the checked revision was saved, the receipt uses
`MAPPING_ROW_REVIEW_FAILED` and exposes a bounded partial-save result. The
browser adopts the saved revision versions, keeps the form marked as needing a
check, and permits a fresh **Check matches** command. It does not misreport the
row review as complete or force the next attempt into a stale-version conflict.

`GET /workspaces/{workspace_id}/mapping/mutation-receipts/{operation_id}` is
the authenticated read-back boundary. `mapping-editor.js` gives mutations a
15-second browser timeout and receipt reads a separate bounded timeout. Every
path clears `aria-busy` in `finally`. A committed receipt becomes **Saved**.
A lookup can arrive while the original POST is still waiting to reserve its
receipt. The editor polls an absent or pending receipt for up to three minutes.
If the outcome is still unknown, **Check save outcome** reads the receipt
again. Only an absent receipt at the deadline offers **Retry original action**.
That explicit retry uses the original operation ID, form and versions. Newer
edits stay in the browser. A recovered
**Check matches** receipt opens its original decision only while the checked
revision and its evidence are current. If the result has been superseded,
the operator can copy unsaved edits and reload **Check and resolve**.
The [check receipt tests](../../../tests/integration/web/test_mapping_check_receipts.py)
cover actor and request binding, changes to Odoo access, and a fresh check of
the same mapping revision. The [row-check tests](../../../tests/integration/web/test_mapping_row_checks.py)
cover row confirmation and a failed row evaluation after the mapping was saved.

Optimistic version mismatches raise `MappingVersionConflict` and return HTTP
409 with the stable `MAPPING_VERSION_CONFLICT` code, submitted and current
versions, and recovery metadata. The browser preserves the form, does not copy
current versions into the stale hidden fields, blocks another mutation, and
offers **Copy my edits** plus **Reload saved version**. Complete failure text
and the operation reference remain in the sticky bottom action region.

`POST /workspaces/{workspace_id}/mapping/formula-validation` is an
authenticated, CSRF-protected, read-only authoring check. It accepts one
dataset identity and one bounded formula, resolves the dataset's current
`column_N` aliases, and delegates to
`domain/recipe/value_rules.py::validate_formula`. It neither stores mapping
evidence nor reads Odoo. The response is `valid` plus one optional lightweight
issue; it never returns the submitted formula.

`mapping-formula-validation.js` waits 500 ms after input, checks immediately on
blur, aborts obsolete requests, and ignores stale generations. A known invalid
or pending formula disables **Check matches**, while **Save progress** remains
available. `mapping_formula_authoring.py` projects the same parser failure into
inline **Must fix** feedback and saved-draft issue summaries. Browser checks
are advisory authoring feedback only: `MappingWorkspaceService` and the domain
semantic validator remain authoritative when JavaScript is absent or bypassed.

### Prepared existing-record references

Mapping contract v25 lets each `ReferenceKeyMapping` carry an optional
[`ReferencePreparation`](../../../src/impodo/domain/mapping/reference_preparation.py).
It prepares one related key or scope component while
retaining the physical source columns as evidence. The editor offers ordered
source and literal parts or a safe formula. Formula aliases retain explicit
stable source-column bindings, so Recipe application can rebind a new delivery
without interpreting an old ordinal as a different column. Prepared mappings
use Recipe mapping contract v4; unprepared mappings retain their existing
portable shape.

The reference editor follows its existing-record matching controls. Both the
ordinary field formula editor and linked reference editor render the same
visible **Available values** legend, pairing each alias with its source heading.
For saved references, this legend follows the retained stable bindings rather
than the source's latest ordinal. An unselected reference rule shows the next
choice instead of a generic matching-field placeholder.

`prepare_reference_value` owns row evaluation and strict input completeness.
All-empty source inputs remain null for the owning relationship's established
policy. Partially populated inputs, invalid formulas, blank output, and
non-text output fail before lookup. The shared safe interpreter's
`evaluate_reference_formula` preserves text identifiers; ordinary scalar
arithmetic retains its existing numeric conversions. Formula and output sizes
remain bounded. Reference preparation is restricted to target-catalog
resolution, because incoming fallback identities must retain their original
keys.

The browser compiler and staging evaluator use private prepared slots rather
than replacing physical source values. Native text expressions compile through
[`compile_reference_preparation`](../../../src/impodo/domain/compiler/reference_expression.py)
and the Polars adapter; unsupported native
expressions retain an explicit bounded fallback. Stage 3 projects only the
required columns through its existing bounded read, prepares and groups lookup
values before target requests, and retains the existing operation scope and
read limits. Preparing a value does not authorize related-record creation or
change missing-match and ambiguous-match policies. Review workbook rules show
the preparation and its source headings while withholding restricted formula
and literal details.

The browser default-recovery actions save the reviewed `odoo_default`
disposition before they validate the exact saved working draft. Individual,
grouped, and freshly captured default decisions each trigger one complete
mapping check. A valid result removes the resolved blocker. An invalid result
replaces the reason panel with only the current remaining blockers. The route
uses the submitted parent revision and the newly saved working-draft version as
concurrency guards. A grouped action performs one validation pass after all
decisions are saved; it does not validate once per field.

The `/mapping/review-workbook` routes create and download the workbook for the
exact current checked revision. `TransformationImpactService.prepare_mapping_review_rows`
reuses `stage_browser_mapping` to read the exact frozen file snapshots and
evaluate every row without publishing a preparation run. It returns canonical
rows plus raw-to-proposed scalar impacts in memory.
`build_mapping_review_row_projection` converts those values and their physical
row lineage into workbook-safe cells; `write_mapping_review_workbook` renders
the immutable revision, bound validation result, source selection, captured
Odoo schema, optional row projection, and verified Recipe-application lineage.
Neither path calls Odoo or opens prepared-data evidence. An invalid validation
result is a supported input because the workbook is intended to help the
operator correct that result. If the optional row evaluation cannot run
safely, the workbook retains its checked mapping evidence and explains that
the row preview is unavailable.

The workbook keeps validation severity authoritative. An error produces red
**Must fix** evidence, while a warning produces amber review evidence. A
confirmed Odoo-default disposition remains amber because the operator chose to
omit the value deliberately. A valid direct mapping is green, and a fixed or
transformed value is blue. **Field matches** is the single row-based field
inventory, including required fields with no source provider. **Transformed
data** contains one canonical output row per evaluated row, retains every
physical row reference for derived rows, and colours each changed, supplied,
fallback, or invalid cell. Its Excel note records the source field, original
value, applied rule, and any invalid result. **Value coverage** contains one
row per distinct current source value with its count, proposed target value,
policy, and correction action. The workbook always pairs colour with a status
and next action.

When the workspace comes from a Recipe application, the route verifies the
application, Project, workspace, and Recipe lineage before exposing the Recipe
name and revision. Value coverage then labels each current distinct value as
covered or not covered by the Recipe-based rules. This is current validation
evidence over the new accepted source data; it does not claim that a gap was
absent from, or introduced after, the Recipe's original source data.

The stored filename binds the mapping revision version and content-hash prefix.
A checked revision can therefore use only its own workbook. A current saved
draft with different content blocks workbook creation and download until the
operator selects **Check matches** again. Protected Odoo-source business values
remain outside the portable row and value-coverage projections.

The overview states the remaining evidence boundary once. There is no
duplicate per-source field inventory and no separate deferred-check sheet.
Stage 4 still publishes and reviews prepared rows, resolves duplicates and
relationships, and Stage 5 still owns the fresh Odoo comparison workbook.

For each conditional Selection rule, the impact snapshot records every
evaluated row, every raw match before priority, every row selected by
first-match priority, and every row where that rule matched alongside another
rule. A zero-match fact and an overlap fact have separate stable fingerprints.
The data manager can inspect and acknowledge those facts, but the preview does
not gate mapping submission. Stage 4 prepares every row and owns the required
prepared-data review. The snapshot identity includes the mapping, source,
schema, evaluator, and impact-contract versions, so a rule edit or reorder
retires the prior optional decisions.

Optional Recipe publication compiles only an eligible submitted mapping and
its required portable contracts. It does not change this working draft or move
its source, schema, impact, preparation, comparison, or execution evidence.
Project-owned application workspaces and drift assessment belong to the
integrated Test workflow.

When a file workspace has saved supporting choices, `SupportingMappingGuard`
checks their current input binding and actual field providers before validation
or submission. Destination-only reuse cannot gain an incoming fallback. An
incoming choice must name its accepted mapped table. Defaults, Odoo ownership
and intentionally empty optional relationships must agree with the rules too.
A conflict names the parent field and points to Odoo data and its Match data
rule. Saving an unchecked draft remains available. These metadata checks make
no source-row scan or Odoo request.

Formula authoring validation reads allowed names and parses the submitted
expression in one `run_page_read` callback. Table-order commands keep local
reads, writes, and rejected-form rendering in one `run_local_operation`.
Live-check preparation ends its local operation before starting the Odoo
worker. Rejected mapping saves read their current versions together off the
event loop. These changes preserve formula restrictions, saved decisions,
authorization, and stale-evidence checks.

Opening the complete Match data page uses `run_workspace_page_read`. Its one
local worker authorizes the parent Project, applies journey and source gates,
checks active preparation, and renders the editor. It opens each distinct
local store once and closes every owner before returning. Active-job redirects
and rejected access cannot reach the editor projection. Other mapping commands
retain their existing admission and command boundaries.

The [Stage 2, 3, and 5 regression fixtures](../../../tests/integration/web/test_stage235_performance.py)
cover Odoo 19 and Odoo 20 with local
and remote access. Their SQL budgets detect repeated catalogue validation even
when the physical connection count stays bounded. Schema counts reported by
the current diagnostic collector include all store contracts; earlier
engine-only measurements in this document retain their original coverage.

## Contract invariants

Each dataset declares one permitted target model and one operating mode:
`upsert`, `create`, `reference`, or `odoo_pinned_update`. Each scalar target
field has exactly one provider. The provider can use a source value, a
constant, a source value with a fallback, an ordered two-to-five-column text
concatenation, ordered conditional Selection rules, or no sent value so Odoo
can apply its default. Transformations, null behavior, comparison policy, and
relationship resolution use closed, versioned choices rather than arbitrary
code.

Mapping contract version 16 adds `RowInclusionPolicy` to each dataset with an
`all_rows` default. `matching_rows` contains one to eight distinct, stable
conditions joined by `all` or `any`. Each condition uses a stable source-column
key, a closed comparison operator, one supported scalar type, and a bounded
comparison value where required. `source_condition_matches` is the shared
typed comparison oracle. An unparseable typed source value is
cannot-evaluate, not a silent exclusion. Older readable contracts project to
`all_rows` without changing their stored layout.

Mapping contract version 15 adds `RelationshipValueSource`. Existing
relationships decode as `source`; `constant_existing` is limited to a
many2one that uses `target_catalog` resolution and `replace` semantics. Version
21 adds the same provider to many2many as a singleton list. Older mapping
versions reject that new shape while retaining their original hashes.
`ConstantBusinessReference` stores one to five ordered key components plus
the governed scope components. Each `ConstantReferenceComponent` contains a
bounded non-blank portable scalar and rejects the technical `id` field. A
constant relationship cannot carry source columns, an incoming dataset,
generated-record projection, inline value mappings, or another relationship
provider. Version-aware decoding keeps the v14 field layout closed and
unchanged.

`relationship_target_fields` is the provider-independent source of the
related-model key and scope field order. Semantic validation and Recipe
contract compilation use this helper so a constant key must satisfy the same
captured-model and governed-reference policy as a source-provided key.

Mapping contract version 14 adds the `concatenate` scalar provider and its
closed `ScalarConcatenation` configuration. It binds two to five distinct
stable source-column keys in order, a separator of at most 20 characters,
`skip_blank` or `block_row`, and per-part trimming. It is valid only for an
Odoo `char` or `text` target with canonical string output. The contract rejects
a concatenation that also carries a single source, literal, fallback,
conditional rules, inline value matches, reference lookup, or formula.

The concatenation provider cannot define a generated-dataset identity or a
relationship reference. `HierarchicalLookupRule` owns that separate Stage 1
meaning. For any generated hierarchy model, the mapping presenter recommends
the active generated dataset for its parent only when the captured schema has
exactly one compatible self-referential many2one. It recommends the same
generated dataset to a consumer only when that consumer has exactly one
compatible many2one. Both recommendations use generated complete-path keys and
do not widen scalar concatenation or assume category-specific field names.
The generated table's parent source option is labelled **(this generated
table)** in the browser so it remains distinguishable from the original source
table. That wording is presentation only; the saved relationship continues to
use the generated dataset identifier and complete-path business key.

`hierarchy_consumer_bindings` in
[`derived_entities.py`](../../../src/impodo/domain/workspace/derived_entities.py)
discovers consumers through either side of each saved exact join, including
pairwise chains and grouped joins. `derived_consumer_links` exposes these
consumers to suggestions and matching-order checks. `derived_dataset_links`
still returns exactly one link per lookup rule for generated-table evaluation
and portable Recipe identities. The effective combined dataset receives a
stable selected-path column even when its projections omit the source levels.
Generated display names avoid collisions with selected output fields.

The joined value reader scans only requested fields, join keys, and the raw
levels needed by a requested hierarchy path. It evaluates those levels with
the shared hierarchy policy inside the existing bounded connection scope.
Ordinary fields retain their snapshot text representation. Hierarchy choice
counts preserve the existing overflow sentinel. Materialized preparation
uses the combined row's physical lineage to recover the same raw levels and
keeps blank-policy findings. An unmatched optional input yields no reference,
whereas a matched blank row still applies its saved hierarchy policy. These
paths do not expand bounded preparation admission or row limits.

[`test_combined_hierarchy.py`](../../../tests/domain/workspace/test_combined_hierarchy.py)
checks source-independent discovery through pairwise chains and independent
combinations. The
[`workflow regression`](../../../tests/integration/web/test_combined_hierarchy.py)
checks all three input positions, omitted levels, matched blank and unmatched
rows, full-path identities, complete lineage, Recipe rebinding, comparison,
loading, reconciliation, and the authenticated page's connection counts.
[`capture_combined_hierarchy.py`](../../../scripts/capture_combined_hierarchy.py)
captures the saved combined-table relationship from an isolated current app
at 1440 by 1024.

For generated lists and hierarchies, `_mapping_dataset_views` supplies the
generated key and original-value columns from `DerivedDatasetLink`. The
identity template names these columns inside closed **Matching key or original
value?** disclosures. Source-row guidance recommends the generated key; Odoo
field guidance recommends the original value only for the generated table's
configured target-name field and model. Physical source tables keep their
existing guidance. These disclosures add no repository reads or Odoo calls.

For a generated list whose target-name identity still reads `canonical_key`,
the Odoo field's disclosure offers **Use original spelling**. The action selects
the generated display-name column in the editor; it does not silently migrate
saved mappings. **Save progress**, checking, and confirmation use the existing
mapping lifecycle. Source identity and the derived plan stay unchanged.
The [browser regression](../../../tests/e2e/test_generated_display_names.py)
checks saving and reopening this choice without rebuilding the list.

Version 14 retains the `conditional_rules` scalar provider introduced in
version 12. A `SelectionRuleSet` preserves author order, applies
first-match-wins semantics, and ends with either one captured Odoo technical
choice or an explicit unresolved-row block. Each rule combines one to eight
typed source conditions with `all` or `any`; the complete field is bounded to
20 rules and 20 distinct source columns. The contract rejects a conditional
provider that also carries a source, literal, fallback, inline value match,
reference lookup, or hidden formula.

`evaluate_scalar_mapping_value` is the shared row oracle for preview and
preparation. `CategoricalCoverageService` projects the union of every
referenced source column in one dataset scan. The columnar compiler emits
`CONDITIONAL_SELECTION`, and the Polars adapter evaluates ordered branches as
native expressions without a Python UDF. None of these paths calls Odoo or
queries a repository inside a source-row loop.

For date fields, the `excel_timestamp` input format validates a timezone-free
Excel timestamp and keeps its calendar date. The Python and native Polars
evaluators share patterns for ISO timestamps and month-first text with a
12-hour or 24-hour clock. The saved mapping carries the format in its scalar
transform policy. Invalid timestamps produce `SOURCE_TYPE_INVALID` during
preparation.

The same scalar oracle joins concatenation parts before the existing whole
value transformations. Null, empty, and whitespace-only parts are blank.
`skip_blank` removes them before inserting separators and returns null when all
parts are blank; `block_row` emits `SOURCE_CONCATENATION_PART_BLANK`. The
columnar compiler emits `CONCATENATE_SOURCE_COLUMNS`, and the Polars adapter
uses native string expressions with identical output-length and issue
semantics. Canonical lineage, browser labels, matching-review exports,
normalization review, and sparse impact evidence name every contributing
column. Recipe compilation stores logical source-column IDs in order and
application rebinds every ID without label-based guessing.

The browser renders captured Odoo choices independently from source values.
The rule form stores strict JSON under 64 KiB, preserves stable rule and
condition UUIDs, and reuses the dataset's one lazy source-option template
instead of expanding every source column once per field or condition. Saving a
rule creates a new mapping hash, so existing validation, impact, submission,
preparation, comparison, and execution evidence no longer satisfies the
current mapping.

The current mapping contract records a required-field disposition when no
value is sent: `odoo_default` means the target configuration must supply the
value, while `odoo_managed` is limited to captured computed, related, one2many,
or many2many fields. Both remain warning-bearing decisions that require review;
Impodo does not call arbitrary Odoo `default_get` logic while editing a mapping.

The same contract provides `odoo_pinned_update` and a sorted
`approved_write_fields` set. A pinned mapping requires an `OdooSourceBinding`
and retains the originating model. It has no source or target business
identity, create policy, field disposition, or relationship write. Every
non-validation scalar mapping requires a separate approval.

Each approved write requires a captured baseline and fail-closed Tier-1 field
metadata. The field must use a supported scalar type and must be stored,
writable, non-computed, non-related, non-translated, and
non-company-dependent. The mapping content hash binds the approvals. Numeric
Odoo IDs never enter the portable mapping or canonical rows.

### Refresh selection choices

The scalar value dialog exposes **Refresh languages from Odoo** for the
selection field named `lang`, and **Refresh Odoo choices** for other selection
fields. Empty captured lists no longer disable the matching entry point.
[`selection_choices.py`](../../../src/impodo/web/selection_choices.py) separates
bounded local preparation, one live field read and protected candidate storage.
Connector construction stays in `composition/target_readers.py`. Both local
and remote paths read the field's effective Odoo choices rather than a global
language catalogue. Field behavior and read identity must remain unchanged.

Each candidate is a bounded workspace report, referenced by its UUID and
SHA-256 digest. It binds schema, governance, source, draft version, workspace
revision and verified access. The domain
[`selection_choices.py`](../../../src/impodo/domain/workspace/selection_choices.py)
validates candidates and rebinds unchanged business keys. Mapping save and
check commands publish schema, governance and mapping through the same DuckDB
transaction, using
[`selection_choices.py`](../../../src/impodo/adapters/duckdb/selection_choices.py).
A failed write rolls all three back. Changed codes retire affected current
checks; an unchanged refresh retains semantic identities and the checked
revision. Candidates do not satisfy validation or execution by themselves.

`mapping-selection-choices.js` owns inline freshness and unavailable-choice
annotations. The editor preserves available selections and retains a removed
scalar choice as review context rather than substituting another code.
Accepting the dialog stages candidate references; **Save progress** or **Check
matches** publishes them with the submitted edits. No extra confirmation
dialog or automatic Odoo write is added.

Focused evidence lives in
[`test_selection_choice_refresh.py`](../../../tests/integration/web/test_selection_choice_refresh.py),
[`test_recipe_selection_refresh.py`](../../../tests/integration/web/test_recipe_selection_refresh.py)
and the authenticated
[`browser checks`](../../../tests/e2e/test_selection_choice_refresh.py).
The browser fixture can reproduce the 1440 by 1024 screenshot with
`IMPODO_LANGUAGE_REFRESH_SCREENSHOT=docs/images/user/11p-language-choice-refresh.png`.
It starts an authenticated isolated application with fictional data.
No running customer workspace is accessed.

A controlled fixture with mocked Odoo metadata measured the saved-choice read
at 164 ms with six physical opens and one schema check. Refresh measured 289 ms
with fourteen opens and three schema checks across its three bounded local
operations. Connection setup took 75 ms and 141 ms respectively; schema checks
took 6 ms and 18 ms. Both recorded zero lock retries. The regression ceiling
allows six source-projection opens and four for each candidate operation.
These measurements exclude live Odoo latency and do not establish a live
performance improvement.

### Match linked records

The combined **Match values** dialog submits `resolver_origin` and
`incoming_dataset_id` to the value-choices route. The local source operation
reads the selected table's saved source identity and row-inclusion policy.
[`value_match_choices.py`](../../../src/impodo/application/workspace/mapping/value_match_choices.py)
delegates per-choice classification to `classify_relationship_health`, so Odoo
precedence, duplicate detection, and payment-term case handling share the early
relationship check's rules. Flat extracted tables use the existing bounded
lookup producer and its authoritative Unicode grouping. The incoming lookup
key follows the same normalization as staging, including consumers in a joined
table. Scoped and hierarchical shapes remain explicitly unchecked in this
quick dialog and retain their complete relationship-check path.

[`Pure classification tests`](../../../tests/application/workspace/mapping/test_value_match_choices.py)
cover exact precedence, duplicate keys, case review, and generated lookup keys.

The route closes the local database operation before reading Odoo. The dialog
receives only ephemeral outcomes for its bounded source choices, rather than a
new persisted reference catalogue. The
[`origin controller`](../../../src/impodo/web/static/mapping-value-match-origins.js)
shows the matched choice, origin, and combined counts. It keeps incoming
matches usable when no Odoo choice exists and preserves unsaved overrides
through refresh and retry. Applying the dialog serializes only Odoo aliases or
explicit blank decisions; it preserves `target_then_dataset` and the incoming
dataset identity. Preparation and Final review remain authoritative.

[`Combined route tests`](../../../tests/integration/web/test_combined_value_match_choices.py)
exercise Odoo 19 and 20 with local and remote readers, extracted terms, saved
row exclusion, form saves, and workspace reopening. Their cold fixture permits
12 physical opens, eight schema checks, and 200 SQL statements, including the
single in-memory lookup producer. The tests assert that no local database owner
or running event loop reaches the Odoo reader. The
[`dialog regression`](../../../tests/e2e/mapping-value-match-origins.test.cjs)
executes the actual controllers against a DOM fixture, covering mixed and
all-incoming matches, missing and duplicate choices, saved aliases, reopening,
and refresh recovery without launching a browser.

Many2one and many2many relationships use one of three closed origins.
`dataset` resolves through one incoming dataset, `target_catalog` resolves
through existing-target business keys, and `target_then_dataset` checks the
target before it falls back to the incoming dataset. A one2many relationship
is represented through the child dataset's inverse many2one field; Impodo
never writes it as an independently owned list. Dynamic value matching reads
one effective source column and fetches target choices in batches. It persists
portable codes or business keys, never numeric Odoo IDs.

Mapping contract v18 adds `RelationshipMapping.blank_source_values` for explicit
blank decisions on optional, single-source-column Many2one fields. The form
encodes these as `{source_value, action: "leave_blank"}`; the unresolved
placeholder never creates such a decision. Saved record matches still use
`ValueMapping`, so no sentinel can collide with an Odoo business key. Captured
required fields, authored required flags, conflicting record matches, and
`ignore_source_null` reject blank decisions.

Categorical coverage counts these source values as handled. Relationship
simulation and supporting-value capture omit them from target-key requests.
Python preparation emits a null reference, and native program contract v7,
compiler v10 uses a native Polars expression before key normalization. Recipe
publication and application preserve the decisions, and Recipe review labels
them **Leave blank (no linked record)** without requiring a target choice.
Historic mapping versions retain their original field layout and hashes.

The browser compiler consumes the synthetic relationship columns produced by
the row transformer. That transformer applies intentional blanks to the
original source choice before expanding reviewed key and company components.
`compile_browser_mapping` therefore does not copy raw `blank_source_values`
into `RelationSpec`. Reapplying them after transformation would reject a
single-choice scoped mapping as multi-column and could discard a selected
target whose name equals an unrelated blank source label. Directly authored
profiles retain their own blank-source validation. The
[checked expectations projection tests](../../../tests/integration/web/test_scoped_blank_expectations.py)
cover opening this state for standard and custom models on both Odoo majors;
the scoped-value tests also compare Python, native preparation, persisted
projection, and local/remote comparison outcomes.

Mapping contract v20 uses the existing `required` and `required_on_create`
settings for every Many2one resolver origin. The Stage 3 **Must have a value**
checkbox requires a populated reference. **Required for new records** is
enforced when preflight classifies a record as a creation; captured Odoo
requiredness remains authoritative. A genuinely empty optional key produces
no reference even when an extraction rule normally sets blank rows aside.
Partially filled keys, malformed populated paths, and missing target matches
retain their checks. Hierarchy fallback values and incomplete-path rules
still apply. The comparison null policy remains independent of requiredness.

Current authoring and Recipes omit the obsolete `blank_source_action` control
introduced in v19. Exact v19 decoding and serialization remain available for
historical hashes. Upgrading a mapping discards that redundant action; old
Recipes rebind using their existing requiredness flags. Columnar compiler v12
omits it from new programs while preserving the v11 layout when reading
history. Browser evaluator v9 invalidates earlier prepared evidence without
rewriting it. This changes no DuckDB query or connection ownership.

[`test_lookup_blank_source.py`](../../../tests/domain/preparation/test_lookup_blank_source.py)
checks optional empty links, retained required checks, populated values, and
malformed paths. [`test_mapping_form_roundtrip.py`](../../../tests/integration/web/test_mapping_form_roundtrip.py)
checks that reopening and saving retains requiredness without an extra control.
[`test_optional_many2one.py`](../../../tests/domain/preparation/test_optional_many2one.py)
checks optional blanks, required blanks, create-only requiredness, and populated
missing references for all three resolver origins.

`CategoricalCoverageService` uses `LogicalSourceValues` for reviewed standalone
and grouped exact-join outputs. `JoinedMappingSourceValues` verifies the saved review,
rule hashes, and every participating immutable snapshot before reading. The
same projection supports source choices, categorical validation, and identity
key reads. Categorical scan contract v5 binds joined results to the effective
selection and all participating physical snapshot hashes. Uncovered explicit
matches remain blocking findings, and stale join evidence requires review.

An original physical table can also expose a generated hierarchy path beside
its frozen columns. The categorical reader sends requests containing that
virtual column to `JoinedMappingSourceValues`, rather than searching for it
inside the immutable snapshot. The adapter verifies the current hierarchy,
physical source and snapshot, then derives the path with the shared hierarchy
rules. One narrow, ordered scan retains duplicate source rows, their numbers,
and the snapshot text of ordinary fields. Missing paths remain blank. The
[consumer-value regressions](../../../tests/integration/artifacts/test_hierarchy_consumer_values.py)
cover row order, leading zeroes, blank paths, choice counts, stale rules and
changed bytes. The [workflow regressions](../../../tests/integration/web/test_hierarchy_identity_reads.py)
cover both majors and access modes, including a bad existing-record lookup
that must return mapping findings rather than a snapshot-verification error.

For an original hierarchy source with a confirmed company policy, the effective
table also exposes **Company from &lt;hierarchy name&gt;** using the generated
company column key. Its portable value is the company name confirmed in the
Stage 1 hierarchy policy. The operating company alone does not select this
field provider. `hierarchy_consumer_values` projects the path and company
separately; the reader returns either or both in the same ordered snapshot
scan. The
[consumer preparation regressions](../../../tests/integration/web/test_hierarchy_consumer_preparation.py)
cover both Odoo versions and access modes, corrected saved mappings, complete
input beyond the preview, and Recipe compilation.

`reviewed_exact_join_output` resolves a standalone join between frozen physical
tables into a one-step execution plan, or selects the requested dataset's
complete join group. It retains the original rules, dataset identities, and
review hashes. Source choices, relationship coverage, Rows to use, and
preparation share this resolution. Standalone joins retain their saved `LEFT`
or `INNER` semantics; grouped joins retain their existing left-deep contract.
Other mapped physical tables, independent join groups, and unrelated preparation
rules do not disable that reader. Categorical coverage qualifies each scanned
dataset separately and binds all physical snapshot identities whenever a join
is read. The adapter verifies the selected group's reviews and materializes only
its participating snapshots. A stale review in another group cannot be used for
this read or substitute for the selected group's evidence. The default
whole-workspace preparation qualifier keeps its separate admission limits.

The DuckDB reader projects only requested output columns and necessary join
keys, scanning each participant once into a narrow temporary table. It
aggregates dialog choices in SQL and returns at most the choice limit plus
one overflow value. Validation reads all needed categorical columns together
in logical row order. Each execution owns one 1 GB, two-thread connection;
the route releases its local operation before contacting Odoo. Original
snapshot columns keep their existing Polars reader. Unsupported derivation
shapes still report their capability limitation rather than claiming coverage.
Related model names and field names come from captured metadata and governed
business keys; this source reader has no model-specific branches.

Source-read failures distinguish `SOURCE_PREPARATION_REVIEW_STALE`,
`SOURCE_PREPARATION_EVIDENCE_INCOMPLETE`, and
`SOURCE_PREPARATION_UNSUPPORTED`. A stale review directs the operator to review
the combination again. An unavailable reader directs the operator to support.
The Match data mutation receipt preserves that failure code and retains the
saved working draft for recovery. Regression coverage is in
[`test_standalone_join_values.py`](../../../tests/integration/artifacts/test_standalone_join_values.py)
and [`test_standalone_join_mapping.py`](../../../tests/integration/web/test_standalone_join_mapping.py).

When a Recipe recreates a standalone join between physical tables,
`DerivedEntityWorkspaceService` reviews the fresh snapshots before publishing
the preparation plan. That review uses the existing 25,000-row pairwise
review limit and records fresh output and lineage hashes. Recipe reuse then
uses the same source reader and bounded preparation path as authoring; the
original workspace's review is never copied. The Odoo 19 and Odoo 20 reuse
journey is covered by
[`test_joined_recipe_preparation.py`](../../../tests/integration/web/test_joined_recipe_preparation.py).

Relational components inside `target_identity` and `target_scope` use the same
three origins. The guided identity form stores `identity_origin_*`,
`identity_dataset_*`, and `identity_resolver_key_*`; an omitted origin retains
the compatibility default `target_catalog`. The identity view offers source
tables whose currently selected target model matches the captured many2one
relation. For a self-referencing scope, this includes the current table,
labelled **(this table)** for supplied data and **(this generated table)** for
a generated hierarchy. Linked-field cards also offer the current table for
self-referencing many2one fields. Semantic validation remains authoritative
when a forged or stale form names another table.

Optional many2one fields in `target_scope` can use `optional_scope_null` with
an explicit `blank_source_column_key`. The **When the source is blank** control
saves that decision through `identity_blank_source_*`. Metadata must declare
the field optional, and the absence column must be connected to the component.
Required fields and ordinary record identifiers retain rejection semantics.
Hierarchy root policies remain separate.

The selected absence column alone determines whether the complete relationship
is empty. This permits a blank lot number alongside a populated product or
company lookup scope. Populated references still require complete, unique
related keys. Stage 3 groups exact empty-field queries separately from dotted
related-key queries; it never drops an empty field from the matching domain.
The existing shared source projection is reused, and lookups remain batched.

Mapping v26, compiled plan v5/compiler v6, native program v9/compiler v15, and
mapping Recipe v5 bind the decision. Recipe publication converts the absence
column to a logical ID and application rebinds it to the new source columns.
Python and native preparation preserve source values and emit the same empty
scope. Final review and execution retain that scope in the business identity.
Coverage includes both Odoo majors and local/remote fixtures in
[`test_optional_linked_scope.py`](../../../tests/application/workspace/mapping/test_optional_linked_scope.py),
native/oracle parity and Recipe rebinding in
[`test_optional_linked_scope.py`](../../../tests/integration/columnar/test_optional_linked_scope.py),
and form save/render recovery in
[`test_optional_linked_scope.py`](../../../tests/integration/web/test_optional_linked_scope.py).
An unrelated document/approver model uses the same contract in
[`test_optional_reference_generality.py`](../../../tests/integration/columnar/test_optional_reference_generality.py).

For an incoming relational component, its selected child source columns are
the reference tuple and the referenced dataset's
`source_identity_column_keys` are the lookup tuple. Their arity must match.
When a submitted compound relationship uses the same unique source-column
names as the referenced identity, `_ordered_incoming_relationship_sources`
stores the child columns in referenced-identity order. It preserves the
submitted order when the names are absent, duplicated, or not the same set, so
Impodo does not guess a correspondence and the existing resolver validation
remains authoritative.
The browser compiler copies the referenced source identity into
`ResolveSpec.target_source_fields`; it never guesses by column label. Dataset
order in the source selection is irrelevant: identity and scope dependencies
are hard edges, preflight resolves the parent recursively, and the execution
snapshot schedules a created parent before every dependent child. Missing,
ambiguous, or blocked parents continue to fail closed. This behavior does not
authorize partial loading of otherwise valid rows.

Mapping contract version 17 introduced `explicit_scope_null` for an optional
self-parent scope on a root row. `mapping_forms.py` now derives this policy
from captured optional many2one metadata and an explicitly selected
incoming-table resolver back to the same dataset. Supplied parent/child
tables therefore receive the same root handling as generated hierarchies,
without requiring a `DerivedDatasetLink`. Every source component must be
blank to form a root; `0` remains a populated key unless explicitly configured.
Required parents, target
lookups, other-table lookups, and ordinary identity components retain
`reject`. The existing mapping contract, compiler and Recipe portability
rules remain unchanged.

Mapping contract v22 adds the explicit `zero_as_scope_null` policy for one
source column in an optional incoming self-parent scope. The identity form
saves **A parent value of 0 means no parent**; its browser compiler, Python
evaluator, native Polars expression, Recipe publication/application, metadata
checks and parent-domain planner preserve that policy. The source snapshot
stays immutable; a new checked mapping and preparation replace current
derived evidence through the normal lifecycle. Existing v21 and earlier
mappings retain their original zero and blank meanings.

Mapping contract v23 carries blank create fallbacks from **Match values** into
the checked mapping and any published Recipe. The value-choices route counts
blank cells in the saved row scope while retaining the populated choices. The
explicit default check reuses the existing read-only, target-bound default
capture for Odoo 19 and 20. The execution planner adds a bounded lookup for a
selected existing fallback through
[`blank_create_reference`](../../../src/impodo/domain/preparation/create_relationships.py).
Preflight decides whether a row creates a record before it applies the fallback.
The execution snapshot either writes the reviewed relationship or omits the
field so Odoo can use its verified default. The
[Stage 3 regression](../../../tests/integration/web/test_blank_create_relationships.py)
checks saving and reopening the decision. The
[preflight and execution regression](../../../tests/domain/preparation/test_blank_create_relationships.py)
checks the saved rule for creates, updates, and Recipe rebinding.

[`incoming_parent_coverage.py`](../../../src/impodo/application/workspace/mapping/incoming_parent_coverage.py)
checks physical incoming scope references during mapping validation. It uses
one narrow projection per participating table, applies each table's row
inclusion rule, and reports `MAPPING_INCOMING_PARENT_MISSING` against the
actual parent field. Blank roots and explicitly declared zero roots are
excluded from the missing-key test. Odoo resolution, generated keys,
ambiguity and dependency cycles retain their runtime owners. The
[root-feedback regressions](../../../tests/integration/web/test_parent_root_feedback.py)
cover both Odoo majors and local/remote targets, source-hash preservation,
and the all-set-aside review. That review automatically opens saved causes
and does not offer zero-row approval; its GET owns one `run_page_read` scope.

The [same-table route regressions](../../../tests/integration/web/test_same_table_hierarchy.py)
cover physical `RecId`, `ParentCategory`, and `Name` columns for Odoo 19 and
20 with local and remote targets. The existing supplied hierarchy workflow
and Recipe fixtures author their parent scope through the browser form
translator before verifying matching, parent-first loading and readback.
The [browser regressions](../../../tests/e2e/test_same_table_hierarchy.py)
save and reopen the same-table selection for both majors. Set
`IMPODO_SAME_TABLE_HIERARCHY_SCREENSHOT=docs/images/user/10c-supplied-category-parent.png`
and run that browser module with Playwright to reproduce the fictional
1440 by 1024 capture. The editor adds no repository reads; route tests retain
the existing eight-connection and two-schema-check ceilings.

A `constant_existing` many2many produces a singleton tuple of target
`LogicalReference` values through the existing Python list-preparation path.
Shared keys are batched by the target-read planner, including when thousands
of owner rows use the same company. The existing native many2one path is
unchanged.

A `constant_existing` many2one produces the same target `LogicalReference`
for every applicable owner row. The row evaluator uses the stored values
directly, while the columnar compiler emits native literal expressions; the
Polars path does not use a Python row function. The record planner deduplicates
the repeated reference before target reads, so 10,000 owner rows with the same
key produce one distinct target request. The relationship creates no incoming
dataset dependency edge.

Recipe publication stores the relationship provider, related model, matching
rule, and ordered key and scope values. Recipe application needs no source
binding for that relationship and resolves the portable values against the
new workspace's Odoo evidence. A changed, missing, or newly ambiguous target
record follows the saved missing or ambiguous policy; it cannot inherit an ID
from the authoring target.

The matching review workbook labels this provider **Same existing Odoo record
for every row** and displays its portable key components without source
attribution. Prepared lineage follows the same rule meaning rather than
inventing a source column.

The `target_then_dataset` resolver retains both the reviewed Odoo key and the
original incoming key. Exact `ValueMapping` entries affect only the Odoo
lookup key. The source preparation path does not rewrite the incoming key, so
an unmatched value can still resolve to the intended incoming row. When the
target lookup returns one exact record, preflight gives that Odoo identity
precedence and classifies the corresponding incoming row as `UNCHANGED` with
no field differences. This precedence is a reference decision, not authority
to update the existing Odoo record.

String identity remains case-sensitive. The bounded record plan captures
case-insensitive candidates with `=ilike`. For target-first payment term
references, a unique case-insensitive candidate wins when there is no exact
match. Preflight records the exact Odoo business key and opaque target binding
for execution. Several candidates remain ambiguous and block incoming fallback.
For other models, a unique case-only candidate still requires review.
`TargetCatalog` caches exact and case-folded field indexes, and the read
planner batches distinct keys.

Execution preserves the reviewed split. A `RESOLVED_TARGET` outcome becomes a
portable `BusinessReference`. A `RESOLVED_INCOMING` outcome becomes an
incoming `LogicalReference`, which keeps the dataset dependency needed to
create and link the missing related record.

Mapping contract version 13 optionally freezes a
`dataset_projection_field` on `target_then_dataset`. It is valid only when the
selected incoming dataset targets a different captured model and that model
exposes a read-only many2one to the relationship target model. Compilation
carries the field into the incoming `ResolveSpec`; execution snapshot version
7 then binds it to the exact relationship intent. Numeric generated IDs remain
runtime journal receipts and never enter the reusable mapping or prepared
canonical rows.

`extract_dataset_dependency_edges` gives browser mappings and compiled
profiles one incoming-dependency meaning. Target identity and scope edges are
hard. A relationship edge is hard when the compiled contract or captured Odoo
schema requires it during create; other incoming relationship edges are
deferrable. Validation retains self-references for row-level analysis and
rejects hard cycles that cross datasets. A required Odoo field is a target
constraint, so the browser form and final browser compiler preserve it even
when an older mapping did not set `required_on_create` explicitly.

The relationship validator and Recipe compiler share the reviewed Odoo 19
standard-reference registry. A resolver that exactly uses a registered key may
compile its narrow field contract without widening the primary schema scope.
The compiler rejects mixed, unregistered, writable, version-mismatched, or
metadata-mismatched reference use instead of guessing a contract.

Mapping validation contract version 3 binds the current reference-policy hash.
Supporting lookups bind the same hash to the lookup key and snapshot.
Impodo rejects retired evidence formats.

Cleanup is stored exclusively as ordered `text_steps`. Retired scalar
search/replacement fields are rejected rather than
silently converted or dropped. Quick matching remains bounded to 500 source
choices and 2,000 target records; composite or scoped identities use the normal
governed relationship workflow.

The recoverable working draft is deliberately non-authoritative. Semantic
validation creates immutable issues and coverage. Submission then binds the
exact valid revision to the source and schema evidence, semantic-validation
warning acknowledgement, and actor. The optional impact preview does not
authorize submission. Relationship health is an early aggregate check bound to
the saved draft and current read identity. Preparation and Final review remain
authoritative for complete row-level uniqueness and relationship resolution;
the authoring result cannot authorize a load.

Formula authoring issues use the stable `MAPPING_FORMULA_INVALID` code and
carry severity, correction, optional one-based character position, dataset,
target field, and portable mapping path. They do not contain formula text or
source values. Saving a malformed formula increments the recoverable working
draft and returns **Saved — needs attention**; it does not create valid
semantic evidence. A direct **Check matches** request still creates an invalid
validation result for the malformed formula.

## Code references

| Role | Code |
| --- | --- |
| Mapping lifecycle | [`MappingWorkspaceService`](../../../src/impodo/application/workspace/mapping/service.py) |
| Saved field-effect summaries, freshness, and exact field links | [Request tests](../../../tests/integration/web/test_field_effects.py) and [browser qualification](../../../tests/e2e/test_field_effects.py) |
| Local Stage 3 ordering recommendation | [`MatchingOrderService`](../../../src/impodo/application/workspace/mapping/order_service.py) |
| Aggregate identity-health browser projection | [`identity_health.py`](../../../src/impodo/web/presenters/identity_health.py) |
| Aggregate relationship-health domain | [`relationship_health.py`](../../../src/impodo/domain/relationship_health.py) |
| Aggregate relationship-health browser projection | [`relationship_health.py`](../../../src/impodo/web/presenters/relationship_health.py) |
| Stage 3 issue-count classification | [`health_issues.py`](../../../src/impodo/application/workspace/mapping/health_issues.py) |
| Shared Stage 3 issue projection | [`matching_health_issues.py`](../../../src/impodo/web/presenters/matching_health_issues.py) |
| Matching-order preference contract | [`MatchingOrderPreference`](../../../src/impodo/domain/matching_order.py) |
| Matching-order preference persistence | [`MatchingOrderRepository`](../../../src/impodo/adapters/duckdb/matching_order_repository.py) |
| Matching-order check schema | [`workspace_engine.py`](../../../src/impodo/adapters/duckdb/schema/workspace_engine.py) |
| Protected unresolved-identity page | [`identity_choice_review.html`](../../../src/impodo/web/templates/mapping/identity_choice_review.html) |
| Protected unresolved-identity browser evidence | [`test_identity_choice_review.py`](../../../tests/integration/web/test_identity_choice_review.py) |
| Protected duplicate publication and paging | [`identity_group_review.py`](../../../src/impodo/application/workspace/mapping/identity_group_review.py), [`test_identity_group_publication.py`](../../../tests/integration/duckdb/test_identity_group_publication.py), and [`test_identity_group_review.py`](../../../tests/integration/web/test_identity_group_review.py) |
| Protected relationship-choice contract, publication, and paging | [`relationship_review.py`](../../../src/impodo/domain/relationship_review.py), [`relationship_choice_review.py`](../../../src/impodo/application/workspace/mapping/relationship_choice_review.py), the [DuckDB index](../../../src/impodo/adapters/duckdb/relationship_choice_review.py), and the [review template](../../../src/impodo/web/templates/mapping/relationship_choice_review.html) |
| Required values, cross-table coverage, and exact correction links | [`required_values.py`](../../../src/impodo/application/workspace/mapping/required_values.py), [`required_values_query.py`](../../../src/impodo/application/workspace/mapping/required_values_query.py), [`required_values_view`](../../../src/impodo/web/presenters/required_values.py), and the [checklist template](../../../src/impodo/web/templates/mapping/required_values.html) |
| Required-value behavior, query boundaries, defaults, and browser evidence | [`test_required_values.py`](../../../tests/application/workspace/mapping/test_required_values.py), [route tests](../../../tests/integration/web/test_required_values.py), and [browser qualification](../../../tests/e2e/test_required_values.py) |
| Mapping contracts | [`contracts.py`](../../../src/impodo/domain/mapping/contracts.py) |
| Constant relationship validation | [`relationships.py`](../../../src/impodo/domain/mapping/validation/relationships.py) |
| Mapping mutation receipts and conflicts | [`mutations.py`](../../../src/impodo/domain/mapping/mutations.py) |
| Mapping draft, revision, submission, and receipt persistence | [`mapping_repository.py`](../../../src/impodo/adapters/duckdb/mapping_repository.py) |
| Semantic validator | [`validator.py`](../../../src/impodo/domain/mapping/validation/validator.py) |
| Governed-reference policy | [`reference_keys.py`](../../../src/impodo/domain/workspace/reference_keys.py) |
| Shared scalar, concatenation, and conditional-rule evaluator | [`scalar_values.py`](../../../src/impodo/domain/mapping/scalar_values.py) |
| Shared dataset row-inclusion evaluator | [`row_inclusion.py`](../../../src/impodo/domain/mapping/row_inclusion.py) |
| Row-inclusion review contracts | [`row_inclusion_review.py`](../../../src/impodo/domain/mapping/row_inclusion_review.py) |
| Row-inclusion check and confirmation use case | [`RowInclusionReviewService`](../../../src/impodo/application/workspace/mapping/row_inclusion_review.py) |
| Protected row-review persistence and paging | [`RowInclusionReviewRepository`](../../../src/impodo/adapters/duckdb/row_inclusion_review_repository.py) |
| Guided rows-to-use controls | [`_row_inclusion.html`](../../../src/impodo/web/templates/mapping/_row_inclusion.html) and [`mapping-row-inclusion.js`](../../../src/impodo/web/static/mapping-row-inclusion.js) |
| Checked-row review page | [`row_inclusion_review.html`](../../../src/impodo/web/templates/mapping/row_inclusion_review.html) |
| Categorical source-domain scan | [`CategoricalCoverageService`](../../../src/impodo/application/workspace/mapping/categorical_coverage.py) |
| Logical source-value read contract | [`LogicalSourceValues`](../../../src/impodo/application/workspace/mapping/logical_source_values.py) |
| Reviewed joined mapping values | [`JoinedMappingSourceValues`](../../../src/impodo/adapters/duckdb/mapping_source_values.py) |
| Narrow joined projection and SQL choice counts | [`DuckDbGroupedExactJoinSource`](../../../src/impodo/adapters/duckdb/grouped_exact_join_source.py) |
| Joined value and scale qualification | [`test_joined_mapping_values.py`](../../../tests/integration/artifacts/test_joined_mapping_values.py) |
| Generic joined Many2one route qualification | [`test_joined_value_matching.py`](../../../tests/integration/web/test_joined_value_matching.py) |
| Joined Many2one preparation and Recipe reuse | [`test_joined_recipe_preparation.py`](../../../tests/integration/web/test_joined_recipe_preparation.py) |
| Explicit blank contract and required-field guards | [`test_relationship_blank_values.py`](../../../tests/domain/mapping/test_relationship_blank_values.py) |
| Blank decisions in live matching and Recipe review | [`test_blank_relationship_choices.py`](../../../tests/application/workspace/mapping/test_blank_relationship_choices.py) |
| Blank choices, reopening, and browser save | [`test_many2one_blank_match.py`](../../../tests/e2e/test_many2one_blank_match.py) |
| Current blank-choice screenshot | [`capture_many2one_blank_match.py`](../../../scripts/capture_many2one_blank_match.py) |
| Native scalar-provider compiler | [`columnar_transformation.py`](../../../src/impodo/domain/compiler/columnar_transformation.py) |
| Row relationship preparation | [`source.py`](../../../src/impodo/domain/preparation/source.py) |
| Rule-impact service | [`TransformationImpactService`](../../../src/impodo/application/workspace/mapping/transformation_impact.py) |
| Rule-impact facts and fingerprints | [`transformation_impact.py`](../../../src/impodo/domain/staging/transformation_impact.py) |
| Native rule-impact summary | [`polars_transformation.py`](../../../src/impodo/adapters/polars_transformation.py) |
| Guided scalar form parsing | [`mapping_forms.py`](../../../src/impodo/web/presenters/mapping_forms.py) |
| Guided relationship controls | [`_relationship_catalog.html`](../../../src/impodo/web/templates/mapping/_relationship_catalog.html) and [`mapping-editor.js`](../../../src/impodo/web/static/mapping-editor.js) |
| Guided scalar controls | [`_scalar_catalog.html`](../../../src/impodo/web/templates/mapping/_scalar_catalog.html) and [`mapping-value-rules.js`](../../../src/impodo/web/static/mapping-value-rules.js) |
| Rule-impact persistence and acknowledgements | [`TransformationImpactRepository`](../../../src/impodo/adapters/duckdb/transformation_impact_repository.py) |
| Matching review workbook | [`mapping_review.py`](../../../src/impodo/adapters/artifacts/mapping_review.py) |
| Optional Recipe compilation | [`RecipeCompiler`](../../../src/impodo/application/recipe_compilation_service.py) |
| Recipe relationship rebinding | [`recipe_application_compilation.py`](../../../src/impodo/application/recipe_application_compilation.py) |
| Browser routes | [`mapping.py`](../../../src/impodo/web/routers/mapping.py) |
| Catalogue projection cache and newest-generation scheduler | [`mapping_catalog_runtime.py`](../../../src/impodo/web/mapping_catalog_runtime.py) |
| Browser catalogue search generations | [`mapping-catalogs.js`](../../../src/impodo/web/static/mapping-catalogs.js) |
| Browser save timeout, receipt read-back, and recovery state | [`mapping-save-recovery.js`](../../../src/impodo/web/static/mapping-save-recovery.js) |
| Mapping view and timing phases | [`mapping_view.py`](../../../src/impodo/web/presenters/mapping_view.py) |
| Mapping timing, local request evidence, and redacted bundle creation | [`diagnostics.py`](../../../src/impodo/web/diagnostics.py) |
| Authenticated health and diagnostic-bundle routes | [`lifecycle.py`](../../../src/impodo/web/routers/lifecycle.py) |
| Same-port server process supervision | [`server_supervisor.py`](../../../src/impodo/web/server_supervisor.py) |
| Browser heartbeat and disconnected state | [`server-recovery.js`](../../../src/impodo/web/static/server-recovery.js) |
| Authenticated recovery-state screenshot capture | [`capture_match_data_recovery_screenshots.py`](../../../scripts/capture_match_data_recovery_screenshots.py) |
| Authenticated hierarchy-tutorial screenshot capture | [`capture_hierarchy_tutorial_screenshots.py`](../../../scripts/capture_hierarchy_tutorial_screenshots.py) |
| Safe-formula parser | [`value_rules.py`](../../../src/impodo/domain/recipe/value_rules.py) |
| Formula authoring issue projection | [`mapping_formula_authoring.py`](../../../src/impodo/web/mapping_formula_authoring.py) |
| Browser-to-runtime mapping compiler | [`browser_mapping_compiler.py`](../../../src/impodo/domain/compiler/browser_mapping_compiler.py) |
| Canonical relationship dependencies | [`relationship_dependencies.py`](../../../src/impodo/domain/relationship_dependencies.py) |
| Shared dataset component ordering and typed recommendation facts | [`matching_order.py`](../../../src/impodo/domain/matching_order.py) |
| Recommended-order browser queue | [`_matching_order.html`](../../../src/impodo/web/templates/mapping/_matching_order.html), [`mapping-order.js`](../../../src/impodo/web/static/mapping-order.js), and [`mapping.css`](../../../src/impodo/web/static/mapping.css) |
| Matching-order and relationship-health domain, service, persistence, issue-projection, and browser tests | [`test_matching_order.py`](../../../tests/domain/test_matching_order.py), [`test_relationship_health.py`](../../../tests/domain/test_relationship_health.py), [`test_order_service.py`](../../../tests/application/workspace/mapping/test_order_service.py), [`test_matching_order_live_check.py`](../../../tests/application/workspace/mapping/test_matching_order_live_check.py), [`test_matching_health_issues.py`](../../../tests/application/workspace/mapping/test_matching_health_issues.py), [`test_matching_order_repository.py`](../../../tests/integration/duckdb/test_matching_order_repository.py), [`test_identity_health_presenter.py`](../../../tests/integration/web/test_identity_health_presenter.py), [`test_relationship_health_presenter.py`](../../../tests/integration/web/test_relationship_health_presenter.py), [`test_matching_health_issues_presenter.py`](../../../tests/integration/web/test_matching_health_issues_presenter.py), [`test_forward_upgrades.py`](../../../tests/integration/duckdb/test_forward_upgrades.py), and [`test_mapping_workflow.py`](../../../tests/integration/web/test_mapping_workflow.py) |
| Batched Odoo read planning | [`planner.py`](../../../src/impodo/domain/execution/planner.py) |
| Target-first resolution and classification | [`preflight.py`](../../../src/impodo/domain/preparation/preflight.py) |
| Governed keys and nested company scope for incoming links | [`incoming_references.py`](../../../src/impodo/domain/preparation/incoming_references.py) |
| Reviewed execution hand-off | [`execution_snapshot.py`](../../../src/impodo/domain/execution_snapshot.py) |

## Evidence and state

The working draft is recoverable but non-authoritative. `MappingRevision`
stores immutable portable meaning. `MappingValidationResult` binds validation
to the revision. `MappingSubmission` binds the current actor decision to the
exact mapping content, source selection, schema, and semantic warning review.
`TransformationImpactSnapshot` remains separate, optional, read-only evidence.
The matching review workbook is also a projection rather than a new decision
source. It cannot change the validation status, acknowledge a warning, confirm
the mapping, or qualify prepared data. The Stage 5 workbook remains a separate
artifact derived from prepared rows and fresh target-comparison evidence.
`MappingMutationReceipt` is operational recovery evidence rather than mapping
approval. It proves whether one browser command committed and identifies the
resulting draft/revision content; it cannot make a draft valid or submitted.
`MatchingOrderPreference` is versioned presentation state, not mapping or
approval evidence. Its source-selection hash supports deterministic display
reconciliation only. Its dataset order is excluded from mapping and Recipe
JSON and from every preparation, preflight, compiled-plan, and execution hash.
`RowInclusionReviewSnapshot` is protected, immutable checked evidence rather
than mapping meaning. Its current pointer is useful only when the complete
review identity matches current inputs. `RowInclusionReviewConfirmation`
approves that snapshot; it does not alter the accepted Data version or permit
an invalid mapping. The initial workspace-engine schema creates the review rows,
current pointer, and confirmation tables through a forward-only migration.

## Completion and navigation

Navigation marks Match data complete only when the current revision has a
submission with the same mapping ID and content hash. A draft or validation
without matching submission does not unlock Prepare data.

After successful confirmation redirects to Prepare data, the mapping route
sets a session marker containing the workspace ID and submitted content hash.
The preparation route checks that marker against the already-read submission
and consumes it after rendering. Ordinary visits, refreshes, rejected commands,
replayed mutation receipts, and another workspace cannot trigger the effect.
Recipe confirmations that still require review do not set the marker.

The preparation page owns
[`match-celebration.js`](../../../src/impodo/web/static/match-celebration.js),
[`match-celebration.css`](../../../src/impodo/web/static/match-celebration.css),
and [`_match_celebration.html`](../../../src/impodo/web/templates/_match_celebration.html).
They show **Good Job Hugo!**, falling confetti, and three soft colour pulses
for five seconds. Continue or Escape dismisses the effect, and reduced-motion
preferences replace animation with a still banner. Leaving or hiding the page
removes it. Preparation still requires its existing explicit action. The marker
and effect add no database access, remote requests, or changes to evidence.
[`test_match_celebration.py`](../../../tests/integration/web/test_match_celebration.py)
covers confirmation, one-time display, receipt replay, workspace isolation,
and the unchanged database budgets for the affected requests.

## Invalidation and recovery

Source or schema changes invalidate the current mapping boundary. Editing a
submitted mapping creates new work; it never rewrites the old revision.
Saving, moving, or resetting a matching-order preference invalidates nothing;
the repository changes only its preference singleton and adds an audit event.
Source changes reconcile the visible preference lazily and continue to follow
the existing semantic invalidation rules without adding another invalidation.
Configured text steps and conditional Selection rules can produce current
optional effect evidence. A cleanup step with no effect or a Selection rule
with zero matches or overlapping priority remains visible in that preview, but
it does not block submission. Stage 4 still requires current prepared evidence
and review before the workflow can continue.

Form parsers must reject unexpected fields and stale versions. Preserve the
working draft when validation fails so the data manager can correct it. A
stale submitted version must return structured HTTP 409 and must not be
replaced with the current version in the retained browser form. A browser
timeout must use receipt read-back; mutation requests are never retried
automatically.
Whenever confirmation is unavailable, the page must show every current blocker
outside paged or filtered field lists and link directly to a recovery action.
The same checked blockers remain exportable through the matching review
workbook. Saving any different working draft makes the prior download
ineligible even when its workbook file still exists as historical evidence.

## Operational diagnostics and responsiveness

The production launcher writes privacy-safe operational evidence to the
`diagnostics` directory beside the protected Project database root. It applies
the same private filesystem policy to that directory before opening the log.
The active `impodo.jsonl` file rotates at 2 MiB and retains five bounded backup
files.

Every request receives an `X-Impodo-Request-ID` response header. Its terminal
record contains only the request identity, HTTP method, registered route
template, status, duration, slow-request flag, exception class when present,
and the current working-draft version when the mapping route exposes one.
Matching commands also expose their validated operation UUID as
`mapping_operation_id`. This is the **Support reference** shown by the editor,
so it can be correlated with the request and protected mutation receipt.
The exported bundle retains that UUID and rejects malformed values. The
recorder does not accept raw URLs, query strings, headers, bodies, source
values, formulas, credentials, CSRF tokens, or launch tokens.

Handled supporting-plan failures retain `SUPPORTING_PLAN_INCOMPLETE` instead
of collapsing into `MAPPING_INPUT_INVALID`. The domain's
`SupportingPlanIncompleteError` carries the qualified Odoo major and metadata
for each issue. The mapping route attaches that projection to request state
before returning its validation response. The terminal request record includes
the closed mapping action and a `validation_failure` object with at most 20
issues, the total issue count, and an explicit truncation flag. Each issue can
identify its technical source model, field, related model, field type, trigger,
requiredness, mapping use, saved choice, and candidate count. Browser guidance
names the affected relationship; diagnostic output omits its display labels
and arbitrary exception text.

Handled supporting-review failures also retain their closed problem code, such
as `STALE` or `MAPPING_CONFLICT`, without exporting exception text. Mapping
conflicts include up to 20 technical model and field identifiers with the saved
source action, total count and truncation flag. Dataset identities, display
labels and entered values remain outside the diagnostic schema. Access refresh
records include the triggering action, changed input categories, qualified Odoo
major, previous and resulting review versions, choice count and recovery outcome.
[`supporting_access_diagnostics.py`](../../../src/impodo/web/supporting_access_diagnostics.py)
compares loaded metadata and exports only
allowlisted codes such as `CREDENTIAL_VERSION`, `COMPANY_CONTEXT`, `CHECKING_USER`,
`PERMISSIONS` and `FIELDS`. It records no credential, company, user or field values.
Both recording and export sanitize the payload. A successful revalidation is
reported only by the application operation that actually published it.

The [application regressions](../../../tests/application/workspace/test_supporting_access_revalidation.py)
cover unchanged choices and rejected drift. The
[HTTP recovery regressions](../../../tests/integration/web/test_supporting_access_revalidation.py)
exercise both majors, local and remote access, and both refresh entry actions.
The [access diagnostic regressions](../../../tests/integration/web/test_supporting_access_diagnostics.py)
verify closed reason codes, privacy and retention after health traffic.

[`web/supporting_diagnostics.py`](../../../src/impodo/web/supporting_diagnostics.py)
validates the same bounded schema when the
request is recorded and again when the bundle is exported. Unknown fields and
decision codes are discarded. Constructing the failure projection uses only
already-loaded metadata and adds no database or Odoo read.
The [diagnostic export tests](../../../tests/integration/web/test_supporting_diagnostics.py)
cover nested sanitization, bounds, and retention. The
[mapping browser tests](../../../tests/integration/web/test_supporting_mapping_intent.py)
cover the handled HTTP 422 path, support-reference correlation, and draft
preservation.

Supporting validation keeps the owning source table on each parent provider,
so two tables using the same Odoo model retain their separate lookup rules.
An invalid explicit provider directs the operator to **Match data** for the
named field. The [hierarchical supporting-review tests](../../../tests/integration/web/test_hierarchical_supporting_review.py)
verify that authoring and preparation consume the same saved review without
rewriting it or opening an Odoo connection.

The complete synchronous mapping-page build runs in the bounded thread pool,
not on the asynchronous event loop. It reports thread-pool queue wait,
workspace-read, view-build, template-render, and total durations through
`Server-Timing`. The field-catalogue fragment also reports projection time. A
lightweight loop monitor records a bounded event when other synchronous work
delays the application event loop beyond the slow-request threshold.

`mapping-catalogs.js` gives each open editor a random identity and gives each
scalar or relationship search a monotonically increasing generation. New
input aborts the older browser request immediately. The route accepts only a
valid identity and positive bounded generation. It returns HTTP 204 for a
generation that became obsolete before or during projection, so an old result
cannot replace the current field list.

`MappingCatalogSearchCoordinator` keeps generation authority separate per
actor, workspace, editor, and catalogue. It also admits only one catalogue
projection at a time per actor and workspace. This workspace gate prevents
parallel DuckDB attachment work while a newer generation for the same editor
can supersede older waiting work. The bounded coordinator retains at most 256
editor and workspace entries. If every slot is actively serving a different
editor, the route returns HTTP 503 with a one-second retry hint.

An uncontended search checks workspace access, applies the journey policy and
reads the catalogue on the same worker. When another search holds the turn,
the waiter releases its database connections, then checks preparation activity
again before rendering. An obsolete generation skips the catalogue read.

Diagnostic exports label field searches and recognized mapping and workspace
submissions with a fixed `request_action` derived from the registered route
and HTTP method. The `mapping_action` still distinguishes Save progress from
Check matches on the shared submit route. These labels also appear on retained
slow requests and failures.

`MappingCatalogProjectionCache` stores at most 64 search-neutral projections.
Its key binds the source-selection hash, schema and governance hashes, physical
selection, derived plan, source catalogues, active dataset, selected Odoo
models, and working-draft or revision identity. Search and pagination filter
this cached field index; they do not rebuild the complete mapping view. The
fragment's `X-Impodo-Catalog-Projection` header reports `hit` or `miss` for
qualification.
The cache is operational only and creates no mapping evidence.

`GET /health` requires the launch-token session and returns only the fixed
healthy status. The signed browser cookie has no fixed maximum age because the
per-launch signing secret already limits it to the current launcher lifetime.
The supervisor retains that secret across its one server-child restart, while
a new launcher creates a new secret and rejects the earlier cookie.

`server-recovery.js` starts a same-origin, no-store health request every four
seconds and gives each request a four-second timeout. A known action still in
progress after 20 seconds produces **Impodo is still working** once per action.
The notice disappears after two seconds. **Got it** dismisses it sooner. The
script shows **Connection to Impodo was interrupted** after at least 45 seconds
without a server response and a recent failed or timed-out connection check.
It then dispatches `impodo:server-disconnected`, which
clears shared single-submit state and makes an in-flight Match data action show
an unknown outcome beside its action buttons. It never repeats the mutation. A
successful later health check shows **Impodo is responding again** and
dispatches `impodo:server-reconnected`. **Check connection** requests an
immediate health check without repeating the action.

An HTTP 401 proves that the server answered but the browser session is no
longer valid. The script immediately shows **This Impodo session has ended**,
stops futile health retries, and dispatches `impodo:session-ended` instead of
claiming that the server is unavailable. Shared forms and the Match data editor
clear their busy state without repeating an action. The older page keeps its
unsaved browser values so the operator can copy them to the most recently
opened Impodo tab.

The launcher retains the chosen loopback port and the session-signing secret,
but the FastAPI and Uvicorn application runs in a spawned child process. A
normal child exit ends supervision. After the first non-zero exit, the parent
binds a fresh exclusive listener to the same port and starts one replacement
child. A fresh socket is required on Windows because an asyncio listener that
was associated with the first child's I/O completion port cannot be reused by
the second process. If the port cannot be acquired safely, or if the
replacement child also exits unexpectedly, the restart circuit opens and no
further automatic restart occurs. Lifecycle records contain the child process
identifier, port, exit code, and restart attempt, but no launch token or
session secret. The same-port and same-session behavior is exercised with two
real spawned server processes on Windows.

The listener ownership check reads the kernel's listening state without
accepting a connection. On macOS it reads the first `tcpi_state` byte from
Darwin's public `TCP_CONNECTION_INFO` option because `SO_ACCEPTCONN` is not a
supported socket query there. Other platforms retain `SO_ACCEPTCONN`. Bound,
connected, closed, and wrong-port sockets cannot satisfy this check.

`POST /diagnostics/bundle` requires the authenticated session, same-origin
request policy, and CSRF token. Bundle construction runs in the bounded thread
pool. It reads at most 5,000 bounded log records and re-sanitizes every field
against a second allowlist before creating the ZIP. The bundle contains a
manifest with application, Python, operating-system, and workspace-schema
versions, sanitized JSON Lines, and at most 100 recent slow-request or
event-loop-delay summaries. Bundle schema version 2 also includes
`recent-failures.json`, with at most 100 failures from retained log files,
including fast HTTP validation refusals. This summary is selected before the
5,000-record limit, so later successful health requests cannot displace a
retained failure from the summary. Log rotation still bounds retention.
The additive `supporting-access.json` file retains up to 100 access transitions
and supporting-review failures before that same limit. It includes successful
recovery, so later health checks cannot displace the explanation. The manifest
reports `supporting_access_record_count`.
The manifest reports the summary count and discloses technical model and field
identifiers. Exported routes are reduced to a fixed route class.
When downloaded from a workspace, bundle schema version 5 also includes
`settings.json` and `settings-summary.md`. The authenticated POST carries the
workspace identifier and authorizes its parent Project before reading settings.
[Settings capture](../../../src/impodo/web/diagnostic_settings.py) reads saved metadata for all six stages in one
bounded synchronous local operation, off the event loop. It does not read
source rows, open protected row evidence, refresh settings, or call Odoo.
`SettingsProjection` applies an explicit dataclass-field allowlist at export;
business literals and authored formula contents are marked as redacted.

The snapshot includes source column names and identifiers, Odoo matching keys
and scopes, supporting-data choices, scalar and linked-field mappings, blank
policies, quality rules, and saved preparation, normalization, comparison and
load status. Saved drafts and confirmed mappings are separate. Preparation
and comparison sections include the exact saved mapping revision referenced by
their evidence. These bindings do not establish which settings an unbound older
attempt used. Unsaved browser edits are unavailable. A global download without
a workspace, a failed stage read, an unsupported setting type, or an export
limit is reported explicitly in `settings_evidence`; missing settings are not
replaced with defaults. Export bounds collections, nesting, total nodes and
encoded size. Settings capture failure does not discard the retained logs.
The [configuration export tests](../../../tests/integration/web/test_diagnostic_settings.py)
cover both supported Odoo majors, local and remote access, privacy, historical
mapping bindings, partial capture, authorization and database budgets.
The exporter cannot include source rows, formulas, credentials, tokens,
request bodies, headers, raw URLs, query strings, or arbitrary exception text.

Launcher and application records distinguish startup, server binding, normal
stopping, shutdown failure, a caught server exception, an unexpected child
exit, a restart attempt, and an opened restart circuit. A hard process
termination still cannot write its own final record, so the supervisor's child
exit record and any missing application stop record preserve the distinction.

`test_mapping_catalog_scale.py` qualifies a representative 1,000-field
catalogue on Windows. It enforces 20 seconds for a cold page, 5 seconds for a
warm cached search, 10 seconds for a coalesced four-generation search burst,
5 seconds for save and stale-version rejection, and 1 GiB for process peak
memory. It also verifies that the mapping renderer has no running event loop,
records the detailed server timing phases, and prints the measured baseline.

The [two-editor macOS samples](../reference/mapping-save-macos.json) record
overlapping catalogue reads, a save and authenticated health requests on one
event loop. Run `python -m tests.performance.mapping_save_concurrency` in a
fresh process for each sample. The [process-interruption tests](../../../tests/integration/web/test_mapping_interrupted_save.py)
read the original receipt in a replacement process using the same session.
The [keyboard test](../../../tests/e2e/test_mapping_save_keyboard.py) exercises
the recovery alert, focus order and explicit retry with an isolated editor.

## Odoo compatibility and performance

Use Odoo technical field names and stable selection codes internally while
presenting business labels. Relationship validation must resolve by portable
identity and batch catalogue reads; never search Odoo once per mapping row or
source value.

Transformation impact must remain bounded and hash-bound. Reusing an impact
report after a mapping edit would be a correctness defect even if its counts
look plausible.

Workbook generation is bounded by the captured schema, validation issues,
categorical coverage, and Excel's row and column limits. It must not scan source
rows, reopen repositories for individual fields, or contact Odoo. Workbook
cells must neutralize spreadsheet formulas in external text. Creation requires
protected-evidence management authority, while download requires
protected-evidence read authority.

Categorical scan contract version 4 keeps three distinct evidence ceilings.
Explicit value or key matching remains limited to 1,000 distinct choices.
Ordinary exact target and business-key policies remain limited to 10,000.
Only an `EXACT_BUSINESS_KEY` relationship whose resolver uses `dataset` or
`target_then_dataset` may retain up to 50,000 distinct incoming keys, which
matches the qualified bounded-direct relationship path. Validation evidence
accepts that larger exact-business-key payload, while collection remains the
authoritative origin-sensitive gate. The opt-in matching-review workbook test
uses `IMPODO_RUN_MAPPING_REVIEW_SCALE=1` to write all 50,000 value-coverage
rows.

### Explicit source-column exclusions

`DatasetMapping.excluded_source_column_keys` records deliberate file-source
choices. Empty exclusions are omitted from the portable mapping, preserving
its existing hash. A saved nonempty choice enters the mapping hash and follows
normal preparation invalidation. The form marker distinguishes clearing the
active table's choices from a partial save that does not contain the control;
other tables retain their saved choices.

`target_source_column_keys` in
[`column_exclusions.py`](../../../src/impodo/domain/mapping/column_exclusions.py)
checks scalar rules, references, matching components, and generated ordering
without reading rows. Semantic validation rejects unknown columns, conflicting
providers, and protected Odoo sources. Source row identifiers and row filters
alone do not provide an Odoo value. Issue links return to **Source columns set
aside** under **Match fields**.

Recipes store exclusions as logical column IDs. An exclusion-only source
column has `required_by` set to `exclusion`; it binds when an exact current
column exists and does not block reuse when absent or ambiguous. A column also
needed by mapping or preparation keeps its required status.

## Verification

`capture_match_data_recovery_screenshots.py::capture` creates isolated
fictional Contact and order-line workspaces, serves the current authenticated
application on
an ephemeral loopback port, and drives the installed Edge browser at 1440 by
1024 CSS pixels with device scale factor 1. It captures Identity health,
Relationship health, the relational identity origin and incoming-parent
controls, the guided
combined-source-column provider, plus the inline formula error, saved-with-issues,
stale-tab conflict, and disconnected-server states that the paired user page
presents. The helper stops the isolated server to
exercise the real heartbeat; it does not edit an operator workspace or use
operational source data.

`capture_hierarchy_tutorial_screenshots.py::capture` creates an isolated
fictional Product workspace and drives the same authenticated application and
Edge viewport. It captures the Stage 1 hierarchy setup and preview, the
generated model's self-parent relationship, and the original Product model's
relationship to the generated table. The fixture covers a complete path, a
missing parent supplied as `Default`, a missing leaf resolved to the deepest
populated level, and an entirely blank path. It uses no operator workspace or
operational source data.

- [`tests/integration/web/test_mapping_forms.py`](../../../tests/integration/web/test_mapping_forms.py)
- [Saved exclusion controls and local read budgets](../../../tests/integration/web/test_source_column_exclusions.py)
- [Exclusion contracts and provider conflicts](../../../tests/domain/mapping/test_column_exclusions.py)
- [Recipe exclusion rebinding](../../../tests/application/test_recipe_column_exclusions.py)
- [`tests/domain/mapping/test_validation.py`](../../../tests/domain/mapping/test_validation.py)
- [`tests/domain/mapping/test_selection_rules.py`](../../../tests/domain/mapping/test_selection_rules.py)
- [`tests/integration/web/test_mapping_impact_presenter.py`](../../../tests/integration/web/test_mapping_impact_presenter.py)
- [`tests/integration/web/test_mapping_workflow.py`](../../../tests/integration/web/test_mapping_workflow.py)
- [`tests/integration/web/test_identity_health_presenter.py`](../../../tests/integration/web/test_identity_health_presenter.py)
- [`tests/integration/web/test_relationship_health_presenter.py`](../../../tests/integration/web/test_relationship_health_presenter.py)
- [`tests/application/workspace/mapping/test_matching_health_issues.py`](../../../tests/application/workspace/mapping/test_matching_health_issues.py)
- [`tests/integration/web/test_matching_health_issues_presenter.py`](../../../tests/integration/web/test_matching_health_issues_presenter.py)
- [`tests/integration/web/test_mapping_catalog_scale.py`](../../../tests/integration/web/test_mapping_catalog_scale.py)
- [`tests/integration/web/test_mapping_catalog_runtime.py`](../../../tests/integration/web/test_mapping_catalog_runtime.py)
- [`tests/integration/web/test_diagnostics.py`](../../../tests/integration/web/test_diagnostics.py)
- [`tests/domain/recipe/test_value_rules.py`](../../../tests/domain/recipe/test_value_rules.py)
- [`tests/integration/artifacts/test_mapping_review_workbook.py`](../../../tests/integration/artifacts/test_mapping_review_workbook.py)
- [`tests/domain/recipe/test_representative_shapes.py`](../../../tests/domain/recipe/test_representative_shapes.py)
- [`tests/domain/preparation/test_target_first_relationships.py`](../../../tests/domain/preparation/test_target_first_relationships.py)
- [`tests/domain/test_relationship_dependencies.py`](../../../tests/domain/test_relationship_dependencies.py)
- [`tests/domain/test_matching_order.py`](../../../tests/domain/test_matching_order.py)
- [`tests/domain/test_relationship_health.py`](../../../tests/domain/test_relationship_health.py)
- [`tests/application/workspace/mapping/test_order_service.py`](../../../tests/application/workspace/mapping/test_order_service.py)
- [`tests/application/workspace/mapping/test_matching_order_live_check.py`](../../../tests/application/workspace/mapping/test_matching_order_live_check.py)
- [`tests/integration/duckdb/test_matching_order_repository.py`](../../../tests/integration/duckdb/test_matching_order_repository.py)
- [Ordering commands on both Odoo majors and access modes](../../../tests/integration/web/test_matching_order_actions.py)
- [Pointer and polling behaviour](../../../tests/e2e/mapping-order.test.cjs)
- [Keyboard and drag reordering, check recovery and applying the result](../../../tests/e2e/test_matching_order.py)
- [`tests/integration/duckdb/test_forward_upgrades.py`](../../../tests/integration/duckdb/test_forward_upgrades.py)
- [`tests/integration/duckdb/test_row_inclusion_review_repository.py`](../../../tests/integration/duckdb/test_row_inclusion_review_repository.py)
- [`tests/domain/mapping/test_row_inclusion.py`](../../../tests/domain/mapping/test_row_inclusion.py)
- [`tests/domain/mapping/test_concatenation.py`](../../../tests/domain/mapping/test_concatenation.py)
- [`tests/integration/columnar/test_polars_transformation.py`](../../../tests/integration/columnar/test_polars_transformation.py)
- [`tests/application/workspace/test_derived_entities.py`](../../../tests/application/workspace/test_derived_entities.py)

Verify draft recovery, stale versions, semantic validation, concatenation
order, both blank-part policies, native parity, Recipe rebinding, relation modes,
ordered transformations, optional zero-match and overlap review, hash binding,
direct exact submission, target-first reuse without updates, case-sensitive
relationship matching, incoming fallback, and required Stage 4 review.
For rows to use, verify strict bounded form fields, pre-transformation
evaluation, reconciled included/excluded/cannot-evaluate counts, zero-included
blocking, 100-row server paging, exact evidence identity, explicit confirmation,
submission gating, stale-version rejection, CSRF, and project access.
For constant existing relationships, verify strict v14 compatibility, closed
v15 provider shapes, governed key and scope order, browser save without a
source column, row/native parity, one distinct request for 10,000 rows, Recipe
application without source binding, and source-free workbook lineage.
The browser regression in
[`test_constant_relationship_editor.py`](../../../tests/e2e/test_constant_relationship_editor.py)
also checks missing values, collapsed cards, lookup failure, provider changes,
and preservation through catalogue row replacement. Run it with Playwright
installed using `python -m unittest tests.e2e.test_constant_relationship_editor`.
It uses fictional data and intercepts all browser requests.
Also verify formula authoring success and failure, CSRF and current-dataset
checks, formula-free responses, saved invalid-draft recovery, and authoritative
server rejection when the browser guard is bypassed.
For the workbook, also verify invalid-check export, issue precedence, written
status alongside colour, exact-revision download, Odoo-source value redaction,
and separation from the Stage 5 workbook.

Run the focused Mapping package with:

```bash
.venv/bin/python -m unittest \
  tests.integration.web.test_mapping_forms \
  tests.domain.mapping.test_validation \
  tests.domain.recipe.test_value_rules \
  tests.domain.mapping.test_selection_rules \
  tests.integration.web.test_mapping_impact_presenter -v
```

## Related documentation

- [User guide: Match data](../../user/workflow/03-match-data.md)
- [Workflow evidence lifecycle](../contracts/evidence-lifecycle.md)
- [Canonical staging contract](../contracts/canonical-staging.md)
- [Optional Recipe publication contract](../contracts/recipe-lifecycle.md)
- [Related-table authoring guide](../../user/guides/related-tables.md)
