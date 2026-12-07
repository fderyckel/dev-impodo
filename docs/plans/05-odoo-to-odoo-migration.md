# Generic Odoo-to-Odoo migration

## Status and outcome

**Status (2026-12-07):** The bounded transfer engine is implemented. Recorded
live Contact qualification covers Odoo 19 relationships. Odoo 20 scalar
transfers include interruption and recovery in both LOCAL-to-REMOTE and
REMOTE-to-LOCAL directions. Broader parent/company identities,
Product and bill-of-material transfer qualification, broader
destination and recovery scenarios, and measured multi-model qualification
remain open. Cross-major transfer and whole-database upgrade are excluded.
The [cross-plan roadmap](00-remaining-work.md) owns implementation priority.

The first scoped increment supports one direct captured writable Many2one to
a selected unscoped parent that already matches uniquely in the destination.
It is controlled-test verified for Odoo 19 and Odoo 20 with local and remote
metadata. A separate bounded alias capability now explicitly maps a source
reference key to another existing destination key, including Company names.
It admits one scalar key on an unscoped existing-only reference dataset and
keeps source data and reference records unchanged. Broader relational scope,
composite/scoped alias datasets and live qualification remain open. These
increments do not qualify Product/BOM transfers or a complete accounting backup.

The ordinary transfer now also admits explicit existing-hierarchy scalar
updates. Every selected hierarchical identity must resolve uniquely to an
existing destination record; the match key, hierarchy scope, ancestry and
relationships remain unchanged. The shared compiler emits only qualified
scalar updates, not upserts, missing-row creates or relationship mutations.
The [controlled hierarchy update regression](../../tests/application/workspace/test_hierarchy_update_transfer.py)
checks Odoo 19 and 20, local/remote access, repeat, interruption before/after
an accepted update, exact target bindings and rejected tampered write scope.
Mixed existing/new hierarchy populations, nonblank external scope, saved or
group reuse of this update policy, broader dependencies and live ORM
qualification remain open.

The transfer uses one current design: matching contract 18 and review contract
9. Retired saved checks and reviews are rejected with an instruction to check
the destination again and rebuild and approve the review. Original source data
is preserved. Do not add obsolete readers or parallel serialization paths to
continue an old approval.

The [shared transfer and restore checklist](32-odoo-transfer-and-restore-checklist.md)
owns the reconciled remaining work for this plan and
[saved Odoo data and restoration](31-saved-odoo-data-and-restore.md). This plan
owns the shared capture, identity, dependency, matching and execution engine.
Plan 31 owns reusable saved versions and the restoration journey. A shared
capability is implemented once and verified through both entry points.

Plan 36, Multi-company Odoo transfer, extends the
same engine. Plan 36 owns the selection of several source companies, the
company-specific capture evidence, the reviewed company mapping and the
coordination of company-scoped MigrationRuns. Plan 05 owns the shared identity,
dependency, matching and execution rules. Extend those rules once, including
parent-scoped identities needed by both Product and bill-of-material transfers
and the Chart of Accounts. A completed ordinary single-company transfer and a
completed multi-company transfer each need their own acceptance evidence.

The existing database generation ledger, explicit reset declaration and
reviewed source rebind provide the shared authority boundary for these plans.
Their controlled tests cover both Odoo majors. The remaining reset work is to
qualify actual database recreation and recovery with reused endpoint, database
name and record IDs. See the shared checklist for the implementation and tests.

A data manager selects records from a supported Odoo 19 or final Odoo 20
instance to move to another instance of the same major. The records may be
Contacts, Products, bills of materials,
transactions, or records from an installed custom model. Impodo proposes the
related records needed by the selected data, lets the manager decide what to
reuse, create, or update in the destination, and executes one approved plan.
It verifies the resulting values and relationships in the destination.

The engine must use captured metadata, selected relationship edges, reviewed
identities, and explicit reviewed policies for any selected record type.
Capture, portable identity, relationship dependency planning, destination
matching, compilation, execution, read-back and recovery are one shared,
model-agnostic implementation. Do not infer a transfer rule from a model or
field name, or add a separate engine path for the model that exposed a
failure. A model with genuinely different native business actions or generated
records may need a versioned, metadata-checked capability adapter; the generic
create/write path must stop when it cannot prove a safe result.

Named record types below are qualification examples, not feature boundaries.
Every shared capability must pass the same journey for an unrelated or
synthetic custom model with the equivalent metadata and reviewed decisions,
on both supported Odoo majors. Keep tests for actual native Odoo differences
separate from the generic contract tests.

The supported transfer pairs use two distinct disposable instances of the
same major: 19 to 19 or 20 to 20. Cross-major transfer remains blocked.
Qualified-plan file-source Production supports both majors; Odoo-source
Production remains outside the transfer lifecycle.

