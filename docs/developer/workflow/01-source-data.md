---
audience: developer
stage: source
status: current
---

# Source data

## Responsibility

Source data converts either registered files or a bounded Odoo selection into
immutable DataVersion evidence. The DataVersion package owns inspection
catalogues, confirmed configuration, selection, freezing, Odoo-source capture,
and snapshot references. A workspace owns only its selected dataset references
and current transformation evidence.

It does not apply the final mapping, publish canonical staging, or perform an
Odoo write.

## Contextual user guidance

The source-organization choice links to the related-tables guide through the
static `source-composition` help target. The shared
[guide-help contract](00-project-setup.md#data-manager-concept-and-guide-help)
owns its external-link behavior and coverage checks.

## Entry conditions

The workspace is `REGISTERED`. File mode requires contained registered files.
Odoo mode requires a captured eligible schema before the bounded record
selection can be saved and frozen. Mapping, summary, and preparation routes
require the derived source-stage readiness result. They must not infer
readiness from a retained mapping submission or another downstream pointer.

## Implementation flow

For file mode, `workspace_setup.py` registers the selected files and invokes
the initial source inspection in the same **Use these files and continue**
request. It then opens the source preview. `sources.py` retains the explicit
recheck route and invokes `SourceWorkspaceService` to save per-file
configuration and freeze the selected tables. The frozen source snapshot is
built from hash-checked CSV or XLSX content and materialized as tagged Parquet
evidence.

`MigrationWorkspaceStateRepository` records each uploaded file in the draft
DataVersion package immediately. `DataVersionOwnedSourceRepository` reads and
writes catalogues and confirmations through that package. The workspace-engine
tables retained for snapshot creation and invalidation are derived caches; a
page never treats them as source-package authority.

File validation and inspection run in spawned, resource-bounded processes.
Each process receives the application build contract that accepted the parent
request and verifies it before opening the source file. A changed editable
installation therefore requires an Impodo restart instead of combining two
builds in one intake operation.

[`SourceInspectionService`](../../../src/impodo/application/data_version/inspection.py)
captures authorization and source state in one local
database operation, closes every owner before materializing or inspecting a
file, and publishes in a second local operation. Publication rechecks
authorization, lifecycle, source selection, and captured workspace state.
Changing those inputs during inspection rejects publication and preserves the
previous catalogs.

The service retains at most 64 successful inspection receipts from its current
instance. Each receipt binds the Data version, complete source record,
canonical catalog hash, and parsing options. An unchanged-file recheck still
hashes every byte and validates the container in the normal resource-bounded
worker. It reuses proven column profiles only after those checks, then rechecks
the current catalog before publication. A new service instance, eviction,
changed source, changed catalog, or different parsing settings requires full
profiling. Equivalent explicit settings can reuse auto-detected profiles.
Receipt timestamps still advance and normal confirmation invalidation still
runs. No receipt retains a database connection or source values.

The first XLSX inspection continues to scan rows and validate worksheet XML.
A streaming XML target counts formulas and merged ranges without constructing
an element for every cell. Sparse-cell profiling avoids repeated method calls
for empty cells. Entity rejection, XML syntax validation, formula and error
evidence, and existing row, column, byte, time, and memory limits remain active.

After every file is confirmed, the Source data page uses the already loaded
catalogues and configurations to render the dataset-name fields and the final
save action. `POST /workspaces/{workspace_id}/datasets/freeze` retains the hard
evidence boundary. Before a selection exists,
`GET /workspaces/{workspace_id}/datasets` returns the data manager to the inline
form; after the save, that route lists the accepted tables with their row and
column counts and the next action. This view uses the already loaded source
selection rather than inspecting source files again.

`source-workflow.js` marks changed file settings as unconfirmed and prevents
table freeze or navigation from silently using an earlier confirmation. The
operator can confirm or discard those changes. Confirming one changed file
preserves other files' pending reading and table settings in the existing
one-use browser position record. These temporary settings do not become
accepted source evidence until their own confirmation succeeds.

For Odoo mode, schema capture occurs first. The source routes then save one
bounded capture selection for each selected model. A model-keyed current
pointer lets the data manager switch between Product and Unit of Measure
without displaying or replacing the other model's fields. The route holds the
read credential in session state, counts every complete plan, runs one capture
job, and publishes all frozen datasets through `OdooSourceCaptureService`.

The capture-plan field list offers **Select all fields** and **Clear
selection** with a live selected-field count. `source-workflow.js` applies
these actions only to enabled `field_names` checkboxes in the current form.
The browser preserves saved selections on entry and changes the selection
without a request. New manual and full automatic plans use
`recommended_odoo_capture_field_names` to select eligible business values
without `create_date`. The creation timestamp remains eligible for deliberate
selection, and saved choices remain exact. Read-only business fields retain
their existing eligibility. **Save fields and continue** submits the selected
fields through the existing validation and linked-data review guard. Dataset
names and request sizes remain under **Advanced capture options**; an invalid
control opens that disclosure before browser validation focuses it.

`OdooCapturePublicationService` creates one tagged Parquet snapshot and one
protected origin sidecar per model. `OdooProvenanceRepository` advances the
complete manifest set, source selection, and snapshot pointers in one DuckDB
transaction. `WorkspaceDataVersionSourceService` accepts the same complete set
as the Data version's source evidence. A failed capture or publication leaves
the previous complete set current.

`derived_entities.py` routes optional lookup extraction, multi-column hierarchy,
and parent/child split rules through `DerivedEntityWorkspaceService`. These
rules remain plans until full preparation expands them over the frozen source.
For a one-field lookup, `preview_lookup` validates and materializes the current
immutable Parquet snapshot, then passes every chosen-field value to
`review_derived_entities`. The result reports exact source-row, output-row,
repeat, blank, incomplete-path, parent-row, and combined-spelling counts before
the rule can be saved. The review runs in a worker thread, reads no live Odoo
business records, publishes no artifact, and changes no source evidence.
The choice controls open one operation within Stage 1 without adding
browser-history entries. `derived_entities/` template partials keep that
operation's editor and review together. `derived-journey.js` presents the
review, retains the editor, and uses the existing save route for **Use this
table**. Saved results appear in compact summaries, with a hierarchy kept in
its own result context. **Save and add another** saves the current valid review
before opening another source choice. **Save and review changes** saves it and
focuses the **Saved changes** summary. A separate **Continue to Odoo data**
action opens Stage 2. Editing its inputs requires a new review. The browser
protects pending work during navigation;
the save command remains the authority for accepting it.

The footer owns the red next-step highlight through review, saving, and
continuation. Inline reviews remain supporting actions. Saved-rule removal
uses a neutral deletion control and a short confirmation owned by
[`source-rule-removal.js`](../../../src/impodo/web/static/source-rule-removal.js).
Confirmation submits the original form through `requestSubmit`, retaining the
pending-work guard, CSRF token, and expected plan version. Cancel and Escape
restore focus to the removal control without submitting the form. The browser
journey tests cover these states for Odoo 19 and 20 with local and remote
destination configurations.

Lookup and hierarchy choices that need Odoo record types open
the shared Odoo access page when the destination is not configured. A bounded
return token survives the connection check and local-stack actions. After the
connection is saved, `target.py` refreshes the record-type list and redirects
to the requesting Stage 1 form. The access check does not save a separation
rule or choose Stage 2 record types. A changed target still invalidates
dependent evidence through the existing target setup rules.

Source-preparation contract v6 can assign every frozen physical dataset one
of three uses: map it directly, use it only to prepare logical outputs, or do
both. `DerivedEntityWorkspaceService.save_dataset_uses` accepts the decision
only when it covers the complete physical selection and agrees with the saved
preparation rules. `mapping_source_selection` then omits preparation-only
physical inputs from **Match data** while staging still receives the complete
physical selection. The saved plan remains hash-bound and the existing atomic
repository save invalidates current mapping and prepared evidence. Version 4
and 5 plans retain their previous mapping inputs.

The parent/child split wizard records the same generic use contract. Its
default is `preparation_only`, which preserves the established behavior where
the two generated datasets replace the physical input in **Match data**. The
data manager can select `map_and_prepare` when disjoint row populations from
the same accepted table need separate mappings. `source_dataset_uses_for_authoring`
materializes a complete deterministic policy and preserves the effective
mapping behavior of older plans that did not yet store explicit policies.
`save_related_split` rejects `map_directly` because a saved split necessarily
uses its physical input for preparation. There is no Odoo-model branch and no
nullable-identity exception.

The related preview and save routes run their validation, service work, and
error rendering in one `run_local_operation` callback. The focused browser
fixture proves that the service runs outside the event loop, the saved policy
keeps the original plus both logical datasets visible, and preview and save
stay within 12 DuckDB connections and 10 schema checks. These are controlled
fixture ceilings, not live latency evidence.

`DerivedEntityWorkspaceService.preview_join` now accepts one model-neutral
`ExactJoinRequest`. It loads every verified physical snapshot once, evaluates
the existing dependency-ordered structural chain, and uses
[`review_exact_join`](../../../src/impodo/domain/structural.py) to assess the
proposed join over the complete frozen rows within the 25,000-row materialized
limit.
The review reports base, added, matched, unmatched, unused, blank, invalid,
and duplicate-key counts. It also returns protected row-number examples and
the expected output count. An optional join preserves every valid base row. A
required join treats any unmatched base row as a blocking finding.

`DerivedEntityWorkspaceService.save_join` repeats the complete review instead
of trusting browser-supplied counts. It checks the expected parent version and
then asks `DerivedEntityRepository.save_derived_entity_plan` to append the
revision in one transaction. Contract v7 stores the rule hash, physical
snapshot identities, complete counts, protected examples, output-table hash,
and lineage hash. Contract v8 additionally stores exact-join group identity,
group step, primary-key uniqueness, and whether an output is map-visible. A
failed repository transaction leaves the prior current pointer unchanged, so
the same semantic request can be reviewed and retried.

`ExactJoinGroupRequest` binds one physical primary table, one to nine physical
added tables, one to five shared typed key parts, and the final projections.
`preview_join_group` compiles it to deterministic exact-join steps and passes
the verified participating Parquet paths to
[`DuckDbExactJoinGroupEvaluator`](../../../src/impodo/adapters/duckdb/exact_join_group_evaluator.py).
The evaluator opens one request-scoped in-memory DuckDB connection, scans each
participating snapshot once into a narrow temporary key table, and performs
all matching, duplicate checks, examples, and streamed lineage hashing over
those temporary tables. It uses a 256 MB memory limit, two threads, projection
pushdown, and no process-wide or cross-request connection cache.
`save_join_group` repeats that work and stores every rule, review, dataset-use
decision, and output-use decision in one optimistic plan revision.
Intermediate steps carry private primary-key columns only as needed and set
`map_output=False`; the final step alone sets `map_output=True`. Removing the
final group output removes its private ancestors and saved reviews in one
revision. Removal remains blocked when a rule outside the group consumes an
output being removed.

The normal browser choice is **Combine tables**.
`exact_join_forms.py` parses the bounded primary-key, added-table, completeness,
and projection matrices, then resolves every posted index, dataset, and field
against the current physical selection. It never trusts a posted source
identity, type, count, hash, or lineage value. The default projection selects
non-empty primary fields. `derived-entities.js` recalculates the recommendation
when the primary table, added tables, or key fields change: it adds non-empty,
non-key fields that are unique to an added table, excludes added keys by
default, keeps a colliding primary field, and places other colliding fields
under **Needs decision** with qualified names. Search, category filters, bulk
selection, bulk clearing, and the effective 200-field count remain client-side
helpers; the server independently rejects an oversized or invalid projection.
For explicit structural chains, open **Advanced options** inside the main
combination task, then select **Combine two tables**. The
[`exact-join group form tests`](../../../tests/integration/web/test_exact_join_group_forms.py)
cover the initial recommendation, qualified collision names, and early
200-field rejection.

Both editors share the initial populated-field recommendation in
`exact_join_forms.py` and the browser recommendation predicate in
`derived-entities.js`. The pairwise editor recalculates selections when its
inputs or keys change, while retaining saved and manual selections. Whitespace
classification comes from complete source inspection rather than preview rows.
Repeated populated values do not make a column empty. The advanced editor also
qualifies repeated added-table labels, identifies custom name conflicts, and
offers **Use table names for duplicates** to resolve them. These recommendations
do not change frozen source data, join cardinality, or persisted selections until
the operator reviews and saves the resulting combination.

`POST /workspaces/{workspace_id}/derived-entities/join/preview` performs the
complete review and renders the counts and protected examples. `POST
/workspaces/{workspace_id}/derived-entities/join/save` repeats the review and
uses the preview's stable rule identifier and optimistic parent version. Each
command, including its validation-error render, runs inside one
`run_local_operation` callback. It performs zero Odoo calls. The normal page
continues to use one `run_page_read` projection.

Saved combination cards list their source columns and output names. The
`edit_join` query parameter reopens a card through `saved_exact_join_form`,
which reconstructs grouped or pairwise form choices from the persisted plan.
Grouped fields are traced through private intermediate projections to their
physical inputs. This read uses the existing page projection and reads no
source rows. The browser preserves restored selections and names until the
operator explicitly chooses **Use recommended output**.

Preview and save identify an existing combination by its rule or group ID.
The service excludes that combination only from the transient review plan,
then repeats the full source review. Saving replaces its rules and reviews in
their existing position within one optimistic plan revision. Unrelated rules
and reviews remain intact. The repository retires mapping and staging through
the existing transaction. A dependent preparation step blocks replacement;
stale versions, failed reviews, and interrupted saves leave the current plan
unchanged. Preview and validation-error forms retain the submitted parent
version so they cannot silently rebase a stale edit.

`POST /workspaces/{workspace_id}/derived-entities/join-group/preview` reviews
the complete group and returns one reconciliation row per added table. `POST
/workspaces/{workspace_id}/derived-entities/join-group/save` repeats the same
bounded review and performs one repository save. The authenticated four-file
customer fixture holds preview and save to 12 DuckDB connections and 10 schema
checks, compares the DuckDB evidence with the Python oracle, proves that the
grouped route bypasses the materialized pairwise row guard, exposes only
`customers_complete` to mapping, and performs zero Odoo calls. The scale
fixture covers 65,299 rows, 262 source fields, 97 empty fields, collisions,
and two joins. It asserts one physical scan per participating snapshot, then
streams 21,766 final rows into the durable canonical preparation session for
the generic target model `x_generic.record`. The preparation manifest admits
the 100,000-row grouped-input route while refusing the 25,000-row materialized
fallback. These are controlled regression facts, not an unbounded scale
guarantee. The
[`grouped exact-join scale test`](../../../tests/performance/test_exact_join_group_scale.py)
owns that fixture.

Saved cards distinguish physical inputs from the mapped logical output and
show whether each input remains visible in **Match data**. The fictional
customer browser scenario saves both physical inputs as preparation-only and
asserts that the effective mapping selection contains only the logical
customer dataset. The preview and save command paths are bounded at 12 DuckDB
connections and 10 schema checks in that fixture. These are controlled test
ceilings, not live latency evidence.

The authenticated fictional BoM scenario exercises the same routes and domain
types without another production branch. It exact-joins two header views into
two header rows and two partial-line views into three line rows. It retains
four repeating operation rows as a separate direct-mapping dataset. All four
join inputs become preparation-only, while the effective mapping selection
contains only the header, line, and operation grains. The scenario performs
zero Odoo calls.

The related-grain domain fixture gives the two BoM outputs complete physical
lineage and maps both repeating datasets back to the incoming header with
`RelationshipResolver(origin=DATASET)`. The existing
`extract_dataset_dependency_edges` and
`order_dataset_dependency_components` contracts put the header before both
consumers. Source composition itself contains no `mrp.bom`,
`mrp.bom.line`, `mrp.routing.workcenter`, or `res.partner` decision; those
model names belong only to the later mapping definitions.

Recipe publication converts each physical preparation input, join key,
projected column, structural output, dataset-use decision, group step, and
output-use policy to logical meaning. The compiler includes private structural
outputs while assigning portable identities even though those datasets are
absent from the effective mapping selection. It requires only the physical
columns that define the saved preparation and mapping meaning. Authoring rule
UUIDs, physical dataset IDs, rows, paths, snapshot identities, accepted counts,
output hashes, and lineage hashes remain outside the semantic Recipe.

Fresh application binds every physical input, including preparation-only
tables, from the accepted Test data version. It creates deterministic
application-owned rule identities and registers each rebuilt structural output
before resolving a dependent rule. It restores the complete dataset-use
policy, then lets the existing preparation evaluator run the exact join over
the current rows. Missing or ambiguous source shapes block binding. Duplicate
added keys and unmatched rows in a required join block current preparation.
The focused
[`Recipe source-composition round-trip test`](../../../tests/domain/recipe/test_source_composition_round_trip.py)
also proves that a serialized application plan can be retried without changing
its rule meaning.

The additive `dataset_uses` field remains optional in
`source_preparation_recipe` contract v1. Recipes published before this slice
continue through the prior application path. Current policies are never
inferred for an older revision or silently dropped from a new one.

`HierarchicalLookupRule` is model-neutral. It binds two to five ordered stable
column keys from one accepted dataset, an arbitrary captured target model and
name field, and explicit missing-parent, missing-leaf, and all-blank policies.
`evaluate_hierarchy_path` is the shared preview and staging oracle. The rule
does not assume Product Categories or technical fields such as `parent_id` and
`categ_id`; Match data discovers compatible self-parent and consumer many2one
fields from the captured schema. The original one-column `DerivedEntityRule`
retains its version-4 meaning.

Source-preparation contract v9 adds an optional `HierarchyParentPolicy` to a
hierarchical lookup. It stores a portable starting path, the count of source
levels that must already exist, the captured self-parent field, and company
business names. An existing starting path allows one to five source fields.
Older plan payloads retain their original serialization and hashes.

`hierarchy/parents` accepts a company-discovery action without requiring a
parent name or reading hierarchy metadata and records. The parent-list action
uses `browse_parent_choices` to fetch at most 51 candidates and return up to
50 full-path choices. An empty filter browses the available parents in the
selected company. A sentinel record marks the list as partial and asks the
operator to narrow the filter. It never becomes complete catalogue evidence.
`read_parent_choices` independently resolves the selected portable path with
an exact predicate before preview and save; filter text cannot become a
selected parent. Refreshes preserve the submitted file fields and selected
parent, including when a filter returns no matches.
The editor groups record type, starting parent, and file levels into three
numbered sections. `hierarchy-editor.js` posts the complete inert form to the
same bounded route and replaces only the picker on success. Rejected lookups
replace only the inline feedback. Network failures leave every form control
in place. Changing company clears the selected parent and loads that company's
choices. Late responses cannot replace choices after the lookup inputs change.
The presentation-only `hierarchy_start` value requires an explicit parent in
existing-parent mode and ignores a hidden old choice in top-level mode. It
does not change portable hierarchy or Recipe contracts. Non-JavaScript
responses retain the submitted editor even when model discovery is unavailable.
`derived-journey.js` reveals and focuses the lookup feedback after a full-page
response, and keeps that submitted editor marked as unsaved.
`hierarchy_parents.py::resolve_hierarchy_parent` authorizes and captures local
inputs, closes its database owners, reads Odoo on a worker, and rechecks the
workspace, source, plan, profile, and credential before publication. The shared
reference policy authorizes the captured self-parent and closed field
projection under `HIERARCHY_PARENT_CHOICES`. Ancestors are fetched in batches
per depth, with a maximum of 20 levels. Company names come from `res.company`
records rather than many2one display labels. Search results remain ephemeral.

Company ownership and company-dependent property values use separate lookup
contracts. A hierarchy's ordinary self-parent does not need
`company_dependent=True`. The JSON-2 reader's `hierarchy_lookup_domain` uses
the already captured parent-field rule and confirmed company context. The
local reader receives `hierarchy_company_field` alongside its qualified
self-parent. Both preserve the complete native field rule and append a
predicate admitting the selected company and shared records. Only the
captured company-field variable and the single allowed company are bound;
unknown dynamic names, calls, and malformed domains stop before record reads.
The interpreter also accepts Odoo's generated `company_id and ... or ...`
wrapper for ordinary checked relationships. It binds only the captured
company field and validates every branch before choosing the resulting
domain. Unknown values in an unselected branch still reject the lookup.
This adds no metadata or record read per source row. Company-property lookup
guards used elsewhere remain unchanged.

Generated source bindings retain this policy. The compiler requires the
generated parent and company fields in the governed identity and emits
compiled-plan contract v4/compiler v5 for these datasets. Existing prefix
nodes become `UNCHANGED` only after a unique current match; missing nodes are
blocked. Their blocked or ambiguous ancestors also block descendants.
Imported nodes keep their reviewed target mode. Anchored source keys encode
path components separately so a literal separator in a name cannot merge
different paths. Legacy hierarchy keys keep their existing meaning.

Company scope is explicit. Fixed existing ancestors retain their captured
company names or shared values; source levels use the selected load company.
An optional company scope permits an explicit blank only for this approved
hierarchy shape. Other identity-null rules remain unchanged. Preparation
rejects a changed load company until its hierarchy is reviewed again.

## Contract invariants

File intake accepts only bounded CSV and XLSX content. Inspection records the
file format, structure, formulas and errors, type suggestions, and bounded
samples. It inventories formulas but never executes them. Digit strings with
leading zeros remain text. Blank or duplicate headers block confirmation,
while other warnings require explicit acknowledgement.

Freeze assigns stable dataset and column identities and publishes every chosen
table as an immutable tagged Parquet snapshot with source-row lineage. The
selection and all snapshot pointers advance in one transaction. Mapping preview
and preparation read the verified snapshot rather than reopening CSV or XLSX.

An integrated Recipe run reaches the same freeze boundary from its run-owned
**Fresh data** page. It uses the selected Recipe revisions to propose the
physical tables and dataset names, but it still calls the ordinary confirmation,
freeze, and DataVersion projection services. Ordinary Authoring retains its
detailed table review; there is no second validation or snapshot implementation.

Each Odoo capture selection is append-only and bound to the current target
identity. Saving one model's selection does not contact Odoo and does not
replace another model's current selection. The complete set must contain one
plan for every model in the current schema, with distinct dataset names. At
most ten explicit root models may define the main migration scope;
relationship preservation may add linked-only support up to a separate
50-model total. Current policy permits up to 10,000 rows per model and all
eligible scalar fields that fit the bounded request. Source policy version 6
replaces the original 50-value-field ceiling with the 64 KiB request-byte
limit. Selection and planning reject a projected field-name list that cannot
fit; the adapter checks the entire request, including context and filters.
The 50-relationship-field limit remains unchanged. The eligible value types
include finite Odoo `float`
values, which the source snapshot records as numeric values and presents as
decimal candidates. The Odoo-source policy hash changes when this capture
surface changes, so an earlier saved selection cannot silently acquire the
new field type. Source policy version 5 also permits editable, searchable,
exportable non-stored scalar projections through
[`is_editable_scalar_projection`](../../../src/impodo/domain/odoo/field_capabilities.py).
An explicit inverse qualifies; native remote descriptions that omit both
compute and inverse evidence use their declared editable surface. Known absent
inverses, read-only calculations, related projections, and company-dependent
storage remain excluded. This is not proof of a custom inverse's durability.
The capture retains its verified context and later loading requires exact
destination read-back. Version-4 and version-5 policy hashes remain readable
as historical evidence but cannot authorize a new capture under the expanded
policy. Refresh the Odoo details and review the capture plans before another
freeze.
The [capability tests](../../../tests/domain/odoo/test_field_capabilities.py)
cover native metadata distinctions. The
[scalar transfer tests](../../../tests/integration/odoo/test_editable_scalar_transfer.py)
exercise source capture, company binding, exact review, and compiled load
values for both supported majors.
This read-only capture change does not enable float updates to
the captured source instance. The browser accepts a group of up to eight
distinct eligible direct scalar fields as root predicates. The data manager
can choose an exact value, an exact set of up to 100 values, or one date or
datetime comparison per field. All predicates must match. `SourceWorkspaceService`
validates typed values, policy limits and metadata, then orders the clauses
by field name before storing the group through
`ProtectedOdooCaptureFilterStore`. The encrypted artifact is bound to the
selection ID, version, DataVersion, and project. The version-5 selection JSON
contains only the ciphertext hash; it contains neither the predicate values nor
an Odoo record ID. `OdooSourceCaptureService` requires and verifies the artifact
before it builds a governed request. Missing or changed artifacts block capture.
The DuckDB admission check validates the selection's schema reference without
using its protected value; it discards that temporary validation request and
cannot use it for a live read.
Earlier version-4 selections remain readable. Editing a filtered plan reuses
the protected group and creates a new encrypted artifact for the new selection
version. The operator must explicitly remove it or enter a replacement group
to change the record scope. The [filter choice regressions](../../../tests/integration/web/test_odoo_capture_filter_choices.py)
exercise both Odoo majors, local and remote metadata, custom models, rejected
and repeated saves, protected filter reuse and the exact bounded JSON-2 count
domain. The controlled save path stays within six database opens, five schema
checks and 90 SQL statements in its fixture; a validation rejection and render
stay within ten opens, nine schema checks and 120 statements. These structural
budgets are not a platform latency measurement.
Version-6 selections mark a supporting model as `LINKED_ONLY`. They contain no
source record IDs and cannot carry a root filter. `OdooSourceCaptureService`
builds a protected dependency closure from the selected root records. It scans
only IDs, write dates, and eligible relationship fields before any business
values. It follows many-to-one and many-to-many links and uses one-to-many
fields to discover children whose inverse many-to-one field owns the portable
link. The closure deduplicates cycles and enforces four steps, 50,000 total
rows, 250,000 links, and the per-model row limit. It rejects missing or
inaccessible linked records and references outside a selected root set, except
for an explicitly approved unavailable optional discovery-only link.
`OdooSourceCaptureService.offer_discovery_omission` issues a short-lived opaque
review token for those exact links. The authenticated
`POST /workspaces/{workspace_id}/sources/odoo-omit-unavailable` consumes the
token and publishes revised version-7 selections with protected omission
references. The encrypted artifact binds the specific links to the selection
revision. The route counts again without changing the other plan choices.
Discovery retries the readable membership and rejects any additional
unapproved reference to an unavailable record. The raw discovery facts remain
part of the final consistency recheck; if a previously unavailable record is
readable, Impodo includes it. Both Odoo majors use the same rule.
Membership is kept in memory inside the protected capture path. Linked value
reads use chunks of at most 100 IDs, and an empty linked set creates an empty
dataset without an unbounded model read. Capture compares IDs, write dates,
and stored links against discovery, then rescans the closure before publication
to detect changed membership or discovery links. The complete manifest set is
still promoted together. Because JSON-2 does not provide a database-wide
snapshot, a source change that reverts between checks remains a limitation.
The reader fetches keyset pages of up to 10, 100, or 500 rows as the saved plan
specifies. If a value response exceeds 8 MiB, it halves the page size and
retries the same keyset and full projection, retaining the smaller size for
the remaining stream. If even one record cannot fit the response limit,
capture stops. It does not retry a request-byte, individual value, row,
snapshot, authorization or consistency failure by reducing the page size.
The accounting records the response-limit retries separately; response bytes
cover completed bounded responses. The reader shares the start and end identity and schema
checks across the set. Root models use one bounded value stream; linked models
use one stream for each protected 100-ID chunk. The live
reader accepts only service-generated requests. It exposes no raw domain,
arbitrary context, generic method, or caller-selected field path.

The source selection page passes metadata-safe many-to-one, many-to-many, and
one-to-many relationships outside the selected schema through
`propose_related_odoo_data`. The discovery engine first classifies non-writable
related, computed, and read-only links as Odoo managed. It then asks the ordered
versioned profiles for a recommendation. The standard profile recommends
common supporting data, related records that normally transfer in full,
optional business data, destination configuration, separate processes, and
excluded history. Profile version 4 recommends full reached-record transfer
for an operation's Work Center and a Work Center's Working Hours. Owned BoM
lines, operations, and working-time rows use the same full-transfer outcome.
These are profile recommendations above the generic engine, not hard-coded
traversal branches.

The independently versioned `impodo.standard.odoo.unit.relationships` profile
uses the captured type and relation to recommend preserving the linked Unit of
Measure for BOM headers and lines. It recognizes `product_uom_id` on Odoo 19
and `uom_id` on Odoo 20. The Product packaging collection `uom_ids` is
optional business data and stays excluded until the data manager chooses it.
The [source scope tests](../../../tests/domain/test_odoo_source_scope.py)
cover both native field shapes and reject a recommendation when the captured
relationship type or model differs.

Recursive business identities require complete protected parent origins,
and any additional reviewed identity-scope relationship. The bounded capture
planner follows identity relationships obtained from captured unique rules or
qualified recommendations, not model names. For example, a linked-only Odoo
20 Category retains its ancestor chain and Company evidence even when the
company assignment is blank. The same capture closure is exercised with
arbitrary custom parent and additional scope field names on both supported
majors. Where a custom identity is selected later, its required relationships
and ancestors must already be present in the capture; review and freeze the
source again when they are not.

An unknown direct many-to-one has no profile classification and receives the
bounded `PRESERVE_LINKED` default when its related model exists in the current
live catalogue. An optional unprofiled one-to-many or many-to-many collection
receives `DO_NOT_CAPTURE`; a required unprofiled collection becomes a named
exception instead of being omitted automatically. A profiled owned collection
receives `CAPTURE_LINKED` so its
quantity, duration, hours, and other selected business values are not reduced
to a minimum-create identity. The web presenter owns the data-manager wording
and keeps the complete currently applicable matrix and technical field paths
under **Advanced** and
**Support details**.

A read-only, non-stored `one2many` without `relation_field` and without a
proven inverse is an Odoo-derived collection. `_classify_relationship` assigns
`ODOO_MANAGED`, so that edge remains automatic and nonselectable. It cannot
contribute a second model-wide destination policy or conflict with a writable
forward edge to the same related model.

The source page keeps related-model selection beside this explanation.
`propose_relationship_action_defaults` is the single direction-aware policy
used by persistence and presentation. On every rebuild, it derives automatic
actions from the retained root models and the current suggestions, capability
evidence, and profile. It carries a prior action only when contract version 6
identifies it as a deliberate model-level override and current capabilities
still permit it. Field decisions from versions 1 through 5 remain historical
evidence; they never become override provenance. The operator selects **Save
linked-data choices** once; the route applies safe defaults without requiring
one confirmation per model. A named exception and the choices under
**Advanced** use the same deliberate-choice evidence.
`relationship_scope_decisions` expands each compatible model policy into one
`OdooRelationshipScopeDecision` per source field. The decision stores the
source and related model, field, relationship type, requiredness, handling,
source-capture action, and recommendation-profile provenance. **Keep linked
value** reuses an exact destination match or creates the minimum required
record and closes optional graph expansion. **Transfer related records as
migration data** keeps the related model on the discovery frontier. **Use
existing destination records only** includes reached identity evidence,
removes the model's outgoing edges from the frontier, and later fixes its
destination handling to `reference_only`. **Do not include** omits the optional
edge.

Source intent is per edge, but the current destination write policy remains
model-wide. If edges to one related model imply different default policies,
the default proposal returns that model as a named exception. The browser asks
for one deliberate model policy with no preselected answer instead of
collapsing incompatible edges.

When recursive closure first exposes that conflict,
`relationship_scope_decisions(..., unresolved_models=...)` omits the
conflicting selectable edges while retaining compatible and automatic edge
decisions. The omission preserves an unresolved review state; it is not a
`DO_NOT_CAPTURE` decision. The route atomically saves the candidate schema,
reached model scope, and partial version-6 relationship scope without capture
plans, then returns `303` to `#related-data-scope`. The following page read
renders the existing named exception selector. A deliberate Advanced choice
removes that model from `unresolved_models`, and the next POST resumes closure.

The leaf rule is capture-role sensitive. A match-existing linked-only model
contributes identity evidence and retains only a relationship that scopes that
identity. A preserve-linked model also remains a leaf, but retains a required
relationship needed for minimum creation and any relationship-scoped identity
component while suppressing other optional relationships. When the operator
explicitly changes the same model to a root plan,
`plan_odoo_source_capture` may traverse its reviewed outgoing or inverse child
relationships. A match-existing model still compiles to `reference_only` for
the destination.

Contract version 6 of `OdooRelationshipScope` retains the explicit root set,
expanded field decisions, `PRESERVE_LINKED`, relationship type, and
profile-driven `TRANSFER_RELATED` handling. It adds
`explicit_actions_by_model` for the deliberate model-level choices made in a
named exception or under **Advanced**. Automatic actions never enter that map.
Versions 1 through 5 remain readable as historical evidence, but their saved actions are not
proof of deliberate intent and are not promoted to version-6 overrides. A
successful rebuild keeps their retained roots where available, derives current
field decisions, and writes a new version-6 revision.

The revision-checked
`POST /workspaces/{workspace_id}/sources/odoo-related-data` validates every
submitted deliberate choice against the current schema-derived policy and
model catalogue. Missing submissions use the domain defaults; they are not treated
as exclusions. The route starts closure from the retained root models. During
each internal pass, it reads authenticated schema for the staged model set,
derives current field decisions, and expands the staged set. It repeats for at
most the four relationship steps allowed by source capture. None of those
remote JSON-2 reads changes repository state. Automatic Odoo-managed and
excluded-history outcomes need no click. Separate-process classifications are
editable recommendations, not capability restrictions. An incompatible
model-wide policy becomes the resumable review checkpoint described above.
Missing related models, depth or capture bounds, and ambiguous identity or
create evidence remain named blockers rather than silent exclusions.

The linked-data form and the per-model field form remain separate commands.
`source-workflow.js` marks the linked-data form as unsaved when a relationship
choice changes. While that state is unsaved, it blocks the field form, focuses
the plain-language save notice, and enables the browser's standard leave-page
warning. Submitting **Save linked-data choices** clears that client-side guard.
After persistence, the presenter lists every deliberate model choice under
**Your saved linked-data choices**, outside the collapsed Advanced section.
The route and evidence contract remain unchanged by this browser safeguard.

After the last remote read, `propose_guided_odoo_capture_plans` derives
persistence-neutral drafts from the final schema, retained roots, and derived
edge actions. Explicit roots and full-transfer children receive every eligible
scalar value field. Existing-only leaves receive their reviewed scalar
identity. Create-capable leaves receive that identity plus required writable
scalar inputs and qualified create-hook inputs. Relationship components stay
in protected origin evidence and are bound to portable related identities
during destination matching; they are not exposed as source Odoo IDs or
duplicated as ordinary value columns.

`SourceWorkspaceService.build_guided_odoo_capture_selections` then validates
the exact complete draft set against the final live schema and relationship
scope and builds the selections without persisting them. A missing model,
stale draft, invalid capture role, field mismatch, or incomplete set stops the
candidate before publication. Automatic root plans deliberately remain visible
as all-matching plans so the data manager can add bounded root filters before
assessment.

`WorkspaceStateService.update_schema_scope` receives one of two validated
candidates. A completed review contains the root and linked model set,
version-6 relationship decisions and deliberate overrides, final schema, and
every generated capture selection. A conflict checkpoint contains the reached
model set, candidate schema, and partial version-6 decisions, but no capture
selections. In both cases, the service checks the workspace revision, prior
relationship-scope hash, model-catalogue hash, model coverage, roles, and
schema references. `WorkspaceStateRepository` publishes the supplied workspace
scope, relationship revision and current pointer, schema, and capture-plan
pointers in one DuckDB transaction and invalidates dependent evidence. The
checkpoint therefore clears capture-plan pointers instead of leaving plans
that were built against the older graph.

A transaction failure rolls back the complete publication. A JSON-2 timeout,
unreachable source, validation failure, or stale-evidence conflict before a
completed publication or review checkpoint leaves the prior workspace
revision, scope, schema, and capture plans unchanged. The same project can run
the action again from its retained main record types; it does not need a new
project or another main-record selection.

Read-only discovery uses the shared
[JSON-2 cooldown policy](02-odoo-data.md#entry-conditions). A temporary HTTP 429
retries the failed read in place, retaining models already read by the same
request. Final identity and publication checks still apply. Exhausting the
retry count or wait budget leaves the previous saved evidence intact; a later
form submission starts fresh discovery and respects the remaining process-local
cooldown. The waiting request continues to use the existing submitting label;
it does not expose a background progress page or resume across application
restarts.

`validate_odoo_capture_selection_reference` checks saved value fields, filters,
policy limits and schema/access bindings at repository admission. It closes
unreviewed outgoing relationships for that disposable validation request,
including linked identity leaves. It does not reconstruct the capture graph
from every model in the schema. Doing so could reject a valid identity-only
plan when an unrelated catalogue exposes more than fifty links. Actual
assessment and capture still call `plan_odoo_source_capture` with the reviewed
relationship policy and enforce its relationship limit. The
[relationship review tests](../../../tests/integration/web/test_odoo_relationship_review.py)
cover publication, manual field saving and reopening with such a leaf for
Odoo 19 and 20. The main error message distinguishes this local preparation
failure from an unavailable Odoo server.

`OdooSourceCaptureService` applies the same scope and complete-set checks before
assessment or capture, so bypassing the browser cannot freeze an incomplete
relationship graph.

The capture projection includes only reviewed relationship origins between
selected models. A linked-only match-existing model contributes its reached
records, scalar identity, and any relationship-scoped identity component, so
unrelated destination setup cannot enter the capture graph through it. A
linked-only preserve model projects only required outgoing relationships and
relationship-scoped identity components. An explicit root
may traverse its reviewed outgoing or inverse child relationships even when
its destination handling remains `reference_only`. A separate relationship
review lists eligible links between selected models before linked capture
assessment. The operator confirms that list as a group. This capture
confirmation remains distinct from the persisted field-level source-scope
decisions: the former confirms the exact fields that the pending capture will
traverse, while the latter records why each related record type was included
or omitted.

[ADR-016](../../decisions/README.md#adr-016--odoo-relationship-scope-combines-generic-decisions-with-profiles)
requires this Odoo-source discovery to extend the existing canonical
relationship engine. Stage 2 now persists four generic per-edge actions,
applies compatible safe defaults through bounded graph expansion, and gates
assessment and freeze on complete relationship evidence. The guided UI keeps
the technical matrix under **Advanced** and asks only about named exceptions,
without turning a profile recommendation into a capability rule.
Stage 4 completes each saved edge with its reviewed business key and
destination policy, then derives the existing `RelationshipMapping` and
`RelationshipResolver` values. Stage 5 uses the shared dependency extractor
over that projection. Do not describe further integration work as a
requirement to add another model-specific workflow rule or another
relationship engine.

Each identity check computes one small company-scope fingerprint from the
primary and available company IDs. Assessment performs one identity and schema
check for the complete set. Capture performs one pair before and after the
complete set. Business-value pages are neither rescanned nor hashed, and consistency
validation does not compute a digest unless the workflow needs an evidence or
form token.

## Code references

| Role | Code |
| --- | --- |
| File and selection orchestration | [`SourceWorkspaceService`](../../../src/impodo/application/source_workspace_service.py) |
| Non-persisting guided capture-set build | [`SourceWorkspaceService.build_guided_odoo_capture_selections`](../../../src/impodo/application/source_workspace_service.py) |
| Odoo relationship recommendations | [`odoo_relationship_profiles.py`](../../../src/impodo/domain/odoo_relationship_profiles.py) |
| Odoo relationship scope discovery | [`odoo_source_scope.py`](../../../src/impodo/domain/odoo_source_scope.py) |
| Versioned Odoo relationship decisions | [`odoo_relationship_scope.py`](../../../src/impodo/domain/odoo_relationship_scope.py) |
| Canonical Odoo relationship projection | [`odoo_relationship_compilation.py`](../../../src/impodo/domain/workspace/odoo_relationship_compilation.py) |
| Atomic scope, schema, and capture-plan command | [`WorkspaceStateService.update_schema_scope`](../../../src/impodo/domain/workspace/workbench.py) |
| Atomic scope, schema, and capture-plan persistence | [`WorkspaceStateRepository.update_schema_scope`](../../../src/impodo/adapters/duckdb/workspace_state_repository.py) |
| Isolated source workers | [`source_worker.py`](../../../src/impodo/application/data_version/source_worker.py) |
| Shared source-file browser commands | [`source_file_commands.py`](../../../src/impodo/web/source_file_commands.py) |
| Odoo source capture | [`OdooSourceCaptureService`](../../../src/impodo/application/odoo_source_capture_service.py) |
| Related Odoo scope policy | [`odoo_source_scope.py`](../../../src/impodo/domain/odoo_source_scope.py) |
| Related Odoo scope presenter | [`odoo_source_scope.py`](../../../src/impodo/web/presenters/odoo_source_scope.py) |
| Protected linked-record closure | [`discover_dependency_closure`](../../../src/impodo/application/odoo_dependency_capture.py) |
| Protected root predicates | [`ProtectedOdooCaptureFilterStore`](../../../src/impodo/adapters/protected_odoo_capture_filters.py) |
| Atomic Odoo capture-set publication | [`OdooCapturePublicationService`](../../../src/impodo/application/odoo_capture_publication_service.py) |
| Protected Odoo origin evidence | [`OdooProvenanceService`](../../../src/impodo/application/odoo_provenance_service.py) |
| Data-version source acceptance | [`WorkspaceDataVersionSourceService`](../../../src/impodo/application/workspace_data_version_source_service.py) |
| Derived downstream source gate | [`assess_source_stage_readiness`](../../../src/impodo/application/workspace/source_readiness.py) |
| Odoo capture jobs | [`OdooCaptureJobManager`](../../../src/impodo/application/odoo_capture_job_service.py) |
| Related-dataset plans | [`DerivedEntityWorkspaceService`](../../../src/impodo/application/workspace/derived_entities.py) |
| Related split and physical-input choice | [`DerivedEntityWorkspaceService.save_related_split`](../../../src/impodo/application/workspace/derived_entities.py) and [`source_dataset_uses_for_authoring`](../../../src/impodo/domain/workspace/derived_entities.py) |
| Exact-join form resolution | [`exact_join_forms.py`](../../../src/impodo/web/exact_join_forms.py) |
| Complete exact-join review | [`review_exact_join`](../../../src/impodo/domain/structural.py) |
| Complete one-field result review | [`review_derived_entities`](../../../src/impodo/domain/workspace/derived_entities.py) |
| Shared one-field grouping semantics | [`_group_lookup_values`](../../../src/impodo/domain/workspace/derived_entities.py) |
| Multi-column hierarchy contract and path oracle | [`HierarchicalLookupRule`](../../../src/impodo/domain/workspace/derived_entities.py) |
| Existing hierarchy parent policy | [`HierarchyParentPolicy`](../../../src/impodo/domain/hierarchy.py) |
| Bounded parent picker and exact selected-path checks | [`browse_parent_choices` and `read_parent_choices`](../../../src/impodo/application/hierarchy_parent_lookup.py) |
| Parent-read authorization | [`authorize_hierarchy_parent_read`](../../../src/impodo/domain/workspace/reference_keys.py) |
| Existing-parent database and Odoo boundaries | [`resolve_hierarchy_parent`](../../../src/impodo/web/composition/hierarchy_parents.py) |
| Authenticated hierarchy-tutorial screenshot capture | [`capture_hierarchy_tutorial_screenshots.py`](../../../scripts/capture_hierarchy_tutorial_screenshots.py) |
| Authenticated exact-join screenshot capture | [`capture_exact_join_screenshot.py`](../../../scripts/capture_exact_join_screenshot.py) |
| Source routes | [`sources.py`](../../../src/impodo/web/routers/sources.py) |
| Related-dataset routes | [`derived_entities.py`](../../../src/impodo/web/routers/derived_entities.py) |
| Source-task focus, navigation, and saving | [`derived-journey.js`](../../../src/impodo/web/static/derived-journey.js) |
| Source layout and review presentation | [`source-journey.css`](../../../src/impodo/web/static/source-journey.css) and [`source-review.css`](../../../src/impodo/web/static/source-review.css) |
| File-confirmation position and pending-setting protection | [`source-workflow.js`](../../../src/impodo/web/static/source-workflow.js) |

## Evidence and state

The draft DataVersion package stores file references, content hashes, bounded
catalogues, and chosen physical-table configuration. The frozen
`SourceSelection` binds stable
dataset IDs, physical schema, row counts, source evidence hashes, and Parquet
storage. Odoo capture adds one selection, provenance sidecar, and target
binding per dataset without using numeric Odoo IDs as portable business
values. The model-keyed selection pointers and dataset-keyed manifest pointers
identify the exact current set. The `SourceSelection` binds all datasets as
one atomic source version.

Related-dataset and exact-join rules are versioned workspace-owned evidence.
An accepted exact join stores its complete reconciliation and the hashes of
every physical snapshot, output table, and lineage projection beside the rule.
A grouped exact join also stores its group step and output-use policy; private
intermediate outputs remain executable Recipe inputs but never become mapping
datasets.

## Completion and navigation

File mode completes when a source selection exists and then unlocks Odoo data.
The file-source gate describes saved evidence; it cannot observe browser-only
changes. The source-task coordinator therefore reviews pending inputs and
saves the current accepted result before showing **Saved changes**. The browser
leaves `return_to` empty so saving stays in Stage 1. The user then selects
**Continue to Odoo data** to open Stage 2 through its existing navigation gates.
The save routes retain the allowlisted `return_to=schema` destination for
explicit callers. Completed rules do not need another save, which would
invalidate downstream mapping and preparation.

Odoo mode deliberately reverses the first two responsibilities. **Select data
to download** captures eligible fields and model-specific plans, then
**Download and freeze** publishes the selection. It then unlocks the separately
bound cross-instance destination workflow. Stage 4 connects that destination
and matches every selected model. Stage 5 derives the generic relationship
order and approves an exact aggregate transfer package. Stage 6 rechecks that
package through a fresh read-only destination call, then performs one more
no-write destination check, stages an exact execution snapshot, requires a
separate hash-bound confirmation, then journals, loads, and reads back the
approved destination changes.

`assess_source_stage_readiness` derives this gate from the current workspace
mode, schema status, schema model set, capture-plan model set, and frozen source
selection. It is not a stored completion flag. For Odoo sources, every schema
model must have exactly one current capture plan and a complete frozen source
selection must exist. A stale direct URL returns to `schema` or `sources` with
the unfinished action. `enqueue_preparation` repeats the gate before it creates
or retries a job, while `PreparationService` retains its evidence validation as
defence in depth.

The source capture and destination checks use two distinct credential roles.
The source-fetch key cannot satisfy destination matching. The one destination
transfer key supports destination matching, read-only preflight, and no-write
load preparation. Only the explicit Stage 6 load confirmation re-probes that same key
for the exact write and read-back scope. No third credential role is used.

## Invalidation and recovery

Before file-table freeze, add/remove commands use workbench revision checks and
delete only the selected DataVersion file and its dependent draft metadata.
After freeze,
source mutation fails closed. A changed hash, selection, capture, or
related-dataset plan invalidates downstream evidence; regenerate rather than
editing stored artifacts. Changing Odoo model scope or one capture plan locks
later browser stages until every current plan is complete and the operator
explicitly freezes the complete set again. The application never promotes a
partial set or automatically freezes it on the operator's behalf.

Background Odoo capture exposes explicit cancel and status routes. Do not
interpret an interrupted job as a published snapshot.

Source-organization preview and save failures retain submitted field choices
and the expected plan version. The browser keeps failed-save inputs in the
current editor. When a save response is uncertain, it requires a read-back
before permitting a retry; it does not repeat a potentially committed command.
Warning acknowledgements, file-table freeze, and Odoo capture retain their
explicit acceptance actions.

## Odoo compatibility and performance

Odoo source capture must remain bounded by an explicit selection and eligible
field policy. Page reads are batched; adding per-row metadata or relationship
lookups would create an N+1 regression. Preparation must consume the frozen
snapshot and make zero Odoo calls.

Files and Source data use `run_workspace_page_read` to share admission,
authorization, journey policy, and complete rendering in one local worker.
Saved tables, related-table cards, and Odoo access setup use bounded
`run_page_read` workers with their existing admission scope. File confirmation
uses `run_local_operation`; configuration reads and rejected-form rendering
also run outside the event loop. Each scope releases its database owners before
returning to the event loop or starting file workers.

Saving file-table choices also uses bounded local operations. The source
service captures the authorized workspace, catalogues, confirmations and
previous selection together, then closes its database owners before reading
source bytes and writing immutable snapshots. A new local operation rechecks
those captured inputs before publishing the selection and snapshot pointers
atomically. Changed inputs reject publication and remove unreferenced snapshot
files. The Data version service accepts the canonical source metadata and
publishes workspace references in a separate local operation. Repeating an
accepted save reuses its persisted evidence without hashing or rewriting files.
The route reads the available choices and renders rejected forms off the event
loop. The complete-request budgets and publication barriers are covered by
[`test_file_selection_performance.py`](../../../tests/integration/web/test_file_selection_performance.py).

[`BrowserQueryService.get_source_page`](../../../src/impodo/application/browser_queries.py)
passes the source package already verified
for workspace state into `SourceReviewPage`. File review and saved related-rule
cards reuse its catalogues, configurations, and selection. Those page reads add
no database work as the saved rule count grows. The explicit **Review resulting
table** command is different: it opens exactly one verified local source
snapshot and scans the selected field outside the event loop. It accepts at
most 100,000 source rows, projects only that field in bounded read batches,
and permits 50,000 resulting related records. The review groups source row
identifiers by related value within that envelope. Preparation compiles its
own capacity from the saved mapping. The review performs zero Odoo calls. The
**Use this table** command scans the same verified field again and saves its
exact generated-record count with the rule. Match data uses that saved count
instead of the bounded distinct-value estimate in the source catalog. This
prevents a high-cardinality related table from appearing as 10,001 rows after
the complete review found more records. The save performs zero Odoo calls.
The package reader computes the content hash once per Data version
read transaction. It compares the result with the stored package hash and,
when present, the hash recorded on the Data version. Workspace projections
verify the package against the reference in their own store.

`review_derived_entities` and the full preparation evaluator both use
`_group_lookup_values`. Capitalization, Unicode normalization, spacing,
optional parent paths, repeated values, blanks, and incomplete paths therefore
have the same meaning in the browser review and in later preparation. The
review is recalculated from accepted evidence when requested; it is not stored
as a second source artifact.

The Odoo capture page reviews saved plans once when protected filters are
present. It verifies each protected filter once and keeps errors keyed by model.
Capture commands continue to read and validate the current complete selection
set independently. Store validators use
[`read_table_columns`](../../../src/impodo/adapters/duckdb/schema/structure.py)
to inspect ordered columns in one catalogue query per check and continue to
reject incompatible structures on fresh reads.

The Odoo capture presenter shares its safe read-credential status with the
read-key dialog when both refer to the same canonical owner and target.
The next request reads status again, and capture commands retrieve and validate
current credentials independently. Capture history remains complete; the page
still offers every saved capture rather than hiding older evidence.

The advanced pairwise exact-join preview and save routes materialize the
complete frozen selection within the 25,000-row browser limit. The normal
grouped route instead materializes verified artifact paths and runs the narrow
DuckDB evaluator described above. Both local command scopes reuse repository
owners and neither caches DuckDB connections across requests. During
preparation,
[`bounded_exact_join_group`](../../../src/impodo/application/workspace/preparation/grouped_exact_join_preparation.py)
admits only one reviewed left-deep group whose physical inputs total no more
than 100,000 rows and whose final output contains no more than 50,000 rows.
[`DuckDbGroupedExactJoinSource`](../../../src/impodo/adapters/duckdb/grouped_exact_join_source.py)
projects each snapshot once into a narrow temporary table, performs the join
set-wise, and streams 1,000-row pages with complete physical lineage into the
durable session. Unsupported structural shapes keep the 25,000-row
materialized limit; the grouped route never raises that general constant or
falls back to unbounded Python work.

The 2026-10-24 controlled pairwise qualification runs 2,000 rows per input
through three fresh processes for both narrow and wide shapes. Preview
consistently uses six DuckDB connections and ten schema checks. Save
consistently uses six connections and six schema checks. The 2026-10-28
grouped qualification adds the 65,299-row, 262-field regression described
above, retains the 200-output-field admission limit, and completes durable
preparation for 21,766 output rows. Exact results, persisted complete review,
generic target-model behavior, and zero Odoo requests remain stable.
Historical measurement details remain available in Git history.

## Verification

The authenticated source journey captures the current choices, table overview,
combination review, hierarchy editor and review, saved summaries, and file
confirmation at 1440 by 1024. Run these cases from the checkout to refresh the
scenes:

```sh
IMPODO_SOURCE_SCREENSHOTS=docs/images/user UV_CACHE_DIR=.uv-cache \
  .tools/uv/uv run --frozen --group quality python -m unittest \
  tests.e2e.test_source_journey.SourceJourneyBrowserTests.test_file_confirmation_moves_to_the_next_required_choice \
  tests.e2e.test_source_journey.SourceJourneyBrowserTests.test_odoo20_local -v
```

`capture_hierarchy_tutorial_screenshots.py::capture` creates an isolated
fictional Product workspace and captures the current authenticated Stage 1
one-field result review, related-split choice, hierarchy form, and hierarchy
preview in Edge. It
exercises complete, missing-parent, missing-leaf, and all-blank paths without
reading or changing an operator workspace.

`capture_exact_join_screenshot.py::capture` creates an isolated fictional AX
customer workspace, drives the authenticated exact-join form in Edge, saves
the accepted composition, and captures both the complete-data review and the
saved logical-dataset summary at 1440 by 1024. It does not read or change an
operator workspace.

- [`tests/integration/duckdb/test_workspace.py`](../../../tests/integration/duckdb/test_workspace.py)
- [`tests/application/data_version/test_source_worker.py`](../../../tests/application/data_version/test_source_worker.py)
- [`tests/integration/web/test_file_intake_performance.py`](../../../tests/integration/web/test_file_intake_performance.py)
- [`tests/integration/web/test_file_selection_performance.py`](../../../tests/integration/web/test_file_selection_performance.py)
- [`tests/domain/data_version/test_source_snapshot.py`](../../../tests/domain/data_version/test_source_snapshot.py)
- [`tests/integration/odoo/test_source_capture.py`](../../../tests/integration/odoo/test_source_capture.py)
- [`tests/application/data_version/test_odoo_capture_publication.py`](../../../tests/application/data_version/test_odoo_capture_publication.py)
- [`tests/application/data_version/test_odoo_capture_jobs.py`](../../../tests/application/data_version/test_odoo_capture_jobs.py)
- [`tests/domain/test_odoo_source_scope.py`](../../../tests/domain/test_odoo_source_scope.py)
- [`tests/domain/test_odoo_relationship_scope.py`](../../../tests/domain/test_odoo_relationship_scope.py)
- [`src/impodo/domain/guided_odoo_capture.py`](../../../src/impodo/domain/guided_odoo_capture.py)
- [`tests/domain/test_guided_odoo_capture.py`](../../../tests/domain/test_guided_odoo_capture.py)
- [`tests/domain/test_odoo_capture_field_defaults.py`](../../../tests/domain/test_odoo_capture_field_defaults.py)
- [`tests/integration/web/test_odoo_capture_field_defaults.py`](../../../tests/integration/web/test_odoo_capture_field_defaults.py)
- [`tests/application/test_source_workspace_service.py`](../../../tests/application/test_source_workspace_service.py)
- [`tests/integration/duckdb/test_atomic_odoo_capture_publication.py`](../../../tests/integration/duckdb/test_atomic_odoo_capture_publication.py)
- [`tests/integration/web/test_odoo_source_scope_presenter.py`](../../../tests/integration/web/test_odoo_source_scope_presenter.py)
- [`tests/architecture/test_workspace_schema_contract.py`](../../../tests/architecture/test_workspace_schema_contract.py)
- [`tests/integration/duckdb/test_forward_upgrades.py`](../../../tests/integration/duckdb/test_forward_upgrades.py)
- [`tests/application/workspace/test_derived_entities.py`](../../../tests/application/workspace/test_derived_entities.py)
- [`tests/application/test_hierarchy_parent_lookup.py`](../../../tests/application/test_hierarchy_parent_lookup.py)
- [`tests/domain/workspace/test_existing_hierarchy_rules.py`](../../../tests/domain/workspace/test_existing_hierarchy_rules.py)
- [`tests/domain/preparation/test_existing_hierarchy_parents.py`](../../../tests/domain/preparation/test_existing_hierarchy_parents.py)
- [`tests/integration/web/test_existing_hierarchy_parents.py`](../../../tests/integration/web/test_existing_hierarchy_parents.py)
- [`tests/integration/odoo/test_hierarchy_parent_domains.py`](../../../tests/integration/odoo/test_hierarchy_parent_domains.py)
- [`tests/e2e/hierarchy-editor.test.cjs`](../../../tests/e2e/hierarchy-editor.test.cjs)
- [`tests/application/workspace/test_exact_join_authoring.py`](../../../tests/application/workspace/test_exact_join_authoring.py)
- [`tests/integration/web/test_exact_join_workflow.py`](../../../tests/integration/web/test_exact_join_workflow.py)
- [`tests/integration/web/test_exact_join_group_forms.py`](../../../tests/integration/web/test_exact_join_group_forms.py)
- [`tests/integration/artifacts/test_grouped_exact_join_preparation.py`](../../../tests/integration/artifacts/test_grouped_exact_join_preparation.py)
- [`tests/performance/test_exact_join_group_scale.py`](../../../tests/performance/test_exact_join_group_scale.py)
- [`tests/integration/web/test_related_split_workflow.py`](../../../tests/integration/web/test_related_split_workflow.py)
- [`tests/integration/web/test_generic_source_composition.py`](../../../tests/integration/web/test_generic_source_composition.py)
- [`tests/integration/web/test_bom_source_composition.py`](../../../tests/integration/web/test_bom_source_composition.py)
- [`tests/domain/recipe/test_bom_source_composition.py`](../../../tests/domain/recipe/test_bom_source_composition.py)
- [`tests/performance/test_source_composition_benchmark.py`](../../../tests/performance/test_source_composition_benchmark.py)
- [`tests/integration/web/test_file_source_workflow.py`](../../../tests/integration/web/test_file_source_workflow.py)
- [`tests/integration/web/test_odoo_source_lifecycle.py`](../../../tests/integration/web/test_odoo_source_lifecycle.py)
- [`tests/integration/web/test_odoo_relationship_review.py`](../../../tests/integration/web/test_odoo_relationship_review.py)
- [`tests/integration/web/test_odoo_relationship_capture.py`](../../../tests/integration/web/test_odoo_relationship_capture.py)
- [`tests/integration/web/test_stage12_page_loading.py`](../../../tests/integration/web/test_stage12_page_loading.py)
- [`tests/integration/duckdb/test_schema_structure.py`](../../../tests/integration/duckdb/test_schema_structure.py)
- [`tests/e2e/test_derived_entities_navigation.py`](../../../tests/e2e/test_derived_entities_navigation.py)
- [`tests/integration/web/test_source_journey_saving.py`](../../../tests/integration/web/test_source_journey_saving.py)
- [`tests/integration/web/test_source_journey_overview.py`](../../../tests/integration/web/test_source_journey_overview.py)
- [`tests/e2e/test_source_confirmation_guard.py`](../../../tests/e2e/test_source_confirmation_guard.py)
- [`tests/e2e/test_source_journey.py`](../../../tests/e2e/test_source_journey.py)
- [`tests/e2e/test_capture_field_selection.py`](../../../tests/e2e/test_capture_field_selection.py)
- [`tests/e2e/test_source_save_recovery.py`](../../../tests/e2e/test_source_save_recovery.py)
- [`tests/integration/web/test_target_workflow.py`](../../../tests/integration/web/test_target_workflow.py)

Cover file hashing, configuration, pre-freeze replacement, post-freeze refusal,
per-model Odoo plans, complete-set capture, atomic publication, capture bounds,
cancellation, lineage, and both navigation variants.

## Related documentation

- [ADR-016: Generic Odoo relationship decisions and profiles](../../decisions/README.md#adr-016--odoo-relationship-scope-combines-generic-decisions-with-profiles)
- [Workflow responsiveness qualification](../../plans/09-responsive-workflow-liveness-and-navigation.md)
- [Platform support and testing](../reference/platform-support-and-testing.md)
- [Source-composition benchmark](../../../scripts/benchmark_source_composition.py)
- [User guide: Source data](../../user/workflow/01-source-data.md)
- [Project lifecycle contract](../contracts/project-lifecycle.md)
- [Workflow evidence lifecycle](../contracts/evidence-lifecycle.md)
- [Related-table authoring](../../user/guides/related-tables.md)
- [Related-table authoring guide](../../user/guides/related-tables.md)
