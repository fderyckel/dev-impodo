---
audience: developer
document_type: plan
status: partially-implemented
---

# Multi-company Odoo-to-Odoo transfer

## Goal and scope

A data manager wants to move the same selected business data from one Odoo
database to another for several companies. For example, the data manager
selects all accessible, non-archived source companies and transfers the Chart
of Accounts in one reviewed operation. Impodo must preserve accounts shared
between companies and accounts that belong to only one company. Accounts
is a demanding qualification case, not a model-specific product feature.

**Model independence is a design requirement.** Company selection,
capture, snapshot publication, matching, review, execution and verification
must use the same engine for every reviewed model. The selected model,
its eligible fields, identity keys, company relationships and verified
context semantics define the work. Keep native model-specific exceptions in
small version-qualified policy rules; do not dispatch on business-model
names in the shared workflow. Unknown semantics block only the affected
operation, not the general model-neutral design.

The proposed workflow has one company selection, one accepted Data version,
one destination company mapping, one consolidated review and one controlled
load. Impodo performs the necessary company-specific checks and operations
behind that review. A successful transfer verifies every selected company,
rather than merely verifying that Odoo returned a successful write.

**Status (7 December 2026):** Implementation has started. The initial local qualification and
read-only company-selection foundation are verified on Odoo 19 and Odoo 20.
The internal draft company choice also has protected storage and revision
checks. Internal model-set publication and acceptance now retain a complete,
authenticated and frozen company capture. Internal group-aware source
projection retains logical origins and observed context-specific values.
The shared matcher now provides protected row evidence for internal scalar,
directly scoped and hierarchical identity reconciliation across reviewed
company contexts. Exact captured metadata and context-bound matching inputs
are retained and prepared without ordinary workspace materialization. An
internal read-only destination admission and matching coordinator now binds
the actual verified destination, current database authority and each company
context. It also produces protected scalar comparisons grouped by shared,
company and root effects, and partial source membership candidates. The group now also reads exact destination membership observations and
retains known outside-company effects separately from unknown global scope.
The existing dependency scheduler produces internal per-company order
candidates without ordinary workspace approval. The group review has durable
DRAFT ownership and encrypted revision evidence. The multi-company
operator journey, materialized child runs, consolidated approvals and
coordinated loads remain planned; unproved impacts require explicit keep
or independently qualified complete proof. This plan extends
[ordinary Odoo transfer](../developer/workflow/06-load-into-odoo.md#odoo-to-odoo-transfer-boundary-in-stage-6) and its
[shared qualification checklist](32-odoo-transfer-and-restore-checklist.md).
It does not activate a new writer, increase a limit, change current
documentation, or authorize a live write. The
[roadmap](00-remaining-work.md) owns the cross-plan priority.

## Implementation progress — 4 December 2026

Package 1 has local native-boundary evidence from two freshly initialized
disposable Community databases with Accounting installed. Each contained
fictional source and destination companies, a branch, an archived company,
shared and separate accounts, and independent reader, writer and restricted
users. The source and destination groups used the same disposable database
for each major to test the individual Odoo operations. This is not yet a
complete database-to-database migration. The normal Impodo and Odoo
databases were not changed or stopped.

| Target | Real Odoo build and environment |
| --- | --- |
| Odoo 19.0 | `157874aad3aebef5bc9268de6e17530641107e31`, Python 3.12.14 |
| Odoo 20.0 | `576abc7f1d5d2a0b686cb4d91ded94ebe29e6a23`, Python 3.13.16 |

Both used a new private PostgreSQL 18.6 cluster and literal loopback JSON-2
connections on macOS. The qualification used fictional data only and did not
enable a product write route. Exact outcomes are independent of the
controlled transport tests.

| Native operation or observation | Odoo 19 | Odoo 20 |
| --- | --- | --- |
| Discover the three accessible active companies and the correct hierarchy; exclude the archived company and a company unavailable to the reader | Passed | Passed |
| Read a shared account in two independent root contexts and a branch; root codes differ and branch code agrees with its root | Passed | Passed |
| Read direct `company_ids` in a single context | Partial membership: one visible member in each independent company and none in the branch | Same |
| Read `company_ids` in the verified broader selected-company context | Both fixture memberships observed | Passed |
| Create one shared account with different codes in two companies through native `load` and independently verify the exact record, memberships and codes | Passed | Passed |
| Update the exposed `code` in one company's context using the existing scoped writer; preserve the other root's code | Passed | Passed |
| Repeat the confirmed native import using its exact External ID | Same account; no duplicate | Same |
| Add a company and its code in a single native `write` | Passed | Passed |
| Reject a duplicate code in the same root | Passed; no record created | Passed; no record created |
| Reject a restricted destination credential attempting the shared import | Passed; no record created | Passed; no record created |
| Native shared import with a missing code for the second root | Rejected; no record created | **Accepted an incomplete account.** Independent read-back showed a blank code in the second root. |

The last row is a material compatibility finding. Impodo must require
complete reviewed codes before a shared-account write, even if Odoo accepts
incomplete input. Membership observations are also context-dependent; a
single-company read must not be treated as the complete assignment.

The disposable native shared create used the reviewed ordered enabled
company context and the fields `id`, `name`, `account_type`,
`company_ids/.id`, `code_mapping_ids/company_id/.id` and
`code_mapping_ids/code`. One account row carried the first company code;
one continuation row carried the second company code. The result contained
one record ID. The native membership addition used a code-mapping create
command and membership link command in the same write. These are confirmed
native operations, not enabled Impodo transfer capabilities. The existing
writer's flat import path rejects deeper relationship paths; a future
reviewed extension must narrowly admit the qualified continuation shape,
retain External ID and journal semantics, and verify every intended code.
The repeated native import proved identity reuse, not zero-write group
behaviour.

The first read-only foundation in Package 2 now includes:

- `Json2ReadConnector.get_company_transfer_access` in
  [the connector](../../src/impodo/adapters/odoo/connectors.py) reads the
  active company list and its parent and root hierarchy in one bound
  hierarchy request surrounded by identity checks. It rejects changed
  authority, incomplete results, and an attempt to silently broaden an
  existing selected context.
- [The company-transfer domain](../../src/impodo/domain/odoo/company_transfer.py)
  validates the company hierarchy, proposes a deterministic selected-company
  context, qualifies the actual account-code and membership field metadata,
  and requires complete nonblank code intent for each proposed membership.
  It rejects differing codes within one root. These transient checks do not
  persist a selection, confer capture or write authority, prove complete
  account membership or approve group execution.
- [The company access regressions](../../tests/integration/odoo/test_company_transfer_access.py)
  exercise the bounded read shape and all of these decisions for Odoo 19
  and Odoo 20, including simulated local and remote transports. Live reads
  confirmed the new hierarchy and field-context rules on both disposable
  targets. The rule rejected the actual incomplete account accepted by
  the Odoo 20 native import.

The next increment of Package 2 saves the exact company choice under the
draft Data version:

- The connector's `verify_company_transfer_choice` rechecks the presented
  choices, then reads the exact ordered subset with a separate selected
  context. It confirms the read principal, permission evidence and selected
  hierarchy. The controlled JSON-2 fixtures cover choosing all active
  companies, selecting a subset, a branch whose root was not selected, and
  rejecting changed choices on both majors and in local and remote modes.
  The later native Accounts trial below also requalified this selected-context read.
- [The Data version company scope service](../../src/impodo/application/data_version/odoo_company_scope.py)
  checks the actual Project, Data version, source database generation, actor
  capabilities and expected draft revision. It stores the exact choice in
  [the encrypted Project evidence store](../../src/impodo/adapters/protected_odoo_source_company_scope.py).
  The Data version keeps only the logical and artifact hashes.
- The Data version store advances from schema version 1 to version 2 through
  a forward upgrade. Packages without a company choice retain their original
  hashes. A changed choice advances the draft revision and clears draft
  dataset references. Ordinary capture-plan saves and acceptance cannot
  replace or freeze the chosen scope as a single-context capture. Existing
  workspace plan history stays intact; the next increment must bind per-model
  capture plans to the scope and reject stale plans before remote reads.
- The [source-package regressions](../../tests/application/data_version/test_source_packages.py)
  exercise real disposable DuckDB stores and encrypted artifacts. They verify
  reopened choices, a stale revision, authority changes, an intervening draft
  edit, changed protected bytes, and unchanged frozen-package hashes. The
  save has two bounded local phases separated by artifact I/O. Its fixture
  enforces a budget of four database opens, four schema checks and 65 SQL
  statements; those are local structural ceilings, not a measured Windows
  or real remote performance claim.

Package 2 now binds a model-neutral internal capture plan and its verified
candidate to the saved draft company selection. The initial Accounts-specific
reader has been replaced rather than retained as a parallel implementation.

- [The shared plan](../../src/impodo/domain/odoo/company_scoped_capture.py)
  qualifies the selected model and fields from live metadata using the
  existing source field policy. It binds the broad selected context and
  every singleton, revision, principal, permissions and per-major policy.
  It discovers conventional `company_id` and `company_ids` membership,
  supports an explicitly reviewed custom membership field, and keeps
  visibility separate when there is no direct membership. Ambiguous
  company relationships require a review decision. Eligible non-stored
  scalar projections and writable related scalars are observed in their
  company context, not assumed global; explicitly reviewed contextual
  fields can also be selected. The
  [field-rule registry](../../src/impodo/domain/odoo/company_capture_rules.py)
  isolates the qualified root-company semantics of `account.account.code`
  from the engine. It inspects `code_store` only as metadata, never as a
  value. Other unsupported company-dependent storage remains excluded.
- [The shared service](../../src/impodo/application/data_version/company_scoped_capture.py)
  rejects stale source choices before Odoo reads. It counts all contexts
  before value reads using the 10,000 context-row limit, retains each
  physical record once within its model, and preserves broad relationships,
  singleton visibility, scoped scalar values and scoped relationship
  observations. A present blank differs from an unavailable observation.
  Restricted reads cannot prove complete global membership.
- [The JSON-2 adapter](../../src/impodo/adapters/odoo/company_scoped_capture.py)
  reuses the same bounded keyset capture for all reviewed models. The
  service independently re-reads context values and origins before returning
  a candidate, comparing page-independent digests and high-water IDs.
  Changed authority, conflicting shared values or membership, inconsistent
  qualified root-scoped values, incomplete reads and cancellation all prevent
  a candidate. No local database owner spans the remote reads.
- [The model capture regressions](../../tests/integration/odoo/test_company_scoped_capture.py)
  use real disposable Data version stores and controlled JSON-2 transports
  for both majors in local and remote modes. The same service handles
  many-valued membership, single-valued ownership, no direct membership and
  reviewed custom company relationships. The Accounts fixture retains four
  unique rows across eleven context rows, including an archived account,
  out-of-scope membership and blank code. The 2,500-record fixture reaches
  10,000 context rows over five pages per context and rejects additional
  observations before reading values. The fixture bounds each prepare or
  capture to six database opens, six schema checks and 85 SQL statements.
  [An architecture regression](../../tests/architecture/test_company_capture_model_independence.py)
  prevents business-model literals and accounting-specific fields from
  entering the shared capture modules.

A new isolated native-read trial used both pinned Odoo 19 and 20 Community
builds, Accounting, private PostgreSQL 18.6 and literal loopback JSON-2.
The same saved active-company choice and the same service captured the
following models, with independently checked membership and values:

| Model | Company relationship | Unique records on each major | Context rows on each major |
| --- | --- | ---: | ---: |
| `account.account` | `company_ids` | 3 | 9 |
| `res.partner` | `company_id` | 14 | 53 |
| `uom.uom` | No declared direct membership | 30 | 120 |

The Accounts and Contacts fixtures preserved shared records, distinct
company assignments and archived records. Accounts retained different
codes for two independent roots. Units of Measure needed no business-model
exception. The draft remained unchanged. The disposable databases and
trial artifacts were removed; no customer data or existing Odoo service
was touched.

### Internal model-set publication — 7 December 2026

The [publication service](../../src/impodo/application/data_version/company_capture_publication.py)
now publishes each reviewed model's unique shared snapshot using the standard
source snapshot writer. It retains typed company observations in bounded,
authenticated Parquet pages through the
[protected observation store](../../src/impodo/adapters/protected_odoo_company_capture.py).
A [manifest](../../src/impodo/domain/odoo/company_capture_manifest.py) binds
the model set, source scope, reviewed fields, contexts, row counts and artifact
hashes to the draft revision. The service rechecks all model receipts before
replacing the draft pointer. Failed or cancelled attempts discard their own
unreferenced artifacts; an uncertain committed result preserves its evidence.

The [controlled publication regressions](../../tests/integration/odoo/test_company_scoped_capture.py)
exercise Odoo 19 and Odoo 20 with local and remote transport, including
deduplicated accounts, contextual fields on unrelated models, archived rows,
blank values, relationships, tampering, cancellation, late drift, competing
publication and a lost response. The single-model publication fixture caps
local work at 16 database opens, 16 schema checks and 220 SQL statements.
These are structural fixture ceilings, not live or Windows latency evidence.

### Internal source acceptance — 7 December 2026

The [company scope service](../../src/impodo/application/data_version/odoo_company_scope.py)
now accepts a complete published capture offline. The
[evidence verifier](../../src/impodo/application/data_version/company_capture_evidence.py)
reconstructs every reviewed plan from the current manifest, authenticates
the unique shared snapshots and protected observation pages, and checks
the exact typed values, context visibility, membership, counts, digests and
high-water evidence. It performs this work without retaining a DuckDB owner
or opening an Odoo connection. Manifest contract 3 retains the reviewed
selection, high-water hash and authenticated protected metadata reference.
Earlier internal manifests require a fresh Data version and capture; their
original evidence is not rewritten.

The [acceptance receipt](../../src/impodo/application/data_version/company_acceptance_receipt.py)
binds the exact capture, package revision, Data version revision, source
authority and operation identity. The persistence path uses the existing
freeze journal and source-store event. It fences new acceptance against a
declared reset and a changed revision, and can finish the original registry
receipt after an interruption without replacing the historical source
generation. Acceptance does not authorize an Odoo write.

The [acceptance regressions](../../tests/integration/odoo/test_company_capture_acceptance.py),
[persistence regressions](../../tests/integration/odoo/test_company_acceptance_persistence.py),
[evidence regressions](../../tests/integration/odoo/test_company_capture_evidence.py)
and [ordinary-path guard tests](../../tests/integration/odoo/test_company_acceptance_projection_guards.py)
exercise both majors and both connection modes using controlled sources and
real temporary stores. The single-model acceptance fixture allows at most
four physical database opens, four schema checks and 80 SQL statements across
the two local phases. This is structural fixture evidence, not a platform
latency claim.

### Internal group-aware source projection — 7 December 2026

The [projection admission service](../../src/impodo/application/data_version/company_projection_admission.py)
requires the frozen Data version, exact source-store acceptance receipt,
committed registry intent, historical source binding and current protected
evidence access. It reads the retained scope outside the local database
operation. An accepted historical generation remains usable after a reset.
It checks the same control facts again after the full scan.

The [projection service](../../src/impodo/application/data_version/company_source_projection.py)
streams every accepted logical record through the existing authenticated
capture verifier. Its [projection contract](../../src/impodo/domain/odoo/company_source_projection.py)
preserves one protected origin per model record, direct observed membership
separately from visibility, and each actually observed company context.
An unobserved context is unavailable, whereas an observed blank remains
blank. Each context receives contiguous deterministic row positions and
scalar-only shared preparation rows; relationship evidence remains tied to
the protected origin. Consumers receive provisional records and must not
publish results until the complete scan returns its value-free receipt.
No ordinary source projection or write authority is created.

The [admission regressions](../../tests/integration/odoo/test_company_projection_admission.py),
[stream regressions](../../tests/integration/odoo/test_company_capture_projection_stream.py),
[domain regressions](../../tests/domain/odoo/test_company_source_projection.py)
and [projection regressions](../../tests/integration/odoo/test_company_source_projection.py)
exercise both Odoo majors and connection modes, including a synthetic
custom model. The scan itself retains no DuckDB owner or Odoo connection;
the complete single-model admission and control recheck use at most four
opens, four schema checks and 44 SQL statements in the controlled fixture.
This is a structural budget, not a platform latency claim.

The accepted group remains internal. Ordinary source projection, Recipe
activation and writing reject a selected-company group.

### Internal company mapping — 7 December 2026

The first Package 3 prerequisite now validates a complete explicit mapping
between two independently checked company choices. The
[mapping contract](../../src/impodo/domain/odoo/company_mapping.py) checks
that every selected source company has one distinct existing destination
company. It preserves the selected ancestry and root relationships and binds
the mapping to the source Data version and destination database generation.
Changes to either scope, the destination permissions or the company evidence
require renewed review. A repeated observation of identical destination
evidence does not change the mapping hash. Numeric IDs are not inferred from
one database to another and remain in the protected planning path.

The [company access regressions](../../tests/integration/odoo/test_company_transfer_access.py)
exercise explicit mappings with differently named companies, branch-only
selection, missing or duplicate assignments, incompatible hierarchy, cross-major rejection
and stale generations, using controlled JSON-2 transport on both majors and
both connection modes. This is a transient prerequisite. It does not persist
a transfer group, approve any business record, establish complete membership,
or authorize writes. Those responsibilities still belong to Packages 3 and 4.

### Internal group identity reconciliation — 7 December 2026

The [projected company mapping](../../src/impodo/domain/odoo/company_projection_mapping.py)
binds each source view to the exact reviewed destination singleton, company
hierarchy, database generation and accepted package. Roots are retained as
effect-scope evidence, not as authorization to widen a branch's read context.
The model read identities must retain the reviewed target, principal,
singleton company, exact model set and unchanged observed permissions.

The [shared destination matcher](../../src/impodo/application/destination_matching_service.py)
can now emit optional [protected row evidence](../../src/impodo/domain/workspace/destination_identity_evidence.py)
after a complete matching check. It uses the existing portable identity,
scope, hierarchy and alias decisions, preserving the ordinary persisted plan
and avoiding additional Odoo reads or local operation phases. Each row
distinguishes a blank, omitted or duplicate source, a missing, ambiguous or
unresolved destination and a unique destination match. Protected evidence is
bound to the exact match plan and verified destination database binding.

The [group identity service](../../src/impodo/application/data_version/company_group_identity_service.py)
rejoins these checked scalar identity tokens to the authenticated logical
origins, verifying context, model, exact row coverage, accepted source receipt
and matching binding. The [reconciler](../../src/impodo/domain/odoo/company_group_identity.py)
blocks inconsistent per-context matches, incomplete or ambiguous identities,
and different source origins collapsing to a single destination record. It
keeps unobserved contexts unavailable. It retains protected candidate identity
decisions rather than captured business rows; no approval or write authority
is created. A reconciliation scan uses the same bounded local admission and
control recheck as projection, with no source Odoo calls.

[Mapping regressions](../../tests/domain/odoo/test_company_projection_mapping.py),
[reconciliation regressions](../../tests/domain/odoo/test_company_group_identity.py)
and [shared matcher integration](../../tests/integration/odoo/test_company_group_identity_service.py)
cover both Odoo majors, including a synthetic custom model with company-specific
keys. The original scalar bridge is extended by the protected relationship
adapter below, without a new matching algorithm.

### Internal authenticated context matching inputs — 7 December 2026

The [captured model schema](../../src/impodo/domain/odoo/company_capture_schema.py)
retains the exact qualified field descriptors and declared uniqueness rules
from the existing metadata probes, without inventing runtime defaults or
credentials. The source qualification includes the bounded connector's
constraint metadata reads; unavailable constraint evidence or differing
model schemas require renewed qualification. The encrypted schema artifact
is bound to the reviewed plan and snapshot, contributes to existing model
and project byte quotas, and is compensated with the unpublished candidate.
Acceptance and projection authenticate it and rebuild the exact reviewed
model spec before emitting any rows. Older internal captures require fresh
capture in a new Data version; there is no legacy format adapter.

The [context matching source adapter](../../src/impodo/application/data_version/company_context_matching_source.py)
uses one authenticated scan to build transient singleton selections, exact
source schema views and a bounded operation-local value reader. It retains
only requested scalar matching and row-condition columns, preserving typed
values and deterministic row positions. Each matching plan's source selection
and schema hash must match its actual context input before reconciliation.
The shared matcher consumes the narrow matching schema contract, without
fabricating a live source catalog or publishing ordinary selections. The
final reconciliation separately authenticates the source and rechecks the
accepted control facts after matching. No DuckDB connection is retained
during Odoo I/O.

The [physical matching budget regression](../../tests/integration/web/test_destination_identity_database_budget.py)
compares the ordinary and protected identity evidence paths on the same
frozen DuckDB source. The optional path now derives counts and row evidence
from one ordered source read, retaining the ordinary aggregate path unchanged.
On the controlled scalar fixture the optional path changed from eight
physical opens, six schema checks and 84 SQL statements to four, three and
42 respectively, matching the ordinary path. The same caps and exact Odoo
request behavior are tested on both majors and both destination modes. The
context matching input and reconciliation fixtures each bound all selected
companies to four opens, four schema checks and 44 SQL statements;
per-context matching on prepared inputs performs no local database reads.
These are structural fixture budgets, not production or Windows timings.

### Internal protected relationship and hierarchy inputs — 7 December 2026

The [context origin collector](../../src/impodo/application/data_version/company_context_origins.py)
retains observed singleton IDs, write dates and explicitly requested captured
relationship columns in the existing bounded protected origin batches. It
never substitutes broad membership or visibility for a singleton reference.
An empty observed link remains empty; an unseen row has no origin entry.
The value and origin candidates share one aggregate memory budget, with no
additional source or local database read per company or record.

The [relationship restriction](../../src/impodo/application/data_version/company_context_relationship_scope.py)
requires exact explicitly reviewed direct edges that were captured, retained
and have a selected related model. It suppresses implicit self or inverse
approval and requires explicit nonroot supporting intent for reference-only
matching. Company membership and the company mapping are not relationship
matching or write authority. A context's selection and schema hashes bind
the exact restriction and retained fields.

The shared matcher uses its existing scalar, scoped and hierarchical identity
functions and returns protected row decisions bound to the exact origin page
and relationship scope hashes. The [source token verifier](../../src/impodo/application/data_version/company_context_identity_tokens.py)
rederives the exact existing portable tokens, checks reviewed scopes and
source counts, and rejects missing parents or differing identities. The final
group reconciliation verifies every retained typed operand, origin and link
against a single authenticated post-matching source scan before returning
candidate decisions. No new ordinary persisted matching-plan format or write
authority is introduced.

The [origin regressions](../../tests/integration/odoo/test_company_context_origins.py),
[relationship restriction regressions](../../tests/application/data_version/test_company_context_relationship_scope.py),
[token regressions](../../tests/application/data_version/test_company_context_identity_tokens.py)
and [accepted capture relationship matching regressions](../../tests/integration/odoo/test_company_context_relationship_matching.py)
prove generic custom multi-model scopes and recursive hierarchies on both
Odoo majors and both modes, including missing parents, conflicting targets,
tampers, and a multi-page origin capture. Preparation and reconciliation each
remain bounded to four physical opens, four schema checks and 44 SQL statements
on the controlled fixtures, with zero local database reads while matching each
prepared company context. This is structural evidence, not platform timings.

### Internal destination admission and group matching — 7 December 2026

The [destination admission service](../../src/impodo/application/data_version/company_destination_admission.py)
authorizes the accepted source and actual destination workspace, requires the
exact committed source acceptance and current destination database binding,
and checks the persisted destination verification and destination transfer
credential. The dedicated group state read does not relax ordinary source
projection, initialization, Recipe or load guards. This increment reuses an
existing configured and verified destination workbench on the accepted
DataVersion. The group-specific destination setup UI remains pending.

The [destination matching gateway](../../src/impodo/adapters/odoo/company_destination_matching.py)
rechecks the reviewed company choice around the group and supplies the
existing matcher with one bounded read session per exact singleton company.
It uses the shared JSON-2 reader, checks the verified target and Odoo major,
and fences each session with fresh model metadata and model-read access.
Company-specific create defaults are checked in their own context; model
descriptors must agree across the group. No destination write or source
credential is admitted by these reads.

The [group matching coordinator](../../src/impodo/application/data_version/company_group_matching_service.py)
performs each matching check on the authenticated prepared inputs with the
existing `DestinationMatchingService`. It reauthenticates the source and
reconciles protected row and relationship evidence, then repeats the reviewed
destination company and local authority checks. No partial candidate is
returned after a changed binding, credential, permission, metadata or
cancellation. Nothing publishes an ordinary matching plan, child run or
approval. The destination transfer-key [composition](../../src/impodo/web/composition/company_group_matching.py)
uses the existing role-qualified credential envelope without reusing the
source key. All local owners close before Odoo transport.

The [admission regressions](../../tests/integration/odoo/test_company_destination_admission.py),
[gateway regressions](../../tests/integration/odoo/test_company_destination_matching.py)
and [coordinator integration](../../tests/integration/odoo/test_company_group_matching_service.py)
use actual persisted temporary stores and controlled JSON-2 transport on
both supported majors and both modes. They preserve the exact company
contexts and demonstrate unchanged workspace state after matching, access
drift or cancellation. Local admission and final fences are bounded for the
complete group, rather than repeated per company. On the three-context
scalar fixture (Odoo 20 remote-mode controlled transport), the full group
check has 12 physical local opens, 12 schema checks, 118 SQL statements and
zero lock retries, including final source reconciliation; preparation of the
source inputs is separate. Destination admission and revalidation account
for 8 opens, 8 schema checks and 74 SQL statements. The group regression
bounds the local budget and requires one business-record read and two
metadata field probes per context. The measured transport also includes
mandatory target, authorization and context probes (91 calls total); review
probe reuse when extending group orchestration without weakening these fences.
These are structural fixture counts, not production latency or Windows
measurements. This is read candidate evidence, not a database-wide
point-in-time snapshot or live write qualification.

### Internal value and membership review candidates — 7 December 2026

The [source value review](../../src/impodo/domain/odoo/company_group_source_review.py)
folds authenticated observations by their captured scalar rules: shared,
exact mapped company, or mapped root. It retains the proposed shared value
once, distinguishes observed blanks from unobserved companies, and blocks
conflicting or blank root identity intent. That root rule comes from the
existing version-qualified capability, not a business-model name in the
review engine. Independent source branches can map to branches of one
destination root; differing proposed root values are not assigned an
arbitrary winner. A branch is never promoted to an operation on its root.

The [source membership review](../../src/impodo/domain/odoo/company_group_membership_review.py)
retains checked direct membership separately from visibility. Only selected,
observed and explicitly mapped company memberships become review candidates;
unmapped source memberships remain identified. A Many2one is not a
Many2many addition, and an observed empty membership is not absence of a
declared field. No removal, reassignment or global coverage is inferred
from restricted observations.

The [destination scalar reader](../../src/impodo/adapters/odoo/company_destination_scalar_reads.py)
reuses the shared matcher's actual observed values when their fields already
cover the captured scalar rule. Additional comparison fields use bounded
exact matched-ID batches on the same singleton read session. The destination
uses the shared capture normalization and metadata-qualified value scopes;
missing or incompatible fields remain unavailable, never an observed blank.
Overlapping values are checked again when an extra exact-ID read is necessary.
The same closing metadata, access, choice and local authority fences remain
in place. This is not a database-wide transaction or write authorization.

The [logical value comparison](../../src/impodo/domain/odoo/company_group_value_review.py)
is built during the existing group reconciliation, with no additional
source scan, destination metadata request or local database owner. It
combines partial membership candidates, actual matched scalar observations,
and root/shared effects on one logical record. It flags inconsistent current
values, unavailable evidence and shared/root changes for which complete
outside-scope impact evidence is missing. Source identity issues still block
the affected logical record; unresolved membership remains a separate check.
No comparison enables a write or persists a review/approval.

The [group integration regression](../../tests/integration/odoo/test_company_group_matching_service.py)
uses real temporary persisted workspaces and controlled Odoo transports. The
three-context fixture on Odoo 20 remote mode measured the same 12 opens,
12 schema checks, 118 SQL statements and zero lock retries for identity-only
fields and for one additional shared scalar. The first still used 91 total
Odoo calls, including three business reads and six field-metadata probes;
the extra scalar used 94 calls, including six business reads and the same
six metadata probes. Both variants retain the earlier structural local
budget, not a production latency or Windows capacity claim. Destination
comparison evidence remains within the existing capture limits.

### Destination membership and dependency candidates — 7 December 2026

The [destination scalar and membership reader](../../src/impodo/adapters/odoo/company_destination_scalar_reads.py)
adds a declared, metadata-qualified direct membership field to the same
exact-ID comparison batches. It reuses captured matcher fields if present,
shares the existing capture relationship decoder and cumulative evidence
limits, and distinguishes missing/incompatible metadata from an observed
blank assignment. The selected singleton, destination target, credential
and closing metadata/access fences are unchanged. The reader never enables
additional companies or asserts completeness of global membership.

The [impact reviewer](../../src/impodo/domain/odoo/company_destination_impact_review.py)
indexes the reviewed company mapping and discovery hierarchy once. It retains
observed selected and outside memberships, observed versus unobserved
requested additions, and possible outside-root/branch impacts. A stored
Many2one direct assignment is not a list addition. A returned member is
positive evidence only; a filtered recordset cannot prove absence. The
current JSON-2 access identity establishes model permission and enabled
company context, not absence of record rules or hidden/archived companies.
Neither choosing every accessible active company nor matching restricted
observations supplies the missing global coverage. Shared/root changes
therefore remain blocked without separate complete scope proof or an
explicit keep-destination decision; removals and reassignments are not
proposed. Existing-only changes to independently qualified company fields
need not infer a global membership set. New records have no existing
shared-field impact but still need complete reviewed creation intent.

The shared [transfer order service](../../src/impodo/application/transfer_order_service.py)
now supplies a pure dependency candidate. Its ordinary persisted-workspace
readiness guard and stamped order plan remain intact. The internal
[group order candidate](../../src/impodo/application/data_version/company_group_order_review.py)
uses that same scheduler for each exact authenticated singleton, retaining
unready matching and dependency blockers without publishing ordinary plans,
a synthetic workspace, or child-run approval. This is dataset ordering,
not yet logical shared-record ownership or an execution schedule. It adds
no DuckDB or Odoo I/O.

The [group integration regression](../../tests/integration/odoo/test_company_group_matching_service.py)
checks a generic custom model with explicit direct company membership,
three selected destination companies and an observed unselected branch.
On the Odoo 20 remote-mode controlled fixture the existing local budget is
unchanged at 12 opens, 12 schema checks, 118 SQL statements and zero lock
retries. The 94 controlled Odoo calls include six business-record reads
and six metadata probes: the additional scalar and membership fields are
fetched in the same exact-ID request. No remote or live database-wide
completeness claim is made.

The [logical review decision](../../src/impodo/domain/odoo/company_group_review_decisions.py)
binds explicit keep-destination choices to the exact protected comparison
and reviewed model handling. An identity conflict cannot be overridden.
Unproved shared or root changes stay blocked unless the affected field is
explicitly kept; a kept field is omitted, not claimed equal. Requested
membership additions/reassignments remain unsupported on existing targets;
keeping membership preserves all observed and unseen assignments. Source
creation intent needs explicit membership and internally consistent root
values. The [consolidated group review](../../src/impodo/application/data_version/company_group_review_service.py)
folds these decisions and the shared per-context order into a bounded
protected candidate. Counts distinguish logical create/update candidates,
observed unchanged, reused/kept records and blocked records. Rebuilding a
review with exact keep choices requires no additional local database or
Odoo I/O; stale comparison hashes are rejected. It creates no persisted
review, child run, approval, write payload or native operation.

The [logical operation ownership candidate](../../src/impodo/application/data_version/company_group_operation_ownership.py)
rebuilds the exact keep decisions and per-context order, retains one owner
per prospective create or existing-target update, and excludes genuinely
unchanged and reused records. A missing group target has no invented
native identifier; all scoped effects on one existing target have one owner.
The [dependency obligations](../../src/impodo/application/data_version/company_group_dependency_obligations.py)
use the canonical shared relationship compilation semantics and exact
protected context-local origins: a missing or blocked provider in that
context remains explicit even if it was observed under another company.
An obligation is not a native row schedule; every actionable owner remains
blocked until actual execution-row compilation. Tests on both majors and
connection modes verify a shared logical hierarchy owner, required and
optional links, sparse provider coverage, existing-target scoped updates,
no duplicate creation ownership and tampered review/origin rejection.
Ownership reconstruction adds no local database or Odoo I/O; the integrated
three-context fixture stays within the existing local database budget.

### Durable group draft ownership — 7 December 2026

The [group draft service](../../src/impodo/application/data_version/company_group_draft_service.py)
rebuilds the checked order, logical decisions and ownership from the exact
protected inputs; it saves an immutable revision over the accepted DataVersion
and actual destination setup workspace. The registry's forward schema v7
binds the DRAFT-only group, revision, actor, operation and authority hashes.
The [protected group draft store](../../src/impodo/adapters/protected_company_group_draft.py)
encrypts bounded logical review pages with the existing project evidence
store; the registry holds only hashes, references and control totals. Stage
outside local database owners, then re-admit source/destination authority and
compare-and-set the revision before publication. Exact completed replay
returns its original saved revision, stale/concurrent operations cannot
replace it, and unpublished artifacts are cleaned only by their own operation.
Opening paginated protected evidence does not contact the source or publish
an ordinary workspace plan. Controlled persisted save/reopen and revision
cases cover both majors and modes, with structural ceilings of 12 database
opens, 12 schema checks and 160 SQL statements for the save operation; these
are not production or Windows timings. The draft service itself does not authorize group execution. The subsequent
[child draft service](../../src/impodo/application/data_version/company_group_child_service.py)
now reserves and links real group-owned DRAFT runs and workspaces with exact
revision-bound source descriptors (registry schema v8). Its
[controlled provisioning and replay tests](../../tests/integration/odoo/test_company_group_child_service.py)
cover both majors and modes, interrupted store linking, new-process recovery
and rejected stale revisions. Ordinary workspace access and mutation cannot
bypass group ownership. The [execution source preparation](../../src/impodo/application/data_version/company_group_execution_source.py)
opens the exact authenticated full typed source rows in one bounded scan,
with no new Odoo calls. These are not yet executable child plans. A separate
[initial group-backed saved capture service](../../src/impodo/application/odoo_saved_company_data_service.py)
retains and reopens an accepted protected multi-company capture without the
source key; it does not admit ordinary saved restore or archive operations.

### Current internal integration — 8 December 2026

The [source capture runtime](../../src/impodo/web/composition/company_source_capture.py)
uses real application authorization, reviewed source generation and the
existing source vault. Its actual composition test covers Odoo 19/20 LOCAL
and REMOTE, capture and acceptance without the source key, and reopening the
accepted source as matching input without Odoo. A two-model prepare comparison
reduced local opens and schema checks from 12 to 6, SQL statements from 108
to 54, and remote calls from 232 to 152 without changing the prepared plans. The [ordinary reviewed source bridge](../../src/impodo/application/data_version/company_capture_authoring.py)
derives complete unfiltered model and relationship projections from the
existing reviewed schema/plan, then verifies each grouped live field shape
and exact local source read authority. Controlled tests across both majors and
modes (3 tests, 32 subtests) produce the same plans and remote count as the
explicit preparation path; unsupported filter/population/linked-only choices
block rather than broaden the capture. It must save ordinary review before the
scope freezes ordinary source edits. Protected authored scope v2 now persists the reviewed model set, exact field
structure and source authority binding under the scope/package CAS. Explicit
credential renewal invalidates prior prepared plans; a final local key check
rejects a rotated authority before publication. Capture and offline acceptance
passed both majors and modes; preparation SQL statements fell from 214 to 144
with unchanged remote call counts. This does not claim atomicity across the
vault and package stores. The source browser now preserves the ordinary relationship-action
policy, uses the shared bounded capture job queue with progress and
cancellation, and resumes offline after publication. The four controlled
major/mode cases pass (28 browser/queue tests and 27 subtests).

The [destination mapping service](../../src/impodo/application/data_version/company_destination_mapping_service.py)
verifies checked explicit one-to-one company mappings against the established
destination credential, generation and exact observed hierarchy. The [group destination setup](../../src/impodo/web/composition/company_destination_setup.py)
now admits the first checked destination after accepted source freeze through
the real app runtime, ordinary vault and reviewed generation. Across both
majors and modes it checks one discovery (10 remote read-only calls), at most
10 local opens/checks and 200 SQL statements with zero retries, no source
calls, and no ordinary workbench bypass. The existing Stage 4 browser action
now opens exact accepted group evidence, checks the destination and displays
one collective company mapping review. Four controlled major/mode cases and
19 ordinary navigation regressions passed. Large company sets use a shared
searchable choice list rather than a quadratic options table; GET refresh
makes no Odoo calls. The checked company mapping can now be saved under exact immutable CAS,
replayed after restart, and checked against current local authority before
group matching. Reopening the durable mapping uses no Odoo calls (11
connections/schema checks and 120 SQL statements). The browser matching
worker publishes only an exact protected draft and keeps key choices
value-free on GET.
The [child compilation service](../../src/impodo/application/data_version/company_group_child_compilation.py)
uses the ordinary shared scalar row compiler and scheduler for bounded
existing unscoped, non-aliased rows, with exact group ownership masks and
canonical child target setups. The [compiled publication service](../../src/impodo/application/data_version/company_group_compiled_publication.py)
retains exact protected DRAFT plan artifacts under the existing operation ledger,
with current group/child/target/row-mask bindings and immutable replay. Eight
controlled both-major/mode cases passed, each 21 opens/checks and 263 SQL
statements (including source preparation and publication), no remote calls
or lock retries. The [read-only group preflight](../../src/impodo/application/data_version/company_group_preflight.py)
rechecks every qualified existing scalar row using the shared matching engine,
with stable semantic data and metadata hashes independent only of observation
time. Value/metadata drift and uncompiled dependencies block. Both major/mode
matrices pass: 15 database opens/checks, 172 SQL and 94 bounded destination
reads, zero source requests or retries. The [durable group approval service](../../src/impodo/application/data_version/company_group_approval_service.py)
records a fresh exact no-drift preflight and explicit consolidated consent
under the operation ledger. Pending/newer, expired or drifted checks invalidate
previous consent. Controlled lost-reply/restart cases pass; durable preflight
costs 23/23/302 (the additional selective native-execution fence) and
the approval 10/10/132, with no RPC on consent. These are group-specific
DRAFT receipts, never ordinary approvals or ordinary executable snapshots. Missing/shared creation, scoped or aliased
identity and blocked dependencies remain explicit uncompiled obligations.

The [native shared Account read-back tests](../../tests/integration/odoo/test_company_account_native_readback.py)
demonstrate identical permission-scoped evidence with and without a hidden
company membership. Neither observed result establishes global membership
coverage or authorizes continuation. Do not widen credentials or contexts;
shared Account execution remains blocked until independently qualified complete
authority exists. The group-backed retained capture now supports atomic refresh,
adjacent comparison and encrypted export/offline verification; the ordinary
singleton restore path is still unavailable for that evidence.

Durable exact draft reconstruction, compilation and consolidated browser
review/preflight/approval now pass the controlled both-major/mode matrix.
The reconstructed three-company preparation reuses the shared matcher and
compilation; one redundant local pre-admission was removed (38→34 opens,
35→31 schema inspections, 439→402 SQL, 94 read-only destination requests
unchanged, no source calls or retries). A committed exact replay requires
6 opens/checks and 68 SQL with no destination requests. Three independent
20 LOCAL controlled fixture preparations from candidate build
`sha256:6d4ad947881bc4dbc764776a28afcda02ec817dcd8438f48dc4f0ea50ef2eb9d`
each measured exactly 34 opens, 31 schema checks, 402 SQL, 94 destination
reads, zero source requests and zero lock retries. Instrumented wall times
were 1.061/1.144/1.049 seconds, process CPU 1.097/1.189/1.082 seconds,
sampled process RSS about 278/283/284 MiB (50 ms sampling). Fixture setup is
excluded; concurrent local workloads and instrumentation overhead are not
isolated. These are small controlled phase measurements, not a live or
cross-platform latency claim. Current review is
one registry read owner (32 SQL); native execution status is also one
owner (34 SQL), without protected-plan materialization or remote I/O.
The comparable three-write unscoped dispatch improved from 126/114/1,312
to 117/105/1,231 (physical opens/schema checks/SQL); read-only recovery
improved from 50/47/469 to 41/41/426. The accepted-write lost-response case
improved from 68/64/768 to 61/57/699, and its recovery from 28/26/289 to
23/22/252. Exact status reads retain one local owner. No database owner is
held across native requests. Remaining: broaden qualified group operation
admission, prove live native Account and other-model acceptance, and
qualify applicable platform measurements.

The bounded native dispatch and lost-response recovery tests now pass for
Odoo 19/20 LOCAL/REMOTE controlled transports (2 tests, 8 subtests). They
exercise the existing shared writer, exact original child journals and
independent read-back rather than retransmission of an uncertain request.
The native plan also admits existing scoped rows with one reviewed direct
Many2one parent, a unique existing unscoped reference-only parent, supported
text/selection identity and scalar updates only. Its protected v2 plan
authenticates the row's direct assignment to the exact mapped company.
Before and immediately after each native packet the runtime checks the
scoped physical parent and direct ownership; independent child read-back
and recovery check them again. A changed owner before a write blocks it;
after a sent request the outcome is unknown, never an unsent rejection or
permission to repeat the request. Five tests and sixteen subtests passed
across both majors and modes, including late parent or owner drift and
lost reply. Four scoped writes require 159/143/1,613 local calls plus
14 membership-only destination reads; independent recovery uses
41/41/426 and six grouped membership reads. Separate JSON-2 requests
are not an atomic database-wide CAS. Scoped lookup and preparation retain
the measured 34/31/402 cost; no per-record new database connection is
introduced by the immutable read expectations.

Shared creation, membership writes, contextual root codes and arbitrary
relationship writes are not yet qualified. In particular, ordinary
company-filtered Odoo visibility is not proof of complete Account
membership outside the observed scope. Do not broaden key permissions or
infer a shared write from that visibility.

**Maintainer decision — 8 December 2026.** Keep Impodo native-only. Do not
introduce an Odoo-side add-on or grant broader access to make an operation
pass. A shared Account membership or root-code change that cannot be
proved complete through the existing public native interfaces remains
explicitly unavailable; the group may retain its checked evidence and
continue only the independently qualified operations. This is an accepted
capability boundary, not evidence that arbitrary Account changes passed.


## 1. Establish the business meaning

Selecting a company for access, assigning an account to a company and
matching a source company to a destination company are three different
decisions. Impodo must keep all three.

Consider two fictional independent companies, North and South, and a branch
of North. The source has the following accounts. The record labels S1, S2 and
S3 represent distinct protected source identities; they are not Odoo record
IDs to copy to the destination.

| Source account | Direct company assignment | Code in North | Code in South |
| --- | --- | --- | --- |
| S1: Trade receivables | North and South | 400000 | 411000 |
| S2: Office expenses | North | 600100 | Outside scope |
| S3: Office expenses | South | Outside scope | 600100 |

Impodo must create or update one shared destination account for S1, with the
correct code in each company. It must keep S2 and S3 separate despite their
equal codes and names. North's branch uses its root company's account code.
Its visibility and relationships still require their own company checks.

Neither a count of three accounts nor a count of four company-specific code
observations alone proves correct membership. Review and verification must
report both. If an account also belongs to an archived or inaccessible
company, record that the selected migration does not cover that membership.
Do not silently assign it to a different company, create an archived company,
or remove an existing destination membership outside the reviewed scope.
If the source or destination reader cannot establish the complete membership,
mark its coverage as unavailable. A restricted view is not proof that an
unobserved membership does not exist.

## 2. Current behaviour and technical constraint

The existing Odoo-source journey already distinguishes main records from
linked support. The ordinary source capture uses the authenticated reader's
verified available company scope when no narrower company is configured.
The destination operation selects one company explicitly.

The [Source data workflow](../user/workflow/01-source-data.md#odoo-source)
explains the existing limit: a frozen capture reflects the current source
company context. The
[load workflow](../user/workflow/06-load-into-odoo.md#1-connect-the-destination)
explains the separate destination company choice. The
[execution contract](../developer/contracts/execution-and-reconciliation.md)
requires matching, load and read-back authority to agree on that context.

The current code excludes direct company-dependent property storage from
ordinary source capture. The editable, non-stored scalar projection
`account.account.code` is eligible, but its value depends on the company.
Accounts use the Many2many field `company_ids`, which represents membership;
it is not a single `company_id` matching scope. The existing direct
Many2one **Match within** capability must not be extended by pretending that
the membership list is such a field.

The official implementations in
[Odoo 19](https://github.com/odoo/odoo/blob/19.0/addons/account/models/account_account.py)
and
[Odoo 20](https://github.com/odoo/odoo/blob/20.0/addons/account/models/account_account.py)
read and change the account code through the current company's root. Both
also expose a native `code_mapping_ids` interface. The underlying
`account.code.mapping` model is a virtual UI model, not a normally persisted
business dataset; see its
[Odoo 19 implementation](https://github.com/odoo/odoo/blob/19.0/addons/account/models/account_code_mapping.py)
and
[Odoo 20 implementation](https://github.com/odoo/odoo/blob/20.0/addons/account/models/account_code_mapping.py).
Use those facts to design the qualification. They do not establish that the
current Impodo writer supports that interface, that the source contains all
codes, or that every installed accounting extension behaves identically.

## 3. Proposed operator journey

The following labels are proposed, not existing controls. Keep the current
Odoo transfer steps. Do not add a multi-company wizard, a per-company
checklist or a separate execution screen for each company.

| Current stage | Proposed decision and result |
| --- | --- |
| Connect source Odoo | In the existing setup, show **Companies to transfer** with **All available active companies (3)** or **Choose companies**. Confirm the exact selection with the existing next action. The picker opens only for a subset or inspection. |
| Select data to download | Select Accounts as usual. Impodo prepares the company links and determines the company-specific fields. Ask only about actual linked-data exceptions. |
| Download and freeze | Show one count of distinct records and selected companies. Keep per-company counts and request estimates available in details. Count and freeze the complete selection with the existing actions. |
| Connect and match destination | Impodo suggests every unique verified company match. The data manager reviews the suggestions together and resolves only the missing or ambiguous ones. Check the company mappings with the ordinary destination matching action. |
| Review transfer | Show one consolidated create, update, unchanged and blocked count. Present each shared account once. Make proposed company membership and code changes inspectable, and bring decisions or blockers into the main review. |
| Load destination Odoo | Confirm once. Show combined progress, then how many companies were independently verified. Open a named company or record for details or recovery. |

### Keep the normal path short

For a new multi-company transfer, recommend all companies that the API user
can access and that are not archived. Keep the selection explicit: no
existing saved one-company or subset choice may broaden automatically.
With only one available company, do not introduce another mandatory step.

Use existing page cards, buttons and navigation. The normal path adds only
the source scope and the collective destination company mapping to the
operator's decisions. Do not ask the data manager to configure operation
contexts, build child runs, select company-specific field mechanics, confirm
each correctly matched company separately, or start multiple loads.

Use short headings, status counts and one action suited to the current
task. For example, with a fictional completed check:

- **Source companies:** 3 selected.
- **Destination companies:** 3 matched. **Review company matches** opens
  the exact source-to-destination pairs.
- **Review transfer:** 3 accounts. 2 to create, 1 to update. The review shows
  the actual changes and any decision required.
- **Transfer complete:** 3 of 3 companies verified.

Keep complete company mappings, shared-record details and per-company counts
available through compact summaries and expandable details. Display material
changes and blockers prominently; do not hide a company affected by a write.
Use one concise message for the issue and its resolution. For example:
`South: no matching company. Choose an existing destination company.`
If root-company semantics affect the decision, explain the business result
in place: `North and its branch use the same account code.` Keep internal
contexts, contracts, record IDs, journal details and request counts under
technical support details.

Use the existing single red next action, including required recovery; do not
duplicate the action in each company card. Keep saved choices on retry.
Open the affected correction directly and retain unchanged selections and
matches. Avoid introductory paragraphs that repeat counts or statuses
already visible on the page.

## 4. Ownership and proposed evidence

The [Project lifecycle contract](../developer/contracts/project-lifecycle.md)
currently requires a MigrationRun to own its exact target binding. Do not
make individual workspaces in one run use different target contexts, or
replace the binding while a load is in progress.

Use a Project-owned transfer group to coordinate the single operator
operation. Each company-scoped operation uses a child MigrationRun with its
own exact target context and current workspace evidence. The group owns the
cross-company decisions, dependencies and aggregate outcome; the existing
runs and execution engine own the individual authorised operations and
journals. This is one composed transfer design, not an independent writer.
The one-company case uses the same design with a single context.

```text
MigrationProject
  accepted DataVersion
    unique source records and protected origin evidence
    reviewed source company selection and company membership
    company-specific value observations
  reviewed multi-company transfer group
    exact company mapping and shared-record identity decisions
    company-scoped MigrationRuns over the same DataVersion
      MigrationWorkspace -> check -> review -> preflight -> execution
    shared-record operations, dependencies and group outcome
```

Use existing protected evidence and immutable revisions. Extend their
contracts deliberately where multiple contexts change their meaning.

| Proposed evidence | Owner and binding |
| --- | --- |
| Source company selection | The Data version's draft source configuration binds the verified source database generation, major version, read principal, permissions, selected company identities, hierarchy, context order and policy. An all-active choice materializes an exact list, not a dynamic rule evaluated again during loading. |
| Source capture manifest | The accepted Data version binds one logical record population per model, its protected original identities and relationship membership, the exact source company observations, the relevant field capabilities, row counts and artifact hashes. |
| Destination company mapping | The transfer group binds reviewed source company identities to verified destination identities and hierarchy in the exact destination generation. A suggestion is not an approved mapping. |
| Shared-record decision | The group retains the association between each source physical record, its company-specific identities and one unambiguous target record or one proposed new record. Company-specific operations depend on this decision. |
| Company operation and review | Each child run binds its accepted dataset view, company context, target evidence, capabilities, resolved references, exact values, approval and preflight. A group approval binds the ordered child plans and shared-record operations. |
| Execution and recovery | The group retains an immutable operation list, dependencies and child receipt references. Each operation binds its exact company context, intended field values, target generation and journalled outcome. The aggregate result is a projection of those receipts, not a replacement for them. |

Keep one unique source record per model and source origin. Store
company-specific field observations in bounded, typed, columnar evidence
keyed by that origin, the verified context and field. Distinguish a captured
blank from an unavailable observation. Preserve direct membership separately
from visibility through a company hierarchy. Child dataset views refer to
the accepted records and observations; they must not copy the Data version
database or flatten different codes into one shared scalar.

Use deterministic ordering and operation identities. A retry provisionally
creating the same group or child must return the original receipt. A changed
company list, company mapping, source scope or field rule invalidates dependent
checks and approvals. Once frozen, a Data version cannot acquire another
company's values. A fresh capture is required for a changed source scope.

Persist only bounded control facts, pointers and receipt hashes in the
registry or shared-server control store. Keep detailed values, numeric Odoo
identifiers and credentials in their existing protected owners. Update
contracts, schema versions and portable serialization together. An existing
single-context capture proves only its recorded context. Never relabel it as
complete multi-company evidence. Reject incompatible retired plans with an
actionable fresh-capture or fresh-review instruction and preserve their
original evidence.

## 5. Implementation sequence

### Package 1 — Qualify the Odoo boundary before designing the writer

Use disposable Odoo 19 and Odoo 20 databases, not a live customer's accounts.
Create independent companies and a parent with a branch. Include a shared
account, separate accounts with equal keys in different companies, a missing
or archived company, a company-restricted reader and a separately restricted
destination credential.

- Verify company discovery, active status, root hierarchy, exact ordered
  context, account membership and visibility through the public interfaces.
  Verify how installed metadata exposes `code`, `code_store`, `company_ids`
  and `code_mapping_ids`.
- In each verified context, read the same shared account and check that the
  code differs between independent roots and agrees within one root. Check
  missing codes, archived accounts and accounts that are visible through a
  parent company.
- Qualify the native import and update boundary for a new shared account,
  existing shared account, membership addition, company-specific code change
  and repeated unchanged import. Check uniqueness, creation requirements and
  side effects through independent ORM read-back.
- Try the supported native account code mapping interface as part of the
  account operation, rather than capturing its virtual model separately or
  writing the raw property dictionary. Determine whether creating a shared
  account requires its memberships and codes in the same native operation.
  Qualify the exact public call, field projection, context and read-back on
  each major separately. Do not infer live inverse behaviour from metadata.

**Exit:** A documented, version-qualified capability matrix specifies how to
read and write each admitted account field and membership. Record which
operations require a single company context and which require an explicitly
reviewed shared-record context. If a safe native shared-account create or
update cannot be established, stop that operation rather than creating
independent accounts or partially populated memberships. Decide how to
handle it before claiming complete multi-company Accounts support.
The maintainer selected the native-only decision above: keep the blocked
operation explicit and do not add an Odoo-side extension or widen access.
Qualify every *admitted* native Account scenario independently.

### Package 2 — Select companies and capture once

Extend the current source connection and company discovery boundary. Reuse
the verified `OdooReadIdentity` and `ProtectedOdooReadContext` contracts.
The selection admits only accessible active companies. Verify the hierarchy
needed for field semantics without granting access to an unselected or
inaccessible company; a required unavailable ancestor is a named blocker.
An empty selection, duplicate identity or subsequently changed access cannot
produce current evidence.

Extend the capture planner with a version-qualified field-context policy.
Classify ordinary scalar values, scalar values requiring a company context,
and governed relationship membership. An unknown capability must produce a
review blocker, not an assumed global value. Qualify the reviewed model
and its fields using the shared capture rules; Accounts, Contacts and
Units of Measure establish initial read coverage rather than a model
allow-list. Keep unsupported company-dependent property fields excluded.
Derive record inclusion from the verified model's company and sharing
semantics. A company selection defines the contexts to inspect; it does not
invent a `company_id` filter for every model. Admit globally shared records
only through their reviewed model and relationship policy.

Reuse `SourceWorkspaceService`, the scope-aware
`OdooSourceCaptureService`, and `OdooCapturePublicationService`. Read shared
membership and values in bounded pages; use an explicitly verified context
when reading each company-specific value. Check visibility in each selected
company even where account code semantics share a root. Optimize repeated
root observations only when equivalent values and coverage are proven. The
capture service, not the browser, applies eligibility and relationship policy
for planning, counting and freezing.

Counts must distinguish unique records and total context observations.
Retain the current 10,000-row per-model limit, 10-main-record-type and
50-record-type total limits, 50-relationship-field limit, and byte and time
safeguards. Initially also bound the total context-row
observations for one model by its existing row limit; qualify any changed
limit separately. Count before reading values. Reject an oversized or
incomplete group and suggest reducing company or model scope; never publish
a silently truncated company set.

Retain the existing high-water and keyset consistency checks for each
context. Recheck the target generation, identity, scope, schema, membership
and origins across the complete capture. Conflicting observations of shared
values or changed source evidence prevent publication. Explain that bounded
reads are not one database-wide point-in-time transaction. Publish all
required contexts atomically and retain the previous complete version when a
check, read, cancellation or publication fails.

**Exit:** A real-store fixture can select all active companies, freeze the
example in section 1 and other reviewed model datasets through the same
publication contract, then reopen the project. It proves exact observed
memberships, unique model records, scoped observations, protected lineage
and unchanged previous evidence on failed capture.

### Package 3 — Map companies, match identities and review the group

Reuse destination connection, company access and the existing-reference
alias capability. A source-to-destination company mapping is explicit and
independent of the operation context. Suggest only the unique verified match
of the reviewed portable company identifier. Do not copy source numeric IDs
or infer equivalence from a company name alone if the match is ambiguous.
The initial scope requires existing, uniquely matched active companies and
does not create or merge them.

Materialize the exact company context for each destination check. Match
each model using its reviewed identity and company-scope rules. For
Accounts, match codes under the relevant root context and prove uniqueness
there.
Relate the matches back to the protected source origin. Two independent
source accounts must not collapse into one target merely because their
codes or names agree; all matches for one shared source account must agree
on the same target record. A missing scoped code, inconsistent shared identity,
ambiguous result, or incompatible branch-to-root mapping is a named issue.
If two selected source roots map into the same destination root and require
different codes for one shared account, the plan must stop.

Reuse `DestinationMatchingService`, `TransferOrderService`,
`TransferReviewService` and `TransferPreflightService` for the per-context
decisions. Extend the common domain identity and review rules to retain the
group's cross-context evidence. Do not implement a second matching engine in
the presenter. Verify authoritative company domains and existing-reference
matches, including fields that depend on an account. Group dependent
operations in the existing execution dependency ordering; one shared account
creation becomes a prerequisite for its other context operations.

For an existing shared target account, retain memberships outside the
selected scope. The initial release permits reviewed membership additions,
not removal of companies from existing accounts. If a proposed shared-field
change would affect a company outside the authorised group, require the
operator to include and check its scope or keep the destination value. Apply
the same check to branches affected by a root-level code change. New shared
accounts use only explicitly reviewed memberships and codes.
An unavailable membership or root-impact check blocks a change whose effects
cannot be bounded. Do not infer completeness from a restricted recordset.

Show one review item per logical model record. Present its company-specific value
comparisons, included and outside-scope memberships, and proposed destination
record within that item, with the details expanded where a decision is
required. Consolidated totals distinguish logical creates,
updates, unchanged records and company operations from reference-only
companies and blocked rows. Each company and shared operation must have
current preflight evidence before group approval. Approval binds the exact
source, destination generation, company mappings, ordered child reviews,
write scope and ownership decisions. An edited company mapping invalidates
all affected comparisons and the group approval.
One group confirmation produces the required child approval receipts for the
exact reviewed plans under the verified Actor. It must not bypass the
existing approval and preflight guards. For a dependent operation on a new
shared account, bind the approved logical identity and planned dependency.
Resolve it to an actual destination record only from the verified journalled
create receipt, then recheck the dependent operation before transport. An
unexpected difference requires renewed review.

**Exit:** The data manager can resolve a company alias, confirm a unique
match, and review three logical records in the example. The controlled
fixture proves no accidental merge, no duplicate shared account, no
unreviewed membership removal, no wrong-context code, and no approval of
incomplete or conflicting company evidence.

### Package 4 — Execute and reconcile the reviewed operations

Extend the shared transfer execution path instead of introducing an
account-specific writer. Each ordinary child run keeps its verified operation
company. A shared-record operation that requires several enabled companies
must bind an exact approved ordered context, including its primary company
and the specifically authorised destination memberships. If Package 1 proves
this is necessary, admit that context as one explicit run binding for the
shared operation. Do not broaden every child to the API user's available
companies. The source read key remains separate. The destination transfer
key must independently prove its required read and write authority in every
bound context; do not introduce a third credential or substitute the
source key.

Use the native field capability and transport qualified in Package 1. Prefer
a single native account operation that safely creates a shared record with
its admitted memberships and codes. If ordered separate operations are
needed, qualify every intermediate state and its exact recovery before
admitting that write plan. Set company-sensitive values through Odoo's
supported field interface in the bound context. Never write `code_store`
directly or derive writes from the virtual mapping record's numeric ID.

Use `TransferExecutionService`, `ExecutionService`, the existing writer and
journal transitions for writes, and `ReconciliationService` for independent
read-back. Retain deterministic create identities and fresh duplicate checks.
Schedule one owner for each shared record; do not send overlapping writes to
it from different companies. Run writes in a deterministic dependency order
initially, not in parallel across companies.

Before each transport call, recheck the destination generation, principal,
permissions, context, applicable schema, references and planned target
identity. Persist the in-flight attempt and its company context before the
call, and persist the returned or unknown outcome afterward. Close local
database owners before transport. An uncertain write stops conflicting and
dependent operations until exact-context recovery read-back establishes what
Odoo did. Reopening the application must recover the original group, child
plans and journal without contacting the frozen source. A changed destination
generation cannot reuse that approval or journal.

Verify each resulting account's identity, shared fields, exact memberships
within scope, preserved outside-scope values, and actual code in each
affected company context. Verify independently of the write response.
Surface partial or unknown results without claiming group completion.
Retain completed child receipts; an explicitly resumed plan can continue only
after rechecking the unchanged current scope and confirming the outstanding
operations. Do not automatically repeat successful creates. A repeat of a
verified unchanged group proposes zero writes.

**Exit:** On disposable real Odoo 19 and Odoo 20 targets, the initial group
creates the required accounts, verifies every company and preserves shared
membership. A repeat proposes no writes. An interrupted or lost reply during
shared-record creation or a context update is reconciled without a duplicate
account or an incorrect code.

### Package 5 — Qualify the workflow and extend model coverage

Complete the model-neutral browser journey and operating evidence with
multiple model shapes, including the demanding Accounts case. Adding a
model may need a capability or identity rule, never a duplicate workflow.
After implementation and verification, update the
owning user and developer workflow pages, contracts, workflow registry,
code map, applicable BPMN and fictional screenshots together. Keep this plan
as the only current owner of proposed behaviour until then.

The normal-path browser test must prove that all uniquely suggested company
matches can be reviewed and checked together, without per-company saves or
advancement through extra screens. A single-company transfer must not gain
an additional mandatory step. Use fictional data to check the normal and
exception states at the standard 1440 by 1024 viewport and a narrow viewport.
Check that the next task is visible, unique, and usable after save, refresh,
return and recovery. Verify compact status summaries, expandable details,
retained choices and the actual persisted result. A successful response or a
hidden control in the DOM alone does not establish usable navigation.

Qualify additional reviewed models such as journals, tax groups, taxes
and fiscal positions through the same company selection, source evidence,
matching, dependencies and execution engine. Verify each model's actual company fields, keys, field
capabilities, account references and Odoo 19/20 differences. Journals and
taxes must resolve their account references in the correct mapped context.
Do not conclude that a model is supported merely because account transfer
works.

Also retain compatibility with the existing single-company transfer,
saved-data restoration, file authoring and Recipe workflows. Multi-company
saved capture, package export/import, refresh, restore and reusable Recipe
publication require corresponding portable context evidence and independent
qualification. Until those entry points preserve that complete meaning,
reject a multi-company package or reusable rule at their admission boundary
with an actionable instruction. Keep their existing single-company
capabilities. Cross-major transfer, Odoo-source Production, arbitrary business
actions, whole-database migration, and direct property storage remain outside
this plan.

## 6. Implementation owners and regression coverage

The routes remain thin: application/domain services own meaning, validation
and persistence; browser presenters render current facts and recovery.
These are existing owners to extend, not proposed replacement components.

| Area | Current implementation and tests to extend |
| --- | --- |
| Company discovery and authority | [Company selection contract](../../src/impodo/domain/odoo/company.py), [company access composition](../../src/impodo/web/composition/odoo_company.py), [JSON-2 connector](../../src/impodo/adapters/odoo/connectors.py), [context identity tests](../../tests/integration/odoo/test_company_context_identity.py) and [company transport tests](../../tests/integration/odoo/test_company_transport.py). |
| Source selection, capture, and publication | [Source routes](../../src/impodo/web/routers/sources.py), [capture planner](../../src/impodo/domain/odoo_source_capture.py), [selection contract](../../src/impodo/domain/odoo_capture.py), [capture service](../../src/impodo/application/odoo_source_capture_service.py), [source publication](../../src/impodo/application/odoo_capture_publication_service.py), [capture integration tests](../../tests/integration/odoo/test_source_capture.py) and [relationship review browser tests](../../tests/integration/web/test_odoo_relationship_review.py). |
| Source ownership and run authority | [Data version source service](../../src/impodo/application/workspace_data_version_source_service.py), [run model](../../src/impodo/domain/run/models.py), [run target setup](../../src/impodo/domain/run/setup.py) and [workspace access](../../src/impodo/application/workspace/access.py). Extend verified lineage and optimistic revision tests for the group and child operations. |
| Matching, references and review | [Destination matching](../../src/impodo/application/destination_matching_service.py), [reference keys](../../src/impodo/domain/workspace/reference_keys.py), [transfer order](../../src/impodo/application/transfer_order_service.py), [review](../../src/impodo/application/transfer_review_service.py), [preflight](../../src/impodo/application/transfer_preflight_service.py), [destination company routes](../../src/impodo/web/routers/transfer_destination.py), [alias route tests](../../tests/integration/web/test_destination_identity_alias_routes.py) and [scoped transfer tests](../../tests/integration/web/test_scoped_transfer_load.py). |
| Write, journal and read-back | [Transfer execution](../../src/impodo/application/transfer_execution_service.py), [execution service](../../src/impodo/application/workspace/execution/service.py), [journal](../../src/impodo/application/workspace/execution/journal.py), [reconciliation](../../src/impodo/application/workspace/execution/reconciliation.py), [editable scalar load/read-back tests](../../tests/integration/odoo/test_editable_scalar_load_readback.py) and [transfer load tests](../../tests/integration/web/test_transfer_load_routes.py). |
| Shared functionality | [Saved-data service](../../src/impodo/application/odoo_saved_data_service.py), [saved restore tests](../../tests/integration/web/test_saved_odoo_restore_flow.py) and [account company supporting tests](../../tests/integration/web/test_account_company_supporting.py). Retain both supported storage routes and the existing authoring and Recipe behaviour. |

Add focused domain, application, persisted-store and browser regressions for
new contracts in the owning suites. Cover the following cases with explicit
expected results, not only a successful HTTP response.

| Case | Required result |
| --- | --- |
| All active or selected companies | Only accessible active companies enter the chosen population. Denied, archived, duplicate, changed or excluded company evidence cannot silently enter it. |
| Shared account across independent roots | One destination account, the correct reviewed memberships and the different root-specific codes. |
| Parent and branch | Visibility is proved in the relevant contexts. A common root has one account code; conflicting root mappings or an unreviewed branch impact block the change. |
| Equal code in different companies | Distinct source records remain distinct; duplicate candidates within a context block rather than selecting the first. |
| Missing or ambiguous company | The affected mapping is named; no company is created, collapsed or inferred from source IDs. Correct and save it, then recheck without losing other mappings. |
| Unchanged, absent or conflicting scoped observation | Each state stays distinct. An unavailable value does not become a blank, and a blank does not prove no target record exists. |
| Existing shared target outside scope | Preserve outside-scope memberships and values; block an unreviewed shared-field or root-code change that would affect them. |
| Incomplete or stale capture | No partial Data version becomes current; unchanged previous source evidence survives refresh, cancellation and restart. |
| Stale destination or changed authority | Reopen and confirm only the current company mapping and context; a stale approval, credential, generation, schema or membership cannot enqueue a write. |
| Uncertain transport, interruption or failed operation | Preserve exact operation receipts and context. Recover by read-back; block conflicting work, resume only known outstanding operations, and verify no duplicate create. |
| Repeat and one-company regression | An unchanged verified group proposes zero writes. A singleton preserves the existing business result and accepted limits. |
| Model extension | Repeat with a second company-owned model and its account references. The general policy must not depend on a special case for the fixture's labels. |

Test Odoo 19 to 19 and Odoo 20 to 20 independently, including local-to-local,
local-to-remote, remote-to-local and remote-to-remote source and destination
paths as applicable. Cover controlled transports and real disposable servers
separately. Include a same-major Enterprise configuration where the field
extensions are used. Run affected file authoring, Recipe application and
saved-data paths when a shared component changes. A mock of the native account
inverse cannot establish live ORM behaviour.

## 7. Performance, security and delivery gates

Follow the [bounded local operation standard](35-reduce-local-database-opens.md)
and the [server fact ownership contract](../architecture/server-fact-ownership.md).
Use grouped source reads, deterministic bounded company-context batches, and
one bulk repository read for each relevant evidence set. Avoid reading every
model or company for every account. Do not add a physical database open per
record, field or company-context observation. Measure work for ordinary
review, rejected commands, publication and recovery as well as successful
requests. Keep local database scopes synchronous and close all owners before
remote I/O or background dispatch.

Establish a controlled baseline using one fixed workload in macOS and Windows.
Vary company count, account count, overlap of shared accounts, branch depth,
width of code observations, linked records and blocked decisions. Count
unique business records separately from scanned records and planned
operations. Record wall time and CPU, sampled memory, physical DuckDB opens,
schema checks, SQL statements, retries, artifact reads and hashes, and remote
request counts. Separate admission, source discovery, per-context lookup,
capture, matching, before-call journals, transport, after-call journals,
verification and recovery. Measure group coordination overhead against the
same one-company workload. Use evidence-based ceilings for complete local
GETs, POSTs and workers. Never infer Windows performance from macOS timings
or a simulated platform test.

Respect source read-only access, the separate destination transfer credential,
project and Data version authorization, target-generation checks, durable
before/after receipts, deterministic identities and existing limits. Routine
diagnostics report bounded counts, phase timings and coverage without
company names, business values, credentials, database paths or source IDs.

Deliver each package only after its exit condition and focused tests pass.
Run the pinned Python quality command and complete repository gate on the
fixed candidate. Real Odoo 19 and 20 acceptance and the applicable portable,
Windows and Linux server evidence remain required for release qualification.
Report failures and omitted checks explicitly. Hosted workflows remain manual;
do not trigger them or perform live customer writes without separate approval.

## Completion criterion

The first release is complete when a data manager can select all accessible
non-archived source companies, map them to existing destination companies,
capture and review the selected models once, confirm one group, and
independently verify all real resulting records, memberships and scoped
values on both supported Odoo majors. Qualify the Chart of Accounts and
another model through that same workflow rather than a separate engine. Shared accounts remain shared, separate
accounts remain separate, and retry after interruption does not duplicate or
misassign an account. If any selected company or shared operation lacks
complete evidence, Impodo must explain the blocker and retain the completed
work instead of reporting a successful group.
