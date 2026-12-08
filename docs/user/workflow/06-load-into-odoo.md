---
audience: user
stage: load
status: current
---

# Load into Odoo

## Goal

Explicitly load the exact reviewed plan for the current data version into its
approved Odoo 19 or final Odoo 20 target, then verify the recorded outcome.

Impodo currently has two paths at this stage. A prepared-data workspace can
continue through the existing load and verification steps. An Odoo-to-Odoo
workspace can continue from its read-only destination preflight through a
separate preparation, explicit load confirmation, and destination read-back.

## Odoo-to-Odoo transfer

Use this path when the current data version was downloaded from one supported
Odoo database and will be loaded into a different database of the same major:
19 to 19 or 20 to 20. The source key can only read the source. The destination
transfer key belongs only to the destination. Impodo does not ask for a third
key. Cross-major transfers remain blocked.

### 1. Connect the destination

1. After **Download and freeze** is complete, select **Connect destination
   Odoo**.
2. Enter the destination address, database, and destination transfer key.
3. Select **Check and save destination**.
4. Confirm that the page names the correct database and shows **Connection
   complete**.
5. Continue to **Match destination data**. There, select **Choose Odoo company**,
   choose the destination company and select **Use this company**. Check and
   save the destination again under that company, then return to matching.
   The destination key must have access to the company. The source keeps its
   own frozen context; its company number is not copied into the destination.

This check is read-only. It does not create or change an Odoo record.

