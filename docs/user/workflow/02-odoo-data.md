---
audience: user
stage: odoo
status: current
---

# Odoo data

## Goal

Choose the top-level Odoo 19 or final Odoo 20 business records needed by the
current data project version. Let Impodo expose their direct supporting
relationships, preview how linked values will be kept, then confirm how it can
identify one destination record.

## Before you start

The current data-version target must be configured. A file-source data version
also needs frozen source tables. Know the top-level business records that the
migration should create or update and agree stable business keys with the
functional owner. You do not need to know Odoo's supporting record types in
advance.

For a file source, **Odoo access** is a separate setup page in the sidebar.
You can check the destination there while finishing Source data, or open it
when this stage asks for access. After the connection check, Stage 2 is where
you choose Odoo record types and inspect their fields. If you opened Odoo
access from **Separate combined information**, Impodo returns to that Source
data choice after it loads the record types.

Impodo supports Odoo 19 and final Odoo 20 workflows. For either supported
major, you can check the connection, capture the live schema, freeze a bounded
Odoo source, read matching values, and continue to same-major loading and
recovery. File-source Authoring can publish reusable Recipes and continue
through qualified-plan Production rollout. Saved Odoo data preserves captured
Odoo records for repeated restoration. If the server
reports an unknown, prerelease, SaaS, later-minor, or conflicting version,
resolve that connection check before capturing details.
A Recipe applies only to its authored Odoo major version, and an Odoo source
and destination must use the same major version.

When you connect a Remote Odoo target, enter the API key that Impodo should
use for checking. You can keep it for checking only, or select **Use this key
for checking and loading** when the same Odoo account is approved to write.
Impodo keeps the checking and loading access separately even when they use the
same secret. Production continues to require a separate limited write key.

Stage 2 and **Download and freeze** show whether the **Source key** or
**Checking key** is saved for the session or on this computer. Password boxes
stay empty when you return. Leave a replacement box empty to keep the saved
key. An Odoo-to-Odoo transfer uses a separate destination key, which you enter
when connecting the destination.

## Steps in Impodo

### Continue to company-specific matching

