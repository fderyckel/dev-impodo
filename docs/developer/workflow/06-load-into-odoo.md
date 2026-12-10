---
audience: developer
stage: load
status: current
---

# Load into Odoo

## Responsibility

Load into Odoo validates the current execution scope, journals every planned
write, executes the reviewed dependency order through a write-only capability,
and reconciles affected records through a separate read capability.

It does not provide a generic Odoo client or whole-migration rollback.

Scoped incoming relationships keep their full business key through saved
execution and read-back. For example, an existing customer and a new customer
can both depend on a newly created payment term in one company. Execution
creates the term first and retains both dependencies after reopening the
workspace. Nested company lookups receive only the fields frozen in the
reviewed snapshot, with no additional parent write permission.

The shared [customer practice runner](../../../scenarios/impodo-practice/v1/README.md)
exercises this relationship and the separate generated-schedule update through
normal application services. Its controlled and live receipts describe the
exact acceptance scope; it does not launch a browser.

## Contextual user guidance

Load-order, confirmation, recovery, verification, and correction headings
link directly to their user-guide sections. The shared
[guide-help contract](00-project-setup.md#data-manager-concept-and-guide-help)
owns these static links and their coverage checks.

## Entry conditions

The current final-review report must be `READY`; its execution snapshot,
preflight hash, mapping, target fingerprint, writable fields, and dependency
order must still match. The target must be explicitly allowed for the practical
rehearsal path and the actor must provide or have already stored the required
write-role credential.

Normal loading and recovery support Odoo 19 and final Odoo 20 without a
version-specific opt-in switch. The shared compatibility policy enables final
Odoo 20 `WRITE`, `RECOVER`, and `PRODUCTION` operation decisions. It continues
to block Odoo 20 prerelease builds, SaaS series, and other major versions.
Production retains its qualified-plan, same-major, target, access, and evidence
checks.

The 2026-10-08 controlled Odoo 20 write canary proved one synthetic Contact
create, exact read-back, and repeat identity match against final Enterprise
Runbot. The later browser load canary
exercised the authenticated file-to-Odoo browser routes, live preflight,
separate confirmation, background execution journal, and automatic
reconciliation. It created and verified three synthetic Contacts with no
updates, fallout, or unknown outcomes on Enterprise Runbot. The local Community
qualification then verified the Local-mode shell and JSON-2 contracts for nine models. It
also repeated the same file-to-Odoo route journey against final Odoo 20
Community, where the journal recorded three creates and reconciliation
verified all three. This evidence supports the declared normal-load boundary.
Visual JavaScript browser behavior, interrupted-write recovery, completed-load
correction, non-Contact execution, Integrated Test, and transfer remain known
live-acceptance coverage gaps to resolve as encountered. These are limits of
that recorded canary, rather than version-specific product restrictions.

## Odoo-to-Odoo transfer boundary in Stage 6

The Odoo-source Authoring variant binds exactly two credentials. `SOURCE_FETCH`
captures and freezes the source. `DESTINATION_TRANSFER` is the second and final
key and belongs only to the different same-major destination. The supported
paths are Odoo 19 to Odoo 19 and final Odoo 20 to final Odoo 20. The destination
key is used for matching, preflight, confirmed loading, and read-back; the
source key is never substituted for it and no third credential role is
introduced.

### Rows to use in a transfer

The current destination-matching contract uses the same guided
`RowInclusionPolicy` used by file mappings. The data manager authors it on
**Match destination data**, checks the population, reviews protected decisions,
and confirms exact exclusions before building transfer order or review.
Zero retained rows and cannot-evaluate values remain blocking. A rule edit
retires the previous order, review approval, and preflight through the existing
matching-plan publication boundary.

[`evaluate_transfer_row_inclusion`](../../../src/impodo/application/transfer_row_inclusion.py)
projects all rule columns once per dataset before evaluating rows.
[`CategoricalCoverageService.source_condition_rows`](../../../src/impodo/application/workspace/mapping/categorical_coverage.py)
preserves exact text, blanks, and Boolean values. It deliberately bypasses
the identity projection's trimming and false-to-blank normalization.
[`row_is_included`](../../../src/impodo/domain/mapping/row_inclusion.py) and
`source_condition_matches` remain the authoritative Python evaluators. There
is no repository or Odoo access inside the rule loop and no new native route.

[`confirm_destination_row_inclusion`](../../../src/impodo/domain/workspace/destination_matching.py)
checks the submitted plan hash and records its population hash. The hash binds
source and schema evidence, policy meaning, original counts, and rule, manual,
and unreferenced decisions for every dataset. Preflight and load preparation
carry confirmation only when a fresh evaluation produces that same population.
`ROW_INCLUSION_SCOPE_DRIFT` prevents a changed rule from inheriting approval,
even when the retained row count happens to be unchanged.
[`compile_transfer_execution_snapshot`](../../../src/impodo/application/transfer_execution_service.py)
also re-evaluates the frozen rule operands before omitting rows. Included
owners whose dependencies were excluded remain blocked by the existing
relationship checks. Recovery retains the journal's exact compiled snapshot.

`GET /destination-matching/rows-to-use` renders up to 100 protected decisions
per page under the workspace prefix. It requires protected-evidence read
access and performs one bulk operand projection. The confirmation POST uses
`run_local_operation` and performs no remote call. Its route regression bounds
connections at six: two request-binding reads and four operation owners. It
also bounds schema checks at one. The page projection uses `run_page_read`.
These are isolated-fixture connection measurements, not live latency claims.

The authenticated 1440 by 1024 captures and keyboard checks are reproducible
with [`capture_transfer_row_inclusion.py`](../../../scripts/capture_transfer_row_inclusion.py).
Focused coverage lives in
[`test_transfer_row_inclusion.py`](../../../tests/application/workspace/test_transfer_row_inclusion.py)
and the [route regression](../../../tests/integration/web/test_transfer_row_inclusion.py).

The opt-in [`qualify_row_inclusion_recipe.py`](../../../scripts/qualify_row_inclusion_recipe.py)
passed against final remote Odoo `20.0+e` on 2026-10-31. It published a real
Recipe from two fictional rows, applied it to three fresh rows, required
confirmation of the new two-included/one-excluded population, and prepared
only the two included Contacts. A scoped JSON-2 canary created and read back
those two Contacts, verified the excluded reference was absent, and removed
the synthetic records. This qualifies Recipe reuse and the scoped adapter
canary. It does not qualify the execution journal or a transfer between two
live Odoo servers. The [canary safety tests](../../../tests/integration/odoo/test_row_recipe_qualification.py)
cover explicit write authorization and cleanup after a lost create reply.

The separate [`qualify_row_inclusion_transfer.py`](../../../scripts/qualify_row_inclusion_transfer.py)
qualified the complete transfer path on 2026-10-31 between disposable LOCAL
Community `20.0-20261015` and REMOTE Enterprise `20.0+e` servers. The LOCAL
image was `odoo@sha256:d5e3a26baa044867c826dddc09058f10e2582706bf83c146ea04fea889720c76`.
The scalar Contact cases passed in both directions, with and without a
controlled interruption after the first accepted `Model.load()` batch. Recovery
reopens durable application state with the same private vault and resumes the
original journal and execution snapshot. Each case verifies two included rows,
absence of the excluded row, a repeat match with no creates, and fixture
cleanup. The [runner safety tests](../../../tests/integration/odoo/test_row_transfer_qualification.py)
cover explicit write authorization, accepted-reply interruption, and exact
cleanup after a lost unlink reply. Failed cleanup retains a private temporary
manifest of the synthetic references so a later check can resolve that exact
namespace.

`DestinationMatchingService` performs bounded metadata and natural-key reads
for every frozen source model. It resolves generic many-to-one and many-to-many
evidence and normalizes inverse one-to-many metadata to the writable
many-to-one field. Most models can select one text key and up to two additional
text or integer components. `CategoricalCoverageService.source_identity_counts`
keeps this exact identity scan separate from the 1,000-choice interactive
value-matching control. Destination reads use exact key domains in deterministic
chunks of 500 and allow one additional row per chunk to detect truncation. The
full ordered tuple is used for match counts, binding hashes, review, preflight,
relationship resolution, and execution. This supports the current 10,000-row
Odoo capture boundary without one broad first-field query.

### Direct parent matching scope

Destination-matching contract version 18 and transfer-review contract version 9
bind an optional single `scope_fields` entry and its selected parent dataset.
The **Match within** control uses
[`destination_match_scope_candidates`](../../../src/impodo/application/destination_matching_service.py)
to offer captured, writable, stored Many2one relationships admitted by the saved
relationship decision or its approved inverse One2many. The related model must
be selected and use an unscoped scalar identity. Ordinary transfer additionally
admits one native integer key within a qualified direct scope. Its field and
Many2one scope need verified stored, searchable, non-company-dependent metadata.
A single exact typed frozen projection avoids the legacy text normalization;
the typed key preserves zero and negative numbers and rejects text, Boolean
and missing values. The capability is explicitly enabled by ordinary matching,
preflight and load preparation, not saved restore or company-group matching.
Every reached parent must match exactly one existing destination record or be
qualified for creation under the ordinary transfer's own explicit policy.
The incoming-parent capability is bounded to one direct scope, one stored
writable searchable text or integer child key, and one stored writable
searchable unscoped text/Selection parent key. Neither record can have an
existing-only policy or a mapped identity. This capability is not admitted in
saved restoration or grouped transfers.

[`captured_scope_references`](../../../src/impodo/domain/workspace/portable_identity.py)
joins protected source relationship origins to the parent's reviewed scalar
identity. `scoped_identity` combines the child's scalar key with that portable
`BusinessReference`. Source counts therefore distinguish equal child keys under
different parents. Matching reads unscoped parents first, then sends bounded
exact child key-and-parent domains for existing parents. If a reviewed
parent is absent, its children's identities remain portable but require no
physical child lookup. The shared compiler uses a hard incoming relationship
dependency and retains the portable parent BusinessReference as scope.
The shared loader rechecks the parent and child identity before journaling,
and rechecks each later create wave after the parent has actually been created;
unexpected generated children block the import rather than create duplicates.
Numeric source and destination IDs remain
inside the protected evidence or current read boundary; they do not enter the
portable scope key or matching plan.

Review binds the selected relationship and parent dataset. Fresh preflight and
load preparation repeat the same scope choice. The execution compiler uses the
existing `ExecutionDataset.scope_fields` and row `business_scope` contracts;
canonical target-scope resolvers carry portable parent references through the
shared writer, read-back and retained recovery snapshot. Only matching version
18 and review version 9 are accepted. Readers reject retired checks and reviews
with an instruction to check the destination again, then rebuild and approve
the transfer review. The frozen source remains unchanged. No obsolete reader
or alternate serialization path is retained for those responsibilities.

The [workspace projection](../../../src/impodo/adapters/duckdb/serialization.py)
inspects only the version envelope to recognize a retired transfer check or
review. It exposes a transient `transfer_evidence_recovery_step` without
rewriting stored rows, source data or journals during a GET. A retired match
removes matching/order/review/approval from the in-memory projection; a retired
review keeps current matching and ordering. Malformed, future or corrupt
current evidence still raises instead of being silently retired.

Workspace engine schema version 11 stores the destination matching and
transfer review contract versions with the compact navigation progress.
The version 10 upgrade reads the saved version envelopes once in the schema
transaction and preserves the source and journal rows. The navigation reader
uses those two version fields to apply the same recovery policy. A retired
match clears matching and later progress, while a retired review keeps
matching and ordering progress. Subsequent navigation reads remain bounded
and use the compact summary. The
[navigation projection tests](../../../tests/integration/duckdb/test_transfer_navigation.py)
also cover the populated upgrade and both Odoo majors.

The shared page notice **Refresh the destination review before loading** keeps
source access available and points to the fresh check or review action. A
current preflight report may remain as a non-authorizing journal receipt.
Direct execute and resume still require the complete current matching, review,
approval and preflight binding; the receipt alone grants no write authority.
An interrupted outcome must be inspected first, and a retired approval cannot
resume its writes. The
[projection tests](../../../tests/integration/duckdb/test_retired_transfer_projection.py),
[direct admission tests](../../../tests/application/workspace/execution/test_transfer_approval_admission.py)
and [notice tests](../../../tests/integration/web/test_transfer_evidence_notice.py)
cover these boundaries. The notice tests perform no database opens.

A null scope, incomplete source origins, missing or ambiguous parent identity,
unqualified missing destination parent, recursively scoped parent, or inbound relationship
to a scoped model is blocked in this increment. Duplicate child keys within the
same parent remain identity issues. Qualified Product Categories use their
separate governed complete-path behavior. Choosing the operation company or a company
as a matching scope does not introduce a source-to-destination company alias.
Scoped identity issues do not use the scalar-only manual row-exclusion path;
that action is blocked and its scalar duplicate listing is suppressed. Guided
row-inclusion rules remain available and retain their existing confirmation.

[Scoped transfer tests](../../../tests/application/workspace/test_scoped_odoo_transfer.py)
cover the shared matching and execution path, including Odoo 19 and Odoo 20
with local and remote metadata. The [native scoped integer tests](../../../tests/application/workspace/test_scoped_integer_odoo_transfer.py)
exercise typed exact lookup domains, shared load, before-write interruption,
lost acknowledgement, read-back, repeat matching, and bounded read calls on
both majors and modes. The
[incoming direct scope tests](../../../tests/application/workspace/test_incoming_direct_scope_transfer.py)
cover mixed existing/missing and all-missing parent populations, hard order
even for nullable scope metadata, interrupted parent and child creation,
reconciliation, repeated matching and absence of unnecessary child reads.
The native Odoo 20 LOCAL-to-LOCAL disposable qualification on 8 December
2026 passed both the shared BoM-plus-owned-line and missing shared
Category-plus-Product scenarios (application build
`sha256:8e60fa4b04f3d1ad2f7d24e29cccadd441c54fd9c458d02d3d42000bc921d7ec`).
Each scenario created exactly two rows, independently reconciled all outcomes,
reported zero unknown or fallout, matched every record without duplicate
creates on repeat, preserved the source and supporting records, and verified
fixture cleanup. The Product scenario also verified the generated variant.
The generic [persisted integer regression](../../../tests/integration/odoo/test_persisted_scoped_integer_qualification.py)
protects the real Parquet typed-value boundary in both majors and modes. Native
Odoo 19 Product/BoM, broader connection and platform qualification are not
implied by these bounded results.
The
[scope-choice route tests](../../../tests/integration/web/test_transfer_matching_scope_choices.py)
cover the browser projection, submitted choices and saved-profile protections.
[Saved scoped-transfer tests](../../../tests/application/workspace/test_scoped_saved_odoo_transfer.py)
cover restore policies through matching, review, fresh preflight, compilation
and independent reconciliation, including wrong-parent fallout. They do not
execute an actual Odoo write or qualify a complete browser restoration.
The [load-preparation route test](../../../tests/integration/web/test_scoped_transfer_load.py)
checks that both destination read phases reach snapshot compilation without
constructing a writer.
These are controlled tests, not live ORM or latency qualification. No new
visual browser capture was produced for this control.

### Reviewed values for existing reference records

**Use different destination values** adds an explicit alias between a captured
reference key and a different existing destination key. The generic boundary
admits only `reference_only` or `reuse_only` datasets with no identity scope.
Ordinary and saved workflows admit the existing single scalar key or two to
three stored, searchable, context-independent text or selection components
whose source and destination metadata are qualified. An explicit capability
gate excludes composite aliases from the company-group path. Composite
mappings use exact ordered tuples and no numeric, scoped or hierarchy
components. The target must exist uniquely and be accessible.
Aliases cannot name an excluded or unknown source, merge retained source
identities, create a missing reference or enable writes to it. Unmapped source
keys retain their ordinary matching meaning. An aliased reference can be the
already existing parent of a scoped child.

[`resolve_transfer_identity_aliases`](../../../src/impodo/domain/workspace/transfer_identity_aliases.py)
derives effective destination identities while preserving frozen rows, origins,
ordering and source identities. Destination-matching contract version 18 stores
only alias counts and bindings to the rule and complete included populations.
Transfer-review contract version 9 carries `identity_alias_binding_hash` and
`identity_alias_count` per dataset. Stage 5's **Reviewed destination values**
notice displays those counts and a return link; it does not display raw rules.
`DESTINATION_IDENTITY_ALIAS_DRIFT` blocks changed choices even when matching
record counts and target IDs happen to stay the same.

[`DestinationIdentityAliasStore`](../../../src/impodo/application/transfer_identity_alias_ports.py)
separates the application from
[`ProtectedDestinationIdentityAliasStore`](../../../src/impodo/adapters/protected_destination_identity_aliases.py).
The adapter encrypts exact per-read rules and binds them to workspace, frozen
source, destination, credential, principal, permissions, context, schema and
record evidence. Reusable profile rules are a separate encrypted artifact.
Alias-specific fields in public matching/review payloads and profile settings
retain hashes, counts and protected references. Authorized execution data retains the original
`source_identity` and effective mapped business identities and references; this
is the existing data-plane contract, not a claim that all execution artifacts
exclude business values. Numeric Odoo IDs remain inside protected evidence or
runtime lookups.

[`read_destination_identity_aliases`](../../../src/impodo/web/composition/identity_aliases.py)
requires protected-evidence access inside one bounded local operation before
the preflight or load-preparation route reads source rows or Odoo. Fresh reads
reapply the approved rules and compilation requires their exact protected
evidence. The shared writer, independent reconciliation and recovery consume
the mapped business references from the frozen execution snapshot.
[`identity_alias_form_rows`](../../../src/impodo/web/presenters/identity_alias_forms.py)
and its form helpers bound the editable draft and preserve invalid submissions
without accepting them. Composite inputs render each component, bind the
protected tuple mapping to the selected field order and reject stale key
changes before destination lookup. Source identity rows are reused from the
existing scan; destination tuple lookups use the shared bounded exact-key
requests. Unavailable saved rules require an explicit replacement
decision; blank replacement choices clear them. No new record-level query or
DuckDB connection loop is introduced by these controls.

Controlled coverage includes
[ordinary aliases and Many2many links](../../../tests/application/workspace/test_aliased_odoo_transfer.py),
[composite existing-only aliases and scoped references](../../../tests/application/workspace/test_composite_aliased_transfer.py),
[saved policies, scoped parents, native account company membership and read-back](../../../tests/application/workspace/test_aliased_saved_odoo_transfer.py),
[domain rules](../../../tests/domain/workspace/test_transfer_identity_aliases.py),
[encrypted evidence](../../../tests/integration/protected_evidence/test_destination_identity_aliases.py),
[matching forms](../../../tests/integration/web/test_destination_identity_alias_routes.py),
[saved-profile choices](../../../tests/integration/web/test_saved_identity_alias_choices.py)
and [encrypted replay through preflight and load preparation](../../../tests/integration/web/test_aliased_transfer_load.py).
[Assembled source-off restoration](../../../tests/integration/web/test_aliased_saved_restore_flow.py)
also covers real capture publication, Parquet and protected origins, encrypted
saved-profile rules, fresh matching/review/preflight, shared execution with a
fictional write adapter, and independent read-back. Four Odoo 19/20 and
local/remote cases each restore twice without source reconnect, preserving
target IDs and creating no duplicates. The same fixture also exercises an
independent installation's encrypted package import, freshly protected rules
and two source-off restore and read-back runs with composite identities in
all four version/mode cases. Repeated restoration may reassert writes; this
is not a zero-write-repeat guarantee. These are controlled adapter tests,
not live Odoo round trips, browser screenshots or platform latency evidence.

### Destination matching and transfer review

The current destination-matching contract separates four Stage 4 handling
modes. `transfer` permits reviewed creates and updates according to the later
model policy. `reuse_or_create` reuses exact matches unchanged and permits only
minimum creation for missing identities.
`reuse_only` requires every retained captured identity to exist exactly once
and prepares no writes for that model. `reference_only` is the destination
setup boundary for models such as Company and Work Center. The service starts
from non-reference transfer rows, follows protected captured relationships,
and checks only the reached setup rows. It records other frozen setup row
numbers as `unreferenced_source_row_numbers`; the execution snapshot omits
them without changing source evidence. A missing referenced row blocks, while
unreferenced rows do not. Both no-write modes are compiled to the Stage 5
`reuse_only` policy, so their matched rows can resolve relationships but can
never create or update destination records. The Stage 5 page renders that
policy as a locked choice, and its build route derives `reuse_only` from the
saved Stage 4 handling instead of trusting a submitted policy value.

`resolver_origin_for_destination_handling` connects those transfer choices to
the existing relationship contract. `transfer` and `reuse_or_create` use
`ResolverOrigin.TARGET_THEN_DATASET`; `reuse_only` and `reference_only` use
`ResolverOrigin.TARGET_CATALOG`. The compiler maps `reuse_or_create` to
`MappingTargetMode.CREATE` with `on_existing="unchanged"`. Destination matching
uses that canonical meaning when it classifies a missing destination
relationship as an incoming record or a blocker.

`compile_odoo_relationship_datasets` then joins each Stage 4 relationship to
its saved Stage 2 edge decision. At this point the related dataset's reviewed
source columns and destination key fields are both available, so the compiler
can produce the canonical `RelationshipMapping` and `RelationshipResolver`
without using a numeric Odoo ID. An exact saved edge or its reviewed inverse
one-to-many edge must authorize a non-self relationship. Stage 5 runs
`extract_dataset_dependency_edges` over these derived mappings and feeds the
result to the shared scheduler. Target-catalog relationships produce no
incoming dependency; hybrid relationships produce hard or deferrable edges
from the canonical required-on-create meaning. A many-to-many relationship
currently requires a single-field reviewed business key; a composite key is a
precise blocker because the canonical list provider cannot yet represent a
composite list item.

When that tuple is blank or repeated,
`CategoricalCoverageService.source_identity_issue_rows` scans only the selected
key columns and one bounded display column. The authenticated Stage 4 page
shows at most 20 affected rows. Their business values remain ephemeral and do
not enter `DestinationMatchPlan`. The data manager may exclude one of those
exact blank or duplicate rows. `DestinationModelMatch` stores only the sorted
physical frozen row numbers in `excluded_source_row_numbers`. A fresh check
validates that each requested exclusion is still an identity issue before it
recomputes matching from the retained rows. A valid source row cannot be put
aside through this boundary.

Record exclusion changes every downstream total. Destination matching skips
excluded owner rows while it counts relationships. It also removes excluded
supporting rows from the source-ID-to-business-key crosswalk, so a retained
owner that still refers to one remains an explicit missing-related-record
blocker. `TransferReviewDataset.excluded_source_record_count` binds the count
to Stage 5 approval. `compile_transfer_execution_snapshot` verifies the full
physical frozen row count and then omits the approved row numbers from its
execution rows. The source snapshot and protected provenance remain unchanged.

The qualified standard Odoo 19 Product Category has a versioned compatibility
profile. Its governed semantic identity
is `name` within `parent_id`, shown as checked read-only components in the
browser. The operational comparison uses the frozen `complete_name` path, while
the protected `parent_id` provenance remains the writable self-relationship.
The read-only computed path is excluded from the write-field compatibility
projection. For another recommended identity whose scalar value is unique only
inside a related record, Stage 4 requires an admitted **Match within** choice
or a deliberately selected standalone scalar identity, such as an approved
external code. The direct existing-parent slice above defines the admitted
scope; a recursive hierarchy within its own selected dataset is a distinct
admitted shape.

The [generic hierarchy identity contract](../../../src/impodo/domain/workspace/hierarchical_transfer_identity.py)
accepts one to three reviewed scalar fields, a nullable stored searchable
self-referential Many2one, and optionally one other nullable Many2one. Its
external value must be explicitly blank on every record, or, for an admitted
ordinary generic hierarchy, populated on every record. It uses the selected
dataset crosswalk and actual field metadata, not model or field names.
Protected source origins must cover the entire ancestor chain. The optional
additional scope requires a selected existing-only dataset even when its
captured row count is zero. Matching reconstructs exact literal identities
and nested `BusinessReference` values and reads bounded candidate groups.
Populated external scopes require a qualified unscoped existing-only provider
with one to three stored searchable text or selection key components, no
identity aliases, and a unique accessible destination match for each linked
provider. The source provider key tuples are retained from the existing frozen
scan. Exact bounded ancestry requests include the full provider identity at
each level, and the same destination read supplies the unique provider
crosswalk. The compiler reconstructs the identical hierarchy without
modifying its keys, scopes or relationships. Incomplete or ambiguous
ancestry, mixed blank and populated scopes, provider drift, and any proposed
create with a populated scope block matching. Group and saved workflows keep
their previous scope boundaries.
With the `reuse_or_create` handling an ordinary transfer can create missing
hierarchy records using compatible scalar keys, every scope relationship,
and required create values. Existing records stay unchanged. An explicit
`update_existing_hierarchy` handling is available in ordinary transfer
matching, recheck and load preparation. Every captured hierarchy identity
must resolve to exactly one existing destination record. The matcher compares
only qualified stored non-identity scalar write fields. The review binds the
existing-only scope, with no create providers or relationship writes. The
compiler independently reconstructs the protected recursive identity and
rejects missing targets, changed field capabilities and any identity or
relationship writes. Execution admission rejects a row whose disposition or
scalar intents differ from that reviewed shape. No row omission, partial
hierarchy update or create is admitted by this existing-only policy. The
separate `update_or_create_hierarchy` handling binds an explicit
`upsert_hierarchy` review policy for ordinary transfers. It requires complete
captured ancestry and permits an optional additional scope only when every
value is blank. Matching compares qualified non-identity scalar fields and,
when records are missing, their identity fields and required relationships.
Review binds both kinds of write; compilation emits identity and create-only
relationship intents only on missing records. Existing updates emit the
reviewed scalar fields excluding every identity component and relationship.
A missing child of an existing updated parent retains the parent's exact
destination binding, while a newly created parent supplies its incoming row
reference to the shared dependency scheduler. Preflight checks that the
explicit policy, field scope and create/update populations have not changed.
Execution rejects forged identity, scope or relationship update intents.
The new policy does not reinterpret an earlier existing-only approval.
Group matching and saved-data restore remain outside the ordinary hierarchy
update capability.

Odoo 20 Product Categories qualify through this same contract, with the native
metadata-specific key recommendation and an explicitly blank Company link.
Version-specific standard-model compatibility profiles live in
[`business_keys.py`](../../../src/impodo/domain/workspace/business_keys.py),
not in matching, ordering, review or execution.

The compiler independently reconstructs the same hierarchy and exact
destination binding before building the execution snapshot. A dependent record
uses its nested reference and reviewed target binding or an incoming reference
to the exact ancestor's portable row identity. The reviewed model wave retains
the recursive parent relationship as a hard dependency, and the shared row
scheduler separates parent and child writes. Execution admission checks that
the create values reproduce the exact reviewed key and scope. Preflight
rechecks both classifications and hierarchy-owned relationship evidence. The
writer verifies absence before journalling and again after a prior wave: a
branch whose reviewed incoming ancestor is absent need not be queried using
an invented target ID, while an existing ancestor must resolve exactly. An
unqualified mandatory identity cannot start a new journal. The original
journal remains the recovery authority for an already-started operation.
The [assembled transfer tests](../../../tests/application/workspace/test_category_transfer_execution.py)
exercise both the native Category example and unrelated custom records with
arbitrary field names through matching, order, review, preflight, compilation,
execution, interruption recovery and independent read-back in controlled local
and remote cases on both supported majors. The
[hierarchy creation suite](../../../tests/application/workspace/test_hierarchy_create_transfer.py)
checks a missing compound-key root and child, an unrelated dependent record,
an explicitly blank external scope, unchanged existing siblings, write
interruption before and after root acceptance, repeat matching, required
values, classification drift and tampered create-intent rejection. These are
controlled fixtures on both majors and connection modes, not live ORM or
Windows performance evidence. The
[hierarchy update suite](../../../tests/application/workspace/test_hierarchy_update_transfer.py)
checks a compound-key custom hierarchy through exact existing target matching,
review, preflight, compilation, journalled scalar updates, independent
read-back, before/after-write interruption recovery, repeat matching, and
missing, ambiguous, incompatible and forged identity/scope update rejection.
It covers both majors, local and remote modes, with and without an explicitly
blank additional scope. The populated-scope cases prove identical paths in
different external scopes remain distinct, no provider or identity writes
occur, the provider key scan is not repeated, and changed scope fails
independent read-back. The
[ordinary load-preparation route](../../../tests/integration/web/test_hierarchy_external_scope_load.py)
rechecks these populated scopes and stages the shared compiled snapshot without
opening a writer. These are controlled cases, not live qualification or a
latency claim. The [mixed hierarchy regression](../../../tests/application/workspace/test_hierarchy_upsert_transfer.py)
checks children of existing and newly created parents, an unrelated consumer,
all existing identity and relationship preservation, interruption before and
after both create and update calls, original-journal recovery and a freshly
compiled repeat with zero creates. It covers both majors and local and remote
modes with no external scope or a blank external scope. The same fixture
checks that the existing source key scans and grouped destination-read calls
are reused; it does not establish live latency or Windows performance. The
[create-ancestor lookup tests](../../../tests/application/workspace/execution/test_create_ancestor_matches.py)
check that an approved absent parent propagates absence without an invented
numeric destination identifier and that unresolved or ambiguous unreviewed
ancestors still block loading. The
[model-independence test](../../../tests/architecture/test_odoo_transfer_model_independence.py)
guards the shared transfer modules against literal business-model dispatch.

For an approved `complete_name` identity, the writer and read-back adapter
search the possible literal category names from the reviewed path, then compare
each returned complete path exactly. They reject incomplete candidate evidence
and responses beyond the 500-candidate bound. The
[nested Category lookup tests](../../../tests/integration/odoo/test_nested_category_lookup.py)
exercise both Odoo majors and connection modes, including missing and
ambiguous paths, company scope and truncated responses. The
[transfer identity tests](../../../tests/application/workspace/test_category_transfer_identity.py)
cover the new-admission and existing-journal boundaries.
The capture publisher rejects selected links that point outside the captured
related rows. `TransferOrderService` derives dependency waves, while
`TransferReviewService` freezes a reviewed policy per model (`reuse_only`,
`create_if_missing`, or `upsert`), create and existing-match counts, write
fields, relationship operations, later relationship passes, and control totals.
The browser defaults to `create_if_missing`, so existing supporting records
are used without changing their fields. `reuse_only` requires every selected
source key to have exactly one destination match. The load compiler represents matched
rows under either reuse policy as `UNCHANGED` with no write intents; their
binding can still resolve selected relationships. The policy is part of the
review action hash and changing it requires new approval. A retired review
package cannot supply a model policy or preserve an earlier approval.
Field compatibility findings remain visible during destination matching, but
block package creation only when the selected model policy would create or
update records. This lets an existing record be reused even when a captured
read-only field cannot be written to the destination.
For `reuse_or_create`, Stage 5 fixes the policy to `create_if_missing` and
limits scalar writes to the reviewed identity plus destination-required or
qualified create inputs. Optional captured scalar fields and optional outgoing
relationships remain evidence only. Exact existing matches receive no write
intents.
For a missing or incompatible scalar field, the data manager can explicitly
put that field aside for the current transfer. `set_destination_field_exclusion`
moves the technical field name into the matching plan's excluded field scope;
it never permits an identity field to be excluded. The frozen source remains
unchanged. A later action can restore the field to its original blocking
classification. `carry_destination_create_field_reviews` carries the choice
through fresh destination checks only while the same field remains missing or
incompatible. `TransferReviewDataset.excluded_source_fields` repeats the
choice and binds it into the Stage 5 action hash.
Stage 4 readiness additionally requires every reviewed create-only default to
be confirmed and every create policy's write-field blockers to be resolved.
An identity-only match result cannot unlock Stage 5 while those decisions are
still pending.

Scalar transfer uses the shared native field capability contract. Stored,
editable calculations may carry explicit values. Editable non-stored scalar
projections require the source and destination capability checks, an explicitly
selected destination company, and a matching observed context hash. Capture,
matching, review, preflight, and read-back remain distinct evidence boundaries.
Public remote metadata declares editability without proving inverse behavior;
the verified destination result remains required. This does not permit direct
company-dependent storage dictionaries or introduce model-specific field
exceptions. Uncoded or repeated identities remain review blockers rather than
being replaced by names or database identifiers.
The [editable value transport tests](../../../tests/integration/odoo/test_editable_scalar_load_readback.py)
exercise the native writer and exact read-back adapters with simulated
transports for both majors. They do not qualify live ORM inverse behavior or
account-specific side effects.

If a destination check fails, the page retains the submitted identifiers,
handling choices, and row rules while leaving saved matching evidence
unchanged. It does not present an earlier saved result as the outcome of the
failed check. The operator can correct the submitted choices and check again.
The [matching recovery tests](../../../tests/integration/web/test_destination_matching_recovery.py)
verify retained form choices and unchanged saved evidence. The
[HTTP read tests](../../../tests/integration/odoo/test_json2_read_failures.py)
and [diagnostic export tests](../../../tests/integration/web/test_json2_http_diagnostics.py)
verify status classification, bounded retries, and redacted support evidence.
The [read-pacing tests](../../../tests/integration/odoo/test_read_pacing.py)
cover shared HTTP 429 cooldowns and retry budgets. The
[parallel-read tests](../../../tests/integration/odoo/test_record_read_concurrency.py)
preserve ordered results and the configured overlap for healthy targets.
These read-only policies do not enable automatic write retries.

The native checking, load and read-back adapters share one process-local
request governor in
[`request_pacing.py`](../../../src/impodo/adapters/odoo/request_pacing.py).
The browser's remote load factories start requests at least one second apart;
local connections retain a zero initial interval. The deployment variable
`IMPODO_ODOO_LOAD_REQUEST_INTERVAL_SECONDS` overrides that interval with a
number from zero to sixty seconds. This setting controls request frequency,
not the number of records in a batch. Healthy checking requests keep their
existing concurrency when no load interval or cooldown applies to the target.

HTTP 429 extends the target's shared cooldown using the parsed `Retry-After`
value or bounded exponential backoff. Adaptive spacing lasts sixty seconds
after the cooldown and then returns to the configured interval. The governor
stores hashed target identities and timing state only. It coordinates callers
inside one process; separate Impodo processes and other clients do not share
this state, and the server's actual quota remains authoritative.

Each admission has a 120-second waiting budget. `OdooWriteAdmission` lets the
native writer wait before the execution service records an in-flight batch.
An admission that cannot finish raises `OdooRequestDeferred` without sending
the write. An already-started run remains `RUNNING`, with its accepted receipts
and remaining planned rows intact, for the existing read-only recovery check.
An already-sent write with an uncertain response remains `OUTCOME_UNKNOWN`
and is never automatically resent. Read-only lookups and verification may
retry within their bounded budgets.

The worker reports the remaining wait through its existing progress message,
using [`observe_remote_wait`](../../../src/impodo/application/shared/remote_wait.py).
It checks for a requested stop between one-second wait slices. The diagnostic
`request_wait` stage measures inclusive waiting separately from local journal
work; it overlaps the parent worker and write or verification stages.
No database owner remains open during admission waits or remote calls.

For each side of an Odoo write, the local journal reads the affected rows in
one query and validates their transitions and receipts in submission order.
One SQL update persists the validated rows of each bounded chunk. All chunks
on that side commit or roll back together. The in-flight receipt commits before
dispatch, and the outcome commits after the response.
The [load pacing tests](../../../tests/integration/odoo/test_load_request_pacing.py)
cover shared cooldowns, unsent admission, uncertain writes, and read-back.
The [admission recovery tests](../../../tests/application/workspace/execution/test_request_admission.py)
cover retained receipts and exact read-back before resuming for both supported
majors and access modes. The
[waiting progress tests](../../../tests/application/workspace/execution/test_request_wait_progress.py)
cover Authoring and Recipe workers and stopping before a new send.

Source capture can retain a non-stored, related, computed, or read-only
relationship as provenance. Destination matching excludes that relationship
from the generic write plan unless destination metadata proves it is a stored,
exportable write field or exposes an inverse that makes the write legal.
Matching reads the full destination field metadata and `default_get` evidence
for required fields. It uses the shared create-field policy to identify
required create inputs missing from the captured fields. Low-risk defaults
can be left to Odoo. The browser asks the data manager to review sensitive
defaults and lets them choose a typed fixed value or a compatible captured
source field when Odoo supplies no usable scalar value. These decisions apply
only to rows classified as `CREATE`.

[`DestinationCreateFieldEvidence`](../../../src/impodo/domain/workspace/destination_matching.py)
stores exact defaults and fixed values in encrypted Project evidence through
[`ProtectedDestinationCreateFieldStore`](../../../src/impodo/adapters/protected_destination_create_fields.py).
`DestinationMatchPlan` stores only provider kinds,
technical field names, and hashes. `compile_transfer_execution_snapshot`
copies a selected source field into a create row. It represents a fixed value
as `SET_PROTECTED` and an Odoo default as `EXPECT_PROTECTED`, so the staged
snapshot contains no protected business value. The writer resolves
`SET_PROTECTED` only at execution. Reconciliation resolves both actions at its
protected boundary, reads the required field in bounded groups, and verifies
the exact expected value. A fresh preflight repeats the field check and blocks
if the field contract, provider, or value hash changes.

Computed, related, read-only, and version-qualified create-hook fields remain
Odoo-managed. For a required Many2one field, matching offers the unique
destination records returned for a selected related record type. Each choice
binds the related business-key fields, protected identity, numeric ID, and
opaque target-record binding. The portable plan and execution snapshot retain
only hashes and technical relationship metadata. A verified Many2one Odoo
default does not require the related type to be selected: the writer omits it,
and read-back compares Odoo's result with the exact protected ID. A required
Many2one with neither a usable default nor one unique candidate still blocks
generic creation.

An unresolved required Many2one can also use an `incoming_reference` choice.
Protected create-field evidence lists unique business identities from another
selected dataset whose model matches the relationship. The portable matching
plan stores the provider, related key fields, selected dataset ID, creation
requirement, and value hash without the chosen business value. When the source
record is missing from the destination, `TransferOrderService.build` adds a
hard dataset edge. Compilation restores the protected identity as a
`LogicalReference`; when the record already exists, it emits a
`BusinessReference` and adds no ordering edge.
[`TransferReviewDataset`](../../../src/impodo/domain/workspace/transfer_review.py)
binds its `create_field_providers` value-safe summary into the Stage 5 action
hash. Exact fixed values, defaults, and selected reference identities remain
outside the review package.
If the full destination metadata exposes a Selection field named `state`,
the generic ORM write path requires a qualified workflow handler. Reuse of
an existing record remains available. This metadata signal is deliberately
conservative and does not prove that every model without `state` is free of
business actions.
Approval authorizes only that immutable package; it does not authorize
transport.

The Stage 6 read-only preflight starts at `POST /workspaces/{workspace_id}/transfer-preflight`. The
route resolves the `DESTINATION_TRANSFER` vault entry and calls only the
read-identity probe and bounded destination readers. `TransferPreflightService`
compares the fresh aggregate result with the exact approved package. A changed
permission or company context, model or field scope, create or update
classification, record identity, or relationship resolution produces immutable
blocker evidence. The route never constructs `OdooWriteExecutor`, creates no
journal, and writes no Odoo record.

The confirmed load boundary is deliberately split in two. `POST .../transfer-load/prepare` repeats
the destination read with the same transfer key, saves that fresh preflight,
and stops on drift. When it is ready, `TransferExecutionService` combines the
frozen Parquet tables, protected source relationship evidence, exact
destination record snapshot, approved transfer order, and preflight into an
`ExecutionSnapshot`. It expresses existing relations as business references,
incoming relations as logical references, preserves approved dependency waves,
and stages the snapshot as a no-write confirmation artifact.

The implementation is owned by
[`TransferExecutionService`](../../../src/impodo/application/transfer_execution_service.py).

`POST .../transfer-load` is the separate write boundary. Its form must carry
the current workspace revision, preflight hash, and execution-snapshot hash.
Only then does the background job re-probe the same destination key through
both the read-identity and exact write-scope interfaces, require the same
principal and company context, construct the writer, and call
`ExecutionService.execute_transfer`.

Immediately before journaling, execution bulk-revalidates every existing
record binding and proves that every key classified for creation is still
absent. Creates use deterministic External IDs. The repository transaction
requires the current ready transfer-preflight hash, workspace, and target,
then saves every planned attempt before transport. The shared dependency
engine performs creates, updates, and deferred relationship completion in the
approved order. For Odoo-to-Odoo transfers it repeats the create-key absence
check before a later wave if an earlier wave committed. A generated child
that now occupies an approved create key blocks remaining writes; the journal
retains the partial result for review. The job attempts automatic read-back through
`ReconciliationService`; its outcome page also permits manual verification
with the same transfer key.

Changing destination identity, matching, order, package, approval, source, or
schema makes the saved evidence stale. A durable transfer journal disables a
second submission. If a process interruption leaves that journal `RUNNING`,
`POST .../transfer-load/recover` first uses
`ReconciliationService.assess_recovery` with the same destination key. It
constructs the writer only after the assessment succeeds and delegates the
same-run continuation to `TransferExecutionService.resume`. A terminal
`OUTCOME_UNKNOWN` transfer must be reconciled and must never be blindly
resubmitted.

## Implementation flow

For prepared-data workspaces, `execution.py` renders the preview, accepts the
hash-bound confirmation, builds the scoped executor, invokes
`ExecutionService.execute`, and exposes reconciliation and fallout routes.

The route resolves only the exact target-bound `WRITE` vault entry. Target
setup may have created that entry from the same operator-approved secret as the
`READ` entry, but execution never substitutes the read role. If no write entry
exists, the confirmation page requires a key approved for loading. Remote
execution probes the selected key against the exact reviewed readable and
writable model scope before writer construction.

Prepared-data recovery uses a separate two-stage browser contract. `POST
.../load/recovery/check` performs no Odoo or execution-journal write. It
re-probes the current write identity and read-back scope, checks production
authority, assesses the targeted recovery scope, and asks
`ExecutionService.review_recovery` to classify safe continuation counts. A
current read-role key is also re-probed when it is available, but losing a
session-only comparison key does not block Test recovery; a bound Production
authority may still require it. The route stores only a disposable, signed-
session receipt bound to the workspace, run, snapshot, and current write-
credential generation. If the original session-only write key disappeared,
the route can stage a replacement generation. It commits and audits that
generation only after its target, principal, observed permissions, and company
context exactly match the interrupted run and the recovery assessment
succeeds. The commit also requires the prior vault entry to remain unchanged
while those remote checks run. A failed or concurrent check leaves the current
vault entry unchanged.

The route groups its synchronous workspace, access, cutover, preview, and
credential reads in one `run_local_operation` callback and ends that scope
before remote Odoo probes. The focused browser test verifies that this work
runs off the event loop and holds the isolated request to at most 12 physical
DuckDB connections, including the reauthorization audit.

`ExecutionService` validates the workspace evidence and API scope, bulk-checks
the frozen existing-target crosswalk, starts a durable run, records planned
rows before write transport, executes datasets in dependency order, and
records row-level results. Before every Odoo call, it also persists the exact
component, component page, transport batch, and operation phase as
`IN_FLIGHT`. If an outcome becomes unknown, the service stops before sending
later writes. `ReconciliationService` then reads back the affected scope and
publishes a separate reconciliation run.

Each verification attempt is append-only. A current pointer selects the newest
valid attempt for the execution run, so `POST .../load/reverify` can perform a
fresh read-only check without changing the journal or replacing history.
Field-level differences are stored as ordinary JSON in the owner-restricted
workspace report store and are bound by size, SHA-256 artifact hash, logical
hash, reconciliation, execution, snapshot, and target. This detail is not
application-encrypted and requires no evidence key; API credentials remain in
the operating-system credential vault. The normal reconciliation projection
contains no business values. The outcome route opens the current protected
detail with the local actor and renders bounded pages of prepared and observed
values. Its field and text filters apply only to that current attempt. The page
calls out BOM lines whose prepared Sequence is empty and whose returned value
is 0 without inferring why Odoo stored that value. When the current snapshot
hash matches the detail, the card uses the already loaded execution rows to
show the BOM and component business keys for each affected line.
`GET .../load/fallout.xlsx?verification=<id>` opens the selected verification
and its protected detail. The load journal identifies the historical execution
snapshot. File-backed differences use the mapping revision and preparation
rules bound to that snapshot. The same field-input and physical-column
resolution used in Final review identifies the cells that contributed to each
value. The export checks the accepted source file's SHA-256 before rendering.
It joins the bound detail to frozen lineage and
generates a derivative copy with an **Impodo Fallout** sheet, exact-cell links,
highlights, and comments while leaving the accepted source artifact unchanged.
It compares `physical_selection_hash` with the frozen physical source selection;
the effective selection used for combined tables may have a different hash.
When verification has no differences, the same export selects the single source
workbook and adds an **Impodo Verification** sheet. The outcome offers
**Download verified source workbook (.xlsx)** for that result, including after
restart. Admission and generation share one bounded local page operation;
export failures return to the saved outcome with an actionable error.
**Earlier verification workbooks** lists 20 downloadable checks per page
from the same load. Opening the list reads saved dates and outcomes. Each
download link retains its verification ID across re-checks and restarts.
The [workbook download regressions](../../../tests/integration/web/test_fallout_workbook_download.py)
cover combined selections, repeat downloads, changed sources, and denied access.

The execution snapshot freezes captured `digits` metadata for numeric target
fields. `ExecutionService` rejects a reviewed value that cannot be represented
without loss before it constructs a write. HTML read-back ignores only Odoo's
outer-paragraph serialization and boundary whitespace; meaningful markup and
internal text differences remain fallout.

`ExecutionPreview.scope_error_code` carries the stable code extracted from the
controlled scope error. The load template uses
`TARGET_NUMERIC_PRECISION_LOSS` to present two owner-correct actions: return to
**Match data** for an explicit rounding rule, or return to **Odoo data** after
the target field precision changes. The browser must not select a rounding
method or infer a unit conversion. A refreshed schema, resubmitted mapping,
new preparation approval, and new comparison are required before loading.

For a verified Authoring load, the execution route also asks
`CorrectionWorkflowService.publish_completed_load` to join the current mapping,
prepared snapshots, execution snapshot, execution journal, reconciliation, and
protected target snapshot. `CorrectionOriginPublisher` then publishes one
whole-artifact origin and exact-target index and atomically closes the original
run and workspace. Failure to publish this optional successor evidence never
changes a verified Odoo outcome into a failed load; no correction action is
shown until the protected binding exists.

## Focused completed-load correction

`corrections.py` presents one run-owned successor journey. A stale mapping URL
for the closed original workspace redirects to this explanation; repository
immutability remains the authoritative guard. `CorrectionSuccessorService`
creates one restart-safe Authoring run and workspace over the same DataVersion,
copies the exact target setup, and seeds the prior mapping as a working draft.

**Review correction** runs in `CorrectionJobManager`, so page reloads reuse the
one active attempt. `CorrectionAuthoringStageCoordinator` checks and submits
the current mapping, invokes the existing preparation and quality owners,
freezes the prepared review, and resolves one current read capability.
`NativeCorrectionReviewPipeline` scans the previous and corrected prepared
Parquet artifacts through Polars, emits only sparse A/C candidates, and reads B
from Odoo only by protected exact identifiers. Browser projections receive
only counts and blocker messages; numeric identifiers, field values,
credentials, and evidence hashes remain protected.

Formula-like transformations, Selection choices, constants, fallbacks,
source-field choices, and casing all produce the same corrected-intent
comparison when their scalar output changes. Exact-existing many-to-one
changes use the same three-way decision after `CorrectionReviewService`
resolves each distinct previous and corrected business key once. It submits at
most 20 exact keys in one `find_records_many` call, requires one case-sensitive
match, and caches that protected identity for every affected candidate row.
Missing, duplicate, unsupported, and changed-field matches block the whole
plan.

The protected plan stores only the resolved relationship IDs needed by the
parent field. Apply does not search again. Its scoped writer can update the
parent model and field only; the related model receives no create or update
capability.

**Apply N corrections** requires an explicit checkbox and a separately resolved
write credential. The route probes the narrow write scope, publishes a
confirmation, probes again immediately before transport, and delegates to
`CorrectionExecutionService`. That service rereads current values, journals
before bounded exact-ID updates, and starts exact-ID reconciliation
automatically. A verified result closes the successor run and workspace.

## Current relationship ordering

`extract_dataset_dependency_edges` derives every dataset dependency from
compiled identity, scope, and relationship resolvers. The same immutable edge
evidence is used by browser and profile validation, compilation, preflight,
and `build_execution_snapshot`. The preflight requirement plan records the
hard and deferrable edges in its semantic hash. The pure
`order_dataset_dependency_components` function calculates strongly connected
dataset components, places every acyclic dependency component before its
consumers, and retains reviewed order only inside a component.
`dependency_ordered_execution_datasets` projects that result onto the snapshot
datasets. The resulting order and dependency list contribute to the
`ExecutionSnapshot` semantic hash.

`plan_execution_rows` then resolves each incoming relationship through the
frozen source business-key index. Each actionable row receives a deterministic
ordinal and component. Each incoming relational field records its resolved
dependency row identifiers and its hard or deferrable strength.

The iterative row scheduler treats an existing unique target as already
satisfied and a new target as satisfied only after its create receipt. It
orders acyclic references, including same-dataset parent hierarchies, without
a relationship patch. When optional edges form a cycle, it omits only the
exact planned owner fields and records those fields in the snapshot completion
list. A hard-edge row cycle or an unusable incoming target creates snapshot
blocker evidence and prevents the execution journal and Odoo transport from
starting.

`NestedIdentityLookup` rechecks nested governed identities from the deepest
ancestor outward. It groups distinct ancestor keys through the existing
bounded writer or read-back port, then submits flat domains containing exact
parent IDs to the native adapters. Odoo therefore never receives a dotted
`search_read` field request. The cache belongs to one synchronous target
operation and contains no database connection. The saved snapshot and its
binding hashes remain authoritative; missing, ambiguous, or retargeted parents
cannot release a dependent write.

The [hierarchy workflow suite](../../../tests/integration/web/test_hierarchy_workflow.py)
and [Recipe suite](../../../tests/integration/web/test_hierarchy_recipe.py)
each qualify eight combinations of generated or supplied category files,
Odoo 19 or final Odoo 20, and LOCAL or REMOTE mode. They use production JSON-2
writers and read-back adapters against an independent fictional transport.
The assertions cover complete business paths, physical source accounting,
frozen order, and durable parent receipts before dependent writes.

The [hierarchy recovery suite](../../../tests/integration/web/test_hierarchy_recovery.py)
adds 36 scenario combinations. Successful recovery rebuilds the application
context against the persisted workspace and replaces a lost REMOTE loading
key through the real recovery-check route. Targeted read-back first checks the
interrupted records. Resume then rechecks their required ancestors before
releasing children. These tests qualify adapter and evidence behaviour; they
do not establish live Odoo defaults, create hooks, or target access rules.

The opt-in [hierarchy qualification runner](../../../scripts/qualify_hierarchy_workflow.py)
drives this journey against an explicitly allocated disposable database. Its
[target boundary](../../../scripts/hierarchy_qualification_target.py) validates
the final runtime major, fixture modules, exact protected credentials, access,
and empty fixture scope before seeding five categories. Its
[application journey](../../../scripts/hierarchy_qualification_journey.py)
captures actual schema and defaults, publishes and replays a Recipe, verifies
18 mapped records and 6 generated variants per load, and checks a repeat
comparison with no further changes. The [runner instructions](../../../scripts/README.md)
define the descriptor, command, output, and fault modes.

LOCAL comparisons use the selected local reader; REMOTE comparisons use the
normal JSON-2 reader. LOCAL authoring captures schema through the local shell.
Recipe activation requires verified API-reader evidence, so the runner uses
the protected READ credential for that schema capture in either mode. It never
invents principal hashes. Execution snapshots retain a local reader's company
context without requiring API principal hashes; partial API probe evidence
remains invalid. The existing [snapshot tests](../../../tests/domain/execution/test_snapshot.py)
cover both contracts.

Comparison collects local schema, supporting evidence, and credential ownership
inside one bounded operation before target I/O. Controlled REMOTE runner tests
reduced the comparison from 29 to 12 physical connections, with 5 schema checks
and no lock retries. The [focused runner suite](../../../tests/integration/odoo/test_hierarchy_qualification.py)
enforces those ceilings and rejects a retained DuckDB scope at every simulated
HTTP or native-reader call. This is fixture evidence, not a live latency claim.
The runner starts no Odoo or PostgreSQL service and performs no Linux server
administration. Cleanup requires exact receipted IDs, complete business-path
read-back, and absence of foreign dependents. Failures retain a sanitized
receipt and private recovery evidence. The live cases covered generated and
supplied roots, Recipe replay, interruption recovery, and real access
rejection for Odoo 19 and final Odoo 20 in both LOCAL and REMOTE modes.
Hosted runtime source revisions and image digests were unavailable.

`ExecutionService` consumes the frozen topological component layers through
pages of at most 500 rows. A page never mixes components. It groups only
dependency-independent rows by dataset and compatible create shape, journals
each create receipt, and requires that receipt before a retained dependency can
write. It then applies the snapshot's completion fields after the required
receipts exist. The journal keeps those rows `PARTIALLY_APPLIED` until
relationship completion succeeds.

When a reviewed incoming relationship targets a record that Odoo generates
from an earlier create, its field intent carries one captured read-only
many2one projection. After the direct source create is journalled, the service
reads that field in exact pages of at most 500 source identifiers and records
the projected model and identifier on the source attempt. The dependent row
uses Odoo's numeric relationship import only after that receipt is durable.
This covers a Product template whose generated variant is needed by a BOM line
without adding a Product-specific service path.

Before the journal starts, the service collects all existing row identities
and reviewed target relationship identities. `find_ids_many` resolves them in
model-grouped pages of at most 100 exact keys. The snapshot's opaque binding
hash proves that a still-unique key did not silently retarget to a different
Odoo record. Numeric Odoo IDs remain runtime-only. Failure returns to **Check
changes** without creating a run or sending an Odoo write.

For a remote many-to-one import, `ExecutionService` uses the dependency row's
reviewed disposition to choose the import identity. A `CREATE` dependency uses
its deterministic External ID after the receipt barrier. An `UPDATE` or
`UNCHANGED` dependency uses its ID from the same prevalidated runtime
crosswalk. This branch performs a dictionary lookup and does not add an Odoo
request, a row hash, or persisted execution evidence.

The implemented relationship planner publishes immutable row edges and
schedules with exact cycle classification. Execution revalidates bounded
crosswalks, requires receipts before releasing dependent components, and uses
read-back to govern recovery. The browser derives bounded progressive guidance
from that same snapshot. The current 25,000-row Product/BOM macOS and Windows
qualifications pass, as does the bounded Odoo 19 generated-variant probe.
Historical Windows evidence also records the green clean-revision repository gate that
retired the relationship qualification plan.

## Browser guidance and progress

`ExecutionService.current_preview` projects the immutable relationship plan
into at most five visible load groups. Each group contains only its sequence,
record count, and at most three prepared-data labels. It also groups equivalent
snapshot blockers into at most five plain-language categories with a record
count, bounded record-type labels, and one next action. These projections do
not recalculate ordering, carry row identifiers into the template, or become
execution authority.

The review page explicitly says that the order follows the current mappings,
included rows, and optional relationships. It is therefore safe for a complex
BOM while preserving the data manager's ability to change those choices and
compare again. Exact hashes and bounded plan counts remain collapsed under
**Support details**.

`LoadJobManager` derives the current load-group position and relationship
totals from journalled row states. `PLANNED`, `IN_FLIGHT`, and `RETRY_READY`
rows keep first-pass progress open. `PARTIALLY_APPLIED` rows keep relationship
progress open. The browser does not call any of those states complete, and it
does not enter relationship completion until every first-pass write has a
recorded outcome.

The worker initializes its compact progress accumulator once from the durable
journal. Successful journal transitions update counters from the previous and
new row states. Intermediate publications carry counts, phase and active group
only; they neither copy journal rows nor ask the job manager to scan them.
Completing a deferred relationship does not count the same create again.

An operator stop can close pending rows outside the worker. When the worker
observes that terminal stopped journal, it reconciles its final counters once
from saved evidence. Ordinary publication and terminal completion do not use
that exceptional reread. The [progress tests](../../../tests/application/workspace/execution/test_progress.py)
instrument row visits at 100, 1,000 and 10,000 rows, independently of host speed.

## Code references

| Role | Code |
| --- | --- |
| Execution orchestration | [`ExecutionService`](../../../src/impodo/application/workspace/execution/service.py) |
| Background load jobs | [`LoadJobManager`](../../../src/impodo/application/workspace/execution/load_jobs.py) |
| Browser load guidance | [`ExecutionPreview`](../../../src/impodo/application/workspace/execution/preview.py) |
| Shared review facts and guidance | [`review_queries.py`](../../../src/impodo/application/workspace/execution/review_queries.py) and [`review_models.py`](../../../src/impodo/application/workspace/execution/review_models.py) |
| Structured snapshot validation | [`execution_snapshot_issue`](../../../src/impodo/domain/execution/validation.py) |
| Scheduled write ordering | [`LoadWriter`](../../../src/impodo/application/workspace/execution/writer.py) |
| Journal-before-call and outcome transitions | [`JournalTransitions`](../../../src/impodo/application/workspace/execution/journal.py) |
| Reviewed payload resolution | [`write_values.py`](../../../src/impodo/application/workspace/execution/write_values.py) |
| Deferred and generated relationships | [`RelationshipCompletion`](../../../src/impodo/application/workspace/execution/relationship_completion.py) |
| Compact runtime progress | [`progress.py`](../../../src/impodo/application/workspace/execution/progress.py) and [`job_projection.py`](../../../src/impodo/application/workspace/execution/job_projection.py) |
| Browser load-job contract | [`LoadJob`](../../../src/impodo/application/workspace/execution/job_models.py) |
| Execution snapshot | [`execution_snapshot.py`](../../../src/impodo/domain/execution_snapshot.py) |
| Dataset dependency order | [`dependency_ordered_execution_datasets`](../../../src/impodo/domain/execution_snapshot.py) |
| Pure dataset component ordering | [`matching_order.py`](../../../src/impodo/domain/matching_order.py) |
| Row dependency scheduling | [`dependency_scheduler.py`](../../../src/impodo/domain/execution/dependency_scheduler.py) |
| Bounded component paging | [`dependency_component_pages`](../../../src/impodo/domain/execution/dependency_scheduler.py) |
| Snapshot row-plan construction | [`plan_execution_rows`](../../../src/impodo/domain/execution_snapshot.py) |
| Odoo identity lookup contract | [`odoo_write.py`](../../../src/impodo/domain/execution/odoo_write.py) |
| Shared portable keys and identity predicates | [`identity.py`](../../../src/impodo/domain/execution/identity.py) |
| Exact API scope derivation | [`execution_api_scope`](../../../src/impodo/domain/execution/odoo_scope.py) |
| JSON-2 bulk crosswalk and projected-receipt adapter | [`writer.py`](../../../src/impodo/adapters/odoo/writer.py) |
| Canonical dependency evidence | [`relationship_dependencies.py`](../../../src/impodo/domain/relationship_dependencies.py) |
| Required dependency validation | [`dependencies.py`](../../../src/impodo/domain/mapping/validation/dependencies.py) |
| Journal states | [`execution/models.py`](../../../src/impodo/domain/execution/models.py) |
| Reconciliation | [`ReconciliationService`](../../../src/impodo/application/workspace/execution/reconciliation.py) |
| Local reconciliation-detail integrity | [`ReconciliationEvidenceService`](../../../src/impodo/application/reconciliation_evidence_service.py) |
| Highlighted source workbook | [`FalloutWorkbookService`](../../../src/impodo/application/fallout_workbook_service.py) |
| Recovery read-back | [`ReconciliationService.assess_recovery`](../../../src/impodo/application/workspace/execution/reconciliation.py) |
| Pure recovery classification | [`classify_recovery`](../../../src/impodo/domain/execution/recovery.py) |
| Read-back-gated resume | [`ExecutionService.resume`](../../../src/impodo/application/workspace/execution/service.py) |
| Odoo-transfer resume facade | [`TransferExecutionService.resume`](../../../src/impodo/application/transfer_execution_service.py) |
| Hash-bound Odoo-transfer resume | [`ExecutionService.resume_transfer`](../../../src/impodo/application/workspace/execution/service.py) |
| Durable batch and recovery transitions | [`ExecutionRepository`](../../../src/impodo/adapters/duckdb/execution_repository.py) |
| Browser routes | [`execution.py`](../../../src/impodo/web/routers/execution.py) |
| Recovery credential staging | [`target_credentials.py`](../../../src/impodo/web/target_credentials.py) |
| Local browser database scopes | [`page_reads.py`](../../../src/impodo/web/composition/page_reads.py) |
| Isolated recovery screenshot | [`capture_load_recovery.py`](../../../scripts/capture_load_recovery.py) |
| Correction browser orchestration | [`CorrectionWorkflowService`](../../../src/impodo/application/correction_workflow.py) |
| Resumable correction jobs | [`CorrectionJobManager`](../../../src/impodo/application/correction_jobs.py) |
| Correction origin and review owners | [`correction_orchestration.py`](../../../src/impodo/application/correction_orchestration.py) |
| Exact-target and relationship correction review | [`CorrectionReviewService`](../../../src/impodo/application/correction_service.py) |
| Protected exact-ID correction execution | [`CorrectionExecutionService`](../../../src/impodo/application/correction_execution.py) |
| Native sparse review pipeline | [`NativeCorrectionReviewPipeline`](../../../src/impodo/adapters/correction_review_pipeline.py) |
| Polars and Parquet sparse reduction | [`write_polars_correction_candidates`](../../../src/impodo/adapters/polars_correction.py) |
| Odoo-to-Odoo destination matching | [`DestinationMatchingService`](../../../src/impodo/application/destination_matching_service.py) |
| Direct existing-parent scope choices | [`destination_match_scope_candidates`](../../../src/impodo/application/destination_matching_service.py) |
| Portable captured scope and exact scoped identities | [`captured_scope_references`, `scoped_identity` and `scoped_record_identity`](../../../src/impodo/domain/workspace/portable_identity.py) |
| Generic no-write reference aliases | [`resolve_transfer_identity_aliases`](../../../src/impodo/domain/workspace/transfer_identity_aliases.py) |
| Alias storage port and encrypted evidence | [`DestinationIdentityAliasStore`](../../../src/impodo/application/transfer_identity_alias_ports.py) and [`ProtectedDestinationIdentityAliasStore`](../../../src/impodo/adapters/protected_destination_identity_aliases.py) |
| Authorized alias replay and bounded form projection | [`read_destination_identity_aliases`](../../../src/impodo/web/composition/identity_aliases.py) and [`identity_alias_form_rows`](../../../src/impodo/web/presenters/identity_alias_forms.py) |
| Canonical resolver meaning for transfer handling | [`resolver_origin_for_destination_handling`](../../../src/impodo/domain/workspace/destination_matching.py) |
| Canonical Odoo relationship projection | [`compile_odoo_relationship_datasets`](../../../src/impodo/domain/workspace/odoo_relationship_compilation.py) |
| Frozen destination-identity counts | [`CategoricalCoverageService.source_identity_counts`](../../../src/impodo/application/workspace/mapping/categorical_coverage.py) |
| Odoo-to-Odoo relationship order | [`TransferOrderService`](../../../src/impodo/application/transfer_order_service.py) |
| Odoo-to-Odoo review package | [`TransferReviewService`](../../../src/impodo/application/transfer_review_service.py) |
| Odoo-to-Odoo read-only preflight | [`TransferPreflightService`](../../../src/impodo/application/transfer_preflight_service.py) |
| Transfer evidence publication and invalidation | [`WorkspaceStateService`](../../../src/impodo/domain/workspace/workbench.py) |
| Synthetic two-instance Contact qualification | [`qualify_odoo_to_odoo_contact.py`](../../../scripts/qualify_odoo_to_odoo_contact.py) |

## Evidence and state

The execution snapshot is semantic-hash bound. `ExecutionRun` and
`ExecutionRowAttempt` distinguish planned, in-flight, retry-ready, committed,
partially applied, failed, blocked, and outcome-unknown states. A partially
applied create can retain immutable projected Odoo receipts as well as its
direct identifier. The attempt record retains the active component and batch
after a process restart without adding a parallel recovery store. Final reconciliation is new evidence and
does not rewrite the journal. A recovery assessment remains unpublished;
execution atomically records its semantic hash on every row before resume.
The compact browser summary and job counters are disposable projections of
this evidence. The read-only recovery-check receipt is another disposable
browser-session projection; it does not alter the snapshot or journal
contract.

## Rejection diagnostics and generated names

Execution separates orchestration from its bounded collaborators. The
[`writer`](../../../src/impodo/application/workspace/execution/writer.py)
orders reviewed calls, the
[`journal boundary`](../../../src/impodo/application/workspace/execution/journal.py)
records durable transitions, and
[`relationship completion`](../../../src/impodo/application/workspace/execution/relationship_completion.py)
retains the exact generated and deferred fields. The
[`progress projection`](../../../src/impodo/application/workspace/execution/progress.py)
publishes transition deltas; the
[`preview values`](../../../src/impodo/application/workspace/execution/preview.py)
remain separate from mutation. Shared domain contracts own
[`portable identities`](../../../src/impodo/domain/execution/identity.py),
[`Odoo API scopes`](../../../src/impodo/domain/execution/odoo_scope.py),
[`recovery classification`](../../../src/impodo/domain/execution/recovery.py),
and [`execution shape validation`](../../../src/impodo/domain/execution/validation.py).
Those boundaries preserve the same frozen request and saved receipt authority
for private errors.

The [private rejection contract](../contracts/execution-and-reconciliation.md#private-rejection-explanations)
keeps actionable operator detail outside routine diagnostics.
[`capture_operator_error`](../../../src/impodo/domain/execution/operator_errors.py)
retains bounded user messages and actual wire values; the
[`private journal companion`](../../../src/impodo/adapters/duckdb/execution_operator_errors.py)
saves them transactionally through `ExecutionRepository.record_outcomes_with_detail`.
Create, update, relationship completion and completed-load correction use the
same companion. Rejected parent transports retain their original receipt
when continuation isolates children.

**Create diagnostic bundle with Odoo error** reads one authorized saved receipt
from the selected record's error page. The diagnostic ZIP identifies the
selected execution run and adds `odoo-rejection.json`. Its messages retain
Odoo's batch positions and field attribution, and its submitted values belong
to the selected record. The route releases the local database owners before
reading diagnostic logs and compressing the archive. The download uses
`Cache-Control: no-store`. The standard download remains suitable for
technical diagnosis without private submitted values.

`GET /workspaces/{workspace_id}/load/errors/{run_id}/{row_id}` calls
`ExecutionService.operator_error` after parent and protected-evidence
authorization. Its single synchronous page operation reads only the requested
saved row and transport receipt. It does not reload a full run, source, or
execution snapshot. The
[`detail template`](../../../src/impodo/web/templates/workspace_load_error.html)
escapes server text, distinguishes reported fields from submitted context,
and keeps batch positions separate from source rows. Missing or unverifiable
detail is explicit. Responses are not cached.

The adjacent `/load/errors` page uses
`ExecutionService.operator_error_rows` and
`ExecutionRepository.operator_error_rows` to read twenty saved rejected or
partial rows plus one next-page sentinel. It retains the selected run and
advances by saved ordinal, using two SQL statements after scoped validation.
Transfer results and completed-load correction outcomes link to this same
review; neither needs a full execution run to list rejection details.

The [adapter tests](../../../tests/integration/odoo/test_operator_errors.py),
[worker privacy tests](../../../tests/application/workspace/execution/test_operator_errors.py),
[saved journal tests](../../../tests/integration/duckdb/test_execution_repository.py),
[upgrade tests](../../../tests/integration/duckdb/test_operator_error_upgrade.py),
and [page tests](../../../tests/integration/web/test_operator_errors.py) cover
capture, persistence, access, escaping, missing detail, and private ZIP exclusion.

Confirmed load diagnostics now survive fatal exceptions as well as returned
row rejections. The
[`load_observation` application boundary](../../../src/impodo/application/workspace/execution/load_observation.py)
carries an optional observer from the HTTP request to `LoadJobManager` and the
execution worker. Guards attach reviewed codes from
[`load_failure_reasons`](../../../src/impodo/domain/execution/load_failure_reasons.py).
The observer records bounded cause types and package source frames. A failure
while preparing field values also records the attempted technical model and
field; it does not claim that Odoo identified a faulty source row.

[`load_diagnostics`](../../../src/impodo/web/load_diagnostics.py) validates each
event and retains terminal evidence separately from request traffic.
[`load_diagnostic_bundle`](../../../src/impodo/web/load_diagnostic_bundle.py)
resanitizes those histories and builds the schema 3 attempt collection,
timeline, and deterministic explanation. The browser exposes the same opaque
support reference on failed progress pages. Authenticated, CSRF-protected
bundle downloads can select that attempt. The exporter performs no workspace
database reads or Odoo calls.

`ExecutionService._continue_run` projects the already-read initial journal
and, when diagnostics are bound, reads its final durable state once on exit.
That synchronous read finishes before progress or further remote work. A
capture failure preserves the original exception and marks final evidence
unavailable. The existing execution journal, evidence hashes, and recovery
rules remain authoritative. No connection is retained across a remote call.

The saved load outcome displays the uncertain write diagnostic from the
journal, including after read-back. The diagnostic bundle includes the same
bounded response observation. The tests exercise a successful first batch
of 10 followed by a configured batch of 15 and show that a short receipt
leaves the second batch uncertain.

The [load diagnostic integration tests](../../../tests/integration/web/test_load_diagnostics.py)
cover Odoo 19 and 20 with controlled local and remote execution, Authoring and
Recipe worker contexts, and destination transfers. They exercise stale
confirmation, rejection after commits, uncertain transport, failed
verification, broken diagnostic storage, retention, restart, and privacy.
These are fixture results; they do not qualify a new live Odoo target or a
restarted operator session.

Prepared-data confirmation selects `RejectionPolicy.STOP` or `CONTINUE`.
If submission fails before the load starts, the confirmation form keeps the
selected policy and batch size. It displays the current comparison and leaves
the loading key input empty.
[`LoadControl`](../../../src/impodo/domain/execution/load_control.py) owns the
versioned failure windows and durable pause/stop state.
[`create_transport_results`](../../../src/impodo/application/workspace/execution/load_transport.py)
isolates only confirmed rollback rejections through journal callbacks. The
[`DuckDB companion repository`](../../../src/impodo/adapters/duckdb/execution_load_control.py) retains original rejected transports, control
history and guarded continuation without rewriting historical row JSON.
Old runs, transfers and completed-load correction keep their strict policy.

When a created product supplies a generated variant to a BOM line, the writer
uses the line's frozen dependency to decide whether it can proceed. With
continuation selected, a rejected product blocks its own consumers. The writer
still reads and journals the variants required by independent lines. The
[product and BOM regression tests](../../../tests/application/workspace/execution/test_projected_rejection.py)
check both the successful variant reads and the outcome of an incomplete read.

`POST /workspaces/{workspace_id}/load/stop` verifies the session and CSRF token,
then calls `ExecutionService.request_stop` inside one synchronous local command.
The journal serializes the stop with the next in-flight transition and releases
its owner before Odoo transport. An existing request finishes and retains its
receipt. The controlled route test allows six physical opens: two navigation
guard owners and four retained command owners, with one schema check.
This is fixture evidence, not a live-workspace latency guarantee.

The browser keeps the pending-stop message when an older worker update arrives,
while still advancing counts from saved outcomes. A journal-derived stopped or
finished state supersedes that pending message. If the worker has already
reported either state, a later stop-route notification cannot move the job
back to stopping. The [stop progress tests](../../../tests/application/workspace/execution/test_stop_progress.py)
exercise both notification orders through Authoring and Recipe workers.

A repeated-error pause leaves the journal `RUNNING` and its remaining rows
unattempted. Check recovery binds the current control hash; confirmed
continuation resets the probe windows without making failed rows retryable.
A paused Recipe application stays at comparison rather than being marked
executed. The progress page and saved result offer **Stop further uploads**.
The support bundle includes policy version, limits, pause reason and bounded
model/operation counts without row identities or values.

The focused suites are
[`test_continuation.py`](../../../tests/application/workspace/execution/test_continuation.py),
[`test_load_transport.py`](../../../tests/application/workspace/execution/test_load_transport.py),
[`test_execution_load_control.py`](../../../tests/integration/duckdb/test_execution_load_control.py),
[`test_load_control_upgrade.py`](../../../tests/integration/duckdb/test_load_control_upgrade.py)
and [`test_load_controls.py`](../../../tests/integration/web/test_load_controls.py).

Workspace schema version 5 upgrades early version-4 stores that lack
`execution_load_control_event`. The additive migration also accepts later
version-4 stores with existing event history and leaves that history intact.
It validates the complete schema before committing the version and migration
ledger. Failed upgrades roll back; incompatible existing event layouts remain
blocked. The migration tests cover both version-4 shapes, preserved evidence,
and rollback. The [project reopening regression](../../../tests/integration/web/test_project_setup.py)
opens an affected workspace through its Project page for captured Odoo 19 and
20 metadata without contacting Odoo or changing the captured details.
The pure budget tests are
[`test_load_control.py`](../../../tests/domain/execution/test_load_control.py).
[`Recipe progress tests`](../../../tests/integration/web/test_recipe_run_progress.py)
cover the paused application state.
They cover both supported majors through controlled local/remote execution,
the 20,000-row all-fail case, isolated rejection, unknown receipts, stop after an
in-flight write, guarded continuation and legacy preservation. These tests do
not claim a live Odoo 19 or Odoo 20 acceptance run.
[`capture_load_controls.py`](../../../scripts/capture_load_controls.py) reproduces
the current controls with isolated fictional workspaces.

[`OdooWriteDiagnostic`](../../../src/impodo/domain/execution/write_diagnostics.py)
retains safe operation context in `ExecutionRowAttempt`. The
[import-response adapter](../../../src/impodo/adapters/odoo/write_diagnostics.py)
validates reported fields and batch ranges, classifies recognized errors, and
fingerprints bounded server text without storing it. The executor attaches
this evidence to `OdooWriteRejected`; the service persists it through the
existing journal transaction. The JSON-2 writer also records a failed
request's HTTP status and any allowlisted Odoo exception name it can read.
Direct writes, completion writes, and uncertain outcomes receive generic
operation context when the adapter has no detail.
The adapter recognizes Odoo's "does not seem to be valid" wording as
`ODOO_VALUE_REJECTED`. It keeps the original fingerprint and trusts only an
explicit, reviewed server field identifier; mentioning a tax number in free
text does not establish a field binding. Historical journal evidence is not
rewritten by this classification change.

The browser separates written, rejected, and unattempted records. On a paused
load, **Review rejected records** links to a paginated view of the affected
rows and their saved errors. The support projection groups attempts by safe
reason and technical operation details using the returned run. These views
use the existing evidence without an extra repository or Odoo call. The
controlled outcome-route tests allow at most six physical connections and
three schema checks in their fixtures.

[`plan_generated_name_repairs`](../../../src/impodo/domain/execution/generated_name_repair.py)
prepares reviewed name corrections from exact flat-list evidence and verified
receipts. It does not execute them. The mapping editor's **Use original
spelling** action prevents a saved normalized target-name identity from being
reused unintentionally. The [execution contract](../contracts/execution-and-reconciliation.md#safe-write-diagnostics)
defines the evidence and privacy boundaries.

## Business expectations

The internal `context.business_intents` API records immutable business
expectations through
[`BusinessIntentService`](../../../src/impodo/application/business_intent_service.py).
[`BusinessIntent`](../../../src/impodo/domain/workspace/business_intent.py) keeps
portable modes, field permissions, relationship operations, and count ranges.
[`derive_business_intent_scope`](../../../src/impodo/domain/workspace/business_intent_scope.py)
narrows the existing checked mapping and qualified write policy.
[`BusinessIntentRepository`](../../../src/impodo/adapters/duckdb/business_intent_repository.py)
publishes an expected revision and Actor audit event atomically in the data
plane. The [business intent contract](../contracts/business-intent.md) owns
serialization, limits, concurrency, historical migration, and database lifetime.

This API saves expectations without approving a comparison or changing an
execution journal. Conventional file-source loads require a current matching
[`BusinessIntentAssessment`](../../../src/impodo/domain/workspace/business_intent_assessment.py).
The pure `observe_business_writes` and `assess_business_intent` functions retain
authored relationship effects and count business records once, including
supporting creates and deferred completion. The
[`BusinessIntentAssessmentRepository`](../../../src/impodo/adapters/duckdb/business_intent_assessment_repository.py)
publishes sidecars with the comparison and binds approval to journal start.

Confirmation, enqueue, and worker entry require the same assessment hash.
`ExecutionService.require_business_intent` rejects a changed expectation before
writer construction. Journal publication rechecks it in its transaction and
conflicts with a racing edit. Recovery retains the original approval and still
requires current read-back evidence. Ordinary review reads fetch bounded state,
one blocker, and hashes without rebuilding row effects. These ports introduce
no Linux browser access to worker-owned DuckDB.

The confirmation page reads its complete preview, target context, and template
inside one `run_page_read` callback. Its hidden assessment hash binds the
reviewed intent and snapshot. `POST /workspaces/{workspace_id}/load/complete-no-changes`
requires that same receipt and publishes an empty completed journal through
`ExecutionService.complete_no_changes` in one local command scope. Repeating
the completed submission returns the same run. Recipe Test automatic zero-write
completion also passes its exact preview assessment hash.

Journal approval stores the bounded review inside its hashed approval envelope.
Check changes and **Originally approved changes** use that original projection
after later intent edits. Execution progress, uncertainty, recovery, and
completion still come from the journal and reconciliation. No display state
can grant write authority or certify an Odoo outcome.

## Completion and navigation

No-change previews complete without transport. A write run completes only when
the journal has no unknown outcome and reconciliation verifies the expected
target state. Navigation reports **Verify outcome** or **Needs attention** when
the write result is not yet proven.

Successful reconciliation remains evidence of this Project-owned DataVersion
and run. It does not publish or qualify a Recipe. A future application of
published rules must create its own run, comparison, execution, and
reconciliation evidence and cannot inherit this write authority. That workflow
belongs to the integrated Test workflow.

## Invalidation and recovery

Fail closed when any snapshot or scope hash differs. On
`OdooWriteOutcomeUnknown`, journal the affected batch, stop later writes, and
require reconciliation before any new action. Do not convert a connection
reset or wrapped HTTP 422 into a safe-to-retry failure.

After a process interruption, prepared-data recovery accounts for every
unfinished row and reads uncertain rows and the committed rows on which the
remaining work depends. It includes exact row dependencies, upstream datasets,
and related models, so a relationship without
an explicit row edge still brings its committed parent model into the check.
The ephemeral report has `readback_scope=RECOVERY_TARGETED`; omitted committed
rows retain their saved receipts and are never called verified by that report.
`ExecutionService.resume` recomputes the required coverage before accepting it.
It checks the uncertain create's External ID even when the business key is
absent. An existing External ID with no matching key blocks the retry.

`ExecutionService.resume_transfer` requires a full recovery read-back,
the current transfer preflight, exact staged snapshot, original destination-key
binding, and matching read and write identity for ordinary recovery. When the
original key is unavailable, **Check recovery key** validates and stores a
replacement without granting write authority. The separately confirmed
**Confirm and resume original transfer** form binds the actor and stored key
to the signed check receipt. The [recovery composition](../../../src/impodo/web/composition/transfer_recovery_review.py)
repeats the metadata and read-back checks and compares their stable contracts
with that receipt. The [typed confirmation](../../../src/impodo/domain/execution/transfer_recovery.py)
and [application admission](../../../src/impodo/application/workspace/execution/transfer_recovery_review.py)
reject changed authority or outcomes before the shared execution service can resume.
The journal transaction rechecks the exact old rows and control state and
records the confirmed receipt and fresh recovery evidence. The original
credential binding, snapshot, approval and journal identities remain unchanged.
The replacement check is consumed when the worker is queued.
Each path records the recovery
report hash atomically before continuing the same journal. It retries only a
create proven absent, an exact update whose reviewed fields still differ, or
the frozen deferred fields of a created row. Both paths revalidate the target
crosswalk before transport resumes. Transfer creates repeat their absence
check and retain their original External IDs.
The replacement-key browser regression is
[`test_transfer_recovery_key_check_route.py`](../../../tests/integration/web/test_transfer_recovery_key_check_route.py).

After a prepared-data continuation, normal final reconciliation reads every
written row, including committed rows omitted from targeted recovery. Only a
full result can be published as verification. A changed unrelated earlier row
may therefore be found after new writes; that result needs attention and does
not roll those writes back. The targeted assessment is a continuation safety
check, not evidence that the whole load has been verified.

For prepared-data workspaces, a `RUNNING` saved run first exposes **Check
recovery**. Only a successful check exposes the separately confirmed **Resume
saved load** form. `POST /workspaces/{workspace_id}/load/recover` requires the
current session receipt, run, snapshot, credential generation, and explicit
checkbox; it cannot accept a key or batch size. The shared load worker checks
workspace access, cutover eligibility, production authority, the current
preview, and the checked loading-key generation again. It repeats the targeted
read-back assessment before constructing the writer, resumes the same journal,
and uses the normal automatic verification and completion publication. The
receipt is consumed when the job is queued. Duplicate submissions return the
existing progress page. Losing the browser session requires another read-only
check, not a new load.
The browser contract is covered by
[`test_load_recovery.py`](../../../tests/integration/web/test_load_recovery.py).
The no-commit-before-validation boundary is also covered by
[`test_target_credentials.py`](../../../tests/integration/protected_evidence/test_target_credentials.py).

When an operator keeps changed Odoo access, the original snapshot cannot
authorize continuation. After refreshing schema and access, confirming the
prepared review, and comparing again, the application boundary
`ExecutionService.close_interrupted_run_for_recomparison` can close an
interrupted create load. It requires the original loading key and principal,
the same prepared rows and business identities, unique current matches, and
matching original Odoo receipts. The journal transaction checks that neither
the comparison nor any journal row changed. It retains every original row,
receipt, and identity binding and records the old attempt as `OUTCOME_UNKNOWN`;
it does not certify success or write to Odoo. A separately confirmed new load
uses the fresh comparison. This boundary is covered by
[`test_recomparison.py`](../../../tests/application/workspace/execution/test_recomparison.py)
and the journal integration tests.

The fresh **Confirm and load** form identifies any prior interrupted run with
`prior_execution_run_id`. The shared worker checks the current preview, run,
workspace revision, saved loading key, and execution authority before calling
the closing boundary. It closes the prior run before constructing the writer
and starting the new journal. A missing or stale prior-run confirmation stops
the request before a load job starts. Browser tests cover this ordering and
ensure an unsafe receipt check cannot reach the writer.

Deferred relationships are applied only after their dependencies exist. A
partial relationship outcome remains explicit and recoverable through the
journal.

If interruption occurs between a direct create and generated-record read-back,
resume reuses the direct journal receipt and repeats only the exact projection
read. It never sends the source create again. A missing or changed projection
blocks the dependent component.

## Load performance evidence

After parsing and securing the form, load submission uses one
`run_local_operation` callback for workspace and credential ownership,
authorization, preview, local keys, both intent confirmations and job display
facts. Its diagnostic stages share those owners. An active job redirects before
credential reads. A handled rejection closes the command owners before a
separate `run_page_read` renders the explanation. Job dispatch and Odoo identity
probes run after the submission owners close; the worker still performs fresh
entry checks.

Final local enqueue preparation and actual dispatch produce two sequential
`submission_enqueue` intervals. The diagnostic summary aggregates their
durations, counts and database costs. The target connection command keeps the
same separation for saving target details, checking Odoo, continuation and
rejected-form recovery. Overview navigation and rendering reuse owners within
one local page read. These scopes preserve independent repository transactions
and do not cache owners across requests.

The queued worker groups its fresh intent and recovery checks before probing
the target. After those probes, a separate local callback stores or audits the
loading key and verifies Production authority. `ExecutionService` receives the
application's `LocalOperation` port from composition. It bounds local admission,
journal start, recovery, stop handling and committed read-back, and passes the
same operation to `LoadWriter` and `JournalTransitions`. Transfer recovery
closes its local owners before checking that proposed creates remain absent,
then publishes recovery in a new local phase before resolving identities.

Every before-call receipt and after-call outcome keeps its own durable
transaction. Local owners close before identity lookups, request pacing,
transport and progress sink callbacks. The lifecycle mutability checks and
post-commit reads still run; sharing an owner does not combine their
transactions. The complete mixed-write worker regression includes verification
and correction publication, so those later costs remain visible separately
from the write phase. Its restart cases preserve in-flight evidence and avoid
repeating an accepted write.

`web/load_performance.py` observes existing DuckDB timing collectors without
opening databases or retaining owners. `observe_load_local_phase` aggregates
journal-start, saved-outcome, and progress callback costs without writing a
diagnostic event per row. `worker_admission` and `execution_checks` attribute the
bounded local checks. Saved-outcome costs also include locally blocked rows
and publication of a proven rejected batch before splitting it; their count
does not imply another Odoo write occurred. Coarse stages keep inclusive
elapsed time and database counters separately. CPU observations label their
owning thread; a submission stage spanning awaits does not measure all worker
CPU.

`web/runtime_diagnostics.py` captures bounded runtime versions, system CPU and
memory capacity, and process architecture. Windows uses a non-privileged
machine-type API to distinguish native execution from emulation when available.
Runtime capacity memory is system-wide; sampled phase RSS is process-wide.
Unsupported or failed probes remain explicitly unavailable. Security scanning,
storage and power attribution are not inferred from elapsed time.

The existing `load-attempts.json` and `load-events.jsonl` members retain these
observations. Terminal summaries preserve coarse stage totals and local-phase
aggregates even when ordinary event retention reaches its limit. Bounded
checkpoints preserve partial aggregates for an interrupted attempt. Each attempt
reports performance coverage; older or uncaptured fields remain unavailable. The
observations never replace journal evidence, authorize a retry, or change
exception propagation.

## Odoo compatibility and performance

Only destination-matching contract 18 and transfer-review contract 9 are
accepted. They bind exact chunked reads, Product Category paths, reviewed
source-field and source-row exclusions, row rules, direct existing-parent scope
and reference aliases. Retired checks and reviews are rejected with a fresh
destination-check and review-approval instruction. Original source data remains
unchanged; no obsolete matching or review reader is retained.

Remote writes use the Odoo 19 or final Odoo 20 JSON-2 boundary with named,
scoped operations.
Creates are grouped by compatible field shape and sent in bounded batches.
Existing-row and target-relationship identities are resolved in bounded bulk
queries; relationship count therefore does not create per-row lookup traffic.
Ordinary load updates still call `update_row` once per changed record. The
completed-load correction path may group up to 50 exact IDs only when
their sparse field payload is identical. Every affected row is journalled
`IN_FLIGHT` before that shared call, and an unknown batch outcome remains
unknown for every included row until automatic exact-ID reconciliation.

Read-back reconciliation batches by model and exact requested field scope.
Different field sets for the same model do not force one broad union read.
Keep write and read interfaces separate so a nominally read-only component
cannot invoke a write method.

The Transfer destination, Destination matching, Transfer order, Transfer
review, and Transfer preflight GET routes use `run_page_read`. Each route puts
its complete synchronous local read-and-render operation on one worker and
reuses database owners only for that request. Session checks remain outside
the callback. Remote Odoo reads, mutations, POST handlers, and background work
remain outside the retained read scope.

New database-backed routes must follow the shared
[local browser database operation scope](../../architecture/code-organization.md#local-browser-database-operation-scopes).
The focused route test must cover the complete callback and enforce a physical
connection ceiling derived from the fixture's expected database-path and
configuration owners. Connection counts support the review, but only paired
timing evidence and a restarted live build support a latency claim.

The saved load landing, review, confirmation and outcome GETs use
`run_workspace_page_read`. Workspace admission, journey policy, active-job
inspection and page construction share one synchronous local operation.
Denied access reaches no child evidence or job inspection. Saved outcomes
remain inspectable after workspace closure under the existing journey policy.
The initial progress HTML runs its local reads and render off the event loop
in `run_page_read`. JSON progress polling keeps its trusted job context and
reads in-memory state without reopening local databases.

The `PRODUCTION` DataVersion purpose does not bypass the current
disposable-target acceptance boundary. Recipe lineage is not Odoo write
authorization.

### Completed-load correction qualification

The opt-in
[`qualify_completed_load_correction.py`](../../../scripts/qualify_completed_load_correction.py)
runner accepts only a database whose name begins with
`impodo_correction_`. It uses the production Polars sparse comparison,
`CorrectionReviewService`, `CorrectionExecutionService`, the closed JSON-2
reader and writer, and automatic reconciliation. A separate fixed setup and
cleanup seam creates and deletes synthetic Products; it cannot grant Unit
writes to the correction scope.

The 2026-08-30 local Odoo 19 qualification verified 768 scalar and 37
exact-existing many-to-one Product fields. Calls scaled by 50-ID pages and two
distinct Unit keys rather than by one Unit lookup per Product. The repeat
review proposed no write, and the conflict, known-rejection, and lost-response
cases remained fail-closed.

The hosted Odoo Online 19 rerun verified the same 805 fields over HTTPS in
100.833865 seconds. An initial reconciliation timeout published no verified
result and cleaned every fixture record. `Json2ReadbackReader` uses the
configured bounded retry for safe exact reads; the writer never retries an
uncertain write.

This evidence qualifies the current literal-loopback and hosted Odoo Online
19 Product boundary. It does not expand the Authoring-only correction scope or
qualify another remote topology.

The JSON-2 read, identity-lookup, and verification adapters include dropped
HTTP connections, reset sockets, and incomplete HTTP reads in their existing
bounded retry policy. A write uses one attempt and retains an unknown outcome
when its response is lost. Before the execution journal is created,
`OdooIdentityLookupUnavailable` supplies a safe reason and attempt count;
execution reports that this attempt sent no records and directs the operator
to **Check changes**. The diagnostic reason is
`LOAD_ODOO_IDENTITY_LOOKUP_UNAVAILABLE`. Controlled
[adapter regressions](../../../tests/integration/odoo/test_disconnection_recovery.py)
and [load-job regressions](../../../tests/integration/web/test_disconnection_messages.py)
cover Odoo 19 and 20, LOCAL and REMOTE modes, and Authoring and Recipe jobs.

## Verification

- [`tests/integration/web/test_load_page_performance.py`](../../../tests/integration/web/test_load_page_performance.py)
- [`tests/integration/web/test_load_submission_performance.py`](../../../tests/integration/web/test_load_submission_performance.py)
- [`tests/integration/duckdb/test_load_worker_performance.py`](../../../tests/integration/duckdb/test_load_worker_performance.py)
- [`tests/application/workspace/execution/test_local_phase_boundaries.py`](../../../tests/application/workspace/execution/test_local_phase_boundaries.py)

- [Business effect assessment tests](../../../tests/domain/workspace/test_business_intent_assessment.py)
- [Business intent execution qualification](../../../tests/integration/duckdb/test_business_intent_assessment.py)
- [Safe write diagnostic tests](../../../tests/domain/execution/test_write_diagnostics.py)
- [Generated name repair tests](../../../tests/domain/execution/test_generated_name_repair.py)
- [Original spelling and load outcome browser tests](../../../tests/e2e/test_generated_display_names.py)
- [Support log privacy tests](../../../tests/integration/web/test_diagnostics.py)
- [Business intent contract tests](../../../tests/domain/workspace/test_business_intent.py)
- [Business intent scope tests](../../../tests/domain/workspace/test_business_intent_scope.py)
- [Business intent service tests](../../../tests/application/workspace/test_business_intent_service.py)
- [Business intent persistence tests](../../../tests/integration/duckdb/test_business_intent.py)
- [`scripts/capture_odoo_transfer_screenshots.py`](../../../scripts/capture_odoo_transfer_screenshots.py)
  reproduces the five authenticated, fictional Odoo-to-Odoo decision screens
  used by the paired user guide.
- [`tests/application/workspace/execution/test_service.py`](../../../tests/application/workspace/execution/test_service.py)
- [Application company-context checks](../../../tests/application/workspace/execution/test_company_context.py)
- [`tests/application/workspace/execution/test_odoo_versions.py`](../../../tests/application/workspace/execution/test_odoo_versions.py)
- [`tests/application/workspace/execution/test_recomparison.py`](../../../tests/application/workspace/execution/test_recomparison.py)
- [`tests/integration/web/test_execution.py`](../../../tests/integration/web/test_execution.py)
- [`tests/integration/duckdb/test_execution_repository.py`](../../../tests/integration/duckdb/test_execution_repository.py)
- [`tests/application/workspace/execution/test_load_jobs.py`](../../../tests/application/workspace/execution/test_load_jobs.py)
- [`tests/domain/execution/test_snapshot.py`](../../../tests/domain/execution/test_snapshot.py)
- [`tests/domain/execution/test_incoming_reference_snapshot.py`](../../../tests/domain/execution/test_incoming_reference_snapshot.py)
- [`tests/domain/preparation/test_incoming_reference_shapes.py`](../../../tests/domain/preparation/test_incoming_reference_shapes.py)
- [`tests/application/workspace/execution/test_nested_reference_scope.py`](../../../tests/application/workspace/execution/test_nested_reference_scope.py)
- [`tests/integration/web/test_practice_customers.py`](../../../tests/integration/web/test_practice_customers.py)
- [`tests/domain/execution/test_dependency_scheduler.py`](../../../tests/domain/execution/test_dependency_scheduler.py)
- [`tests/domain/recipe/test_profile_and_values.py`](../../../tests/domain/recipe/test_profile_and_values.py)
- [`tests/domain/test_relationship_dependencies.py`](../../../tests/domain/test_relationship_dependencies.py)
- [`tests/domain/test_matching_order.py`](../../../tests/domain/test_matching_order.py)
- [`tests/application/workspace/execution/test_reconciliation.py`](../../../tests/application/workspace/execution/test_reconciliation.py)
- [`tests/integration/odoo/test_readback_retries.py`](../../../tests/integration/odoo/test_readback_retries.py)
- [`tests/integration/web/test_load_workflow.py`](../../../tests/integration/web/test_load_workflow.py)
- [Shared background-page layout](../../../tests/integration/web/test_background_page_layout.py)
- [`tests/domain/preparation/test_hierarchy_identity.py`](../../../tests/domain/preparation/test_hierarchy_identity.py)
- [`tests/integration/web/test_hierarchy_recipe.py`](../../../tests/integration/web/test_hierarchy_recipe.py)
- [`tests/integration/web/test_hierarchy_recovery.py`](../../../tests/integration/web/test_hierarchy_recovery.py)
- [Morrow manufacturing lost-reply recovery](../../../tests/integration/web/test_practice_manufacturing.py)
- [`tests/integration/web/test_hierarchy_workflow.py`](../../../tests/integration/web/test_hierarchy_workflow.py)
- [`tests/integration/web/test_correction_workflow.py`](../../../tests/integration/web/test_correction_workflow.py)
- [`tests/application/test_correction_jobs.py`](../../../tests/application/test_correction_jobs.py)
- [`tests/application/test_correction_orchestration.py`](../../../tests/application/test_correction_orchestration.py)
- [`tests/application/test_correction_execution.py`](../../../tests/application/test_correction_execution.py)
- [`tests/integration/columnar/test_polars_correction.py`](../../../tests/integration/columnar/test_polars_correction.py)
- [`tests/performance/test_correction_qualification.py`](../../../tests/performance/test_correction_qualification.py)
- [`tests/application/workspace/test_destination_matching.py`](../../../tests/application/workspace/test_destination_matching.py)
- [`tests/domain/workspace/test_odoo_relationship_compilation.py`](../../../tests/domain/workspace/test_odoo_relationship_compilation.py)
- [`tests/application/workspace/mapping/test_categorical_coverage.py`](../../../tests/application/workspace/mapping/test_categorical_coverage.py)
- [`tests/application/workspace/test_transfer_order.py`](../../../tests/application/workspace/test_transfer_order.py)
- [`tests/application/workspace/test_transfer_review.py`](../../../tests/application/workspace/test_transfer_review.py)
- [`tests/application/workspace/test_transfer_preflight.py`](../../../tests/application/workspace/test_transfer_preflight.py)
- [`tests/application/workspace/test_transfer_execution.py`](../../../tests/application/workspace/test_transfer_execution.py)
- [`tests/integration/web/test_odoo_transfer_journey.py`](../../../tests/integration/web/test_odoo_transfer_journey.py)
- [`tests/integration/web/test_transfer_order_navigation.py`](../../../tests/integration/web/test_transfer_order_navigation.py)
- [`tests/integration/web/test_transfer_review_routes.py`](../../../tests/integration/web/test_transfer_review_routes.py)
- [`tests/integration/web/test_transfer_review_steps.py`](../../../tests/integration/web/test_transfer_review_steps.py) verifies the separate transfer contents and approval pages without changing package decisions.
- [`tests/integration/web/test_transfer_review_presenter.py`](../../../tests/integration/web/test_transfer_review_presenter.py)
- [`tests/integration/web/test_transfer_preflight_routes.py`](../../../tests/integration/web/test_transfer_preflight_routes.py)
- [`tests/integration/web/test_transfer_page_reads.py`](../../../tests/integration/web/test_transfer_page_reads.py)
- [`tests/integration/web/test_transfer_load_routes.py`](../../../tests/integration/web/test_transfer_load_routes.py)
- [`tests/integration/duckdb/test_transfer_order_persistence.py`](../../../tests/integration/duckdb/test_transfer_order_persistence.py)

Verify scope enforcement, dependency order, create batching, update behavior,
journal-before-transport, unknown outcomes, deferred relationships,
reconciliation, and repeat-preview safety against an explicitly disposable
supported Odoo target.

## Related documentation

- [User guide: Load into Odoo](../../user/workflow/06-load-into-odoo.md)
- [Execution and reconciliation contract](../contracts/execution-and-reconciliation.md)
- [Security and infrastructure](../../architecture/security-and-infrastructure.md)
- [Local browser database operation scopes](../../architecture/code-organization.md#local-browser-database-operation-scopes)
- [Platform support and testing](../reference/platform-support-and-testing.md)
- [Remote Odoo acceptance](../runbooks/remote-odoo-acceptance.md)
- [Recipe and data-version lifecycle contract](../contracts/recipe-lifecycle.md)
- [Proposed exact-record repair for known fallout](../../plans/06-load-fallout-source-cell-workbook.md)

## Saved stages and continued Authoring loads

`web/routers/history.py` reads a selected completed workspace without entering
mutable authoring routes. Its continuation command creates or resumes a
successor, refreshes read authority, and rebinds saved rules. All local reads
and commands use bounded off-loop operations. Odoo capture and artifact
construction happen after local owners are released.

`web/routers/continuation.py` presents prepared-data readiness, exact-target
comparison, results, confirmation, and outcome. The existing correction job,
comparison, scoped writer, journal, and reconciliation services own execution.
[`application/continuation_publication.py`](../../../src/impodo/application/continuation_publication.py) seals the complete target index for
another cycle. Its protected audit observations support a zero-write outcome
and a selected-comparison workbook. Earlier saved comparisons remain immutable.

The initial scope is direct file-source Authoring with native prepared snapshots
and standard data checks. The successor seeder rejects generated or combined
datasets and manager-authored or scope-approved checks before provisioning; it
must never silently omit their rules.
Native compilation rejects row filters and other evaluator-only rules; changed
source populations and identities cannot become implicit creates. Recipe Test,
Production, and Odoo-source transfer keep their owning execution journeys.

[`tests/integration/web/test_post_load_continuation.py`](../../../tests/integration/web/test_post_load_continuation.py) exercises forgotten fields,
repeat cycles, saved-stage reads, selected workbooks, and saving completed rules
while a different draft exists. It uses fictional targets and real local
repositories for Odoo 19/20 and local/remote contracts. This is controlled
qualification, not a live-server or JavaScript-browser acceptance claim.
[`tests/integration/columnar/test_continuation_fields.py`](../../../tests/integration/columnar/test_continuation_fields.py) covers added and removed
fields and preservation of independent Odoo changes.

[`tests/application/test_continuation_eligibility.py`](../../../tests/application/test_continuation_eligibility.py)
checks that unsupported source construction and additional checks cannot be
silently discarded when starting another working revision.

### Archived multi-company destination preparation

The [archive destination route](../../../src/impodo/web/routers/company_archive_destination.py)
uses the same checked destination and company mapping controls for a
receiver-owned accepted archive, with an explicit archive coordinator and
no historical source key or SOURCE database binding. The
[browser integration regression](../../../tests/integration/web/test_company_archive_destination_routes.py)
checks exact archive/project ownership, persisted collective mappings and
offline reopen. Record-write approval is separate from this preparation.