The [company selection guide](03-match-data.md#choose-the-company-for-this-load)
explains shared records, parent-company links and the difference between the
import company and a record's mapped Company field. Confirm the company
before checking destination matches. A frozen source captures one current
company context; it does not prove every company's property values were
downloaded.

![A fictional Odoo-to-Odoo project after the destination connection has been checked, with Match destination data as the next action.](../../images/user/19-destination-connection.png)

### 2. Match the frozen records

1. Select **Match destination data**.
2. Under **Rows to use**, keep **Use every row** or choose **Use only rows that
   match** and enter the conditions for this transfer.
3. For each record type, choose the stable business field that identifies the
   same record in both databases. Add another field only when the first field
   can repeat. When the complete identifier repeats under different parents
   or companies, choose the captured relationship under **Match within**.
4. Select **Check destination matches**.
   If the check fails, Impodo keeps the identifiers, handling choices, and row
   rules you submitted so you can correct them and check again. The failed
   check does not replace saved matching evidence or change Odoo records.
5. Review **Rows checked**, **Included**, **Excluded by rule**, and **Could not
   be checked**, followed by the **Reuse**, **Create**, and **Identity issues**
   totals.
6. Select **Review rows** to inspect the decisions. If the rule excludes any
   rows, select **Confirm N rows to use** for the exact checked result.
7. Complete every other item marked **Needs decision**.

For example, a fictional source contains Alice and Bob. Choosing **name**,
**is exactly**, `Alice`, and **Text** includes Alice and excludes Bob. You can
combine up to eight conditions with **all** or **any**. This keeps the accepted
Data version unchanged.

![The transfer row builder uses an exact text condition to include Alice from a fictional frozen Odoo source.](../../images/user/13a-transfer-row-rule.png)

The check accounts for every original row. A rule that includes no records,
or a value that cannot be checked as the selected type, blocks the transfer.
Changing the rule requires another check and confirmation before transfer
review and loading can continue.

![The checked transfer accounts for two original rows, one included row, one exclusion, and no unreadable values, with explicit confirmation.](../../images/user/13b-transfer-row-counts.png)

**Review rows** shows up to 100 decisions per page. Filter by source table and
decision to inspect the relevant source values. Filtering never changes which
records will be transferred.

![The protected transfer review shows Bob as the excluded second source row.](../../images/user/13c-transfer-row-review.png)

Rules and **Put this source record aside** remain separate choices. An included
record that still needs an excluded related record remains blocked; Impodo
does not silently drop its relationship or the included record.

Use a business reference, code, or another stable value. Do not use a numeric
Odoo record ID. For standard Odoo records, Impodo may recommend or require a
matching rule appropriate to the connected Odoo version and fields. For
example, two Product Categories with the same name under different parents
must remain distinct. The matching rules also work with custom record types
when their selected fields establish the same kind of identity.

For each record type, choose its **Destination handling** in Stage 4:

- **Use only to match related destination records** is for destination-owned
  setup such as **Company**. Impodo checks only the setup
  records referenced by data that will be transferred. It ignores other
  captured setup records and never creates or updates this record type. A
  referenced record that has no unique destination match remains a blocker.
- **Reuse existing destination records only** checks every captured source
  identity and stops when any one of them has no unique destination match.
- **Keep linked value** is fixed by the
  Stage 2 related-data choice. Impodo reuses an exact match unchanged. If none
  exists, it prepares only the identity and required values needed to create
  the linked record; it does not copy optional fields from that model.
- **Transfer missing records using selected fields** reuses existing matches
  and allows missing records to be created after review.

Some Odoo identities are unique only inside another linked record—for example,
a unit name within its unit category or an operation name within its Bill of
Materials. Choose that direct relationship under **Match within**. For example,
an operation called `Cut` under `Assembly A` remains separate from `Cut` under
`Assembly B`. The captured source must include the parent record type and its
own stable matching fields. Each referenced parent must either match exactly
one destination record or be qualified for creation under its own reviewed
policy. An ordinary transfer can create a missing direct parent first when
parent and child use verified, writable, stored single-field identifiers.
The parent must have a text or Selection identifier and cannot itself be
scoped within another record. Other missing-parent cases require a separate
transfer before checking the children.

For a direct link to another record type, this choice supports a parent or
company whose record
has its own standalone identifier. A blank link, ambiguous parent, missing
parent without a qualified create policy, or parent that itself needs a
matching scope stops the check. Another
transferred record cannot yet refer to a record type matched this way. In an
ordinary Odoo transfer, a single stored integer such as a Bill of Materials
line's sequence number can be the identifier if its reviewed direct parent
already matches or qualifies for creation first. A number is not an identity
by itself across all records.
Use no additional identifier fields for this integer choice. If the number
occurs twice under the same parent, correct the matching identity before
continuing. This capability is not available in saved restore or grouped
company transfers. Repeated text identifiers within the same parent still need
another stable matching field.
Leave **All records** selected only when the complete identifier is unique
across that record type.

For a hierarchy within one record type, choose its parent relationship under
**Match within**. Impodo keeps all captured records and ancestors. An optional
**Additional hierarchy scope** may be explicitly blank for every hierarchy
record or populated for every record in a custom hierarchy. For a populated
scope, include its linked record type with an unscoped matching identifier
and an existing-only destination policy. Every external reference must match
exactly one destination record; do not map it to different destination values.
For example, two regions can have identical ancestor names and identifiers
without their hierarchies being merged. This is an existing-only hierarchy
capability, not a create-missing capability. Impodo still requires Odoo 20
shared Product Categories to have no company assignment.

Under **Hierarchy policy**, choose:

- **Reuse existing destination records only** if every record already exists
  and must remain unchanged.
- **Reuse existing; create missing hierarchy records** to prepare missing
  records while keeping existing matches unchanged. For example, if `Europe`
  and its child `Belgium` are missing, Impodo prepares the minimum identity and
  required values for `Europe` first, then `Belgium`, then any records linked
  to them. Review any required values before approving the transfer.
- **Update existing hierarchy values only** to change the selected writable
  stored values of existing records. Every captured record must match exactly
  once. Select other fields besides the identifiers. Impodo keeps record
  identities, parent links and other relationships unchanged. If a record is
  missing, choose a separate create-missing transfer first, where supported.
  Populated additional hierarchy scopes do not yet support creating records.
- **Update existing values; create missing hierarchy records** to do both in
  one transfer. For example, Impodo can update the selected description of
  existing `Europe` without changing its name or parent, then create missing
  `Belgium` with its parent and required values. Existing relationships stay
  unchanged; any additional hierarchy scope must be blank on every record.

Ambiguous identities stop matching. Odoo 19's standard Product Category uses
the qualified stored complete path. These recursive hierarchy choices apply
to an ordinary transfer, not a saved-data restore.

For records matched within a parent, **Put this source record aside** is not
available for identity issues. Correct the identifier or parent choice and
recapture changed source data when needed. **Rows to use** remains available
for direct scopes when you deliberately want to restrict the transfer population;
keep every captured row for a recursive hierarchy.

Choosing **Match within** a Company does not map that source company to a
differently identified destination company. The company must be found using
its own selected matching fields or the explicit destination-value mapping
below. The company chosen for the load controls the operation context separately.

When a linked record already exists under a different name or code, use
**Use different destination values**. For example, a saved link to `Company A`
can explicitly use existing `Company B` in the destination.

1. For that reference record type, choose **Use only to match related
   destination records** or **Reuse existing destination records only**.
2. Select one matching field, or two or three stored, searchable text or
   selection fields that together identify the record. Leave **Match within**
   at **All records**. Check the destination matches to reveal the mapping
   inputs for the selected fields.
3. Expand **Use different destination values**. Enter the captured identifier
   under **Source value** and the exact existing identifier under
   **Destination value**. For a composite identifier, enter every source and
   destination component in its own labelled input.
4. Select **Check destination matches** to validate and save the choice.

The destination value must identify exactly one accessible existing record.
The source value must belong to the included source records. Distinct source
records cannot be combined into one destination record. Impodo uses the
destination value for matching and links; it preserves the captured source and
does not rename, create or update the reference record. An aliased existing
parent can also supply the **Match within** scope for its children.

Clear all the inputs for a mapping and check again to remove it. Another blank
mapping appears after a successful check when you need one. Before changing
the matching field order, clear the previous mappings and check the new fields. If **Review the
saved reference mappings** appears because the saved choices cannot be opened,
review the replacement values and explicitly confirm their replacement. Blank
replacement values clear the saved mappings.

For a BOM transfer, choose **Use only to match related destination records**
for **Company**. The frozen Company rows then remain lookup evidence for the
BOM relationship; they are not company records to load into the destination.
BOM Lines and BOM Operations are transferred records, so keep **Transfer
missing records using selected fields** for them. Work Centers are context-dependent: use
existing-only handling when they are destination setup, or choose related
record transfer when the migration must bring their selected configuration and
schedule values.

The results distinguish three types of field handling:

- **Put aside for this transfer** is your decision not to write that captured
  field.
- **Managed by destination Odoo** means that Odoo rebuilds the field. Impodo
  excludes it from writes and verification automatically; you do not need to
  decide what to do with it.
- **Complete values for new records** asks you to confirm a value that is
  needed only when a new destination record will be created.

![The current destination-matching result separates reuse and create totals from a field that destination Odoo manages automatically.](../../images/user/20-destination-matching.png)

If an identity is blank or repeated, choose another stable identifier, correct
and recapture the source, or select **Put this source record aside**. Putting a
record aside excludes that whole record from this transfer. Putting a field
aside excludes only that field from writes. Neither action changes source
Odoo or the frozen evidence.

### 3. Review the order and exact transfer

1. In Stage 5, open **Transfer order** and select **Validate transfer order**.
2. Confirm that supporting records appear before records that use them.
3. Open **Transfer contents**.

**Reviewed destination values** lists how many reference mappings each record
type uses. Select **Review destination value mappings** to inspect or change
them in destination matching. Stage 5 shows counts rather than the mapped
business values. Changed mappings require fresh checks and transfer approval.

A **wave** is one group of record types that Impodo can load together. Impodo
calculates the waves from the saved relationships; you do not arrange them by
hand.

Stage 5 keeps **Use only to match related destination records** fixed for
destination-owned setup such as Company. Review the referenced and ignored
record counts. You cannot enable creates or updates for those record types
here. It also keeps **Keep linked value** fixed to **Reuse existing, create
missing**: existing matches remain unchanged and only the minimum reviewed
fields may be written for a missing record. Stage 5 also keeps
**Update existing hierarchy values only** fixed: review the selected scalar
fields, with no creates or relationship changes for that record type. When
you chose **Update existing values; create missing hierarchy records**, the
review fixes that policy too. Only missing records receive identity and
required relationship values; existing records receive only selected scalar
changes outside their identities.

For each other transferable record type, choose one policy:

- **Reuse existing, create missing** reuses a unique match and creates only a
  missing record.
- **Reuse existing only** stops the transfer when a record is missing.
- **Update existing, create missing** permits the reviewed fields on existing
  matches to change and creates missing records.

Select **Build review package**. Check the source count, reuse count,
create count, fields to write, fields and records put aside, create-only
values, and load order. Select **Continue to approval** to open **Approve
transfer**. Add an optional approval note, select the approval checkbox, and
then select **Approve exact transfer package**. Opening these pages does not
build or approve a package; the explicit actions retain those decisions.

### 4. Run the final read-only check, then load once

1. In Stage 6, select **Run read-only preflight**.
2. Confirm the destination database and compare the current reuse, create,
   field, and relationship totals with the approved package.
3. Continue only when the page shows **Preflight passed**.

![The current destination preflight names the database and makes clear that the check cannot write to Odoo.](../../images/user/23-transfer-preflight.png)

The safety notice calls this check **8A**. For you, it is the read-only
preflight at the start of Stage 6.

4. Select **Prepare exact destination load**, then **Prepare exact load
   confirmation**. This performs one last read and still cannot write.
5. On **Confirm and load**, check the database, record totals, relationship
   fields, and wave order. If every record is reused, Impodo offers no load
   action because no write is needed.
6. Select **Load ... into destination Odoo** once. This is the first action in
   this path that can write.
7. Wait for **Verify result**. A transfer is complete only when Impodo reads
   the destination back and verifies the result.

If the destination changed after approval, Impodo stops before loading. Return
to **Match destination data**, rebuild and approve the transfer package, then
run preflight again. If a write was interrupted, do not start a second load.
Use **Assess and resume interrupted transfer** or **Verify what happened in
Odoo**, whichever the saved outcome page offers.

If Impodo reports that a saved destination check or transfer review uses a
retired format, return to **Match destination data** and check the destination
again. Rebuild and approve the transfer review before running preflight. The
captured source remains unchanged. **Refresh the destination review before
loading** points to the next required step. If loading already started, inspect
the saved outcome first; the retired approval cannot authorize another load or
resume an interrupted write.

### Transfer several companies

After reviewing the source record types and related data, open **Source
companies**. Select at least two accessible companies and choose **Download
and freeze selected companies**. Impodo preserves one capture and the
reviewed company-specific observations; it does not write to the source.

Open the group destination and **Check and save destination**. Match each
source company to one existing destination company, then check all destination
records using the reviewed business identities. Continue with **Prepare group
review**, **Check group before approval**, and the explicit group approval.
Only the supported checked updates can be loaded. If the original load
started but its response was interrupted, choose **Verify original load**
instead of submitting the load again.

The currently qualified controlled group write path is a test transfer of
existing records and supported scalar values, including a qualified direct
parent identity with verified direct company assignment. Shared creation,
membership or scoped relationship changes requiring unavailable evidence
remain blocked. This is not a complete Chart of Accounts backup or a
qualification of all live Odoo configurations.

## Before you start

For a prepared file-source load, the saved business expectations must agree
with the proposed creates, updates, fields, and relationships. For example,
an expectation of zero new Products blocks a comparison that would create
Products. Confirming individual records or setting aside groups does not
approve that difference. Use **Edit business expectations** in
[Final review](05-final-review.md#review-your-business-expectations), then review
**Expected versus found** again before loading. The optional editor remains
available in [Match data](03-match-data.md#set-business-expectations).

The current final review must be **Ready**. Confirm the data version purpose,
target, exact write totals, dependency order, writable fields, and required API
key. This key authorizes only the reviewed target operation; it does not grant
authority to another data project, data version, or future rollout.

## Steps in Impodo

The following steps apply to a prepared-data workspace. Use the Stage 6
sequence above for an Odoo-to-Odoo workspace.

1. Open **Load into Odoo**, then review **Check changes**.
2. Confirm the target, exact snapshot, new and changed totals, field scope, and
   the compact **What Impodo will load first** order.
3. Continue to **Confirm and load**.
4. If Stage 2 did not save a loading key, enter an API key approved for this
   load. If a loading key is available, Impodo uses it without asking you to
   enter it again.
5. Read the explicit confirmation and select the single load action once.
   Under **If Odoo rejects a record**, choose **Stop at the first rejection**
   or **Set aside rejected records and continue**. Continuation keeps rejected
   records visible and lets independent records load. An uncertain response
   always stops further uploads.
6. Follow the current load group and relationship-completion totals. Do not
   resubmit an uncertain request.
7. Open **Verify result** to read back the affected records. For a verified
   load from one source workbook, select **Download verified source workbook
   (.xlsx)** to save the original data with a verification summary. This also
   works after you close and reopen Impodo. Use **Create review workbook** or
   **Download review workbook** to save the comparison used for the load.
8. Review reconciliation when any row cannot be verified. Use **Review rejected
   records** to see why Odoo declined a write. Use **See the different values**
   to inspect the values Odoo returned after a write. For example, Impodo
   accepts `http://www.example.test` when Odoo adds the default scheme to the
   prepared Contact website `www.example.test`.
   For a BOM line, the card also shows the reviewed BOM and component keys.
   Compare the prepared and Odoo values and read **What to check** before
   deciding whether the change matters. When a BOM line's prepared Sequence is
   blank and Odoo returns 0, the card counts those lines. Confirm that 0 gives
   the intended line order; the read-back difference alone does not mean the
   component is missing. Select **Re-check Odoo now** for a
   fresh read-only attempt, or download the highlighted source workbook to
   locate the worksheet cells that contributed to each difference. If a formula
   chose one of two columns, only the column it used is highlighted when that
   choice was recorded. **No proven source cell** means Impodo can show the
   difference but cannot identify a cell to highlight.
   Select **Earlier verification workbooks** and choose the date and outcome
   to download the result of an earlier check. The original source workbook is never
   changed. Do not load the same review again.

![Current Check changes screen with exact new, changed, up-to-date, and per-table totals.](../../images/user/17-load-preview.png)

![Confirm and load repeats the approved expectations, exact target, and proposed record totals before the load action.](../../images/user/17c-expected-load-confirmation.png)

Confirmation applies to the exact comparison and expectations you reviewed.
If either changes while a load is queued, Impodo stops before starting that
load. A load that already started keeps its original approval. On its outcome
page, open **Originally approved changes** to review that scope; use the saved
load and verification results to understand what happened in Odoo.

When the current comparison proposes no writes, **Confirm no changes are
needed** offers **Complete without loading**. A minimum-count expectation can
still block that completion. Completing records your approval without an Odoo
write; verification remains a separate read-only check.

![Current fallout outcome with the different-values card, field filter, prepared and Odoo values, and read-only re-check.](../../images/user/18-load-fallout.png)

## Understand a stopped load

Before sending records, Impodo checks the existing Odoo records used by the
load. If that connection is interrupted, Impodo retries the read within its
configured limit. If every attempt fails, the message identifies the lookup
failure and confirms that this load stopped before sending records. Check the
Odoo connection, then run **Check changes** again. If a write response is lost,
use the saved load's recovery actions to establish what Odoo accepted before
continuing.

With **Set aside rejected records and continue**, Impodo isolates a known
rejection, retains its diagnostic, and continues independent records. A rejected
parent blocks records that need it. For example, if Odoo rejects one contact
update with a validation error, Impodo saves that rejection for review and
sends the next independent contact update. Previously accepted records remain
in Odoo.

The same choice applies when one group contains several kinds of data error.
For example, if one product is missing a required value and another has a
duplicate code, Impodo can set both aside and load the other products. A
bill of materials line that needs a rejected product stays blocked. Lines
for successfully created products can still load once Impodo confirms their
variants in Odoo.

Impodo pauses after ten consecutive record rejections for one record type and
operation, or a rejection rate of at least 20% after twenty settled records in
the latest fifty results. It also limits attempts to isolate a bad batch when
no write succeeds. Rolled-back peers do not count as individual rejections.

On a paused load, select **Review rejected records** to see the saved message
for each affected row. Then select **Check recovery** if you intend to continue.
After that read-only check, confirm **Continue with the next small group**
only if you want to try the remaining records. Rejected records are not retried.
Fixing them requires a fresh comparison and approval.

Use **Stop further uploads** on the progress page or paused result to stop.
An Odoo request already in progress finishes first and its receipt is saved.
Stopping keeps earlier accepted records and prevents subsequent write requests.
Closing the browser is not a stop request.

If Odoo limits requests, Impodo spaces out subsequent requests and shows
**Waiting for Odoo's request limit** with the seconds until its next check.
Your accepted records remain saved while it waits. If the required wait is
too long for the current attempt, open the saved result and use **Check
recovery** when offered before resuming. If a request was sent but its result
is uncertain, use the offered verification action before another write.
Keep working from the saved outcome instead of starting the full load again.

![A paused fictional load retains ten rejected records and offers guarded continuation or Stop further uploads.](../../images/user/18c-load-paused.png)

![Confirmation offers Stop at the first rejection or Set aside rejected records and continue.](../../images/user/18d-load-policy.png)

The outcome separates records **written in Odoo**, **rejected**, and **not
attempted**. For example, if Odoo accepts one related record and rejects the
first customer, later customers may remain unattempted. Those later records
were not individually rejected. Keep the records that were written.

Select **Review rejected records** to see the rejected rows first. One failed
request can mark several records as rejected. The row message includes the
affected field and position within the group when Odoo identifies them.
If Odoo denies access, the outcome names the affected model. Ask your Odoo
administrator to check the loading user's permissions and company access.
Select **Review Odoo error** beside a rejected record to read Odoo's saved
explanation and the values actually sent after preparation. A reported field
is identified separately from other submitted fields shown for context. If
Odoo gives a record-level explanation, the page says **Odoo did not identify
a field**. A group rejection may concern another record in that request.

The private page retains the failed attempt's values when you return later.
It identifies missing or shortened detail. Older attempts may have no saved
explanation; discarded text cannot be recovered from the code. Use **Review
Match data** when offered to review the authoring rules, or review the source
or destination rule named by Odoo.

For help with a specific rejection, open **Review Odoo error** and select
**Create diagnostic bundle with Odoo error**. The download includes
`odoo-rejection.json` with the saved explanation and the values sent for the
selected record. The file identifies which messages apply to the record
and which describe the batch. Review the
explanation and values before sharing the ZIP. Use **Create diagnostic
bundle** for a standard download with technical details about the failure.

If the load stops unexpectedly, use **Create diagnostic bundle** beside its
**Support reference**. Share the ZIP with your support engineer or AI agent.
The reference connects the failed action to its recorded checks, Odoo calls,
and saved results. The bundle's `diagnosis.md` explains the recorded cause,
what is known about changes in Odoo, and the next safe action. It also lists
missing evidence. An older bundle cannot recover an error that Impodo did
not record. Keep using the saved outcome to verify or recover uncertain work.

When a batch ends without a usable reply, **Why Impodo stopped sending
records** describes what Impodo observed. For example, Odoo might return 14
record IDs for 15 submitted records. The explanation stays on the saved
result after read-back so you can see why uploads stopped and what the
read-back found.

If loading is unusually slow, create the bundle after the slow action and note
which action you performed. It includes available timing measurements,
application and library versions, and computer capacity information to help
support distinguish local preparation from Odoo calls. Missing measurements are
identified as unavailable. These measurements do not identify antivirus or disk
problems by themselves.

![A fictional load outcome separates one written record, one rejected record, and one record that was not attempted.](../../images/user/16h-load-rejection-diagnostic.png)

Correct the reported setup or data, prepare again, and run a fresh **Check
changes** before confirming another load. Check that existing related records
are reused. If an outcome is uncertain, use the offered read-back or recovery
action before attempting another write.

## Correct a verified Authoring load

You can inspect the saved stages, continue editing the same files, and save
the successful rules as a Recipe. Each completed load keeps its own results.

For example, you may notice after importing customers that you forgot to map
a description. Select **View saved review** or a saved stage to inspect the
completed load. Select **Continue editing** to open a working revision in
Stage 3. Add the description, confirm your mappings, prepare and approve the
revised data in Stage 4, and compare with current Odoo values in Stage 5.

The continuation updates the exact records identified by the earlier load.
It proposes zero creates. Review the field changes, then confirm the updates
in Stage 6. Impodo checks the reviewed values before writing and reads them
back afterward. If the comparison needs no writes, Impodo records that result
without requesting a loading key.

Removing a field from the mapping leaves its Odoo value untouched. An
unchanged mapping also preserves values edited independently in Odoo. When
both your revised value and the current Odoo value differ from the earlier
import, resolve the conflict before loading. A missing or unreadable earlier
record blocks its update instead of creating a replacement.

Use **Save these rules as a Recipe** to save the selected completed load's
rules. On the project page, **Rules to save** distinguishes rules from a
completed load from current working rules. Recipe saving still checks whether
the rules can be reused; it does not require another load.

Saved Stage 5 and Stage 6 pages retain the selected load's comparison and
review workbook. The next working revision does not replace them. You can
continue again after its load has been verified.

Continuation currently covers direct file-source Authoring loads with retained
exact record associations, standard data checks, and native prepared data.
Combined or generated source tables and additional business checks require
further qualification; their saved stages and eligible Recipe saving remain
available. Changing the source population
or record identity requires a separately reviewed workflow. Rules that require
the bounded preparation evaluator, including row filters, stop with an
explanation. Recipe Test and Production keep their selected Recipe versions;
Odoo-to-Odoo transfers keep their existing transfer journey. An uncertain or
interrupted continuation blocks another comparison or load until its owning
attempt is resolved.

## How saving a Recipe relates to the verified outcome

Loading does not create, change, or save a Recipe. If you save the
workspace's reusable rules, the resulting Recipe version still does not own
this execution or its read-back evidence.

Applying saved rules to replacement rollout data requires a fresh run. That
run must start with a new data version and
must not inherit this run's files, server settings, credentials, comparison,
approval, execution, or read-back evidence.

## What to check

- The target is the intended disposable Local or Remote Odoo 19 or final Odoo
  20 database.
- The preview hash and totals are the current reviewed values.
- Every writable field is within the approved scope.
- The first visible load groups put supporting records before records that use
  them. The summary shows at most five groups and reports how many later groups
  follow.
- The journal records every attempted row.
- Read-back verification accounts for the final outcome.
- A weight or amount with more decimal places than the captured Odoo field can
  store is resolved before confirmation. Impodo stops the load rather than
  silently rounding it or guessing a unit conversion.

When **Load unavailable** names `TARGET_NUMERIC_PRECISION_LOSS`, choose one
explicit recovery:

- Select **Refresh Odoo precision** after an Odoo developer changes the field
  to the required precision. In **Odoo data**, check for Odoo changes and use
  the updated details. Then submit the field matches, prepare, approve, and
  compare again.
- Select **Adjust the number rule** only when the business accepts a documented
  rounding rule. In **Match data**, open the affected field, set **Decimal
  rounding**, its places, and method, review the impact, then prepare, approve,
  and compare again.

Changing the Odoo field precision is the non-lossy option when the prepared
values are correct. A unit conversion is a separate business rule and is safe
only when the source unit and Odoo unit are both explicitly known.

## How Impodo handles related records

Impodo reads the relationships that you confirmed in **Match data** and places
supporting record types before the records that use them. For example, it
loads reviewed units and categories before new Products, and reviewed Products
and bill of materials (BOM) headers before their component lines. You do not
need to arrange the source files in that order.

If two new records have an optional relationship to each other, Impodo creates
what it safely can and then finishes that relationship after both records
exist. If a required supporting record is missing, ambiguous, or cannot exist
first, **Check changes** must stop the load. Resolve that warning before you
select **Confirm and load**.

Impodo also freezes dependencies between rows in the same dataset. A parent
row therefore loads before its child when their reviewed business keys make
that order clear. Impodo uses the second relationship step only for an actual
optional cycle; it does not require you to rearrange an acyclic hierarchy.

**Check changes** expresses that frozen order as plain numbered load groups.
Each group names at most three prepared record types and a record count; later
groups are summarized rather than expanded into a very long list. This is an
explanation of the current reviewed mappings, not a fixed Product or BOM
workflow. You keep the freedom to change included rows, business keys,
mappings, and optional relationships, then compare again to produce another
safe order.

When loading starts, the progress page names the current group. A record is
counted as having a final write result only after Impodo has saved its Odoo
outcome. An in-flight call or a row waiting for its reviewed relationship does
not count as finished. If optional relationships need a second pass, the page
shows how many affected new records are finished and how many remain.

Immediately before loading, Impodo checks existing Odoo records and related
records in bounded groups. A reviewed key must still point to the same unique
record. If it was removed, became ambiguous, or now points somewhere else,
Impodo creates no load journal and writes nothing; return to **Check changes**
for a fresh comparison. You still control the mappings, included rows, and
optional relationships. This check derives safety from those choices rather
than imposing a Product- or BOM-specific workflow.

Larger, multi-level BOM migrations remain part of the
[deferred scale qualification](../../plans/00-remaining-work.md#1-qualify-related-and-mixed-preparation-at-100000-rows).
The current related-data limit stays in place while that work remains open.

## What Complete means

Either the reviewed snapshot required no writes, or execution finished and
reconciliation verified the expected Odoo state. A successful HTTP response
alone is not completion evidence.

For the Odoo-to-Odoo path, **Preflight passed** completes only the read-only
preflight within Stage 6. **Load destination Odoo** becomes complete only after
the confirmed load has a verified destination read-back. A prepared confirmation or accepted
Odoo response alone is not completion evidence.

For a completed-load correction, Complete means its automatic exact-record
read-back is verified. A submitted correction request or accepted API response
is not completion evidence.

## What changes and what does not

This is the workflow stage that can create or update Odoo records. It does not
provide whole-migration rollback, save a Recipe, or carry write authority
into another run. Unchanged and blocked rows are not written.

## Needs attention

When relationship planning blocks the load, **Check changes** groups equivalent
issues by reason and record type. Each message states why those records cannot
load and the next business action, such as adding a missing supporting record,
choosing a unique key, or making a relationship optional. Resolve the listed
issue in the earlier workflow, then compare again. Support details remain
bounded and do not expose source values or internal row identifiers.

### Recover an interrupted load

The question mark beside **Reconnect and check recovery** or **Recovery ready**
opens these steps while keeping the interrupted-load page available.

Do not blindly retry a timeout, connection reset, HTTP 422, or other unknown
write outcome. First inspect the execution journal and reconcile the target.
For an Odoo-to-Odoo transfer whose page shows **Interrupted transfer**, select
**Assess and resume interrupted transfer**. Impodo uses the same destination
transfer key to read the exact affected fields before it continues the same
saved journal. If that key is no longer available, enter a replacement key for
the same Odoo user and company context and select **Check recovery key**.
Review the confirmed and waiting records. The check makes no changes to Odoo.
Select the confirmation checkbox and **Confirm and resume original transfer**
to continue; Impodo checks the destination again and stops if the evidence has
changed. If you lose the browser session, check the replacement key again.
Impodo can retry an interrupted create only when no matching record
exists, and it keeps the same External ID so the retry cannot silently create
an unrelated duplicate. If the saved outcome is terminal rather than
interrupted, use **Verify what happened in Odoo**; do not submit the transfer
again.

For a prepared-data load interrupted when Impodo or your computer stopped,
open **Review interrupted load**. If Impodo restarted and no longer has the
loading key, enter a key for the same Odoo user, target, permissions, and
company context that started the load. Select **Check recovery**. This action
does not create or update records. It checks the current Odoo identity, the
uncertain requests, and the earlier records that the remaining work depends
on. A re-entered key is retained only after those checks succeed.

Review the resulting accepted, safe-to-retry, relationship-completion, and
remaining-work counts. Select the confirmation, then select **Resume saved
load**. Impodo repeats the safety check before constructing the writer, keeps
the accepted records, and continues the same saved journal and batch size.
Repeated checks are read-only, and a repeated resume returns to the active
recovery instead of starting a second load. Impodo reads all loaded records
after the remaining work before it can report a verified result. Keep the
workspace and its matching rules intact while recovering.

If Odoo access changed and you keep the new access, refresh the Odoo fields,
confirm the prepared review, and compare again. **Confirm and load** then
explains that an earlier upload was interrupted. Its load action checks the
saved receipts and closes the earlier attempt before loading the fresh
comparison. The original records and receipts remain saved.

![Interrupted prepared-data load offering a read-only Check recovery action before resume.](../../images/user/18b-load-recovery.png)

For an Odoo-to-Odoo transfer, Impodo checks every earlier completed group before
it continues. For a prepared-data load, it checks the earlier records needed by
the remaining work. If a created record is waiting for an optional relationship,
recovery writes only the relationship fields that were already reviewed. A
changed required record, ambiguous record, missing receipt, changed key, or
changed loading identity stops recovery and requires a new review. The final
read-back can also find a change in an earlier record that was not needed to
resume. In that case, the result needs attention; Impodo cannot undo the new
Odoo writes automatically.

If the load is complete but the newest verification shows fallout, do not
reload the records. Use **Re-check Odoo now** after correcting Odoo or the
affected exact records. The previous verification remains as history and the
new read becomes the current result. The highlighted workbook is a local
derivative containing business values; it is access-controlled and
integrity-checked inside the project, while API keys remain in the operating-
system credential vault.

## What makes this work stale

A new source, schema, mapping, reusable-rule, parameter, control,
preparation, comparison, target fingerprint, credential generation, or
dependency order invalidates the execution preview. Return to the earliest
changed stage and regenerate the evidence for this data version.

## Next stage

Keep the execution journal, reconciliation result, and approved review package
with the data project. Resolve any fallout before considering the data version
complete. You may separately save the reusable transformation rules from the
data project overview; that action does not change this load record.

## Related documentation

- [Developer implementation: Load into Odoo](../../developer/workflow/06-load-into-odoo.md)