Choose the record types here after checking the connection. At the top of
Stage 3, **Match data**, choose the [company for this load](03-match-data.md#choose-the-company-for-this-load).
Impodo checks company-specific defaults after that choice, so the checking
user's default company does not silently choose those values for you.

### Choose record types and supporting data

When creating rules for a file-source migration, **Odoo data** has three
substeps in the sidebar. Open a substep to review or change its choices.

| Substep | What to do |
| --- | --- |
| **Choose records** | Select **Show available Odoo data**, choose the business record types, then select **Save record types**. Impodo loads their fields and opens the related-value review. |
| **Related values** | Choose a source for each required relationship, then select **Save choices**. Open **Supporting data Impodo found** for the relationship preview. Select **Continue to matching rules** when ready. |
| **Matching rules** | Review each record type's suggested rule and available fields. Correct any **Needs attention** item, then confirm the complete set once to continue to **Match data**. |

**Choose records** highlights the current next action in red. Changing your
selection highlights **Save record types**; restoring it highlights
**Continue to related values**. A required retry or confirmation of changed
Odoo details takes priority. Optional refreshes keep their blue outline.

![Choose records shows saved Contact selections, a blue Save record types button, and the red Continue to related values action.](../../images/user/08e-odoo-record-choices.png)

Switching substeps keeps your unsaved entries in the open page. Use the save
and confirmation buttons to keep your decisions. A substep becomes
**Complete** when its saved choices satisfy the existing checks.

For an Odoo source, open **Odoo source data**, choose the record types, and
select **Save record types**. Continue to **Source data** for the bounded
relationship and field plans. Recipe runs keep their saved requirements and
the existing Odoo check.

If you return and save the same main record types, Impodo keeps the linked
records, captured fields, and saved plans. Changing the main selection starts
a new review of the affected data.

For an Odoo source, Impodo gives main records and profiled full-transfer
children their eligible business values. Existing-only support receives its
identity, while a minimum-create link receives identity and required values.
Open **Edit saved capture plans** only to change that protected field surface,
add a root filter, or change **Records per Odoo request** under **Advanced
capture options**. New plans leave **Created on** unticked; you can include it
deliberately when you need the original creation date in the backup. Request
size changes batching, not membership. Numeric Odoo record identifiers and modification
timestamps remain protected provenance and are not selectable source values.

The Odoo supporting-data review uses direct relationships in the captured live
schema. It keeps automatically reached support separate from the main record
types selected by the data manager. Depending on relationship direction and a
versioned profile, it may retain a linked value with minimum-create evidence,
transfer reached business records in full, require an existing destination
match, or leave an unrelated collection out. Stage 3, **Match data**, proves
which source links are populated and applies the currently published outcome.
If a later Source data rebuild cannot finish an Odoo read, these selected main
record types remain available in the same project for another attempt.

**Keep linked value** first reuses a matching destination record. When no match
exists, Impodo prepares only the portable identity and required values needed
to create the related record; it does not follow the rest of that record's
relationship graph. **Use existing destination records only** protects
destination setup such as Company: a missing match stops the load instead of
creating or updating that setup. Exact standard-profile relationships may
already recommend moving the reached related records as migration data. That
recommendation is visible and can be changed under **Advanced**; custom
required collections and incompatible policies remain named exceptions with
no preselected answer.

![Impodo previewing Keep linked value for direct Product relationships.](../../images/user/08c-odoo-supporting-data.png)

### Review support for accepted file data

For a file-source migration, choose how each required relationship will be
supplied under **Related values**, then select **Save choices**. For example,
Contacts can reuse existing Odoo Countries without putting Countries into the
migration's write scope. Opening or saving this review does not contact Odoo.

**Save choices** turns red when required choices or edits need saving. After
saving, **Continue to matching rules** becomes red. Restoring your saved
choices restores that continuation. Optional checks keep their blue outline.

![Related values shows saved Country reuse, optional choices collapsed, blue supporting actions, and the red Continue to matching rules button.](../../images/user/08f-odoo-related-values.png)

You can choose **Reuse existing Odoo records**, **Use the checked Odoo default**,
or **Handled by Odoo** when the captured field supports that choice. You can
leave an optional relationship empty. To use incoming related records, first
select and save their business record type, load its Odoo details, and then
choose **Use an accepted incoming table** with its accepted table name. Saving
supporting choices never adds another record type to the write scope.

Optional collections such as Contact Activities, Invoices, and Sales Orders
can remain unused. Their presence in Odoo does not require incoming tables.
If you map incoming child records to their parent, Impodo still checks that
relationship and rejects a conflicting choice to leave it empty.

For **Product · Products**, choose **Handled by Odoo** when Impodo recognizes
the standard Product variant relationship. Odoo creates those variants when
it creates the Product, so you do not need a separate incoming variants table.
Keep **Product · Product Category** connected to your category hierarchy table
when those categories are incoming data. Then select **Save choices**.

After saving reuse choices, **Check existing Odoo values** explicitly
reads their reviewed matching and display fields. Several relationships that
use the same matching rule share one grouped read. The check cannot change
Odoo records and does not prove that every source value resolves. Save the
corresponding field or relationship rule in **Match data**, where Impodo checks
the actual mapped values.

For ledger accounts, choose **Reuse existing Odoo records** for **Account ·
Companies**, then select **Save choices** and **Check existing Odoo values**.
Impodo checks accessible company names without adding Companies to the records
you will import. If two companies have the same name, that name remains
ambiguous. In **Match data**, choose **The same existing Odoo record for every
row** on Companies to select one existing company for all accounts. You can
also connect company names supplied by your source or prepared table. Choosing **Company
for this load** sets the operating context; it does not fill this list.

If the accepted data, prepared table rules, selected business scope, Odoo
details, or captured read access changes, review and save your supporting choices
again. If you saved no choices and no required relationship needs a decision,
an older empty review does not block **Match data**. Impodo checks the current
required relationships before allowing you to continue.
Impodo preserves your accepted data and matching rules. It blocks
confirmation until the required supporting choices are current.

### Choose how existing records are found

Open **Matching rules** and select a record type to inspect its rule and
available fields. Confirmation saves the complete set of rules.

Select the question mark beside **Tell Impodo how to find existing records**
to open this explanation while keeping your matching choices available in
Impodo.

The matching-rule summary separates **Suggested**, **Confirmed**, **Changed**,
and **Needs attention** record types. When every card has a proposed or saved
rule, select **Confirm suggested matching rules and continue** in the footer.
The suggested values are already in the form; you do not need to select a
suggestion on every card. This single red action confirms the complete set
and opens Match data.

![One red footer action confirms the suggested matching rules and continues to Match data.](../../images/user/08d-odoo-matching-next-action.png)

After confirmation, **Continue to match data** is red. Editing a saved rule
highlights **Confirm matching rules and continue**. Restoring every edited
rule to its saved values highlights **Continue to match data** again.

![Three restored matching rules show Rule confirmed, with Continue to match data as the single red action.](../../images/user/08g-odoo-matching-restored.png)

For a child record, **Within** can identify the owning parent. For example,
Impodo proposes:

- **Sequence**, within **Parent BoM**, for a Bill of Material Line; and
- **Operation**, within **Bill of Material**, for a Work Center Usage.

Under **Within (optional)**, select **Choose fields** and tick each field that
limits the match. Use the search box to find a field. You can
select several fields. For example, choose **Parent Location** and **Company**
when a location name can repeat under different parents or in different
companies. The selected labels remain visible when you close the list. Select
a label's remove button to remove that field, or **Clear** to remove all scope
fields. When the rule is ready, select
**Confirm matching rules and continue**.

This parent scope means that the child value needs to identify one line only
inside that parent. It does not use either record's numeric Odoo ID. A component
can legitimately appear more than once in one BoM, so **Component within Parent
BoM** remains an advanced override rather than the default. Use **Change
suggested rule** when the functional owner has approved a different identity.

If you change a suggestion, Impodo keeps the changed values in the form when
another card needs correction. After confirmation and reopening, the reviewed
override remains the matching rule instead of being replaced by the original
suggestion.

Impodo leaves a record type as **Needs attention** when Odoo exposes several
possible unique rules or no reviewed rule. It does not guess from a field name
or translated label. A convention warning also remains visible because Prepare
data and Final review must still prove that the actual values are populated and
unique.

Under **Choose records**, **Check for Odoo changes** reads the same selected
record types again. If their technical Odoo details are unchanged, Impodo
records the successful check and keeps the current mapping and later review
work. A new check time or translated display label does not replace that work.

If Odoo fields, types, requirements, selections, relationships, constraints,
target identity, or selected scope changed, **Odoo data** becomes **Needs
attention**. Impodo shows the detected differences but keeps the current
evidence in place. Review the differences, then select **Use updated Odoo
details** only when the new target definition is correct. That confirmation
replaces the schema and retires dependent work that described the previous
definition.

Use portable values such as customer reference, internal product reference,
country code, or BoM reference. Do not choose an Odoo numeric database ID as a
portable business key.

A reviewed standard reference, such as Country matched by its version-specific
country code, can remain outside the top-level migration scope. Impodo may read
only the bounded identity and required values needed for matching and Final
review. That minimum relationship evidence does not turn the whole supporting
record type into full migration data.

Bills of Materials and their lines use `product_uom_id` in Odoo 19 and
`uom_id` in Odoo 20. The examined standard builds of both versions also use
reference units to define conversion ratios. Impodo shows the fields from
your connected database. If your units use a reference unit instead of a
category, choose and review a matching rule that identifies those units
uniquely in your destination.

## How Recipes reuse this work

The saved Recipe keeps the portable Odoo target contract: required models,
fields, selection codes, relationships, and matching meaning. It does not keep
the server address, database, API key, live schema snapshot, or numeric Odoo
record IDs.

Each later data version must connect its own target, use a fresh read-only key,
and capture current Odoo details. Applying Recipes to later data versions uses
fresh work areas and target evidence. Saving a Recipe never copies the
current target evidence.

A Recipe also keeps your reviewed supporting choices. For example, a BoM can
use Products from the next accepted delivery while those Products reuse
existing Odoo categories. Impodo binds incoming choices to the new tables and
checks that the Recipe's relationship rules still agree. A conflict stops for
review instead of changing your decision automatically.

If you change a supporting choice, return to **Match data** and check the
corresponding rule again. Saving the same choices again keeps their dependent
checks. Older Recipes continue to use their existing saved relationship rules.

## Preserve clean Odoo data between test resets

To preserve clean records in an Odoo-source project, open **Project actions**
and select **Set up saved Odoo data**. Its **Capture configuration** reuses the source
models, fields, filters and related-data choices reviewed here. **Saved data**
then keeps dated versions of those records. **Update saved data** captures the
complete configured scope; **Restore all** checks and restores a selected
version into the chosen same-major destination.

For an accepted multi-company capture, the saved-data page can retain that
group, compare complete adjacent versions, and download an encrypted group
package. **Capture a fresh version** opens a new source review; save only a
complete accepted successor. Earlier versions stay unchanged. When importing
an encrypted group package, choose **Multi-company package**. The receiving
Project owns the accepted historical data; it does not inherit the old
source key or a destination approval. Group archive restoration remains
separate from the ordinary **Restore all** action.

Restoration can use a retained version without contacting the original source.
For source-company choices, field policies, schema differences, protected
downloads and importing on another installation, follow
[Save clean Odoo data and restore it after a reset](../guides/saved-odoo-data.md).

## What to check

- The model is the intended Odoo record type, including custom models when
  applicable.
- Required fields and selection choices reflect the connected database.
- For a file source, each business key is expected to find zero or one record,
  never several.
- For a parent-owned child, the matching field is unique within the chosen
  parent scope. Repeated components, operations, or line numbers are reviewed
  before confirming the rule.
- An ordinary populated link can reuse one destination match or create only the
  minimum related record when no match exists.
- Destination-owned setup such as Company uses an approved existing destination
  record and is not created or updated by the relationship default.
- A related record type does not enter the top-level transfer merely because
  another record links to it.
- The scope contains no unrelated business areas.

## What Complete means

For a file source, every selected writable record type has one confirmed rule.
Every required direct relationship has an available, safe default for later
matching: keep the linked value, use existing destination setup, or let Odoo
manage it. The selected schema and complete business-key governance are saved
together and **Match data** becomes available. For an Odoo source, the eligible
schema is captured and you next define and freeze the bounded source-record
selection.

## What changes and what does not

This stage reads and stores target metadata for this data version. It does not
create or update Odoo records, save a Recipe version, or reuse a Test
credential in Production. Saving a key for later loading does not authorize a
load; Stage 6 verifies its exact write access and requires explicit
confirmation. Confirming a business key does not prove that every current
value is unique; the later comparison checks current target evidence.

## Needs attention

If your Odoo choices were saved but their details could not load, select
**Try loading details again**. When the saved record-type list needs fresh
access verification, Impodo refreshes it once and retries your saved choices.
You do not need to select those choices again or start a new project. If the
check finds changed details or access, review the result before selecting
**Use updated Odoo details**.

If access changes again during that retry, Impodo stops and keeps the current
details. Check the read user and company access before retrying.

If **Migration issues** says that required related Odoo data is unavailable,
use **Review available Odoo data**. The issue names the affected business
record and field, the correction owner, what remains saved, and the required
recheck. Refresh the available Odoo record types or correct the read user's
access, then load the selected Odoo details again. Impodo preserves the
accepted source data and the selected top-level business records.

Do not continue when the wrong database, model, inherited field, or business
key is shown. Refresh the available record types or select **Check for Odoo
changes**. When Impodo finds a change, review it before selecting **Use updated
Odoo details**. If access is unavailable, resolve the Odoo plan, credentials,
or permissions instead of guessing field definitions.

## What makes this work stale

Checking unchanged Odoo details does not make later work stale. Confirming a
changed model scope, field definition, or business key invalidates dependent
mapping and review evidence in this data version. Recheck the next stages
against the new captured schema. A target change does not rewrite an already
saved Recipe version.

## Next stage

For a file source, continue to [Match data](03-match-data.md). For an Odoo
source, return to [Source data](01-source-data.md) and freeze the selected
records before matching.

## Related documentation

- [Save clean Odoo data and restore it after a reset](../guides/saved-odoo-data.md)
- [Connect to Odoo on this computer](../guides/local-odoo.md)
- [Developer implementation: Odoo data](../../developer/workflow/02-odoo-data.md)
