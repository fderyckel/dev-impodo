---
audience: developer
stage: odoo
status: current
---

# Odoo data

## Responsibility

Odoo data captures selected qualified Odoo 19 or final Odoo 20 model and field
metadata. The shared
**Odoo access** page configures the destination and checking credential outside
the numbered file-source stages. In file mode, Odoo data also governs the
business keys used by mapping and comparison. It owns
the confirmed target-schema boundary. It keeps source-read checks separate from
destination-read checks and records where the captured metadata came from.

It does not read an unrestricted business-record export and does not expose a
generic RPC escape hatch.

## Contextual user guidance

The record-scope and matching-rule headings link to their own user-guide
sections through `odoo-scope` and `odoo-identity`. The shared
[guide-help contract](00-project-setup.md#data-manager-concept-and-guide-help)
owns these static links and their coverage checks.

## Entry conditions

File mode requires frozen source data before Stage 2 metadata capture. Shared
Odoo access can be configured during Stage 1. If the destination is not
configured when the schema route opens, it redirects to Odoo access and returns
after a successful read-only check. Odoo source mode already has its source connection
and reaches schema capture before source records are frozen because eligible
fields define what may be captured.

The file-source sidebar links directly to **Odoo access** outside the six
numbered stages. Stage 2 groups file Authoring into **Choose records**,
**Related values**, and **Matching rules**. A Stage 1 lookup
or hierarchy request carries one of two allowlisted return tokens through
connection testing and local-stack setup. Saving a checked connection then
refreshes the model list and returns to the requesting form. A missing key on
an already configured Remote target uses the inline read-key dialog and
resumes the same Stage 1 model refresh.

The schema and Odoo capture pages render the existing role-bound credential
status through `_saved_read_credential.html`. The status names the source or
checking role and reports its actual session or vault retention without
rendering the secret. Empty replacement fields preserve the existing key.
Destination transfer credentials retain their separate target and role
binding. Retention controls reflect the saved storage class on return.
The [credential visibility tests](../../../tests/integration/web/test_credential_retention_visibility.py)
exercise save, return, and blank replacement for both supported majors.

JSON-2 read failures record only the bounded model, allowlisted method, HTTP
status, category, and actual attempt count. Authentication failures retain
their classification; a permanent 404 is not retried. URLs, credentials,
request values, and server response bodies remain excluded. A 404 identifies
an unavailable operation without proving which server-side condition caused
it.

The read connector shares process-local cooldowns by hashed Odoo target. On
HTTP 429 it parses only `Retry-After`, accepting seconds or an HTTP date.
Retries wait at least that long and use a jittered exponential fallback of
2, 4, 8, 16, then at most 30 seconds. The configured retry count still applies.
Before each attempt, the connector checks a 120-second retry window that
includes elapsed transport and cooldown time. A longer cooldown stops the
read without sending an early retry. The remaining window also caps the next
socket timeout; it is not a hard deadline for an already running HTTP call.
A new read blocked entirely by that cooldown records zero actual attempts.

After throttling, request starts to that target are spaced by one second,
doubling up to eight seconds on repeated 429 responses. The recovery window
expires sixty seconds after the last cooldown. Healthy targets retain their
configured concurrency. Coordination retains only timing state for up to 256
hashed targets; excess active targets conservatively share an overflow window.
It does not coordinate separate application processes. No database owner or
registry lock is held during a wait or an HTTP call. Write execution and its
post-write recovery retain their separate retry contracts.

The [read-pacing tests](../../../tests/integration/odoo/test_read_pacing.py)
verify both supported majors, completed-model retention during retry, shared
cooldowns, dates, malformed headers, budget exhaustion and privacy. The
[parallel-read tests](../../../tests/integration/odoo/test_record_read_concurrency.py)
continue to verify overlap, deterministic hashes and worker diagnostics.

## Implementation flow

### Focused Odoo-data substeps

`schema_journey.resolve_schema_journey` selects the file-Authoring panel from
the requested `step`, recovery context, and existing saved evidence. It
accepts only `records`, `related`, and `matching`. A recovery panel takes
priority; otherwise an explicit valid step wins, followed by the first
responsibility needing work. Sidebar status remains separate from the
currently viewed panel. Neither the query parameter nor the status grants
permission or confirms a choice.

The schema presenter supplies this projection with the current page data.
`workspace_schema.html` renders the forms through focused `schema/` partials.
`schema-journey.js` reveals one panel at a time and opens the owner of an
existing section link. Switching panels retains unsaved controls in the open
document. Save, check, refresh, and confirmation remain explicit commands.
Matching-rule confirmation still submits the complete rule set, including
record types whose editor is collapsed.

The existing Odoo-source handoff and pinned Recipe setup do not use these
Authoring substeps. They retain their current scope, checks, and redirects.
Panel selection uses saved page evidence and adds no Odoo request or database
read. The existing bounded page and command operation scopes remain the
performance owners.

The [substep tests](../../../tests/integration/web/test_schema_journey.py)
cover location defaults, sidebar status, passive navigation, and rejected
confirmation for both supported majors with local and remote reads.
The [interaction tests](../../../tests/e2e/schema-journey.test.cjs) cover
unsaved values, browser history, direct links, and focused validation recovery.

### Shared button purposes

The shared button roles use blue outlines for local actions, grey for
navigation and help, and a neutral style for deletion. The single filled red
action advances the current step. `button-roles.js`, loaded by `base.html`,
selects the visible enabled `data-next-step` control. Hidden panels and open
dialogs scope the selection; an edited advancing form receives priority over
a later page transition. This presentation module submits no form and adds
no Odoo call or database read.

In **Choose records**, required access setup takes priority over loading or
confirming Odoo details. A required retry or pending-detail confirmation takes
priority over editing record types. An edited selection highlights **Save
record types**; a saved selection highlights **Continue to related values**.
`schema.js` compares the selected record types with their initial values so
reverting a change restores the continuation. Search and display filters keep
the saved state. Optional list and field refreshes remain supporting actions.
The [record-choice browser tests](../../../tests/e2e/test_record_choice_buttons.py)
cover discovery, save, edit, revert, reload, failed reads, changed-detail
confirmation, and local setup for both supported majors. Set
`IMPODO_RECORD_BUTTON_SCREENSHOTS` to a temporary trial directory to reproduce
`08e-odoo-record-choices.png` at 1440 by 1024.

**Related values** highlights **Save choices** for required work, edits, or a
rejected save. A current saved review highlights **Continue to matching rules**.
`schema.js` compares the action selections and incoming-table values with their
initial values, so reverting an edit restores the continuation. An untouched
optional review can continue directly. **Check existing Odoo values** keeps its
supporting role. Native form submissions, conflict checks, and saved-position
restoration retain their existing owners. The
[Related values browser tests](../../../tests/e2e/test_related_value_buttons.py)
cover both supported majors and access modes, including optional first entry,
reverted edits, stale-save recovery, persisted choices, and continuation. Set
`IMPODO_RELATED_BUTTON_SCREENSHOTS` to a temporary trial directory to capture
`08f-odoo-related-values.png` at 1440 by 1024.

Matching-rule cards retain their controls while the footer owns the complete
confirmation. The duplicate card submission has been removed. A confirmed
page highlights **Continue to match data**; editing a saved rule highlights
**Confirm matching rules and continue**. Restoring every edited rule restores
the continuation. Each existing card carries its stored matching fields, scope,
and description; `schema.js` compares controls with that saved selection and
clears the form's edited state only when every rule is restored. Rejected
entries remain drafts relative to the stored selection. `schema-journey.js`
refreshes compact summaries after scope-button actions, using the original
event path when a removed chip has already left the document. Save progress,
previews, exports, and help retain their supporting roles.

The [button contract checks](../../../tests/architecture/test_button_roles.py)
enforce explicit roles and central ownership of the red fill. The
[selection tests](../../../tests/e2e/button-roles.test.cjs) exercise hidden,
disabled, edited and dialog states. The
[browser tests](../../../tests/e2e/test_button_roles.py) verify both supported
Odoo majors and access modes, native confirmation, reverted fields and scope,
multiple edited cards, rejected drafts, and saved descriptions at desktop and
phone widths. Set `IMPODO_BUTTON_SCREENSHOT_DIR` to a unique temporary trial
directory when running that browser module to reproduce
`08d-odoo-matching-next-action.png` and `08g-odoo-matching-restored.png` at
1440 by 1024.

### Matching-rule scope selection

The **Within (optional)** control renders labelled checkboxes from captured
field metadata. Operators can select several scope fields without entering
technical names. `schema-scope-fields.js` keeps the selected labels and ordered
technical mirror current. It loads before `schema.js`, which owns the draft,
conflict and confirmation states. Existing rules retain their scope order.
The `schema/_scope_picker.html` partial groups selected labels, removal actions
and a searchable disclosure. Scope names are mirrored in a hidden form input
instead of a second visible editor. Search never changes selected fields, and
Enter in the search box cannot submit the governance form. Escape closes the
disclosure and returns focus to its summary.

The governance route reads repeated `scope_choice_*` form values when the
checkbox-presence marker is submitted. Checked fields are authoritative, so an
explicit empty selection clears a stale mirror even without JavaScript.
Historical forms still use the existing scalar or combined-field contract.
The same domain validation rejects duplicate or incompatible fields. The
picker reads captured metadata only and adds no Odoo or DuckDB requests.

The [scope-selection regressions](../../../tests/integration/web/test_stage2_scope_selection.py)
cover saving, reopening, error recovery and clearing for Odoo 19, Odoo 20 and
a custom model. The [interaction tests](../../../tests/e2e/schema-scope-fields.test.cjs)
cover labelled selection, field order, search, keyboard behaviour and removal
of individual or all scopes.

### Company selection and protected ownership

The operator confirms the load company in
[Match data](03-match-data.md#company-and-business-expectations), after the
connection and field discovery. File-target discovery skips `default_get`
until a company has been confirmed. JSON-2 metadata reads use the optional
`include_create_defaults` flag; the fixed local-shell script applies the
same condition. Source capture retains its independently pinned context.
Stage 3 refreshes company-specific defaults through `check_refresh`; this
does not change field metadata hashes merely to record a company choice.

`odoo_company.py` exposes closed POST commands to read available companies
and confirm one operation company. The commands require the current session,
CSRF token and Project-edit authority. Confirmation rechecks the workspace
revision, credential generation and available choice after the remote read.
Available choices come from the authenticated user's active companies through
bounded JSON-2 reads, or from the fixed local-shell reader. Neither path
changes the user's default company.

`MigrationRunTargetSetup` owns the company binding hash and its workspace
owner. The initial workspace-engine schema creates the immutable
`odoo_company_binding` companion table through
[`create_odoo_company_bindings`](../../../src/impodo/adapters/duckdb/schema/odoo_company.py).
The initial registry schema creates the pointer columns. The protected DTO
verifies its exact target and content hash when projected into `WorkspaceState`.
A new project requires an explicit company confirmation. No numeric company ID
enters a Recipe or registry business payload.

Exact schema validation rejects unknown tables, columns, and mixed layouts.
The [company workflow tests](../../../tests/integration/web/test_odoo_company.py)
cover saved choices, target binding, and invalidation. The
[storage tests](../../../tests/integration/duckdb/test_forward_upgrades.py)
cover fresh initialization and rejection of unsupported generations.

Materialization copies the protected immutable company DTO into each isolated
application workspace. Its current run binding hash remains authoritative.
The browser and preparation worker read the local copy and verify that hash;
neither opens a sibling setup workspace during a workspace-bound command.
The Recipe-run browser check requires this company's confirmation before it
can activate application workspaces.

The context contains only `allowed_company_ids` with the single confirmed
company. Target schema, defaults, supporting choices, comparison, writer and
read-back factories use that context. Local shell reads apply it to their
environment; their context evidence does not claim an authenticated API
principal or model permission probe. Source capture retains its independently
pinned context. Odoo-to-Odoo destination selection uses the destination key
and projects `destination_company` only into the destination workspace.

A safe change retires supporting lookups and preparation, comparison and
approval pointers while preserving source, schema and mapping rules. A
company-only schema refresh preserves mapping meaning only when the target,
principal, permissions and field structure agree. A freshly verified key
generation can replace the old generation during that company refresh.
Changed defaults
and company context are refreshed through a narrow guarded repository write.
Other changes retain the pending-schema-review path. Active, partially applied
or uncertain writes block a company change. An activated non-authoring run
requires a fresh run to choose a different company.

Local command preparation and publication use separate bounded synchronous
operations; every DuckDB owner closes before the Odoo read. The company-save
fixture measures ten physical connections across four owner paths, two schema
checks and zero retries. It performs no source-row or Parquet scan. This is
controlled structural evidence, not a live latency benchmark.

`test_odoo_company.py` covers browser persistence, stale and unavailable
choices, transfer isolation, local context and active-load rejection.
`test_company_transport.py` covers both qualified majors, a model without a
company field, shared records, load context, read-back and create-access
rejection. The joined Recipe tests rebind another company on another database;
the 65,299-row test retains two combined outputs and confirms a fresh company
for Recipe reuse. Hosted Linux deployment and live Odoo writes are separate
qualification activities; these fictional tests do not certify them.

The implementation and focused checks are:

- [Company-domain interpreter](../../../src/impodo/domain/odoo/company_domains.py)
  and its [closed-expression tests](../../../tests/domain/odoo/test_company_domains.py).
- [Grouped Odoo compatibility reads](../../../src/impodo/adapters/odoo/company_checks.py)
  and [protected preflight application](../../../src/impodo/domain/preparation/company_references.py),
  covered by [shared and parent-company tests](../../../tests/integration/odoo/test_company_reference_checks.py).
- [Native transport tests](../../../tests/integration/odoo/test_company_transport.py)
  for model-independent matching, loading, read-back and create access.
- [Joined Recipe reuse](../../../tests/integration/web/test_joined_recipe_preparation.py)
  and [65,299-row preparation with two combined outputs](../../../tests/integration/web/test_mixed_join_preparation.py).

`target.py` and `OdooConnectionTestService` identify the exact database and
verify either source-read or destination-read purpose without discovering
models or fields. `schema.py` then refreshes the permitted model catalogue,
saves the selected scope, captures field details, and, for file mode, submits
key governance. `SchemaWorkspaceService` coordinates these operations through
separate ports for the model catalogue, schema catalogue, source selection,
and mapping invalidation.

For Odoo sources, the main-record picker submits only relationship-scope roots.
When those roots are unchanged, `prepare_schema_scope` passes the existing
complete model set to `update_schema_scope`, retaining automatically linked
records and current capture evidence. The same authorization, revision, and
workspace-state checks still run. A genuine main-record change invalidates
dependent work and captures the new field details through the existing path.
The [main-record return regressions](../../../tests/integration/web/test_odoo_main_scope_return.py)
cover both supported Odoo majors and local and remote metadata, including
unchanged choices, changed choices, stale revisions, and bounded database work.

After a live destination capture, `supporting_models.py` derives direct
relationships from the selected schema. It classifies each relationship as
reuse existing, checked default, Odoo managed, or review incoming. The Stage 2
presenter joins that domain result with the saved model catalogue and the
versioned relationship profiles, then projects a preview of the later generic
outcomes. Ordinary links show **Keep linked value**; destination configuration
shows **Use existing destination records only**; Odoo-managed links remain
separate. This preview cannot promote a related model into top-level transfer
scope. The detailed edge decision remains in the source relationship review.
Opening the page remains local: this projection is not persisted and makes no
Odoo request.

### Source-aware supporting proposal query

`SchemaWorkspaceService.supporting_data_plan` now provides a separate,
read-only application query for file-source dependency proposals. It authorizes
the supplied Actor before reading the current workspace, accepted source
selection, captured schema, and saved source-preparation plan. The caller must
supply the expected source, schema, and preparation hashes. Changed inputs,
another workspace's preparation, or a changed target reject the query.

`supporting_sources.py` describes physical tables and saved lookup, hierarchy,
split, and structural outputs from metadata. It reuses the existing generated
dataset identities and map-eligibility rules. It does not evaluate source rows,
build previews, load source artifacts, or obtain a mapping-source selection.
Saved lookup rules provide their explicit target-model hint. Physical and
structural tables require an explicit dataset/model intent; similar labels do
not establish a binding. Query intents are proposals bound to these exact
inputs, not persisted scope decisions.

`supporting_plan.py` indexes those descriptors and captured models once. It
retains each required or explicitly intended relationship edge. Optional
collections do not become blocking dependencies merely because the schema
declares an inverse field. The direct Stage 2 preview can still show them.
`close_supporting_plan` derives optional intent from actual relationship,
identity, and scope providers. It retains an inverse child only when its
incoming mapping points to the exact parent dataset. Explicitly skipped
optional fields remain unused; a conflicting actual provider is still rejected.
Reviewed reuse, checked-default, and Odoo-managed choices take effect before
candidate expansion. A target-catalog mapping also retains reuse intent when
no supporting choice was saved. These rules prevent unrelated accepted tables
from creating spurious ambiguity or missing-metadata errors.
Relationship intents retain `source_dataset_id`. Two tables mapped to the same
Odoo model can therefore use independently selected parent providers. Conflicts
within one table, unknown owners, and unavailable incoming tables remain
blocking. An inverse child collection can include several incoming tables
whose parent mappings point to the same table, including that table's own
hierarchy rows. These providers contribute children; they do not compete to
supply a single parent. `MAPPING_DEFINED` records multiple fully specified table-owned
providers on one model-field edge; it does not authorize writes or override a
reviewed supporting choice. The
[generic hierarchy regressions](../../../tests/domain/workspace/test_hierarchical_supporting_plan.py)
cover locations, categories, account groups, and a custom model. The
[persisted-review regressions](../../../tests/integration/web/test_hierarchical_supporting_review.py)
exercise authoring and preparation for both majors in LOCAL and REMOTE modes.
The walk follows uniquely proposed incoming models, preserves repeated uses of
one related model as separate field edges, and deduplicates cycles. Ambiguous
tables, unavailable incoming metadata, invalid intent, and limit exhaustion
produce an explicitly incomplete result. A complete proposal does not prove
relationship values or authorize reads, writes, or a stage transition.

Contract version 3 binds reviewed choices, actual provider intent, and source
table ownership into the derived proposal hash. Saved reviews, schema hashes,
source evidence, and
mapping identities retain their existing contracts. The planner permits
100 reached models, 1,000 relationship edges, five
dependency expansions from the selected roots, 1,000 dataset descriptors, and
200 source-preparation rules. Existing checked defaults and Odoo-managed
fields retain their direct-classifier meaning. The browser keeps its direct
supporting preview and also presents the reviewed file-source decisions
described below. Odoo-source edge ownership is unchanged.

[`SupportingPlanIncompleteError`](../../../src/impodo/domain/workspace/supporting_errors.py)
retains metadata for failed edges and names the relationship in browser
guidance. The intent regressions are covered by the
[domain cases](../../../tests/domain/workspace/test_supporting_plan_intent.py),
[local and remote authoring and preparation checks](../../../tests/integration/web/test_supporting_mapping_intent.py),
and [Recipe run checks](../../../tests/integration/web/test_recipe_supporting_intent.py)
for Odoo 19 and Odoo 20.

The composition injects source, schema, preparation, workspace, and
authorization ports. There is no PostgreSQL or DuckDB dependency in the
application query or pure planner. A local caller owns one synchronous read
operation. A shared-server caller must supply authorized verified evidence
through its adapters; this query does not permit a Linux web request to open
worker-owned DuckDB state.

### Reviewed file-source supporting decisions

`SupportingReviewService` validates closed choices for each captured parent
field: incoming data, existing Odoo records, a checked default, Odoo ownership,
or an unused optional field. Incoming choices require a compatible accepted
descriptor and an already selected related business model. A save cannot widen
the write scope. Actual field providers and value-level resolution remain
owned by Match data.

The review, dependency proposal, and mapping-conflict check share the qualified
create-hook policy from `create_field_policy.py`. With the exact standard
`product.template.product_variant_ids` One2many to `product.product` on a
supported Odoo version, **Handled by Odoo** is a valid saved choice. Odoo
generates these variants when it creates the Product. This choice does not
add a variant table to the write scope. Missing version evidence, custom
collections, and incompatible field shapes retain their normal review rules.
The Product name remains an independently checked input to the create hook.

The [Product supporting-review browser tests](../../../tests/integration/web/test_product_supporting_review.py)
verify saving, reopening, matching-rule confirmation, and the downstream
mapping check on Odoo 19 and 20. The
[Product supporting-review capture helper](../../../scripts/capture_product_supporting_review.py)
reproduces the saved choice in an isolated fictional workspace.

`supporting_data_review` stores immutable complete revisions in the contained
workspace engine. The initial schema creates this table and
`supporting_review_projection`, a rebuildable local summary containing bounded
counts and verified evidence hashes. No review is approved implicitly.
An empty saved revision contains no supporting choices to renew.
`SupportingReviewService.validate_review` verifies its workspace and normalizes
an empty choice set against current metadata, then returns no effective review.
New required relationships still block. A stale empty revision cannot block
Match data solely because its input binding changed. No hash or saved revision
is rewritten, and nonempty reviews retain every freshness check. The
[supporting-review application tests](../../../tests/application/workspace/test_supporting_review.py)
cover both majors and access modes; the
[mapping browser regressions](../../../tests/integration/web/test_supporting_mapping_intent.py)
exercise Save followed by Check matches and verify committed receipts.

Publication compares the expected review version, reserves the operation UUID,
checks retry meaning and Actor identity, and writes the revision and audit in
one transaction. An exact retry returns the original revision. Changed choices
retire dependent mapping and preparation evidence while preserving accepted
source data and saved business-key meaning.

The binding hash covers the accepted source, preparation rules, captured schema,
selected business models, target and Odoo version, reference-policy hashes, and
captured credential, principal, permission and company-context hashes. Required
missing or stale choices block `SchemaWorkspaceService.govern_complete` and
appear through `WorkflowIssueProjection`. The page reads the saved review and
preparation plan once each, reusing its already loaded workspace, source,
schema, and governance evidence. Candidate table names appear in one shared
bounded list rather than a repeated catalogue per relationship.

Reuse choices retain an exact key, scope and display projection derived from
`GovernedReferenceRequest`, the reviewed reference policies, or the bounded
supporting-match probe. Caller-provided wider shapes are rejected. The explicit
`/schema/supporting/check` command prepares immutable metadata and grouped
requirements inside one local operation, releases every database owner, and
calls the existing read-only supporting capture path. It rechecks all current
inputs and the exact saved review inside a second local operation before
publishing any returned lookup. Changed access or input evidence rejects the
old result. The existing capture limits, returned-metadata verification, and
protected lookup snapshots remain authoritative.

On Odoo 19 and Odoo 20, `reference_keys.py` also allows exact reviewed
candidates with one unscoped `name` key through captured `many2many` relationships. Companies and Account
Tags use their reviewed `name` candidates, including
`account.account.company_ids` and `account.account.tag_ids`. The bounded
`MATCH_CHOICES` probe denies unreviewed list identities and wider projections.
These candidates do not establish globally unique standard reference keys.
Duplicate names stay ambiguous in the target-bound lookup. The shared policy
checks returned candidate field types before accepting them as captured
governed evidence. Account Tag names can repeat across applicability or country,
so a repeated name remains blocking rather than selecting the first tag.

Saving this review performs no Odoo read. The explicit check groups company
relationships with the same identity into one read and retains the existing
local operation boundaries before reading and before publishing. Recipe
publication uses the verified lookup's field contracts; subsequent runs check
their own supporting metadata and values. Reference policy version 7 changes the
current hashes for both majors. Historical hashes remain readable, while
currentness checks require renewed review and lookup evidence. Reference policy
version 8 adds company-context account-code candidates and exact account-name
choices for both majors. It does not treat account codes as globally unique or
introduce a singular company field on accounts. Current lookups must be
captured under the new policy before reuse.

The save and check routes authorize the request Actor before governed work.
They expose no generic Odoo method or write. The complete decisions, read
scopes, approvals and lookup values remain data-plane evidence. A future
server adapter must supply authorized worker evidence and verified receipt
projections; these routes grant no Linux web access to worker-owned DuckDB.

### Recipe closure and downstream freshness

`SupportingMappingGuard` reconciles reviewed choices with the bounded
source-aware plan before mapping validation or submission, Recipe compilation,
and preparation. Stale inputs and contradictory field providers block those
actions. Historical file mappings without a saved review retain their existing
path. Odoo-source relationship compilation continues to own full incoming
migration, minimum preservation, destination reuse, and ignored edges.

`RecipeCompiler` stores reviewed choices in the target contract using existing
logical dataset identities. It retains metadata for intentionally unused and
Odoo-managed relationships too. `RecipeApplicationService` rebinds incoming
identities and checks the materialized rules before publishing a mapping.
The additive choice data constrains existing mapping meaning; it adds no
resolver and contains no target-access evidence.

`application/recipe/odoo_requirements.py::extract_odoo_requirements` owns shared
portable extraction. The run query still authorizes and bulk-loads exact
revisions once, then verifies hashes and merges in memory. Its result retains
every revision, Recipe reason and relationship path while deduplicating
compatible reads. Conflicting choices stop the query without choosing a winner.

Permission hashes include the probed model scope. Supporting hashes therefore
remain separate from primary-schema permission hashes. The explicit review
check verifies current primary-scope access and exact supporting access. Equal
scopes share one identity probe; distinct scopes use two bounded probes.
Page rendering performs neither. Changed captured permission evidence also
retires a review through its input binding.

The review transaction publishes `supporting_review_projection` with the
decision and audit. It contains bounded counts and input, decision and complete
evidence hashes. Authorized `summary` and `rebuild_summary` service methods read
or reconstruct that metadata without Odoo capture. Currentness requires a
matching verified input binding; future PostgreSQL publication also requires a
verified worker receipt. Identical decision meaning preserves dependent mapping
and preparation pointers when another operation records a new revision.

The mapping guard reads each metadata owner once. Preparation reuses its loaded
workspace, source and rule metadata. The controlled guard test permits four
physical owners and zero retries. The page probe used six connections, one
schema check, zero retries and zero Odoo calls in both saved and unreviewed
states. These are fixture measurements, not live-server latency qualification.

### Capture and refresh

For a non-Production target, the connection form can explicitly keep the same
submitted or already stored secret for later loading. `target.py` writes two
target-bound vault envelopes with distinct `READ` and `WRITE` roles and audits
both credential generations. The option grants no write operation and performs
no speculative write call. Stage 6 probes the saved `WRITE` role against the
exact reviewed execution scope before constructing a writer. Production setup
does not expose this option and continues to require a separate limited write
key.

The first capture publishes the selected target schema. A later **Check for
Odoo changes** builds and validates a candidate before publication. The
service compares its semantic fingerprint with the current catalogue:

- An unchanged result keeps the current catalogue content hash and dependent
  current pointers. It records the check time, actor, and current access
  binding, and clears any older pending candidate.
- A changed result stores the candidate and its bounded model/field change
  summary beside the current catalogue. It marks the stage **Needs attention**
  and blocks new Odoo source freezes without invalidating current evidence.
- **Use updated Odoo details** compares the candidate and current hashes again,
  then atomically publishes the candidate and invalidates schema governance,
  source-capture selection and snapshot pointers, mapping, and later evidence.

The semantic fingerprint binds technical target identity, selected model
scope, field types and flags, relationship metadata, selection codes,
constraints, usable required create defaults, origin, and read-access
meaning. It excludes capture/check times, actors, credential generations, and
translated display labels. Those facts are freshness, access provenance, or
presentation rather than schema structure.

Local capture uses the isolated local reader. Remote capture uses the narrow
JSON-2 read connector. Both normalize metadata into the same domain catalogue
before governance is saved.

When an adapter supplies `allowed_company_ids`, the identity probe verifies
that each company is available to the authenticated user and preserves their
order. The first company determines Odoo's current company and therefore the
value of company-dependent fields. Empty, duplicated or invalid selections
cannot produce identity evidence. Without a supplied context, the existing
user-default and available-company behavior remains unchanged. The explicit
browser company selection supplies this adapter context.

## Saved Odoo data and repeat restoration

The project-level **Saved Odoo data** path preserves selected clean records
for later same-major restoration. It reuses an Odoo-source workspace's reviewed
model, field, filter, archived-record, and relationship choices. It does not
introduce a separate unrestricted model picker or make a Recipe own source rows.
The paired [user guide](../../user/guides/saved-odoo-data.md) explains the two
operator-facing levels and exact controls.

`SavedOdooDataDefinition` owns reusable capture meaning and a configuration
revision. `SavedOdooDataVersion` references a complete frozen DataVersion and
its manifest hashes and model row counts. Publishing data advances the saved
definition's optimistic revision without silently revising its configuration.
Capture configuration contract version 2 binds the reviewed relationship scope
alongside the selected models and fields.
`SavedOdooRestoreProfile` separately remembers destination settings, matching
keys, field rules, and required-value providers. It contains no API key.

| Browser command | Owner and result |
| --- | --- |
| `GET /projects/{project_id}/saved-odoo-data` | Projects visible definitions, saved versions, destination profiles, and current action status. It does not capture or restore data. |
| `POST /projects/{project_id}/saved-odoo-data/configure` | Rechecks the source company and metadata, then creates or revises the capture definition. It does not download business rows. |
| `POST /projects/{project_id}/saved-odoo-data/{saved_data_id}/update` | Enqueues a complete refresh. The previous complete saved version remains usable if the new attempt fails. |
| `POST /projects/{project_id}/saved-odoo-data/{saved_data_id}/restore` | Checks the destination under the selected version and policies. `Check destination` is read-only; explicitly confirmed `Restore all` can continue through checked execution and read-back. |
| `GET /projects/{project_id}/saved-odoo-data/{saved_data_id}/versions/{version_number}/compare` | Compares the saved version with its immediate predecessor when the source identity and capture coverage are comparable. It reads retained evidence only. |
| `GET /projects/{project_id}/saved-odoo-data/{saved_data_id}/versions/{version_number}/retention` | Shows recorded evidence size, direct references and exact retirement blockers. It does not change the version. |
| `POST /projects/{project_id}/saved-odoo-data/{saved_data_id}/versions/{version_number}/close-capture` | Separately confirms ordinary lifecycle closure of a qualified unused internal refresh capture. Binds the exact version, definition revision, registry workspace revision and capture-workbench revision; leaves the saved version available. |
| `POST /projects/{project_id}/saved-odoo-data/{saved_data_id}/versions/{version_number}/retire` | Requires explicit confirmation, CSRF, exact version hash, capture workspace identity, definition revision and operation identity. Retires an eligible older version without removing its files or closing its workspace. |
| `GET /projects/{project_id}/saved-odoo-data/{saved_data_id}/retired` | Lists bounded retired-version numbers for an authorized retention reviewer. |
| `GET/POST /projects/{project_id}/saved-odoo-data/{saved_data_id}/versions/{version_number}/cleanup-review` | Shows and explicitly records metadata-only published artifact references for the exact isolated retired capture. The command rechecks the preview hash and operation identity; all storage remains protected. |
| `POST /projects/{project_id}/saved-odoo-data/{saved_data_id}/versions/{version_number}/download` | Exports that exact version and configuration inside a password-protected `.impodo` file. |
| `POST /projects/{project_id}/saved-odoo-data/import` | Authenticates and validates a complete package before admitting new source ownership in the selected project. |

### Source context and complete refresh

Source company ownership is separate from destination company selection.
Workspace schema version 7 adds `odoo_saved_source_company`; its serialized
`OdooCompanySelection` is checked against its binding hash. Selecting a changed
source company retires dependent metadata and capture plans. A frozen source
requires a fresh successor before changing that context. The run's destination
company binding remains separate.

`SavedOdooDataService.configure` and `refresh` separate local admission from
remote source checks. `All restorable fields` reevaluates eligible scalar
fields against current metadata. Explicit selection keeps its reviewed field
list. Both paths preserve the reviewed relationship scope. The source capability
policy still excludes company-dependent property values, translations, binary
content, and other ineligible fields; the label does not broaden that policy.

`OdooSavedDataWorkspaceService.prepare_refresh` provisions an Authoring
successor with a draft DataVersion. Fresh schema, access, company context,
capture plans, and protected filters are bound to that successor.
`OdooCapturePublicationService` publishes complete immutable Parquet and origin
evidence, then `WorkspaceDataVersionSourceService.accept_odoo_capture` freezes
the canonical source package. The saved repository advances its version pointer
only for a complete set. Operation receipts and optimistic revisions prevent
retries or concurrent edits from replacing accepted data with a partial result.

Atomic local publication is distinct from Odoo capture consistency. Paginated
API reads observe a bounded interval. Membership, schema, context and available
change checks detect observed drift, but cannot provide a transactionally
simultaneous database snapshot or detect every change that reverts between
checks. Capture start and finish evidence remains retained.

### Retained-version retirement

The retention page uses one registry reference query for both its informational
counts and the exact retirement blockers. The command repeats those checks in
its own transaction after authorizing the Project and protected evidence
change. It admits only an isolated older version whose capture workspace is
already closed; the latest complete version, active or additional runs, and
shared source/restore/profile references remain protected.

Before archive export, adjacent-version comparison or saved restore
preparation reads protected artifacts, the saved-data repository records an
immutable claim for each exact version. It admits adjacent claims together in
one registry transaction, sharing the DataVersion write-conflict guard with
retirement and internal capture closure. Independent readers may coexist.
The admitted actor's exact release removes a blocker. A repeat release is
idempotent, and elapsed time does not release an interrupted claim.
The claim lasts across the materializing operation without holding the
registry transaction open. A restored run's durable references continue to
protect its version after preparation releases its claim.
The page reports the outstanding claim count in the same reference query.
It cannot distinguish an interrupted synchronous reader from an active reader
by elapsed time, process restart or an empty in-memory job list.
For local saved-data reads, [read-use recovery](../../../src/impodo/application/odoo_saved_archive_use.py)
uses an [OS-owned lock](../../../src/impodo/adapters/saved_odoo_archive_locks.py)
created after authorized version admission and before the exact claim group
is registered. The registry binds the immutable file identity, content hash
and complete claim membership in one transaction. Ordinary and group archive
readers and adjacent-version comparisons hold the original descriptor through
the protected reads and terminal release. The ordinary restore-preparation
holder covers synchronous source materialization until durable run and
restore references are stored. An authorized reviewer can attempt explicit
recovery. Impodo must acquire the original unchanged lock exclusively,
recheck every owner and complete claim group, and commit release and its
audit receipts while the lock remains held. A comparison pair cannot release
partially. Missing, replaced, locked or unproved holders stay protected.
The [controlled recovery tests](../../../tests/integration/web/test_saved_odoo_read_use_recovery.py)
include process death and rejection of a live holder across processes.
Older claims without holder evidence stay protected, and releasing a restore
preparation claim never releases existing durable restore-run references.
This action deletes no captured records or artifacts.

The retention page can offer a separate closure of an open internal refresh
capture only for the selected source successor. It checks the exact capture
operation, historical configuration and parent DataVersion, requires workspace
edit authority in addition to retirement authority, and blocks ordinary
configured sources, additional references, pending project operations and
active workspace or saved-data jobs. A compact workspace-engine query checks
for existing authoring, preparation, comparison and load evidence without
materializing records. The close command rechecks the confirmed revisions,
then uses the standard workspace lifecycle CAS and audit event inside the
registry reference-check transaction. Closing is not retirement; the version
remains available. Retirement requires its own fresh confirmation and
reference check. The closure checks durable saved-data read claims, but does
not assert universal exclusive control of every workspace worker or release
any evidence.

The immutable [retirement receipt](../../../src/impodo/domain/odoo_saved_data_retention.py) binds the selected version, evidence hash,
operation, actor and original revision. An exact replay returns that receipt.
The saved list, export, restore, capture replay and new DataVersion/run/workspace
admission reject the retired version. Adjacent comparison reports unavailable
if the immediate predecessor has been retired. A successful command returns
to the saved versions and preserves their monotonic numbering.

No cleanup or workspace closure is performed by retirement. Retired evidence
remains pinned against ordinary expiration; neither the recorded capture size
nor the receipt is evidence of reclaimed disk space.

The **Review retired evidence** link opens a separate bounded metadata-only
review of an explicitly retired singleton capture. The
[`odoo_saved_cleanup` service](../../../src/impodo/application/odoo_saved_cleanup.py)
requires retention-management and protected-read authority, zero outstanding
claims, an exact immutable retirement receipt, a closed isolated root and an
available latest version. It reconciles the frozen source-package metadata
with the current and historical manifest references. Missing, extra,
inconsistent or shared artifact references fail closed. The review records
published value/origin storage references and their recorded sizes, not
physical file integrity or complete storage inventory. A fresh exact preview
hash, bounded registry recheck and operation identity are required to store
the immutable [review receipt](../../../src/impodo/domain/odoo_saved_cleanup.py).
A later changed review does not overwrite the
historical record. No protected record bytes are opened, unpinned or deleted;
universal worker admission, durable interruption recovery and evidence
disposition still require qualification before any disposal executor.

The current saved-data admission audit distinguishes materializing protected
readers from ordinary registry and metadata readers:

| Reader or worker | Current durable boundary | Remaining qualification before disposal |
| --- | --- | --- |
| Singleton package export and adjacent comparison | Independent exact saved-version read claims (two versions together for comparison), released after local artifact processing | Interrupted synchronous reader cannot be force-released without durable completion evidence. |
| Saved restore preparation | Exact read claim before creating and binding the new run and workspace; subsequent durable run/workspace/restore references block retirement | Already admitted execution and generic workspace readers need a common worker-completion and disposal fence. |
| Group adjacent comparison | Native group-version claims use the same registry conflict fence; a single group archive claim uses that native boundary when its export path is admitted | Group retirement is unavailable. Group reopen and other protected group reads must be fenced before any group disposal. |
| Capture refresh and ordinary source metadata | Current source definitions, capture operations, successor Data version lineage and pending registry operations constrain retirement. Saved-version pages read catalog/selection metadata, not captured record bytes. | Live saved-action and workspace job listings are informational, not durable proof that every worker has stopped. |
| Other admitted workspace/Data version readers | Additional run/workspace references and pending registry operations block the bounded isolated-version retirement command | Direct protected origin, snapshot, correction, preflight and preparation readers have not all been qualified under one exclusive cleanup admission protocol. |
| Metadata-only retired evidence review | Existing immutable retirement receipt, fresh root/reference checks and exact metadata-only review receipt | No physical file inspection, full orphan/history disposition, force release or disposal authority. |

### Fresh restore ownership and field decisions

Each new restoration uses a fresh run and workspace over the selected frozen
DataVersion. `OdooSavedDataProjectionRepository` checks matching project and
DataVersion ownership, source selection and manifest hashes, and artifact
integrity before attaching immutable caches. It reuses the DataVersion-owned
Parquet and protected origin artifacts without copying previous destination
approvals or execution journals.

`SavedOdooRestoreBinding` records the source owner and a fresh generation.
This dedicated admission permits a reviewed restore after a reset at the same
server address and database name. Connection identity alone does not prove
database generation. Ordinary Odoo-source transfer protections still apply
outside this retained-data entry point, and an old interrupted journal cannot
authorize recovery against the replacement database.

Before provisioning a write-capable restoration, `restore_saved_odoo_data`
checks the selected destination database generation for unfinished restore
journals in the project. An unresolved journal directs the operator to its
saved outcome before a new restore binding is created. A retry of an existing
operation finds its saved generation and retains the original run and journal.
The destination admission check repeats after configuration to detect changes
that occurred during provisioning.

`restore_saved_odoo_data` resolves the destination company with fresh access,
captures destination metadata, and calls `compile_odoo_restore` for all selected
models. The pure domain plan classifies captured fields, schema changes,
creation requirements and field policies. Matching keys cannot be excluded
or renamed through an ordinary field policy. Required related values still
need an admitted existing or incoming provider; a numeric scalar default does
not supply a relationship.

The consolidated review retains explicit exclusions and replacement field
names, reports incompatible types and missing models, and accepts reviewed
scalar defaults for new records. `apply_odoo_restore` derives each row's effective
write and verification values. Keep policies preserve current values; fill-empty
policies preserve meaningful false and zero values. Many2many replacement,
keep and additive policies distinguish record membership from record deletion.
Destination-only records and extra children are preserved.

The **How matching records are found** section also offers **Match within**
for admitted captured Many2one relationships. A saved destination profile
retains `settings_json.scopes` as a model-to-selected-field mapping alongside
its scalar keys. The composition passes those fields to the same
`DestinationMatchKeyChoice` used by ordinary transfer. Selected scope fields
are identity inputs to `compile_odoo_restore`; field policies cannot rename,
exclude or keep a different destination value for them.

The admitted scope is one direct writable stored relationship to a selected
unscoped parent that already matches exactly one destination record. Null,
missing, ambiguous or recursively scoped parents, and inbound links to the
scoped model, remain blocked. This matching scope does not itself remap source
companies; explicit reference aliases supply that separate decision. The
[load workflow](06-load-into-odoo.md#direct-parent-matching-scope)
owns the shared portable identity, matching, execution and recovery boundary.

**Use different destination values** remembers an explicit alias for an
unscoped existing-only reference dataset with one scalar key or two to three
qualified stored, searchable text or selection key components. Composite
mappings preserve the complete ordered source and destination tuples and bind
the form to the checked key order. The shared matching engine validates the
included source identity, target uniqueness,
access and non-collapsing population on every restore. This permits a saved
`Company A` reference to use existing `Company B`, including the admitted native
`account.account.company_ids` Many2many surface, without changing the source or
writing Company records. It does not establish a complete accounting backup.

[`saved_identity_alias_rule_owner`](../../../src/impodo/domain/odoo_saved_data.py)
binds remembered rules to project, saved set, source database/company/major,
profile, destination company and connection, and chosen keys/scopes.
`settings_json.identity_alias_rules` stores only a protected reference containing
`rules_id`, `rules_hash`, `artifact_hash` and `owner_key`. Exact values belong
to the separately encrypted reusable-rule artifact exposed through
[`DestinationIdentityAliasStore`](../../../src/impodo/application/transfer_identity_alias_ports.py).
[`saved_identity_alias_rules`](../../../src/impodo/web/composition/saved_odoo_restore.py)
authorizes before opening those rules; profile-revision checks reject stale
forms before decrypting. Unavailable rules require explicit replacement before
a check can save replacement values or deliberately clear them.

Each fresh restore revalidates the rules against its own data and destination
and emits new per-read evidence. It carries no prior write approval. The
[shared alias boundary](06-load-into-odoo.md#reviewed-values-for-existing-reference-records)
owns review, preflight, compilation and retained recovery semantics. Controlled
independent-installation tests exercise package import, fresh-key rebinding,
source-off destination checks, restore, independent read-back and repeat on
both majors and connection modes. They do not establish live ORM, actual
database reset or interrupted-restart qualification.

The composition continues through destination matching, dependency order,
exact transfer review, fresh preflight and `TransferExecutionService`.
Only current matching contract 18 and review contract 9 are admitted. Retired
runtime checks and reviews require a fresh destination check and newly built
and approved review; this does not retire or rewrite the retained source data.
The submitted confirmation authorizes that selected version, destination and
field policy set. Changed evidence stops execution. The shared writer journals
attempts and independently reads back the effective policy result. There is
no transaction spanning the complete restore and no whole-restore rollback.
Recovery uses the retained execution snapshot without contacting source Odoo.

### Portable archives and retention

`OdooSavedDataArchiveService` authorizes export of the exact saved version and
its historical configuration. The archive backend selects explicit schema,
company, selector, filter, scope, Parquet and origin members. With **Include
saved destinations and reference mappings**, it also includes the remembered
destination fields, matching choices, required values and separately protected
rules in the encrypted package. It never exports workspace databases, API
credentials, original encryption keys, credential workspace references or
prior write authorization. An explicitly source-only download remains available
when destination choices are stale or should not travel with the data.

The package codec authenticates the encrypted container before exposing its
members. The payload validator checks its closed metadata shape, complete
model and relationship coverage, selector and snapshot bindings, Parquet
hashes and physical schema, row counts, filters, and protected origins before
creating imported roots. Import is project-authorized before provisioning.
The UI limits uploads to 100 MiB; the codec separately bounds member counts,
member bytes and total bytes.

Import creates new DataVersion, selector, dataset, run and workspace identities.
Stable model and field column keys allow identical Parquet bytes to be
preserved. Protected filter values are rebound to the new project and data
version. `prepare_capture_origins` encrypts original source IDs, write dates
and relationship columns with the new DataVersion key. New manifests retain
the original capture interval while assigning local retention. Package-bound
operation identities let a repeated import return its existing saved version.

Archive metadata contract 2 transports closed, bounded portable destination
choices. Import rejects a retired metadata contract before provisioning and
asks the operator to download a new package. The importer creates new profile
IDs, clears credential references and re-encrypts alias rules using the new
project key and the shared owner-binding policy. It checks the existing profile
IDs in one bounded query and publishes missing profiles in one transaction.
An interrupted admission can finish the missing profile publication; repeating
an import does not undo later edits. Every restore needs fresh destination
access, matching and approval.

The saved registry pins complete DataVersions. The protected-provenance
retention callback checks those pins after authorization, so ordinary expiry
or successful-load cleanup does not remove a reusable restore point.
Explicit project deletion remains a separate authorized lifecycle action.
Progress jobs are process-local; accepted versions, operation receipts and
execution journals are durable evidence.

The [comparison service](../../../src/impodo/application/odoo_saved_data_comparison.py) checks the exact reviewed source generation, capture
configuration, access context, field and relationship coverage before reading
two retained versions. Protected source IDs identify the same records within
that generation only. The comparison joins ordinal pairs using the typed
columnar snapshots and reports complete added, changed, removed and unchanged
counts per model. Unavailable or invalid evidence produces no partial counts.
The private DuckDB comparison disables temporary storage and performs no Odoo
requests. The [controlled comparison tests](../../../tests/integration/web/test_saved_odoo_version_comparison.py)
exercise both supported majors and connection modes.

The [read-only retention view](../../../src/impodo/application/odoo_saved_data_retention.py) checks authorization and exact version ownership,
then obtains a single registry reference snapshot. It reports complete counts
and at most 50 related run details, including runs that share the Data version
without a restore binding. The manifest-recorded evidence bytes do not measure
reclaimable disk space. The [retention tests](../../../tests/integration/web/test_saved_odoo_version_retention.py)
exercise this bounded read without changing a pin, run or saved version.

Local page reads and commands use bounded synchronous scopes. Source and
destination network calls and package streaming run after local owners close.
Model-level batching and columnar snapshots remain the reuse boundary; do not
add a source-record loop that opens DuckDB or reads metadata per row.

## Contract invariants

Connection and capture checks use the shared operation policy in
[`domain/odoo/compatibility.py`](../../../src/impodo/domain/odoo/compatibility.py).
The adapters cross-check structured version information when Odoo provides it.
An official final package may append a valid calendar build date, such as
`20.0-20261015`, while its release tuple reports `20.0`. Recognition retains
the exact reported string and accepts this pair only when the release and
edition agree. Other conflicts still block connection and capture.
Unknown, malformed, or contradictory evidence cannot authorize capture. Odoo
19 retains its existing acceptance rules. Final Odoo 20 enables connection,
schema capture, bounded source capture, comparison reads, Recipe authoring,
loading, recovery, and qualified-plan Production. The live Community
and Enterprise qualification details remain available in Git history.

Target evidence is either verified `LIVE_API` capture or an unverified
`LOCAL_MANUAL` draft. A manual draft may support mapping work but cannot
authorize mapping submission. Abstract and transient models are excluded, and
related models are never silently added to the permitted scope.

Supporting-model derivation is generic and limited to direct captured
required relationship fields outside the selected write scope, plus
one-to-many child data with a captured inverse. It excludes non-exportable and
company-dependent fields, does not recursively traverse the Odoo model graph,
and never changes `intended_models`. Optional many-to-one and many-to-many
fields wait for accepted-source or Recipe intent in a later slice. A
one-to-many with a captured inverse is presented as related incoming business
data; computed, related, read-only, and inverse-managed relationships remain
Odoo managed. A usable required create default remains a checked-default
decision.

A required relationship classified as reuse existing must point to a model in
the current target-bound model catalogue. Otherwise the presenter emits a
current **Must fix** issue and `govern_complete` rejects Stage 2 completion. An
unavailable inverse-owned child model remains a **Review** finding. This proves
model availability only; Stage 3 and later checks still own source-value
coverage, identity, ambiguity, and record-level relationship resolution.

Field capture records the effective inherited field set from the connected
Odoo major. For each field, it records requirements, read-only state,
relationships, inverse fields,
and selection codes. It performs one `fields_get` request per selected model,
then at most one `default_get` request for that model's supported required
writable fields; neither request runs per field or source row. A positive
Many2one record identity can be retained only as evidence for this exact target
context. Other relational defaults and unusable scalar values are not retained.
Impodo fetches optional uniqueness metadata in one bounded model batch. If it
cannot read that metadata, it does not present a recommendation as confirmed
governance.

The verified standard Odoo 19 BOM and BOM line models use `product_uom_id`.
Odoo 20 uses `uom_id` for the same relationships. Both examined standard
Product models use `uom_id` and `uom_ids` for the inventory unit and additional
packaging units. Both examined Unit of Measure models use `relative_uom_id`,
`relative_factor` and a computed, stored `factor`. Odoo 19 retains a computed
compatibility `rounding` field. These are the native contracts in the
[Odoo 19 Unit of Measure model](https://github.com/odoo/odoo/blob/157874aad3aebef5bc9268de6e17530641107e31/addons/uom/models/uom_uom.py)
and [Odoo 20 Unit of Measure model](https://github.com/odoo/odoo/blob/576abc7f1d5d2a0b686cb4d91ded94ebe29e6a23/addons/uom/models/uom_uom.py).

The schema adapter preserves the connected database's field definitions. The
curated Unit name within Category recommendation requires the actual category
relationship in the captured schema. A relative-unit schema requires an
explicit reviewed business key until a separate recommendation for that shape
is qualified.

Business keys are explicit, versioned, and actor-confirmed. A recommendation
may come from one exact supported rule or one unambiguous Odoo uniqueness
constraint, but it remains non-authoritative until confirmation. Relationships
and matching use these portable keys rather than remembered numeric Odoo IDs.

`business_keys.py` owns recommendation policy version 2. It classifies a
preferred rule as `ODOO_ENFORCED` or `CURATED_CONVENTION`, and returns
`MULTIPLE_CANDIDATES` or `NO_SAFE_CANDIDATE` without a preferred rule when it
cannot choose safely. A curated rule is an exact model, field type, and relation
contract; a translated label or a field merely named `code`, `ref`, or `name`
does not qualify another model.

The current Odoo 19 matching-rule policy covers Country code, Language code,
Currency code, Contact reference, Company name, Product and Product variant
Internal Reference, Product category name within its parent, Unit name within
its category, BoM reference, BoM line sequence within its parent BoM, and Work
Center Usage operation name within its BoM. Convention rules carry a warning
when Odoo permits blanks or duplicates. In particular, BoM Component within
Parent BoM is not the default because the same component may legitimately
occur more than once; it remains available through the advanced editor.

For the captured company-aware Category field surface, the recommendation
includes both the parent and company relationship. The standard Odoo 20
Category model exposes this shape. Missing or incompatible metadata cannot
qualify a name-only recommendation. A previously actor-confirmed rule retains
its recorded meaning when a new recommendation policy is introduced.

`_schema_key_views` server-renders the preferred fields, scope, and description
when there is no submitted draft and no confirmed rule. A submitted draft wins
over the recommendation after validation failure, and an existing confirmed
rule wins over a later policy version. JavaScript updates the advanced editor,
but it is not required to place suggested values in the submitted form.

The authoring route binds confirmation to both the captured schema content hash
and the recommendation-policy version. `SchemaWorkspaceService.govern_complete`
requires exactly one confirmed rule per captured model before publishing new
Stage 2 governance. Recipe application continues to use `govern`, because its
saved Recipe already defines the required model subset. A used suggestion
stores its basis and policy version in backward-compatible governance evidence;
an advanced override stores only the reviewed matching shape. Page rendering
and confirmation remain local and make no additional Odoo call.

The representative browser qualification installs captured Odoo 19 evidence
for a standard Contact, an extended-standard Product with a custom legacy
field, and a custom Asset with an enforced unique constraint. It proves one
confirmation, override persistence after a validation error and reload, and a
visible unresolved custom-model blocker. Connector call vectors are recorded
after capture and must remain unchanged across every review and confirmation
request.

`reference_keys.py` owns separate Odoo 19 and Odoo 20 governed-reference
policies. A
captured parent relation may authorize a reviewed supporting model outside the
primary schema only for its exact key, scope, display fields, and read purpose.
The policy rejects write use, unrestricted metadata, extra fields, wrong
relations, and incompatible captured metadata. The supporting model therefore
remains outside the migration write scope.

## Code references

| Role | Code |
| --- | --- |
| Target company choice boundary | [`odoo_company.py`](../../../src/impodo/web/routers/odoo_company.py) |
| Schema orchestration | [`SchemaWorkspaceService`](../../../src/impodo/application/schema_workspace_service.py) |
| Purpose-specific connection check | [`OdooConnectionTestService`](../../../src/impodo/application/odoo_connection_service.py) |
| Schema governance | [`governance.py`](../../../src/impodo/domain/schema/governance.py) |
| Matching-rule recommendations | [`business_keys.py`](../../../src/impodo/domain/workspace/business_keys.py) |
| Supporting-model derivation | [`supporting_models.py`](../../../src/impodo/domain/workspace/supporting_models.py) |
| Source-aware dependency proposal | [`supporting_plan.py`](../../../src/impodo/domain/workspace/supporting_plan.py) and [`supporting_sources.py`](../../../src/impodo/domain/workspace/supporting_sources.py) |
| Reviewed supporting decisions | [`supporting_review_service.py`](../../../src/impodo/application/supporting_review_service.py), [`supporting_review.py`](../../../src/impodo/domain/workspace/supporting_review.py), and [`supporting_review_repository.py`](../../../src/impodo/adapters/duckdb/supporting_review_repository.py) |
| Downstream supporting constraint | [`SupportingMappingGuard`](../../../src/impodo/application/supporting_mapping_guard.py) and [`supporting_closure.py`](../../../src/impodo/domain/workspace/supporting_closure.py) |
| Shared portable Recipe requirements | [`extract_odoo_requirements`](../../../src/impodo/application/recipe/odoo_requirements.py) |
| Governed supporting references | [`reference_keys.py`](../../../src/impodo/domain/workspace/reference_keys.py) |
| Workflow issue projection | [`issues.py`](../../../src/impodo/application/workspace/issues.py) |
| Browser routes | [`schema.py`](../../../src/impodo/web/routers/schema.py) |
| Browser presenter | [`schema.py`](../../../src/impodo/web/presenters/schema.py) |
| Odoo-data substeps | [`schema_journey.py`](../../../src/impodo/web/presenters/schema_journey.py) and [`navigation.py`](../../../src/impodo/web/presenters/navigation.py) |
| Supporting-data presenter | [`supporting_models.py`](../../../src/impodo/web/presenters/supporting_models.py) |
| Browser review | [`workspace_schema.html`](../../../src/impodo/web/templates/workspace_schema.html) |
| Matching-rule screenshot capture | [`capture_matching_rule_screenshots.py`](../../../scripts/capture_matching_rule_screenshots.py) |
| Odoo-source eligible-field screenshot capture | [`capture_odoo_source_eligible_fields.py`](../../../scripts/capture_odoo_source_eligible_fields.py) |
| Saved source configuration and immutable version lifecycle | [`SavedOdooDataService`](../../../src/impodo/application/odoo_saved_data_service.py), [domain records](../../../src/impodo/domain/odoo_saved_data.py), and [registry persistence](../../../src/impodo/adapters/duckdb/odoo_saved_data_repository.py) |
| Independent refresh and restore workspaces | [`OdooSavedDataWorkspaceService`](../../../src/impodo/application/odoo_saved_data_workspaces.py) and [immutable source projection](../../../src/impodo/adapters/duckdb/odoo_saved_data_projection.py) |
| Source company storage | [Source company command](../../../src/impodo/adapters/duckdb/odoo_saved_source_company.py) and [schema companion](../../../src/impodo/adapters/duckdb/schema/odoo_saved_source_company.py) |
| Restore policies and checked execution | [Pure restore plans](../../../src/impodo/domain/odoo_restore.py) and [restore composition](../../../src/impodo/web/composition/saved_odoo_restore.py) |
| Saved-data routes, progress, and source access | [Router](../../../src/impodo/web/routers/saved_odoo_data.py), [jobs](../../../src/impodo/application/odoo_saved_data_jobs.py), and [source composition](../../../src/impodo/web/composition/saved_odoo_data.py) |
| Portable archive lifecycle | [Archive service](../../../src/impodo/application/odoo_saved_data_archive.py), [backend](../../../src/impodo/adapters/duckdb/odoo_saved_data_archive.py), [semantic validation](../../../src/impodo/adapters/duckdb/odoo_saved_data_archive_payload.py), [import ownership](../../../src/impodo/adapters/duckdb/odoo_saved_data_archive_import.py), and [encrypted codec](../../../src/impodo/adapters/odoo_saved_data_package.py) |
| Saved-data documentation capture | [`capture_saved_odoo_data.py`](../../../scripts/capture_saved_odoo_data.py) |
| Local reader | [`local_odoo_reader.py`](../../../src/impodo/adapters/odoo/local_reader.py) |

## Evidence and state

The model catalogue records the available scope. The schema catalogue binds
models, fields, types, requirements, selections, relations, and target
provenance. It may also carry one unconfirmed refresh candidate while its
current content hash continues to identify the published schema. In file mode,
`SchemaGovernance` binds the confirmed business-key rules to that exact schema
revision.

Stable technical model and field names are evidence; translated UI labels are
presentation. Numeric database IDs must not become portable identities.
Supporting groups and workflow issues are derived projections of the current
schema and model catalogue, not a second mutable evidence store.

## Completion and navigation

File mode completes only when both the schema catalogue and schema governance
exist and no required reuse dependency is absent from current model discovery;
it then unlocks Match data. Odoo source mode completes its first responsibility
when the eligible schema exists, then unlocks the bounded capture and freeze
responsibility.

The captured file-mode target is fresh evidence owned by the current
DataVersion. Optional Recipe publication can compile required portable Odoo
semantics, but the server identity, schema capture, and credentials never
become Recipe meaning. Project-owned application planning belongs to the
integrated Test workflow.

## Invalidation and recovery

An unchanged schema check does not invalidate dependent evidence. Detecting a
change preserves the current revision while the data manager reviews the
candidate. Confirming that candidate invalidates dependent mapping revisions
and later artifacts. Governance changes retain their existing invalidation
boundary. Local draft capture is a deliberate development path and may not be
presented as live Odoo evidence. Connector failures must retain the upstream
cause instead of being reduced to a generic browser status.

When field capture detects that the saved model catalogue belongs to older
read access, `SchemaWorkspaceService` raises
`OdooModelCatalogRefreshRequired`. The schema reader refreshes model discovery
once and repeats the field read with fresh identity verification. Both the
browser request and Recipe background job use this recovery. Model discovery
keeps the selected scope and current schema evidence. An existing live schema
still uses candidate comparison and explicit confirmation of changes.

Only this stale-catalogue failure triggers recovery. Authentication, transport,
target, and field-validation failures retain their normal handling. If access
changes again during the retry, the operation stops and retains the current
schema and saved choices.

## Odoo compatibility and performance

Model selection and matching-key confirmation run their complete local command
and recovery rendering through `run_local_operation`. Metadata capture and
model discovery publish in bounded synchronous local phases that close before
Odoo reads and before a retry. Capturing metadata still checks the same access,
target, source, and stale-evidence bindings. Both Odoo 19 and Odoo 20 retain
local and remote access coverage.

The [stage performance regressions](../../../tests/integration/web/test_stage235_performance.py)
exercise successful confirmation and rejected
matching keys, including unchanged evidence after rejection. They bound SQL
statements as well as physical opens. The shared schema counter now includes
linkage and Data version store checks; earlier engine-only measurements below
record the counter coverage of their original build.

Opening `/workspaces/{workspace_id}/schema` renders saved evidence through
`run_workspace_page_read`. The worker retains database handles for that page read and
closes them before returning. This avoids repeated database opens and keeps
the event loop responsive to other requests. Opening the page does not call
Odoo or refresh evidence; capture and change checks remain explicit actions.

The route passes its
[`SourceReviewPage`](../../../src/impodo/application/browser_queries.py)
into the schema presenter, so the
presenter reuses the workspace state and source package that the route verified.
Each request still checks source lineage and package hashes. The access
middleware supplies an admission callback that resolves authorization and
applies its local route policy before page construction in the same bounded
worker. The isolated fixture opens each of its four database owners once:
registry, Workspace linkage, Workspace engine, and Data version.

The route also passes one authorized
[`RunSetupPage`](../../../src/impodo/application/run/setup_service.py)
to the presenter. Routing, Odoo requirements, and Test recovery reuse its
selection, including an absent setup.
[`RunOdooRequirementsUseCase.for_selection`](../../../src/impodo/application/run/odoo_requirements.py)
retains Project access and selected Recipe hash checks. Active Test recovery
uses a [scalar required-default blocker count](../../../src/impodo/adapters/duckdb/migration_run_planning_repository.py)
instead of loading application bundles and complete issues. This display
count grants no recovery authority; full evidence checks remain in command
and review readers. Production retains its
qualified Cutover plan check and does not enter Test recovery.

The schema presenter shares its safe read-credential status with the read-key
dialog only when the resolved credential owner and target are identical.
Another owner requires a separate status read. Status is discarded after the
request; capture and refresh commands still retrieve and validate current
credentials independently.

Database schema checks use
[`read_table_columns`](../../../src/impodo/adapters/duckdb/schema/structure.py)
to read ordered columns in one catalogue query instead of
issuing a query per table. Each check remains fresh, including after a schema
change on the same connection. Retaining database owners does not cache
verification or combine repository transactions across stores.

Supporting-model derivation is one bounded pass over the captured fields plus
local catalogue joins. It performs no recursive graph walk and adds no network,
per-model, per-field, or per-row request.

The separate source-aware proposal query makes four bulk application reads,
independent of table row counts or dependency-edge counts. In the composed
local fixture, one retained read operation opens the registry, canonical
Workspace, Data version, and workspace engine once each. Its regression test
requires four physical connections, at most four schema checks, and zero lock
retries. This is structural fixture evidence, not a live latency claim. The
planner makes no database or Odoo call and adds no work to the current page.

The reviewed-decision page adds two bulk reads, independent of relationship
count, within the existing retained page operation. The action-rich fixture
requires at most six physical connections, at most six schema checks, and zero
lock retries. Rendering and saving perform no Odoo read. Two reviewed edges
using Countries share one metadata/record request group and one lookup
publication. The capture fixture proves that no retained DuckDB owner crosses
the Odoo boundary and that a schema change during the read publishes no old
lookup. These are controlled fixture results, not live latency measurements.

Read capability is explicit and narrow: model catalogue, metadata, target
fingerprint, and planned record requests. Batch metadata and record reads by
model. Never call `fields_get`, selection providers, or relationship catalogues
inside a source-row loop.

A schema check performs the same bounded metadata read as an initial capture:
one `fields_get` request and at most one `default_get` request per selected
model, plus the bounded constraint batch. Candidate comparison and confirmation
run locally. Confirmation does not call Odoo again and introduces no per-field
or per-row requests.

A stale-catalogue recovery adds at most one model-discovery read and one repeat
of the bounded field check. A normal field check adds no model-discovery call.
The model-discovery read and its persistence run in the synchronous worker.

Odoo 19 inherited fields and dynamic selections must come from the connected
database. Do not hard-code a standard-only catalogue when custom modules are in
scope.

## Verification

The Stage 2 substep screenshots have not been refreshed. The isolated browser
fixture could not bind a loopback port, native browser access timed out, and
Playwright was unavailable without network access. The user guide retains the
unchanged Odoo-source relationship illustration and omits the previous
file-Authoring layout images. The matching-rule capture helper now targets the
substeps and collapsed editors for a later permitted capture.

- [Restore field, membership, schema and value policies](../../../tests/domain/test_odoo_restore.py).
- [Saved definitions, immutable versions, profiles and operation persistence](../../../tests/integration/duckdb/test_odoo_saved_data_repository.py).
- [Offline restore projections, retry and source-company ownership](../../../tests/integration/web/test_saved_odoo_workspace_projection.py).
- [Source-company forward upgrade and protected hash checks](../../../tests/integration/duckdb/test_saved_source_company_upgrade.py).
- [Restore policies through transfer matching and execution compilation](../../../tests/application/workspace/test_saved_odoo_transfer.py).
- [Direct existing-parent matching and execution](../../../tests/application/workspace/test_scoped_odoo_transfer.py) and [ordinary and saved scope-choice protection](../../../tests/integration/web/test_transfer_matching_scope_choices.py).
- [Saved scoped field policies, fresh preflight, compilation and independent reconciliation](../../../tests/application/workspace/test_scoped_saved_odoo_transfer.py) cover both majors and local/remote fictional metadata. Actual Odoo writes and a complete browser restoration remain separate qualification.
- [Saved reference aliases, scoped parents, native account company membership, recovery and fresh-key rebinding](../../../tests/application/workspace/test_aliased_saved_odoo_transfer.py), [encrypted rule storage](../../../tests/integration/protected_evidence/test_destination_identity_aliases.py) and [saved-profile forms](../../../tests/integration/web/test_saved_identity_alias_choices.py) cover the bounded alias capability. Raw rules stay out of profile settings and public review evidence.
- [Encrypted package format and rejection of malformed containers](../../../tests/integration/artifacts/test_odoo_saved_data_package.py).
- [Independent-installation archive round trips](../../../tests/integration/web/test_saved_odoo_archive_lifecycle.py) cover Odoo 19 and 20 with local and remote source metadata, new keys, filter rebinding, no source access, retry, malformed metadata, and authorization rejection. These are controlled fixtures; they do not qualify live ORM behavior or a complete Chart of Accounts.
- [Composed multi-company saved data browser routes](../../../tests/integration/web/test_company_saved_data_routes.py).
- [Saved-data browser routes and destination review](../../../tests/integration/web/test_saved_odoo_data.py), [initial and repeated source capture](../../../tests/integration/web/test_saved_odoo_data_refresh_lifecycle.py), and [checked restoration through the assembled application](../../../tests/integration/web/test_saved_odoo_restore_flow.py).
- [Assembled saved-alias restoration](../../../tests/integration/web/test_aliased_saved_restore_flow.py) runs one method with four Odoo 19/20 and local/remote cases. Each captures two models into encrypted provenance and Parquet, retains protected profile choices, disables source access, then restores and independently verifies twice through the shared execution flow and a fictional write adapter. Eight verified restores retain stable destination record IDs without duplicate creates. A repeat may reassert writes. This does not qualify live ORM behavior, independent package import or a same-endpoint database reset.

Fresh saved-data page screenshots were not captured during this implementation:
the execution sandbox rejected browser Mach registration, and native browser
access timed out. The user guide's illustration shows the existing verified
source-field selection step. It is not presented as visual verification of the
new saved-data page. The reproducible capture script remains available for an
environment that permits browser capture.

- [Supporting closure and conflicting business choices](../../../tests/domain/workspace/test_supporting_closure.py)
- [Portable supporting decisions in Recipes](../../../tests/domain/recipe/test_supporting_decisions.py)
- [Consumer freshness and bulk metadata reads](../../../tests/application/workspace/test_supporting_mapping_guard.py)
- [Lookup freshness across scoped permission evidence](../../../tests/application/workspace/test_supporting_lookup_freshness.py)
- [Primary and supporting remote-access probes](../../../tests/integration/web/test_supporting_read_access.py)
- [`tests/integration/duckdb/test_workspace.py`](../../../tests/integration/duckdb/test_workspace.py)
- [`tests/integration/odoo/test_local_reader.py`](../../../tests/integration/odoo/test_local_reader.py)
- [`tests/application/workspace/test_odoo_connection.py`](../../../tests/application/workspace/test_odoo_connection.py)
- [`tests/application/workspace/test_schema_governance.py`](../../../tests/application/workspace/test_schema_governance.py)
- [`tests/domain/workspace/test_business_keys.py`](../../../tests/domain/workspace/test_business_keys.py)
- [`tests/domain/workspace/test_supporting_models.py`](../../../tests/domain/workspace/test_supporting_models.py)
- [`tests/domain/workspace/test_supporting_plan.py`](../../../tests/domain/workspace/test_supporting_plan.py)
- [`tests/domain/workspace/test_supporting_sources.py`](../../../tests/domain/workspace/test_supporting_sources.py)
- [`tests/application/workspace/test_supporting_data_plan.py`](../../../tests/application/workspace/test_supporting_data_plan.py)
- [`tests/application/workspace/test_supporting_review.py`](../../../tests/application/workspace/test_supporting_review.py)
- [`tests/integration/web/test_supporting_review.py`](../../../tests/integration/web/test_supporting_review.py)
- [Company-list policy boundaries](../../../tests/domain/execution/test_company_reference_policy.py)
- [Local and remote account company review](../../../tests/integration/web/test_account_company_supporting.py)
- [Constant company chooser and parent-field placement](../../../tests/integration/web/test_constant_company_list.py)
- [Singleton company preparation and batched reads](../../../tests/domain/preparation/test_constant_list_relationships.py)
- [Constant company-list mapping in the browser](../../../tests/integration/web/test_constant_company_list.py)
- [Constant list relationship preparation](../../../tests/domain/preparation/test_constant_list_relationships.py)
- [Account company Recipe publication and rebinding](../../../tests/domain/recipe/test_account_company_references.py)
- [`tests/application/workspace/test_workflow_issues.py`](../../../tests/application/workspace/test_workflow_issues.py)
- [`tests/integration/web/test_schema_presenter.py`](../../../tests/integration/web/test_schema_presenter.py)
- [`tests/integration/web/test_stage12_page_loading.py`](../../../tests/integration/web/test_stage12_page_loading.py)
- [`tests/application/run/test_setup_page.py`](../../../tests/application/run/test_setup_page.py)
- [`tests/application/run/test_odoo_requirements.py`](../../../tests/application/run/test_odoo_requirements.py)
- [`tests/integration/duckdb/test_schema_structure.py`](../../../tests/integration/duckdb/test_schema_structure.py)
- [`tests/integration/web/test_stage2_supporting_models.py`](../../../tests/integration/web/test_stage2_supporting_models.py)
- [`tests/integration/web/test_target_workflow.py`](../../../tests/integration/web/test_target_workflow.py)
- [`tests/integration/web/test_schema_capture_recovery.py`](../../../tests/integration/web/test_schema_capture_recovery.py)
- [`tests/e2e/test_stage2_matching_rules.py`](../../../tests/e2e/test_stage2_matching_rules.py)

Verify inherited fields, selection normalization, business-key revisioning,
read-only capability, batched requests, invalidation, and both source modes.

## Related documentation

- [User guide: save and restore clean Odoo data](../../user/guides/saved-odoo-data.md).
- [Workflow responsiveness qualification](../../plans/09-responsive-workflow-liveness-and-navigation.md)
- [User guide: Odoo data](../../user/workflow/02-odoo-data.md)
- [Workflow evidence lifecycle](../contracts/evidence-lifecycle.md)
- [Platform support and testing](../reference/platform-support-and-testing.md)
- [Architecture decisions](../../decisions/README.md)