## Order of the next implementation increments

1. Reconcile actual field and relationship capabilities for Odoo 19 and Odoo
   20 using connected model metadata. Use Product, Product Category, Unit of
   Measure and BOM as qualification examples, with an unrelated model to
   verify the same shared identity and relationship policies.
2. Extend the generic portable identity and dependency contracts to nested
   and newly created parents, optional and company-scoped relationships, and
   links to a scoped record from another selected record type. Derive the
   identity components and referenced datasets from the reviewed definition
   and checked metadata. Generalize any model-specific hierarchy implementation
   before accepting the slice. Preserve existing direct-parent matching,
   aliases, ambiguity checks, execution ordering and recovery semantics.
   Prove the complete journey with a hierarchical custom model and an unrelated
   dependent record using the same matching, compiler and writer paths.
3. Qualify the shared engine in ordinary two-instance transfers on each major.
   Use Product and BOM scenarios, including generated variants, missing
   supporting records, lines and operations, as breadth tests of shared
   capabilities rather than introducing model-specific workflows.
4. Integrate Plan 36's company-specific source evidence and reviewed company
   mapping with the shared matching, dependency and execution contracts. Its
   source capture work can proceed independently of the Product qualification.
5. Verify ordinary rule reuse, broader bounded filters, complete repeat and
   interrupted-run recovery, and the shared saved-data restoration acceptance
   sequence. Retain the existing supported-platform and live qualification
   requirements.

### Version-specific qualification findings

The following findings come from the exact standard Community source revisions
used for Plan 36's native checks. Installed modules may change the effective
fields, so each qualification must still capture the live schema.

| Field or behavior | Odoo 19 (`157874aad3aebef5bc9268de6e17530641107e31`) | Odoo 20 (`576abc7f1d5d2a0b686cb4d91ded94ebe29e6a23`) |
| --- | --- | --- |
| BOM header and line unit | `product_uom_id` | `uom_id` |
| Unit of Measure conversion | `relative_uom_id`, `relative_factor` and computed `factor`; computed compatibility `rounding` | `relative_uom_id`, `relative_factor` and computed `factor` |
| Product unit and additional packaging units | `uom_id` and `uom_ids` | `uom_id` and `uom_ids` |
| Product Category full name | Stored computed `complete_name` | Non-stored computed `complete_name`, with changed search behavior |
| Product Category company | No `company_id` on the standard category model | `company_id` can restrict a category to a company |
| Product variants | The parent create generates variants | The parent create generates variants |

The pinned sources are the Unit of Measure models for
[Odoo 19](https://github.com/odoo/odoo/blob/157874aad3aebef5bc9268de6e17530641107e31/addons/uom/models/uom_uom.py)
and [Odoo 20](https://github.com/odoo/odoo/blob/576abc7f1d5d2a0b686cb4d91ded94ebe29e6a23/addons/uom/models/uom_uom.py),
Product Category models for
[Odoo 19](https://github.com/odoo/odoo/blob/157874aad3aebef5bc9268de6e17530641107e31/addons/product/models/product_category.py)
and [Odoo 20](https://github.com/odoo/odoo/blob/576abc7f1d5d2a0b686cb4d91ded94ebe29e6a23/addons/product/models/product_category.py),
Product models for
[Odoo 19](https://github.com/odoo/odoo/blob/157874aad3aebef5bc9268de6e17530641107e31/addons/product/models/product_template.py)
and [Odoo 20](https://github.com/odoo/odoo/blob/576abc7f1d5d2a0b686cb4d91ded94ebe29e6a23/addons/product/models/product_template.py),
and BOM models for
[Odoo 19](https://github.com/odoo/odoo/blob/157874aad3aebef5bc9268de6e17530641107e31/addons/mrp/models/mrp_bom.py)
and [Odoo 20](https://github.com/odoo/odoo/blob/576abc7f1d5d2a0b686cb4d91ded94ebe29e6a23/addons/mrp/models/mrp_bom.py).

Qualify Product Category matching using each category's parent and company
assignment where the native model exposes them. The stored Odoo 19 identity
uses `complete_name`. Odoo 20 changes its search behavior and ordinary
capture excludes that non-stored, read-only scalar. The initial Odoo 20
hierarchy slice uses the captured name, parent links and blank company
assignments instead. The remaining qualification must include newly created
parents and company-specific categories where supported. Qualify relative
Unit of Measure dependencies and exact reviewed identities using actual
metadata on both majors.

The first compatibility increment now has controlled coverage. The source
relationship profile recognizes the native BOM unit fields and optional Product
packaging units. Category lookup for execution and reconciliation compares
returned full paths exactly and rejects incomplete or oversized candidate
results. Ordinary transfer admits the qualified stored Odoo 19 Category path
and blocks unqualified Category hierarchies before a new load can start.
Existing journals retain their recovery authority.

The bounded recursive-identity increment now uses one model-agnostic contract
for an existing hierarchy, including the Odoo 20 shared Product Category
example. It consumes checked arbitrary scalar key fields, ordered reviewed
scope fields, protected self-parent origins and optionally an explicitly blank
external scope. Controlled tests exercise native Categories and custom
hierarchical records with compound keys and unrelated dependent records on
Odoo 19 and Odoo 20, locally and remotely, including lost replies and resumed
execution. The shared modules are guarded against literal model dispatch.
The model-specific native compatibility profiles remain separate from the
generic matching, compiler, writer and reconciliation paths.

The 7 December increment admits missing hierarchy records in an ordinary
create-only transfer. Impodo keeps existing records unchanged and compiles the
complete scalar identity and recursive parent relationship into its shared
row-level dependency schedule. Its [generic hierarchy-create tests](../../tests/application/workspace/test_hierarchy_create_transfer.py)
cover compound keys, newly created parents and descendants, an unrelated
dependent model, repeat checks, interruption and original-journal recovery.
The 24 controlled scenarios cover both majors and both connection modes.
Tampered identity intents, missing required values, an excluded source row,
and a newly appeared destination ancestor block the write. Updates to existing
hierarchy records, nonblank additional scope, saved-restore reuse and live
independent-database qualification remain open.

The opt-in [Product qualification runner](../../scripts/qualify_odoo_to_odoo_product.py)
now prepares a fictional shared single-variant Product using separate source fixture
authority. It admits both requested final majors and local or remote endpoints,
requires explicit disposable write authorization, and independently verifies a
single reviewed creation, a repeat match and exact fixture cleanup. Its
[controlled tests](../../tests/integration/odoo/test_product_transfer_qualification.py)
cover admission and cleanup, including a lost reply. The bounded trial uses
an existing active root Unit with matching unconverted factors in both
databases. The Odoo 20 runner selects an existing shared root Category and
records the Company evidence.
A real Product transfer on each major remains to be qualified.

For Plan 36, account membership remains a separate Many2many relationship.
The company root determines the account code, while the company's hierarchy
determines eligible matching candidates and the impact of a code change. The
shared matching rules must preserve this distinction. Qualify sibling branches,
archived duplicate accounts, Bank and Cash account restrictions, and the
different permitted account-code characters on Odoo 19 and Odoo 20 before
approving shared-account writes. Qualify the Odoo 20 parent-account relationship
and retained-earnings account type through the same version-specific field policy.

## Current implementation used by this plan

The browser already captures bounded Odoo source tables, stores protected
relationship origins, matches selected models by one to three scalar fields, builds
relationship waves, obtains review approval, runs read-only preflight, and
loads through a journal and read-back. The
[source workflow](../developer/workflow/01-source-data.md) and
[load workflow](../developer/workflow/06-load-into-odoo.md) describe that
current behavior.

The first implementation changes admit finite Odoo `float` values into source
capture and give every selected model an approved reuse-only,
create-if-missing, or upsert policy. Reused records have no update intents.
The source screen presents writable relationships and one-to-many child fields
whose related model is outside the selected scope as a grouped business-scope
proposal. The qualified Product policy preselects recommended supporting
models for review, but the manager still saves the model choice explicitly.
For a supporting model already in that scope, the manager can choose
linked-only capture. A bounded protected closure follows eligible relationships
from root records, resolves only the linked rows, and checks membership again
before atomic publication. The manager confirms eligible relationship defaults
as a group. The saved decisions remain inspectable by field, and bounded graph
expansion stops at named exceptions that need a decision.
When selected record types are captured together, publication now rejects
links whose target row was excluded from the frozen set. The destination
matching page supports a first text field and up to two more captured text or
integer fields. Matching, approval, preflight, relationship resolution, and
execution use the same ordered fields. Destination reads use exact identity
tuples in batches of at most 500, with one additional result per batch to
detect truncation. This supports the current source bound of 10,000 rows per
model. The separate 1,000-choice interactive value control is not a total
destination-matching limit.
Matching now reads all destination field definitions and their available
required-field defaults. It blocks a proposed create when required inputs
are neither captured nor automatically safe to leave to Odoo. Preflight
rechecks that coverage. The data manager can review a business-sensitive
destination default, choose a typed fixed value or captured source field, or
choose a governed related record where that provider is supported.
Models whose destination metadata exposes a Selection field named `state`
now require a qualified workflow handler before generic creates or updates.
Existing destination records can still be reused. This guard does not detect
every possible business action on a custom or standard model.
These changes do not add a model-specific path or allow updates to the
captured source instance. The phases below retain the accepted design and
historical implementation notes. Their future-tense wording is not an
outstanding-task list; use the shared checklist to distinguish delivered
behavior from remaining implementation and qualification.

On 2026-09-18, a read-only rehearsal used two distinct private Odoo
`19.0+e` demo instances. The matching service classified one sampled Contact
by `name` and `company_type`, then one sampled Product by `name` and
`default_code`. Both identities had one existing destination match and no
matching blocker. This verifies the scalar matching path for those samples;
it does not qualify source capture, creation, updates, relationship loading,
or recovery on live Odoo. The instances also exposed different field counts
for several common models despite sharing the same Odoo version, so the
destination field check remains a required part of each transfer.
One sampled BOM line matched by `display_name` and `sequence` had no
destination match, and the write-field check rejected `display_name` as
incompatible. That combination therefore cannot be treated as a proven
create path. A parent-scoped identity and a writable field plan remain
necessary for this record type.
The full-field rehearsal also found unresolved required create fields on the
demo destination for Contacts, Products, and BOM lines. The sampled Contact
and Product already existed, so they did not need those create inputs; the
BOM line was missing and remains blocked.

| Sampled model | Required destination fields still needing values or reviewed handling |
| --- | --- |
| `res.partner` | `autopost_bills`, `group_on`, `group_rfq` |
| `product.template` | `product_variant_ids`, `service_tracking`, `tracking`, `type`, `uom_id` |
| `mrp.bom.line` | `bom_id`, `product_id`, `product_uom_id` |

This is a check of one selected field surface per model. The exact gaps can
change when the manager captures more source fields or the destination's
modules and defaults change.

On 2026-09-23, the first complete Contact vertical passed through the
authenticated browser workflow against two distinct disposable Odoo 19
Enterprise demo instances. The synthetic frozen source contained one Company
and its Contact. The destination already contained the Company, while the
Contact was absent. Destination matching reused one record and proposed one
create. The data manager reviewed the three required Odoo defaults listed
above, approved the Contact's parent relationship, and loaded the exact
package. Automatic read-back verified both records with no fallout or unknown
outcome. A fresh destination match then found two existing records and
proposed zero creates. A deliberate duplicate Company test stopped before an
execution journal existed. The runner removed every uniquely tagged synthetic
record from both instances after the check.

That qualification also found source relationship provenance that Odoo does
not allow a generic transfer to write. Destination matching now excludes
non-stored, related, company-dependent, unexportable, computed-without-inverse,
and read-only-without-inverse relationship fields from the transferable field
plan. Writable stored relationships such as a Contact's parent remain eligible.
This is a generic metadata rule rather than a Contact-specific exception.
The demo source had no sampled `sale.order` identity in its first 20 rows,
so no order transfer was qualified. Its destination metadata does expose a
Selection field named `state`, which activates the workflow-handler guard.

## Phase 1: freeze a complete selected source set

The data manager chooses one or more root record types and a bounded record
filter. Impodo uses captured Odoo metadata to propose relationship edges and
related record types. The manager reviews the proposal before a complete read.

- Extend the closed source value policy to the scalar types needed by the
  selected records. Each type needs a bounded decoder, immutable snapshot
  representation, and round-trip test. The initial `float` addition covers
  numeric quantities and durations without granting source write authority.
- Follow only approved relationship edges. Deduplicate protected source IDs,
  detect cycles, and enforce per-model, total-row, depth, and company bounds.
- Report a missing, inaccessible, or out-of-scope required dependency before
  publishing the source set. Do not silently omit an unselected link.
- Detect source changes during a multi-model capture and require recapture
  when selected values or relationships cannot be shown consistently.

The capture form now accepts up to eight direct scalar root filters on distinct
fields. Impodo combines the predicates with AND and admits exact equality,
sets of exact values and the four date range comparisons under the verified
major's source policy. Values are stored in an encrypted, selection-bound
project artifact, while the saved selection carries only its hash. Assessment
and capture require that artifact. Linked-only capture derives related IDs
inside the protected boundary and enforces row, link, and depth limits before
promoting the complete set. The browser shows model and row counts without
exposing source IDs. Company access is bound to the source identity check.
The [filter regressions](../../tests/integration/web/test_odoo_capture_filter_choices.py)
verify exact typed request predicates, protected storage, reopens and rejected
forms on both majors and both modes. Browser-rendered evidence and ordinary
rule reuse qualification remain open.

**Historical implementation status (2026-09-23):** The source page first
presented captured
out-of-scope relationships as a business-scope proposal instead of a technical
model warning. It distinguishes supporting data, optional data, destination
configuration, Odoo-managed records, separate processes, excluded history,
and unresolved custom links. The qualified Product policy recommends Product
Categories, Units of Measure, and the Unit of Measure Category when its link is
discovered. The review link preselects only recommendations that exist in the
current model catalogue, while the existing schema-scope POST remains the
explicit save boundary. The grouped control now persists individual edge
decisions. One normal continue action applies compatible safe defaults and
expands the bounded graph internally until it closes. The page asks the data
manager only about named exceptions; the complete currently applicable
field-level decision matrix remains available under **Advanced**.

[ADR-016](../decisions/README.md#adr-016--odoo-relationship-scope-combines-generic-decisions-with-profiles)
records the accepted direction for closing that gap by extending the existing
file-to-Odoo relationship engine. Schema-derived per-edge decisions remain
authoritative; versioned standard and organization profiles recommend common
choices but cannot turn a default into the only workflow.

**Implementation status (2026-10-11):** Standard recommendations now belong to
a versioned, injectable profile instead of the discovery engine. Generic
many-to-one relationships preserve the linked value without expanding the
related model's graph; unprofiled one-to-many and many-to-many relationships
remain excluded. Exact profiled edges may recommend transferring the complete
linked business record, such as BoM operations to Work Centers and Work
Centers to their Working Hours. Metadata for a non-writable related, computed,
or read-only relationship is shown as Odoo-managed evidence instead of being
silently removed. A single normal action records immutable, versioned defaults
for each current edge, refreshes newly included schema, and repeats within the
bounded depth until the graph closes. Incompatible model-wide policies,
unavailable selectable metadata, changed saved edge meaning, depth or capture
bounds, and missing identity or create evidence interrupt that flow with a
named exception; all defaults remain inspectable and overridable under
**Advanced**. Once Stage 4
has chosen each selected model's business key, the saved Stage 2 edge decision
and Stage 4 evidence now compile into the
canonical `DatasetMapping`,
`RelationshipMapping`, and `RelationshipResolver` contracts. `transfer` means
target first and then the incoming dataset; both no-write modes mean target
catalogue only. Stage 5 derives its relationship edges through the shared
dependency extractor before scheduling. The transfer-specific relationship
wrapper remains as protected instance-count evidence and is still used by the
row-level execution projection.

The Stage 2 grouped control now distinguishes transfer-and-expand,
match-existing-as-a-leaf, and exclusion. A match-existing decision retains only
reached records and identity evidence, suppresses that model's outgoing graph,
and fixes Stage 4 to a no-write `reference_only` policy. The implementation is
schema- and edge-driven; standard profiles only recommend initial actions.

On 18 September 2026, a read-only check against the private demo source
retrieved seven Contact samples and found one exact-name match. It verified
the Odoo equality domain without printing the chosen name. This check did not
exercise a complete browser capture with the protected filter.
Another read-only Odoo 19 check sampled five BOMs and resolved all 25 IDs
returned through their `bom_line_ids` field. Five Contacts returned one child
ID through `child_ids`, which also resolved. This confirms the JSON-2
one-to-many response shape for those samples. It does not qualify a complete
linked-only browser freeze or destination load.

**Exit gate:** A selected Contact group, Product group, BOM, or transactional
set produces one reviewable frozen set with its approved dependencies. Every
required edge is present or has a clear blocker. Source reads are bounded and
make no writes.

## Phase 2: classify destination records and links

Impodo matches the frozen source set against the different destination using
one read-only destination key.

- Extend the implemented single-field and scalar composite matching to
  relational scope identities. A Contact
  might use a reference; a Product might use an internal code; a line might
  use its parent identity and sequence. The manager chooses the rule from the
  fields and constraints available for that model. Align this with the shared
  `TargetIdentitySpec` component and scope semantics, then adapt frozen Odoo
  rows to those semantics instead of adding model-name matching rules.
- The manager can choose `reuse_only`, `create_if_missing`, or `upsert` for
  each model in Stage 5. The browser defaults to `create_if_missing`, so
  capturing a supporting model does not automatically make its existing
  records update candidates. Broader identity and preflight checks remain.
- Check destination uniqueness, permissions, required create fields, usable
  defaults, selection values, company scope, and every selected relationship.
- Require a reviewed handler for generated records or model-specific side
  effects. A generic transfer must not duplicate an Odoo-generated child or
  assume that a business workflow action is an ordinary field write.

For relational scope, resolve each protected source parent or company ID to
its reviewed portable identity, then resolve that identity to the destination
record before classifying the child. Carry the relation as a reference into
execution so the destination lookup uses its actual ID at write time. The
implemented existing-parent slice uses portable `BusinessReference` scope in
the existing execution snapshot and canonical resolver contracts. Missing/new,
null, ambiguous or recursively scoped parents and inbound links to a scoped
model remain blocked. Extend that contract deliberately for broader cases;
never place a source or destination numeric ID in a portable key.

Required destination defaults that select another record, workflow choice,
or company context need a review control bound to exact destination default
evidence. Generated child records need an explicit handler that predicts and
reconciles their post-parent identities before the load is approved.

### Required create fields: accepted design and implementation

The existing implementation supplies the core create-field providers described
below. The design also retains their accepted evidence and acceptance
requirements. Reconcile any remaining contract differences and model or live
coverage through the shared checklist before planning another implementation.

**Implementation status (2026-09-23):** Destination matching now handles exact
scalar and Selection defaults, typed fixed values, and compatible captured
source fields as create-only providers. The browser keeps exact defaults and
fixed values in encrypted Project evidence. The staged execution snapshot
contains only their hashes. The writer opens a fixed value only at the
protected write boundary, while a source-field provider reads the current
frozen source row. Neither provider changes a reused destination record.

An Odoo default now produces a separate protected read-back expectation. The
create request omits that field, then reconciliation reads it and compares the
result with the exact reviewed default. Stage 6 preflight and load preparation carry a reviewed
choice only while its field contract, provider, and value hash remain
unchanged. A changed default or provider returns as
`DESTINATION_CREATE_FIELD_DRIFT` before a write. The live Contact qualification
covers `autopost_bills`, `group_on`, and `group_rfq` and removes their
create-field blocker after review without writing to Odoo.

Destination matching also offers a governed existing-record choice for a
required Many2one field when the related record type is selected and the
bounded destination read proves a unique business identity. A Many2one Odoo
default uses that identity evidence when available; otherwise Impodo can still
omit the field and verify the exact protected target ID after creation. The
numeric target ID remains inside encrypted evidence and is resolved only at
the write or read-back boundary.

The data manager can also choose **Use one selected source record** for a
required Many2one field. Impodo lists unique business identities from another
selected source table whose Odoo model matches the required relationship. The
choice applies to every new owner record. If that selected record is missing
from the destination, Stage 6 places its table in an earlier transfer wave. If
it already exists, Impodo reuses it without adding an unnecessary dependency.
A required Many2one field without a usable Odoo default or one of these
governed choices stays named and fails closed.

A required destination field must not leave the data manager at a technical
dead end. After Impodo checks destination matches, it should show **Complete
values for new records** for each record type that has missing destination
records. This proposed control belongs to destination matching because the
decision depends on the exact destination, its current defaults, and the
number of records that Impodo may create.

Impodo should classify every required create field and present one of these
outcomes:

| Destination condition | Impodo action | Data-manager decision |
| --- | --- | --- |
| A compatible captured source field supplies the value. | Use the captured value for each new record. | No extra decision is needed unless the field is business-sensitive. |
| The exact destination supplies a straightforward, non-company-specific default. | Leave the field out of the create request and record that Odoo will supply it. | Show the field under **Handled automatically**. |
| The exact destination supplies a linked record, workflow choice, monetary value, or company-sensitive default. | Show the current value and why it needs review. | Confirm **Use this Odoo default**, choose another supported provider, or change the model policy. |
| Odoo supplies no usable default for a writable scalar or Selection field. | Offer a typed create-only value or a compatible captured source field. | Choose **Set one value for new records** or **Use a source field**. A Selection value must come from the current destination choices. |
| A required Many2one field needs a value. | Resolve an existing destination record by its governed business key or use a selected incoming record type. | Choose the reviewed destination record or incoming relationship. Impodo never asks for or stores a portable numeric Odoo ID. |
| The field is computed, related, read-only, or covered by a qualified Odoo create hook. | Mark the field as managed by Odoo and omit it from the create request. | No value is requested from the data manager. |
| The field participates in an unqualified business action or generated-record workflow. | Explain the missing handler and keep generic creation unavailable. | Choose **Reuse existing records only** or wait for a qualified handler. |

The page should call an incomplete supported choice **Needs decision**, not a
destination-field blocker. Once every create-only field has a current valid
decision, the model can proceed to transfer review. Impodo must still stop
when no legal value exists, when the user has not made a required business
decision, or when the model needs an unqualified business operation. A safe
workflow cannot promise that every installed custom model is generically
creatable.

The choices apply only to rows classified as `CREATE`. They must not overwrite
an existing destination record during `upsert`, and a `reuse_only` model does
not need create-field choices. If a fresh destination check changes the create
count to zero, Impodo keeps the earlier decision as history but excludes it
from the active transfer package.

#### Evidence and execution contract

Add one immutable `DestinationCreateFieldPlan` for the current destination
matching result. Each field decision should bind the Project, Data version,
workspace, source selection, source schema, destination target, destination
schema and defaults, read principal, company context, model policy, field
contract, provider kind, actor, and decision time. The closed provider kinds
should be:

- `source_field`, which copies a compatible captured source value;
- `odoo_default`, which deliberately omits the field so that the exact
  destination applies its verified default;
- `fixed_value`, which writes one typed value to every new record of that
  type;
- `existing_reference`, which resolves one reviewed destination record by a
  governed portable identity;
- `incoming_reference`, which resolves a reviewed record from another
  selected source table and orders that table first when creation is needed;
  and
- `odoo_managed`, which is valid only for captured computed or related
  behavior, a read-only field, or a version-qualified create hook.

The ordinary destination-matching plan and browser projection should retain
technical field names, provider kinds, counts, and evidence hashes. A fixed
business value, an exact Odoo default, and a target-bound Many2one identifier
belong in protected target evidence. Numeric Odoo IDs must not enter portable
matching, review, download, journal, or Recipe artifacts.

For `odoo_default`, the execution snapshot needs two separate meanings. Its
write intent omits the field, while its protected reconciliation expectation
records the reviewed value that Odoo is expected to apply. Read-back must
verify that expected value after creation. For a Many2one default, the
expectation binds the exact reviewed destination record. It also retains the
portable identity when the related type is in matching scope; it never copies
the numeric ID into another target or portable run artifact.

Stage 5 now binds the destination-matching plan hash and lists each create-only
field with its provider kind without including the chosen business value.
Stage 6 preflight should repeat `fields_get` and one
bounded `default_get` request per affected model, then compare the resulting
field contracts and default evidence with the approved plan. Load preparation should
repeat that check before it stages the execution snapshot. A changed default,
company context, field definition, model policy, or provider invalidates the
decision and returns the user to **Complete values for new records** with the
new current choice. It must perform zero writes and must not report a generic
stale-evidence error when it can name the field that changed.

The compiler should add `fixed_value`, `source_field`, and resolved reference
providers to create intents. It should omit `odoo_default` and `odoo_managed`
fields from the Odoo payload. Reconciliation should read every provided or
expected required field in bounded model-and-field groups. Default capture,
reference resolution, compilation, and read-back must not add a request per
source row.

#### Reuse the shared create-field policy

This work should extend
`domain.mapping.create_field_policy` instead of creating transfer-specific
rules for required fields. Authoring, Recipe application, and Odoo-to-Odoo
transfer should agree on which defaults are automatic, which require review,
and which fields Odoo manages. The transfer workflow needs its own target-bound
decision evidence because it has a separate destination, create count, model
policy, review package, preflight, and execution snapshot.

The first browser increment should reuse the existing **Review Odoo defaults**
interaction for verified defaults. It should then add the typed fixed-value
and governed-reference choices needed when `default_get` has no usable value.
It must not infer a default from the first Selection choice, the first related
record, a similarly named source field, or a model name.

#### Acceptance cases

The implementation is ready for the first transfer scenario when all of these
cases pass:

- The sampled Contact required fields `autopost_bills`, `group_on`, and
  `group_rfq` appear as automatic or reviewable destination decisions. After
  the required review, they no longer prevent an approved Contact create.
- A required Boolean default of `false` remains a usable explicit default; it
  is not mistaken for a missing value.
- A required Selection default displays its current business label and stored
  key, requires review, and becomes stale when the destination choice changes.
- A required Many2one default shows its reviewable business identity when the
  related type is in matching scope. Otherwise it shows the current
  destination default, keeps the numeric ID in protected evidence, and verifies
  that exact result after creation without forcing the related type into scope.
- A required field with no default can use a typed create-only fixed value or
  a compatible captured source field without changing reused destination
  records.
- A required Many2one field can use one reviewed record from another selected
  source table. An existing destination match creates no dependency; a missing
  match adds a hard create-order dependency and compiles to a symbolic incoming
  reference.
- `product_variant_ids` and other proved generated or read-only fields never
  ask the data manager for a source mapping or fixed value.
- An unsupported state transition or generated-record side effect remains a
  named workflow-handler requirement and cannot be bypassed through a field
  default.
- Default reads and reference reads are bounded by model and distinct key,
  and call-count tests prove there is no hidden per-row destination lookup.
- A changed target, principal, company context, schema, default, model policy,
  or source selection invalidates the decision before a journal or Odoo write
  exists.
- Review packages, portable snapshots, reports, and downloads contain no
  target numeric IDs or protected default and fixed values.

The **Match within** control now resolves the admitted direct existing-parent
relationship as an identity component. It does not resolve broader relational
scope or select a missing model type. The publication check validates links
between selected record types, and linked-only capture obtains referenced rows
for selected supporting models. The shared checklist retains the remaining
scope and qualification work.
At load time, after an earlier wave commits, Impodo rechecks remaining create
identities before each later wave. If Odoo generated a record that the plan
expected to create, the transfer blocks later writes and keeps the journal
for review. It does not silently reuse that generated record; a qualified
handler still has to define how that record and its links are reconciled.

**Exit gate:** The preview accounts for every selected source row and link as
reuse, create, update, or a clear blocker. Matching, ordering, review, and
preflight make no destination writes.

## Phase 3: load and verify one approved plan

The confirmed Stage 6 load uses the approved per-model policies and the
existing journal, writer, recovery, and reconciliation boundaries.

- Create approved missing dependencies before rows that refer to them.
  Resolve destination links from exact existing matches or durable receipts
  for newly created rows.
- Recheck identity, company scope, required fields, and create-key absence
  immediately before writing. Stop later writes after an unknown outcome.
- Apply only supported ORM create and write operations. Stateful transactions
  and business actions need their own qualified operation contract.
- Verify all intended values and links through destination read-back. A
  repeated transfer must not create duplicate rows.

**Exit gate:** Contact, Product, and related-record scenarios load to empty
and partly populated disposable destinations through the browser. An
interrupted load resumes only work that read-back proves safe.

**Implementation status (2026-09-23):** The Contact portion of this gate has
passed for a partly populated destination, including required defaults,
Company reuse, Contact creation, relationship read-back, ambiguous-key
blocking, repeat matching, authenticated screenshots, and cleanup. Product,
BOM and broader empty-destination qualification remained open at that date.

**Qualification update (2026-10-31):** The
[load workflow](../developer/workflow/06-load-into-odoo.md) records live Odoo 20
scalar Contact transfers in both LOCAL-to-REMOTE and REMOTE-to-LOCAL
directions. Controlled interruption after an accepted batch, durable reopen,
recovery of the original journal, read-back and repeat matching passed. This
does not qualify Product or BOM transfer, multi-model relationship recovery,
or the complete Odoo 19 and 20 connector matrix.

## Phase 4: reduce operator work

The browser starts from the selected root records and shows one dependency
proposal, one set of matching exceptions, and one final load preview. It
remembers approved identity and model policies for later compatible runs
without reusing credentials, source snapshots, or destination results.

**Exit gate:** A data manager can run a second similar migration without
listing all supporting models or rebuilding the same rules. Only ambiguous
matches and business decisions require manual work.

Plan 31 already remembers capture configurations and destination restore
choices for saved-data restoration. Verify ordinary migration reuse separately;
those restore profiles do not establish that every ad hoc transfer can reuse
the same choices.

The current encrypted saved-data package can include destination profiles and
protected alias rules. The receiving installation allocates new local identities
and encrypts those rules using its own keys. The ordinary transfer engine still
requires fresh destination checks and approval. Controlled independent import,
source-off restore and repeat pass on both supported majors and connection
modes. Joined reset, restart recovery and ordinary ad hoc rule reuse remain
separate qualification work.

## Phase 5: qualify model breadth, size, and cutover

The current source limit remains 10,000 rows per model. Destination matching
already issues bounded batches of at most 500 exact keys. Measure end-to-end
time, memory, source and destination calls, and local database work at the
current boundary before considering a higher limit. Existing batching is not
evidence that every representative workload or platform is qualified.

Run independent two-instance scenarios for Contacts, Products with generated
variants, BOMs with lines and operations, and one transactional model with
company scope and state constraints. Include partially seeded destinations,
changed source data, access restrictions, changed target keys, rejected
writes, lost responses, recovery, and repeat runs. A scenario may pass with
an expected blocker only when it proves zero writes.

Before Production use, establish the cutover window, backup and restore
checks, source freeze or delta policy, permission set, and post-load
reconciliation owner.

**Exit gate:** Representative migrations pass at the intended size on the
supported platforms. Each supported model class has a recorded field and
operation boundary. Production use begins only after separate cutover
evidence is accepted.

## First vertical scenario

This vertical passed on 2026-09-23 with fictional Contacts. Source A contained
one Company and one Contact. Destination B contained the matching Company and
did not contain the Contact. The first pass showed one reuse and one create
before writing. The confirmed load created the missing Contact and verified
its fields and Company link. The second pass proposed no duplicate creates.
A separate ambiguous Company check blocked before a journal was created.

Apply the same contracts next to Products and a BOM with lines and operations.
The BOM scenario exercises composite line identities and generated Product
variants; it must not add a separate transfer engine or a BOM-only matching
rule.
