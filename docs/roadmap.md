# OpenBGA Pathology LIMS roadmap

Staff can take an anatomic pathology case from accessioning through slide checks. Next adds
pathologist review, sign-out and reports in the client portal.

Later lists work in order. Exploring items need evidence or a decision. Priorities can change
with laboratory feedback. No release dates are committed. Reviewed 2026-12-08.

See [product scope](product.md) for current and planned capabilities and [workflows](workflows.md)
for the steps staff and clients follow.

## What the planned work claims

OpenBGA Pathology LIMS records staff actions and blocks steps taken out of order. The pathologist
interprets slides, images and results and makes the diagnosis. Diagnosis release requires the
pathologist's signature. The
software provides no interpretation or suggested diagnosis. The laboratory is responsible for
its accreditation, compliance, certification and validation. The project makes no medical-device
claim. References identify the records the software supports and distinguish proposals and rules
that are still to take effect.

The laboratory sets its retention periods, turnaround targets, workload limits, interpretation
categories, reportable lists, charge codes and prices. The software ships no defaults for these
settings. Demo values are marked. Laboratories enter or load any licensed content they use
under their own licences. The software ships no licensed procedure codes, clinical terminologies,
staging manuals, cancer reporting protocols or report templates.

## Patient information in every item

These rules apply wherever an item stores or shows protected health information. Each item's
**Patient information** note gives any details specific to that work. The repository, demo, tests
and screenshots use synthetic data only.

1. Mark patient names, dates of birth, identifiers, addresses and phone numbers with
   `core.patient_information.mark`. Staff need **Can view patient information**
   (`view_patient_information`) to reveal one value at a time through
   `core.reveal_confirmation.may_reveal`. Each reveal writes an access record
   (`core.access.note`). All authorized readers can see the case number, patient number, sex
   and an age range that stays the same across a birthday. Showing a clinical age requires a
   reveal under the same rules. Use `patients.ages` for both.
2. Portal accounts can see patient information only for their own organization's cases. Opening
   a case page or report records access in the client capacity.
3. Keep marked values out of audit payloads, logs, saved form entries and email notices. An email
   notice identifies the case only by number. Keep clinician names and contact details out of
   audit payloads, logs and notices too.
4. Audit clinical histories, gross descriptions, diagnoses, comments and reasons as written.
   Field help tells staff to leave patient names and identifiers out of those fields.
5. Only staff with the capability see patient names in lists and search results. Identifier
   searches match the exact value.
6. The demo uses invented patients and marks them as demonstration records wherever they appear.

## Dashboards

Each staff role and the client portal has its own start page. An item's table defines each figure
and names the work that adds it. As workflows go live, add their figures to the relevant pages.

1. Show Work, then At risk, then Performance for roles that manage the laboratory's work. Omit
   sections with no defined figures. Group queues by area as on the current dashboard. Aim for
   about seven figures per page and give roles that need more a separate page.
2. Open the page for the first role the person holds that has a dashboard, in
   `accounts.roles.ROLES` order. Staff with several roles can switch between their own pages.
   Save the choice in `core.preferences`. It grants no additional access.
3. Count the rows of the linked list using the same selector and filter. Add any missing filter,
   and test that every link opens a list with the same count. Beside each work count, show how
   many have a priority ahead of the laboratory's default and how long the oldest has waited,
   using the time named in the figure's definition.
4. Count only records the person can open. Use `cases.selectors.readable_cases` and selectors
   built on it, or `clients.portal.client_scope` and `current_access` for the portal. A role sees
   the queues it works on. Lists authorize every request.
5. Show only counts, case numbers, part, block and slide identifiers and times. Keep patient
   names, birth dates, numbers, identifiers and narrative fields off dashboards. Do not break
   counts down by sex, age or diagnosis. Show small counts as recorded because they cover
   records the reader can already open and stay in the application. Define a small-count rule
   first for any later figure that leaves the application or counts records the reader cannot open.
6. Calculate figures from recorded events such as receipt, grossing, creation, cutting,
   staining, checking, rejection, return to histology, assignment and sign-out. A figure that
   needs a timestamp the system does not record waits for the workflow that records it.
7. Use dates in the laboratory's time zone (`cases.days`). Show hours and calendar days until
   Turnaround targets and overdue cases adds working days and holidays. The laboratory sets
   thresholds such as time in fixative and days before a delay. There are no defaults. Hide a
   figure until its threshold is configured, and mark demo values.
8. For performance figures, state the numerator, denominator, clock, calendar and period.
   Show the previous period beside the current one. Exclude cancelled cases and exclude demo
   records outside a sealed demo database (`core.demo`). Include and mark demo records on Work
   and At risk as the lists do. The laboratory interprets the figures. They make no compliance claim.
9. Calculate each page on request and show when it was calculated. Use `no-store` for
   signed-in responses and keep figures out of server caches. Use one aggregate query per
   figure and test that each role's page runs the same number of queries with 1 case and 40.
   Calculate period figures over indexed stored times. Store monthly counts later only if tests
   show a need.
10. Render pages on the server. Say when there is no work waiting. If a query fails, show an
    error for that section, render the others and log the failure without record content.
    Hide sections that need an unbuilt workflow or an unset threshold.
11. Follow the [interface standards](ui-standards.md) for phone and desktop, both themes and
    keyboard access. Use text with status colors and define each figure in Queue definitions.
    Show trends only in small tables, with the previous period beside each period.
12. Dashboard exclusions are a dashboard builder, per-person layouts, real-time push or
    automatic refresh, business-intelligence export, comparisons between laboratories and forecasts.
13. Meet the criteria under [How work is taken](#how-work-is-taken-from-this-list). Seed the demo
    so every affected section has data. Pass the count and query tests, run a browser journey
    through each role's page and one link from each section, and define every figure in
    `docs/pages/core/dashboard.json`.

## How work is taken from this list

Take the first ready item in Next, then in Later. An item is ready when its dependencies are
built and it has no Skip until condition. Leave Exploring items for consideration. Skip until
marks work waiting for a policy decision, laboratory input, a licence, spending or access.
Follow the default for any [open decision](#open-decisions).

Each item covers a workflow and lists its scope, dependencies and exclusions. A Basis note
identifies the rule, standard or recommendation and its jurisdiction. [Sources](#sources)
records where and when the project read it. Check the cited text before building. An explicit
instruction to read it again means the project saw only part of the text or a secondary account.
If an item names code to port, read it at the sibling project's Git ref and adapt the mechanism
to this laboratory's terms and rules.

An item is done when the workflow runs on the public demo with synthetic data, at phone and
desktop widths and in both themes. The server checks permission for each step and records each
change in the audit history. Include tests, a browser journey, page help, a changelog entry and
demo records. Bench and sign-out pages are mainly desktop workflows. On phones they need 44 px
targets and the main action in the thumb bar, without horizontal scrolling.

When an item ships, move it to Built and update [product scope](product.md) and
[workflows](workflows.md) where they mark it planned.

## Built

| Area | What is in place |
| --- | --- |
| Application shell | Use role-based work queues, sidebar navigation and lists with filters, saved layouts and page sizes. Forms and dialogs support light and dark themes. At phone widths, the main actions sit in a thumb bar with 44 px targets. |
| Laboratory profile | An administrator keeps the laboratory's name, address, contacts, logo, certificates, director, security and privacy contacts, and retention statement. |
| Accounts and sign-in | Administrators create staff and portal accounts. Require an authenticator with recovery codes if needed. The system enforces password and failed sign-in limits, warns before session limits, and lists sessions and sign-in history. Administrators can mark a password as compromised and deactivate an account, keeping a record of its access at deactivation. |
| Roles and capabilities | The server checks eight staff roles: Administrator, Laboratory supervisor, Accessioning and client services, Pathologist, Pathologists' assistant, Histotechnologist, Cytotechnologist and Billing. Grant the explicit Can view patient information capability to a person or group. A grant can have an end date. |
| Patient-information safeguards | Every reveal requires Can view patient information, and no staff role implies it. The laboratory can require a second factor and confirmation before the first reveal in a session. Security settings lists patient-information facts. The database protects access records from changes and deletions. Signed-in responses carry browser no-store instructions. Marked values stay out of saved form entries, email, logs and audit payloads. See [safeguards](safeguards.md). |
| Client organizations | Record client specialty, parent organizations, account numbers, sites and contacts with responsibilities. The organization record includes a timeline. Types include practices, clinics, surgery centers, hospitals and health systems, referring laboratories, research institutions, public health agencies and internal departments. |
| Ordering clinicians | Accessioning and client services staff or supervisors record clinician credentials, phone, fax, email and preferred contact for urgent findings. Link clinicians to their organizations and sites, and end or restore those links while keeping history. Store identifiers exactly as entered and confirm duplicates within their scheme. Search by name or exact identifier, or open an organization's Clinicians panel. The audit history records that names and contacts were entered or changed without their values. Supervisors maintain schemes, and setup loads a starter list. |
| Patients | Accessioning and client services staff or supervisors record patients with permanent numbers such as `PT-000123`. Keep names, date of birth (estimated if staff enter age), sex from the laboratory's list, contact details and identifiers under the laboratory's schemes. Each identifier can have an issuer. Staff confirm duplicates within a scheme. Find patients by patient number or exact identifier. Only holders of Can view patient information can search by name and date of birth. Staff see the number, sex and age range. Each identifying detail is revealed one at a time and records access. Give a reason for corrections. Deactivate patients while keeping their records. See [safeguards](safeguards.md). |
| Cases and specimen parts | Accession a requisition for an existing or new patient and a client organization. Issue the case number and lettered parts, attach the scan and find the case by number, submitter's reference or receipt details. The case keeps the patient's sex and age at collection. [Accessioning workflow](workflows.md#accession-a-case-with-its-specimen-parts) |
| Grossing and blocks | Work from a queue sorted by priority and receipt. For each part, record the gross description, how it was submitted, whether tissue was kept, inking, decalcification, photographs, and who grossed it and when. Number blocks in order within the part (`A1`, `A2`) and record their contents, creator and time. Add more blocks without renumbering. Withdraw with a reason and keep every number from reuse. [Grossing workflow](workflows.md#gross-description-and-blocks-submitted) |
| Slides and their stains | The microtomy queue lists blocks without slides by priority and receipt. Number slides from a block (`A1-1`, `A1-2`) or directly from a part for touch and smear preparations (`A-1`). Keep the slide kind, stain and catalog revision, who cut it and when. The system fills in the default stain. Cut slides for a block or the first slides for the whole case. A block with slides cannot be withdrawn. [Microtomy workflow](workflows.md#cut-slides-and-order-stains-on-them) |
| Staining and checking | The queue sorts by priority and receipt. Staff mark slides stained and checked against their block in bulk or one at a time by typing or scanning an identifier. Each step records who and when once. Reject with a reason and request a recut from the same block if needed. Ready for review applies once every part is grossed, every block has a slide and every stained slide is checked. The case leaves the histology queues. Staff can send it back with a reason and mark it ready again. [Staining and checking workflow](workflows.md#record-stained-slides-and-mark-the-case-ready) |
| Client portal | Each account belongs to one organization. Give it access to the organization or listed sites, with an optional end date. |
| Reference data | Supervisors maintain case types and number prefixes, procedures, fixatives, ordered priorities with a default, and patient sex values including unknown. Keep codes fixed and retire entries while retaining them. The audit records each change and its reason. `setup_lab` loads a small starter list for each. |
| Stain and procedure catalog | Keep routine and special stains, immunohistochemistry, in situ hybridization and other procedures. Record whether each needs a control slide and add a staff note. Choose one default stain for new blocks. Changes to name, kind, required control and note create permanent numbered revisions with checksums. Slides and orders keep the revision they used. Retire entries while retaining them. |
| Audit and access records | The append-only change history records who made a change and its request ID. Access records track what readers opened. Sign-offs keep the exact signed content and a checksum. |
| Platform | The application has help on each page, announcements, What's new and a changelog. Attachments get format checks and a checksum. One command runs scheduled jobs, including email retries. The demo resets its invented records. |
| Release checks | Pull requests run linting, formatting, unit and browser tests, migration and deployment checks, page-help coverage, static analysis, dependency auditing and a secrets scan. |

## Why this order

Next completes a surgical pathology workflow in the demo. The earlier steps already cover
clients, ordering clinicians, patients, accessioning, grossing, blocks and slides. The next
items add case assignment, diagnosis, sign-out, report versions, portal access and email
notices for newly signed reports.

The first [dashboards](#dashboards) cover work the laboratory can already do, including
grossing, microtomy, staining and checking, accessioning and installation upkeep. Each figure
that needs a new workflow follows that workflow. The dashboard tables show where the figures
go and which item adds them.

Later starts with safeguards for real patient records, then specimen tracking and controls,
follow-up after a report, further work from the microscope, cytology and consultations.
Structured reporting, storage and retention follow. Charge lines and their export completes
the first version.

The remaining work covers exchange with other systems, remote review records, needs in other
markets, and clinical pathology in that order. Registry and clinician messages wait for testing
partners.

## Next

### Pathologist assignment and worklist

Let supervisors and pathologists' assistants assign a case, and let pathologists take a case
themselves. Record who assigned it and when, and require a reason for reassignment. Each
pathologist's worklist shows cases ready for review before those still in histology. Within each
group, sort by priority and receipt time and show case type, client, parts and days since receipt.
Give supervisors an unassigned list. Use stacked rows on phones.

- **Depends on:** Record stained slides and mark the case ready (built).
- **Patient information:** worklist rows show the case number, patient number, sex and age; the
  patient's name for holders of the capability (rule 5).
- **Leaves out:** assignment rules by specialty or client; workload counts; second review
  (Exploring).

### Dashboards by role, starting with the histology bench

Add the role switch and dashboard sections, calculation time, error and absent states, and count
and query tests described in the [dashboard rules](#dashboards). Give the Pathologists' assistant
(`pathologists_assistant`) the grossing queue and the count of specimens in fixative too long.
Give the Histotechnologist (`histotechnologist`) the cutting, staining and checking queues and
items returned for more work.

The Pathologist (`pathologist`) sees the grossing figures until [Pathologist's
dashboard](#pathologists-dashboard). Keep Active organizations without an active contact and
Recently added organizations on the roles that see them today. A role with no figures sees
announcements and a message that the page counts no work for the role.

Add a priority filter for priorities ahead of the default to grossing, microtomy and staining
queues. Add Waiting for (staining, checking, cutting again, sent back) to the staining queue. Add
In fixative longer than the limit to the grossing queue and let administrators set Longest time in
fixative before grossing on the laboratory profile in hours. The setting starts empty.

- **Depends on:** Record stained slides and mark the case ready; Gross description and blocks
  submitted (built); Cut slides and order stains on them (built).
- **Port from:** the built dashboard (`core/views.py` `_queue` and `_work_queues`,
  `templates/core/dashboard.html`, `tests/test_dashboard.py`), which already counts through the
  list's own queryset; OpenBGA Environmental LIMS `core/views.py` (queues by area with overdue
  counts).
- **Patient information:** none: counts, case numbers and block and slide identifiers (dashboard
  rule 5).
- **Leaves out:** due dates and overdue counts (Turnaround targets and overdue cases); counts per
  person; what dashboard rule 12 leaves out.

| Figure | Page and section | What it counts | Opens | Added by |
| --- | --- | --- | --- | --- |
| Cases to gross | Pathologists' assistant and Pathologist: Work | Cases with a part that has no grossing record; how many are before the default priority; the oldest by the case's received time | Grossing | This item |
| Specimens in fixative too long | Pathologists' assistant and Pathologist: At risk | Cases with a part not yet grossed whose recorded time placed in fixative is longer ago than the laboratory's limit; parts without that time are not counted, and the definition says so; absent while the limit is empty | Grossing, In fixative longer than the limit | This item |
| Blocks to cut | Histotechnologist: Work | Blocks not withdrawn with no slide; how many are before the default priority; the oldest by the block's created time | Microtomy | This item |
| Cases with slides to stain | Histotechnologist: Work | Cases with a slide neither stained nor rejected, unstained slides aside; the oldest by that slide's cut time | Staining and checking, Waiting for staining | This item |
| Cases with slides to check | Histotechnologist: Work | Cases with a stained slide neither checked nor rejected; the oldest by its stained time | Staining and checking, Waiting for checking | This item |
| Cases with slides to cut again | Histotechnologist: At risk | Cases with a slide rejected to be cut again and not yet cut again; the oldest by its rejected time | Staining and checking, Waiting for cutting again | This item |
| Cases sent back to histology | Histotechnologist: At risk | Cases with a send-back not yet marked ready again; the oldest by its sent-back time | Staining and checking, Sent back | This item |
| Further work to cut and stain | Histotechnologist: Work | Open further-work orders by kind (levels and recuts, special stains, immunohistochemistry and in situ hybridization); the oldest by its ordered time | The further-work queue, by kind | [Further work ordered from the microscope](#further-work-ordered-from-the-microscope) |
| Slides to stain again after a control | Histotechnologist: At risk | Patient slides on a stain run whose control was not acceptable or missing and that are not yet on a new run; the oldest by the run's end | Stain runs, Control not acceptable | [Stain runs with control slides](#stain-runs-with-control-slides) |
| Retrieval requests and overdue loans | Histotechnologist: Work | Open retrieval requests, the oldest by the date asked for; loans past their due date, the oldest by due date | Loans and retrievals, with that filter | [Loans and retrievals](#loans-and-retrievals) |
| Unassigned cases ready for review | Pathologists' assistant: Work | As on the [Pathologist's dashboard](#pathologists-dashboard) | Unassigned cases | [Pathologist's dashboard](#pathologists-dashboard) |

### Laboratory supervisor's dashboard

Give the Laboratory supervisor (`supervisor`) a [dashboard](#dashboards) that shows where work is
piling up, which cases stalled or came back, and whether slide rework is rising. Add a Rejected
slides list under Staining and checking for supervisors and histotechnologists. Filter by date and
show each slide's case number, stain, who rejected it, when and why. Add Open to the case status
filter to include every status before sign-out.

- **Basis:** ISO 15189:2022, clauses 5.5 d) and 8.8.2 (quality indicators across the examination
  process, their monitoring planned; international). Read the cited text again before building.
- **Depends on:** Dashboards by role, starting with the histology bench.
- **Patient information:** none: counts and case numbers (dashboard rule 5). The rejection reason
  appears on the Rejected slides list, not on the dashboard.
- **Leaves out:** counts per person; staffing figures; the monthly indicators (Quality indicators
  for supervisors).

| Figure | Section | What it counts | Opens | Added by |
| --- | --- | --- | --- | --- |
| Work in progress by stage | Work | A table with a row for each case status before sign-out (Accessioned, At grossing, In histology, Ready for review, and the stages later items register): the cases, how many are before the default priority, and the oldest by received time | Cases, with that status | This item |
| Cases sent back to histology | At risk | As on the Histotechnologist's page | Staining and checking, Sent back | This item |
| Slides rejected | Performance | Slides rejected in the last 28 laboratory days as a share of slides checked or rejected in those days, with both counts and the 28 days before; unstained slides, cancelled cases and demonstration records outside the demonstration left out | Rejected slides, for those dates | This item |
| Unassigned cases ready for review | Work | As on the [Pathologist's dashboard](#pathologists-dashboard) | Unassigned cases | [Pathologist's dashboard](#pathologists-dashboard) |
| Requisition holds | At risk | Cases with an open deficiency that holds the case or a part; the oldest by when the deficiency was raised | Deficiencies, open and holding | [Requisition deficiencies and acceptance](#requisition-deficiencies-and-acceptance) |
| Delayed cases | Work in progress by stage, a column | Open cases received more than the laboratory's delayed-case days ago, by stage | Cases, with that status, received before that day | [Quality indicators for supervisors](#quality-indicators-for-supervisors) |
| Significant findings without a call | At risk | Cases flagged with a significant finding and no call recorded; the oldest by flag time | The call log's list of flagged cases | [Significant findings and the call log](#significant-findings-and-the-call-log) |
| Overdue and due today | Work in progress by stage, columns | Cases past their due date, and due today, by stage | Cases, with that status and due state | [Turnaround targets and overdue cases](#turnaround-targets-and-overdue-cases) |
| Turnaround within target | Performance | The last complete month and the one before, as on [Quality indicators for supervisors](#quality-indicators-for-supervisors) | Quality indicators | [Turnaround targets and overdue cases](#turnaround-targets-and-overdue-cases) |

### Accessioning and client services dashboard

Give Accessioning and client services (`client_services`) a [dashboard](#dashboards) for cases
missing requisition files or an ordering clinician and clinicians missing an urgent contact. Move
Active organizations without an active contact and Recently added organizations to this page
alone. Add Files (none) and Ordering clinician (none) to the case list and Urgent contact (not
recorded) to the clinician list.

- **Depends on:** Dashboards by role, starting with the histology bench; Laboratory supervisor's
  dashboard (the case list's Open choice).
- **Patient information:** none: counts and case numbers (dashboard rule 5).
- **Leaves out:** counts of cases accessioned per person or per day; notices to clients.

| Figure | Section | What it counts | Opens | Added by |
| --- | --- | --- | --- | --- |
| Cases without a requisition file | Work | Open cases with no file attached that is not withdrawn; how many are before the default priority; the oldest by received time | Cases, Open, Files none | This item |
| Cases without an ordering clinician | Work | Open cases with no ordering clinician; how many are before the default priority; the oldest by received time | Cases, Open, Ordering clinician none | This item |
| Clinicians without an urgent-findings contact | Work | Active clinicians with no preferred contact for urgent findings | Clinicians, Urgent contact not recorded | This item |
| Active organizations without an active contact | Work | As built | Client organizations, as built | Built |
| Open deficiencies | Work | Deficiencies not resolved, how many hold a case or part; the oldest by when raised | Deficiencies, open | [Requisition deficiencies and acceptance](#requisition-deficiencies-and-acceptance) |
| Oral requests past the laboratory's limit | At risk | Cases from an oral request without the written authorization attached, older than the laboratory's limit; the oldest by received time | The item's list of oral requests | [Requisition deficiencies and acceptance](#requisition-deficiencies-and-acceptance) |
| Report versions not delivered | Work | Signed versions with a print or fax recipient and no delivery record; the oldest by signed time | Versions not yet delivered by hand | [Copy-to clinicians and report delivery records](#copy-to-clinicians-and-report-delivery-records) |
| Amended reports without a client notice | At risk | Amended versions with no record of who at the client was told; the oldest by signed time | Amended reports, client not told | [Amended reports](#amended-reports) |

### Administrator's dashboard

Open the Administrator (`admin`) [dashboard](#dashboards) first for administrators. Let them
switch to any operational role's page. Show jobs and notices that need attention, accounts missing
a required second factor and laboratory certificates due for renewal.

- **Depends on:** Dashboards by role, starting with the histology bench.
- **Port from:** the built Scheduled jobs page (`jobs/selectors.py` `scheduler_status` and
  `notices_needing_attention`), `core/second_factor.py` `counts`, and `core/due.py`.
- **Patient information:** none.
- **Leaves out:** grants and portal access ending soon, which the admin console shows its owners;
  server health beyond the scheduler, which belongs to whoever deploys.

| Figure | Section | What it counts | Opens | Added by |
| --- | --- | --- | --- | --- |
| Scheduled jobs needing attention | At risk | Jobs whose last run failed, and the scheduler when it has not started a run in its expected interval, as the Scheduled jobs page judges them | Scheduled jobs | This item |
| Email notices needing attention | At risk | The notices the Scheduled jobs page lists as needing attention | Scheduled jobs, notices | This item |
| Accounts without a required second factor | At risk | Active accounts the second-factor rule covers that have no second factor | Security settings | This item |
| Laboratory certificates to renew | At risk | Certificates on the laboratory profile past their valid-until date or within 30 days of it, by the product's due rule | Laboratory profile | This item |
| Emergency access uses awaiting review | Work | Uses of emergency access not yet reviewed, shown to the people who may review them; the oldest by start | The list of uses, not reviewed | [Emergency access to a case's patient information](#emergency-access-to-a-cases-patient-information) |
| Outbound messages that failed | At risk | Outbox messages in a failed state; the oldest by first attempt | The outbox page, failed | [Outbound message outbox and resend](#outbound-message-outbox-and-resend) |

### Pathologist's dashboard

Give the Pathologist (`pathologist`) a [dashboard](#dashboards) for cases to review, cases still
held up and outstanding calls and amendments. Add Unassigned cases ready for review to the
Pathologists' assistant and Laboratory supervisor pages. “My” means assigned to the signed-in
pathologist. Calculate waiting time from receipt. The system determines readiness from the current
case state and stores no ready time.

- **Depends on:** Pathologist assignment and worklist; Dashboards by role, starting with the
  histology bench.
- **Patient information:** none: counts and case numbers (dashboard rule 5).
- **Leaves out:** each pathologist's workload or turnaround compared with colleagues (turnaround by
  pathologist is a supervisor's report in Turnaround targets and overdue cases); time since a case
  became ready.

| Figure | Section | What it counts | Opens | Added by |
| --- | --- | --- | --- | --- |
| My cases ready for review | Work | My cases with the status Ready for review; how many are before the default priority; the oldest by received time | Worklist, ready for review | This item |
| My cases in histology | Work | My cases not yet ready for review; the oldest by received time | Worklist, still in histology | This item |
| Unassigned cases ready for review | Work | Cases ready for review with no pathologist assigned; the oldest by received time | Unassigned cases | This item |
| Cases to gross | Work | As on the Pathologists' assistant's page | Grossing | [Dashboards by role, starting with the histology bench](#dashboards-by-role-starting-with-the-histology-bench) |
| My cases waiting for further work | Work | My cases with an open further-work order; the oldest by ordered time | Worklist, further work | [Further work ordered from the microscope](#further-work-ordered-from-the-microscope) |
| My amendments not signed | Work | Amendments I opened and have not signed; the oldest by opened time | Worklist, amendments | [Amended reports](#amended-reports) |
| My significant findings without a call | At risk | My cases flagged with a significant finding and no call recorded; the oldest by flag time | The call log's list, mine | [Significant findings and the call log](#significant-findings-and-the-call-log) |
| Overdue and due today | Columns of my work figures | My cases past their due date, and due today | Worklist, with that due state | [Turnaround targets and overdue cases](#turnaround-targets-and-overdue-cases) |
| Cytology supervision | Work, for holders of Can supervise cytology | As on the [Cytotechnologist's dashboard](#cytotechnologists-dashboard) | As there | [Gynecologic screening and release](#gynecologic-screening-and-release) and the items after it |

### Diagnosis by part

Let the assigned pathologist draft a diagnosis for each part or one diagnosis covering several
parts. Show clinical history, gross descriptions, blocks and slides beside the draft. The
pathologist can add a microscopic description or comment, return to the draft and preview the
report. Keep draft history. Pathologists without Can sign out cases can prepare drafts for a
holder.

- **Basis:** 42 CFR §493.1273(e) (acceptable terminology of a recognized system of disease
  nomenclature; the wording is the laboratory's; United States).
- **Depends on:** Pathologist assignment and worklist.
- **Patient information:** the page reveals the patient's identity to holders of the capability
  for identification at review (rule 1); rule 4 for diagnoses and comments.
- **Leaves out:** coded diagnoses (Code systems the laboratory loads); structured findings
  (Structured findings on cases and reports); snippets; previous cases (Previous cases of the
  patient).

### Sign out a case and issue the report

Let the assigned pathologist with **Can sign out cases** (`sign_out_cases`, added by migration)
re-enter their password to sign out. Record the sign-off as Signed out. Refuse sign-out if any
part lacks a diagnosis or any slide still needs checking. Signing changes the case status and
releases its first report version (`S26-000123-R1`) immediately ([open decision](#open-decisions)
7). Keep the frozen report content, PDF and SHA-256 checksum unchanged. Staff can read and
download the report from the case.

The PDF includes the laboratory's name and the address where the work was done. Put the case
number and page number on every page. Include the patient's name, an identifier, sex and age, the
client and ordering clinician, collection and receipt dates, and clinical history. For each part
show its source, gross and microscopic descriptions, diagnosis and comment. Name the signer and
signing time and mark the end of the report.

- **Basis:** 42 CFR §493.1273(d) (tissue pathology reports signed; an electronic signature
  authorized by the individual who examined and diagnosed) and §493.1291(c) (report content)
  (United States); ONC information blocking FAQ, updated 2025-09-12 (delays for clinician review are
  likely an interference; United States).
- **Depends on:** Diagnosis by part.
- **Port from:** OpenBGA QM LIMS `core/services.py` (`sign_transition`: signer and record locked,
  revision compared, change, signature and audit in one transaction) and `reporting/models.py`
  (immutable versions with a checksum); OpenBGA Environmental LIMS `reporting/models.py`
  (`ReportFile` kept out of list queries) and `reporting/pdf.py` (a PDF from a frozen copy that
  fetches nothing from outside); the built sign-offs (`core/signoffs.py`).
- **Patient information:** the frozen copy and the PDF hold the patient's identity; the version's
  download is an access record; the sign-off's signed facts name the case, not the patient; the
  audit event carries the version number and checksum, never content (rule 3).
- **Leaves out:** addenda and amendments; structured findings in the report; the condition of
  rejected parts (Requisition deficiencies and acceptance); copy-to recipients; preliminary reports
  (Exploring); signing by anyone but the assigned pathologist.

### Reports in the client portal

Let client portal accounts find their organization's cases and read and download signed report
versions. Scope access to the ordering organization and to the account's sites when its grant is
limited. Mark the current report version and show only signed versions. Treat another
organization's case as missing.

Show the case number, patient name, submitter's reference, collected date and status (received, in
progress, signed out). Allow search by case number, reference or patient name. Stack rows on
phones and open a report in one tap.

- **Basis:** 42 CFR §493.1291(f) (results released only to authorized persons; United States).
- **Depends on:** Sign out a case and issue the report.
- **Port from:** OpenBGA Environmental LIMS `reporting/portal_views.py` (every query starts from the
  signed-in client); the built `clients/portal.py`.
- **Patient information:** rule 2: each case page and download is an access record in the client
  capacity; the portal never shows drafts, notes or staff names beyond the signer.
- **Leaves out:** copy-to organizations; results shown as data on the page; ordering from the
  portal; patient accounts ([open decision](#open-decisions) 8).

### Client portal home with its cases and reports

Show new reports and cases in progress above the client's sites and contacts. Follow the
[dashboard rules](#dashboards) and add filters for the linked counts to the portal case list. Show
figures only for accounts with an active portal grant.

- **Depends on:** Reports in the client portal.
- **Port from:** the built `clients/portal.py` (`client_scope`, `current_access`); the built access
  records (`core.access`), which say which versions an account has opened.
- **Patient information:** none on the home page: counts and case numbers. Every query starts from
  the signed-in account's organization and its sites in force (rule 2).
- **Leaves out:** turnaround figures for the client; counts across organizations; notices beyond
  Report-ready notices.

| Figure | Section | What it counts | Opens | Added by |
| --- | --- | --- | --- | --- |
| New reports | Work | Signed versions of cases the account may see, signed in the last 30 days, that this account has not opened: no access record of this account for the case's page or the version's download made after the version was signed | Cases, Not opened by me | This item |
| Cases in progress | Work | Cases the account may see that are received and not signed out; the oldest by received time | Cases, In progress | This item |
| Addenda and amended reports | Work | Addendum and amended versions signed in the last 30 days for cases the account may see | Cases, Addendum or amended | [Addenda](#addenda) and [Amended reports](#amended-reports) |
| Cases held for a requisition problem | At risk | Cases the account may see with an open deficiency that holds them, each with the reason from the laboratory's list and never its note; the page asks the client to contact the laboratory | Cases, On hold | [Requisition deficiencies and acceptance](#requisition-deficiencies-and-acceptance) |

### Report-ready notices

When a report version is signed, queue an email to ordering-organization portal accounts that can
see the case and have kept notices on. Also notify contacts with the Results and reports
responsibility and an email address. Give the laboratory name, case number and portal link. The
demo keeps email off and marks these notices as not sent.

- **Depends on:** Reports in the client portal.
- **Port from:** the built outbox (`jobs/outbox.py`, `jobs/registry.py` `NOTICE_TOPICS`).
- **Patient information:** rule 3: the notice carries no patient name, identifier, diagnosis or
  clinician name; the outbox refuses data naming a marked field.
- **Leaves out:** the report attached to the email ([open decision](#open-decisions) 3); text
  messages; fax.

## Later

### Emergency access to a case's patient information

Let holders of **Can use emergency access** (`use_emergency_access`) confirm their identity and
temporarily reveal information for a case they cannot otherwise see. Require a reason from a list
and in their own words. The laboratory sets the time limit and recipients of a notice. Record each
use and send it to a list for review by another person. Add Emergency access uses awaiting review
to the [Administrator's dashboard](#administrators-dashboard).

- **Basis:** 45 CFR §164.312(a)(2)(ii) (emergency access procedure, Required; the laboratory writes
  the procedure, the application supplies the means; United States).
- **Depends on:** Accession a case with its specimen parts (built).
- **Port from:** OpenBGA Lab Ops `desk/emergency.py`, `desk/emergency_views.py`,
  `audit_review/emergency.py` and `audit_review/emergency_views.py`, and its `use_emergency_access`
  capability and migration.
- **Patient information:** each reveal during a use is an access record marked as emergency access;
  the reason in the person's own words is narrative and its help says not to name the patient; the
  notice names the case number only.
- **Leaves out:** emergency access to change records; access review across records (Access review).

### Requisition deficiencies and acceptance

Record a requisition deficiency on a case or part using a reason from the supervisor's list and a
note. Reasons include missing or mismatched labels, a mismatch between container and requisition,
missing requisition or history, fixative problems and leaks. Record each client contact, including
both people, when and how.

A hold blocks grossing and sign-out until staff accept the case or part with a note, relabel it
with client confirmation or reject it. A rejected part takes no blocks. The report lists the
condition and disposition of each part that failed the laboratory's criteria. Flag oral requests
until written authorization is attached and list requests beyond the laboratory's time limit.

Add the figures defined by the [Accessioning and client services
dashboard](#accessioning-and-client-services-dashboard), [Laboratory supervisor's
dashboard](#laboratory-supervisors-dashboard) and [client portal
home](#client-portal-home-with-its-cases-and-reports).

- **Basis:** 42 CFR §493.1241(b) (oral requests and written authorization within 30 days),
  §493.1283(a)(3) and §493.1291(c)(7) (condition and disposition of unacceptable specimens)
  (United States).
- **Depends on:** Sign out a case and issue the report.
- **Port from:** OpenBGA Environmental LIMS `receipt/services.py` (receipt inspection and decisions).
- **Patient information:** deficiency notes are narrative (rule 4); a client contact record names
  the contact, kept out of audit payloads (rule 3).
- **Leaves out:** notices to clients about a deficiency; the client's confirmation through the
  portal.

### Quality indicators for supervisors

Give supervisors and administrators a Quality indicators page for management review. Follow the
[dashboard rules](#dashboards) and show each indicator below for this month so far and the
previous 12 months, with numerator, denominator and links to the underlying records. The
laboratory sets objectives and limits and interprets the figures.

Add Days before a case counts as delayed in calendar days. Leave it unset by default and mark 20
as a demonstration value in the demo. Add Delayed cases to the [Laboratory supervisor's
dashboard](#laboratory-supervisors-dashboard).

- **Basis:** ISO 15189:2022, clauses 5.5 d) (quality indicators across pre-examination,
  examination and post-examination; its note names unacceptable samples, registration and receipt
  errors, corrected reports and turnaround) and 8.8.2 (monitoring planned and indicators reviewed)
  (international); The Royal College of Pathologists, Key performance indicators, proposals for
  implementation (July 2013), KPI 6.4 and 6.5 (reporting within calendar days of the procedure;
  cases unreported after 20 calendar days; a recommendation since replaced; United Kingdom). Read
  the cited text again before building.
- **Depends on:** Requisition deficiencies and acceptance; Laboratory supervisor's dashboard.
- **Patient information:** none: counts, and case numbers on the lists they open.
- **Leaves out:** shipped objectives or benchmarks; per-person figures, except turnaround by
  pathologist in Turnaround targets and overdue cases; cytology program statistics (Annual cytology
  statistics); export.

| Indicator | What it counts | Clock and period | Added by |
| --- | --- | --- | --- |
| Delayed cases | Cases whose first report version was signed more than the laboratory's delayed-case days after receipt, as a share of cases whose first version was signed in the month; and open cases past those days at the month's end | Calendar days in the laboratory's time zone from received to first version signed; month of signing | This item |
| Requisition deficiencies | Deficiencies raised in the month for every 100 cases received in the month, by reason | Month of raising and of receipt | This item |
| Slides rejected | As on the Laboratory supervisor's dashboard, by month | Month of checking or rejection | This item |
| Turnaround within target | Cases whose first version was signed within the target for their case type and priority, as a share of cases signed in the month that have a target; cases without a target counted apart | Working days on the laboratory's calendar, from receipt or collection as the laboratory sets each target; month of signing | [Turnaround targets and overdue cases](#turnaround-targets-and-overdue-cases) |
| Amended reports | Amended versions signed in the month for every 1,000 cases whose first version was signed in the month, by reason kind | Month of signing | [Amended reports](#amended-reports) |
| Significant findings communicated | Flags raised in the month with a call recorded, the median hours from flag to call, and flags with no call at the month's end | Hours from flag to the call's recorded time; month of flagging | [Significant findings and the call log](#significant-findings-and-the-call-log) |
| Intraoperative consultations | Consultations reported within the laboratory's minutes, as a share of consultations in the month; and the correlation outcomes with the final diagnosis (agree, deferred, minor or major discrepancy) | Minutes from received to reported; month of receipt | [Intraoperative consultations](#intraoperative-consultations) |

### Correct, move or cancel a case

Let staff correct accessioning details with a reason and keep the previous values. Before
sign-out, staff can correct a part's site or procedure or cancel the case with a reason. A
cancelled case keeps its number. A supervisor can move a case to another patient with a reason and
a record in both histories. Use an amendment for corrections after sign-out.

- **Depends on:** Accession a case with its specimen parts (built).
- **Port from:** OpenBGA Environmental LIMS `receipt/corrections.py` (corrections as records with a
  reason).
- **Patient information:** the move records both patient numbers, never names (rule 3); the move
  form shows both patients' identity to holders of the capability only.
- **Leaves out:** splitting or merging cases; changes after sign-out (Amended reports).

### Duplicate patients and merging

Find possible duplicates by exact identifier or by matching name and date of birth. Limit the list
to staff with Can view patient information. A supervisor can merge the cases and identifiers under
one patient number with a reason. Keep the other record marked as merged and linked to the record
kept. List the merge on both patients and in the merge list.

- **Depends on:** Correct, move or cancel a case.
- **Patient information:** the duplicate list and the merge form reveal identity only to holders of
  the capability, each an access record; the audit records patient numbers only.
- **Leaves out:** undoing a merge, which is a further move of cases with a reason; a master patient
  index shared with other systems.

### Access review

Let holders of **Can review access records** (`review_access_records`) review access records,
emergency access and changes across records. Filter by person, record, kind of read and date.
Provide reports by patient or by person and let reviewers sign their findings as text.

- **Basis:** 45 CFR §164.312(b) (audit controls: record and examine activity; United States).
- **Depends on:** Emergency access to a case's patient information.
- **Port from:** OpenBGA Lab Ops `audit_review/access_views.py`, `audit_review/access_report.py`,
  `audit_review/access_reviews.py` and `audit_review/reviews.py`.
- **Patient information:** the workspace shows patient numbers; the per-patient report reveals the
  patient only to holders of both capabilities, each reveal an access record.
- **Leaves out:** automated alerts on unusual access; export to a security information system.

### Labels for containers, cassettes and slides

Let supervisors set label layouts by type (container, cassette or slide), including stock size and
a two-dimensional or Code 128 barcode that carries only the identifier. Print the readable
identifier and, for slides, the stain. Printing a patient's name starts off ([open
decision](#open-decisions) 2). Print PDFs through the computer's print dialog from grossing and
microtomy, one case at a time. Count reprints and require a reason.

- **Basis:** 42 CFR §493.1232 (positive identification from receipt through reporting; United
  States).
- **Depends on:** Cut slides and order stains on them (built).
- **Port from:** OpenBGA QM LIMS `labels/kinds.py`, `labels/layout.py` and `labels/render.py` (one
  PDF page at the stock size, a QR code holding only the identifier, text refused rather than cut);
  OpenBGA Environmental LIMS `receipt/labels.py` (Code 128).
- **Patient information:** printing a label that names a patient needs Can view patient information
  and is an access record; layouts without the name print for any bench role.
- **Leaves out:** printer languages and direct printing to cassette or slide printers (Exploring);
  requisition labels for clients.

### Scanning at the stations

Check scanned items at grossing, embedding, microtomy, staining and case assembly. Accept input
from a scanner that types into the field or a phone camera. Match each item to what the station
expects, such as a part and its cassette or a block and its slides. Show both identifiers if the
scan fails. At assembly, list expected and scanned slides. Record the station, person and time of
each scan. A separate Scan page opens a part, block, slide or case by its identifier.

- **Basis:** 42 CFR §493.1232 and §493.1283(a)(1) (positive identification; United States).
- **Depends on:** Labels for containers, cassettes and slides; Record stained slides and mark the
  case ready (built).
- **Port from:** OpenBGA QM LIMS `labels/views.py` (the scan page).
- **Patient information:** scanning shows identifiers only; the opened item follows rule 1.
- **Leaves out:** where items are between stations (next item); RFID; offline scanning.

### Locations and custody of parts, blocks and slides

Show where each part, block and slide is and who last handled it. Give supervisors a list of
locations covering bench work, processors, offices, storage and places outside the laboratory. Add
an append-only custody event for each scan and handover, with the source, destination, person and
time. The case page shows where all its items are.

- **Depends on:** Scanning at the stations.
- **Port from:** OpenBGA Environmental LIMS `receipt/models.py` (`CustodyEvent` with from and to
  locations, relinquished and received by, occurred and recorded times).
- **Patient information:** none beyond the case number.
- **Leaves out:** archive storage and loans (Storage locations and filing; Loans and retrievals);
  legal chain of custody with seals.

### Processing runs

Let histotechnologists start a run with the laboratory's processor and program names and scan in
its cassettes. Record start, end and operator, and flag missing cassettes and cassettes run twice.
Record who embedded each block and when.

- **Depends on:** Scanning at the stations.
- **Port from:** OpenBGA Environmental LIMS `analytical/run_lists.py` (a run gathering items).
- **Patient information:** none.
- **Leaves out:** reagent lots and changes; processor interfaces.

### Stain runs with control slides

Record special stain, immunohistochemistry and in situ hybridization runs. Keep the stain
revision, scanned slides, named stainer and operator. For stains that require a control, record
the control slide and whether its reaction was acceptable, including positive and negative
reactions for immunohistochemical and fluorescent stains.

When a required control is missing or unacceptable, prevent checking patient slides until they are
stained in another run. Show the control and result on each patient slide. Add Slides to stain
again after a control to the Histotechnologist's page ([Dashboards by role, starting with the
histology bench](#dashboards-by-role-starting-with-the-histology-bench)).

- **Basis:** 42 CFR §493.1273(a) and (f) (controls each time of use and with each special stain
  slide or group, reactions documented; United States).
- **Depends on:** Scanning at the stations; Stain and procedure catalog.
- **Port from:** OpenBGA Environmental LIMS `analytical/qc.py` (the evaluation pattern only).
- **Patient information:** none.
- **Leaves out:** reagent and antibody lots; stainer interfaces; control material inventory.

### Copy-to clinicians and report delivery records

Let staff add copy-to clinicians, their organizations and delivery methods (portal, print, fax or,
later, interface). Give organizations designated for portal delivery access to the case and send
them the notice. Staff record each printed or faxed version they deliver, the recipient, who sent
it and when. List versions awaiting manual delivery and count them on the [Accessioning and client
services dashboard](#accessioning-and-client-services-dashboard).

- **Depends on:** Report-ready notices.
- **Patient information:** rule 2 for each copy-to organization's portal; rule 3 for clinician
  names in the delivery record's audit.
- **Leaves out:** sending fax from the application; reports by email ([open
  decision](#open-decisions) 3).

### Addenda

Let a holder of Can sign out cases add text and any further-work results to a signed-out case.
They sign with their password. Issue the next version as an addendum and identify the version it
supplements, which remains current for its own findings. Show both versions to staff and clients.
Name the addendum in the notice and count it in Addenda and amended reports on the [client portal
home](#client-portal-home-with-its-cases-and-reports).

- **Depends on:** Copy-to clinicians and report delivery records.
- **Port from:** OpenBGA Environmental LIMS `reporting/models.py` (versions with a reason and a
  change list, a check that only later versions carry one).
- **Patient information:** as for report versions (Sign out a case and issue the report).
- **Leaves out:** changing what was reported (next item).

### Amended reports

Let holders of Can sign out cases open an amendment with a reason and correct a diagnosis,
comment, part site or accessioning detail while keeping the original. On signing, issue the next
version as “Amended report” with the reason and the version it replaces. Keep the earlier version
readable and mark it replaced.

Record who told the client, whom they told, when and how. The notice says a report was amended.
Supervisors maintain amendment reason categories. The software ships none. The demo uses invented
categories such as patient identification, diagnosis and other information that matters for care.
Add the figures defined by the [Pathologist's dashboard](#pathologists-dashboard), [Accessioning
and client services dashboard](#accessioning-and-client-services-dashboard), [client portal
home](#client-portal-home-with-its-cases-and-reports) and [Quality indicators for
supervisors](#quality-indicators-for-supervisors).

- **Basis:** 42 CFR §493.1291(k) (notify promptly, issue corrected reports promptly, keep duplicates
  of the original and the corrected report; United States).
- **Depends on:** Addenda.
- **Patient information:** a correction of the patient's identification keeps the earlier values
  as marked fields (rule 3).
- **Leaves out:** lists of reports affected by a problem; the label "corrected" instead of
  "amended", which is a setting a later item can add.

### Significant findings and the call log

Record findings given by phone or in person, including what was communicated, who gave it, who
received it, when and whether it was read back. A pathologist's significant-finding flag keeps the
case on a list until someone records a call. The laboratory chooses where the log prints in the
report. Add the figures defined by the [Pathologist's dashboard](#pathologists-dashboard),
[Laboratory supervisor's dashboard](#laboratory-supervisors-dashboard) and [Quality indicators for
supervisors](#quality-indicators-for-supervisors).

- **Basis:** 42 CFR §493.1291(g) (immediate alert for imminently life-threatening findings) and
  (h) (notifying delays; United States).
- **Depends on:** Amended reports.
- **Patient information:** the call record's person is a clinician or contact (rule 3); what was
  given is narrative (rule 4).
- **Leaves out:** which findings are significant, which is the laboratory's policy; paging or text
  alerts; deadlines for calls.

### Previous cases of the patient

Show the patient's earlier cases at this laboratory and their signed diagnoses on the diagnosis
page. Open an earlier case in one step. Link previous or related cytology or histology cases with
a reason.

- **Depends on:** Diagnosis by part.
- **Patient information:** the list follows rule 1; opening an earlier case is an access record.
- **Leaves out:** cases from other laboratories; correlation records (Correlation with histology
  and the five-year look-back).

### Text snippets for gross and diagnosis

Insert snippets into gross descriptions, diagnoses, microscopic descriptions or comments by typing
a short code. Pathologists keep personal snippets and supervisors maintain shared snippets,
including gross descriptions by procedure.

- **Depends on:** Diagnosis by part.
- **Patient information:** none; help says snippets must not hold patient details.
- **Leaves out:** fields inside snippets that fill from the case; structured templates (Structured
  report templates).

### Further work ordered from the microscope

Let pathologists order and give a reason for levels, recuts, deeper sections, unstained slides and
special stains from the catalog for a block or slide. Send orders to histology to cut and stain.
Block sign-out while orders are open and return the case to the ready list once they're complete.
Report work requested after sign-out in an addendum. Require a reason for cancellation.

Add Further work as a case status and show it in the supervisor's Work in progress by stage. Add
the figures defined by the [Pathologist's dashboard](#pathologists-dashboard) and the
[Histotechnologist's page](#dashboards-by-role-starting-with-the-histology-bench).

- **Depends on:** Addenda; Stain runs with control slides.
- **Patient information:** queue rows show identifiers only (rule 1).
- **Leaves out:** immunohistochemistry results by marker (next item); send-outs.

### Immunohistochemistry and in situ hybridization

Record marker results on the diagnosis page and print them in the report or an addendum. Use the
laboratory's result list and free text, plus intensity and proportion where it uses them. Keep the
clone, supplier as text and protocol note in the stain catalog. Let staff order panels of markers
together.

- **Depends on:** Further work ordered from the microscope.
- **Patient information:** as for diagnoses (rule 4).
- **Leaves out:** image analysis or automated scoring, which is not planned; reagent lots;
  predictive marker reporting templates (Structured report templates).

### Send-out tests to another laboratory

Track a test sent to a referral laboratory. Keep the laboratory and address in a register and
record the test as written, material sent, date, carrier and tracking number. Show each block or
slide as out in its custody record and scan it back on return. Attach the referral report
unchanged with its own number. Summarize its result in an addendum that names the laboratory that
performed it.

- **Basis:** 42 CFR §493.1242(c) and §493.1291(i) (refer only to certified laboratories; do not
  revise the testing laboratory's results; keep an exact duplicate; tell the orderer where testing
  was done; United States).
- **Depends on:** Immunohistochemistry and in situ hybridization; Locations and custody of parts,
  blocks and slides.
- **Port from:** OpenBGA Environmental LIMS `receipt/subcontracts.py` and
  `receipt/subcontract_models.py`.
- **Patient information:** the attached report holds patient details and is read only by those who
  may read the case, each download an access record.
- **Leaves out:** electronic exchange with the referral laboratory; send-out fees.

### Non-gynecologic cytology cases and preparations

Record non-gynecologic cytology on its own case type, with each part's source, volume, adequacy
and preparations (smear, cytospin, liquid-based preparation or cell block). Number slides from the
part (`A-1`) and record cell blocks as blocks of the part. A cytotechnologist records screening
and notes. A holder of Can sign out cases diagnoses and signs out through the same report
workflow.

- **Depends on:** Sign out a case and issue the report.
- **Patient information:** as for surgical cases.
- **Leaves out:** rapid on-site evaluation (Exploring); workload records (Screening workload limits
  and records).

### Cytotechnologist's dashboard

Give Cytotechnologists (`cytotechnologist`) a [dashboard](#dashboards) with screening and
rescreening queues and the screener's workload against their limit. Give holders of Can supervise
cytology a Cytology supervision group on each of their role pages, with cases to confirm and
workload limits to reassess. “My” refers to the signed-in screener. Add filters to the screening
list where the figures link to it.

- **Basis:** 42 CFR §493.1274(c), (d) and (e) (rescreening before reporting, workload limits and
  records, supervisory confirmation; United States), as cited by the items that add each figure.
- **Depends on:** Non-gynecologic cytology cases and preparations; Dashboards by role, starting
  with the histology bench.
- **Patient information:** none: counts and case numbers (dashboard rule 5).
- **Leaves out:** comparisons between screeners, which belong to Annual cytology statistics; a
  limit shipped as a default.

| Figure | Section | What it counts | Opens | Added by |
| --- | --- | --- | --- | --- |
| Non-gynecologic cases to screen | Work | Non-gynecologic cytology cases with a preparation not yet screened; how many are before the default priority; the oldest by received time | Screening, non-gynecologic | This item |
| Gynecologic cases to screen | Work | Gynecologic cytology cases with no primary screening recorded; the oldest by received time | Screening, gynecologic | [Gynecologic screening and release](#gynecologic-screening-and-release) |
| Negative cases to rescreen | Work, for holders of Can rescreen gynecologic cytology | Negative gynecologic cases selected for rescreening and not yet rescreened; the oldest by selection time | Rescreening, waiting | [Rescreening of negative gynecologic cases](#rescreening-of-negative-gynecologic-cases) |
| My slides in the current 24 hours | At risk | My slides counted from my screening records over the 24 hours the workload item defines, shown with my limit prorated by the hours entered | My workload page for today | [Screening workload limits and records](#screening-workload-limits-and-records) |
| My days without hours entered | At risk | Days in the last 14 laboratory days with my screening records and no hours entered | My workload page, those days | [Screening workload limits and records](#screening-workload-limits-and-records) |
| Gynecologic cases to confirm | Cytology supervision | Gynecologic cases screened with a category a cytotechnologist may not release, not yet confirmed; the oldest by screening time | Screening, awaiting confirmation | [Gynecologic screening and release](#gynecologic-screening-and-release) |
| Workload limits due for reassessment | Cytology supervision | Screeners whose limit was set longer ago than the laboratory's reassessment period, or is due within 14 days | Workload limits, due | [Screening workload limits and records](#screening-workload-limits-and-records) |
| Rescreens that changed the category | Cytology supervision | Rescreened cases whose category changed and that a holder has not yet decided; the oldest by rescreen time | Rescreening, changed | [Rescreening of negative gynecologic cases](#rescreening-of-negative-gynecologic-cases) |
| Correlations and look-back reviews open | Cytology supervision | Correlation records and look-back reviews not yet recorded; the oldest by the signing of the case that opened them | Correlation, open | [Correlation with histology and the five-year look-back](#correlation-with-histology-and-the-five-year-look-back) |

### Gynecologic cytology cases with their history

Accession gynecologic cytology under its own case type. Record last menstrual period, prior
abnormal reports, treatment or biopsy, the laboratory's other history fields, the specimen source
and whether preparation was conventional or liquid-based. Create slides from the part and record
requested adjunct tests as text.

- **Basis:** 42 CFR §493.1241(c)(7) (for Pap smears, the last menstrual period and previous abnormal
  report, treatment or biopsy; United States).
- **Depends on:** Non-gynecologic cytology cases and preparations.
- **Patient information:** the gynecologic history is clinical detail shown with the case, not a
  marked identifier; rule 4 for its text.
- **Leaves out:** screening and release (next item).

### Gynecologic screening and release

Let cytotechnologists record adequacy and interpretation at primary screening. The laboratory
maintains both lists and decides which categories are negative and which cytotechnologists may
release. The software ships no categories, so none are available for release until configured
([open decision](#open-decisions) 10).

Cytotechnologists re-enter their password to sign cases they may release. Otherwise a holder of
**Can supervise cytology** (`supervise_cytology`, added by migration) confirms and signs. Print
the screener and confirming pathologist on the report. Add the figures defined by the
[Cytotechnologist's dashboard](#cytotechnologists-dashboard).

- **Basis:** 42 CFR §493.1274(e) (a technical supervisor confirms gynecologic preparations with
  reactive or reparative changes or the listed epithelial cell abnormalities, and the report is
  signed to reflect that review; all non-gynecologic preparations reviewed by a technical
  supervisor; unsatisfactory specimens reported as such; United States).
- **Depends on:** Gynecologic cytology cases with their history.
- **Patient information:** as for surgical cases.
- **Leaves out:** shipped category lists; automated screening devices; rescreening (below).

### Screening workload limits and records

Let holders of Can supervise cytology set and date individual screener limits and remind them when
those limits need reassessment. The laboratory sets the reassessment period and absolute 24-hour
maximum. The demo marks its value of 100 as a demonstration value.

Count slides from screening records over 24 hours. Use hours entered per day and prorate shorter
days by the formula in the rule. Refuse a screening record above the screener's limit. Show a page
per screener and day and add the figures defined by the [Cytotechnologist's
dashboard](#cytotechnologists-dashboard).

- **Basis:** 42 CFR §493.1274(d) (workload limit per individual reassessed at least every 6 months;
  100 slides in 24 hours as an absolute maximum in no less than an 8-hour workday, prorated; records
  of slides and hours per individual; United States).
- **Depends on:** Gynecologic screening and release.
- **Patient information:** none: workload records hold counts and case numbers.
- **Leaves out:** half-slide counting of some liquid-based non-gynecologic preparations, which the
  laboratory records as a note; scheduling.

### Rescreening of negative gynecologic cases

Hold randomly selected negative gynecologic cases until a holder of **Can rescreen gynecologic
cytology** (`rescreen_gynecologic_cytology`) rescreens them. Select at least the laboratory's
percentage (10 or more) plus cases marked higher risk by the screener. Send changed categories to
a holder of Can supervise cytology. Keep selection and results by screener. Add the figures
defined by the [Cytotechnologist's dashboard](#cytotechnologists-dashboard).

- **Basis:** 42 CFR §493.1274(c)(1) and (4) (review of at least 10 percent of negative gynecologic
  cases, randomly selected, completed before reporting; records of rescreening; United States).
- **Depends on:** Screening workload limits and records.
- **Patient information:** as for surgical cases.
- **Leaves out:** statistics (Annual cytology statistics).

### Correlation with histology and the five-year look-back

For a gynecologic case signed in a category the laboratory marks as high-grade or malignant,
compare it with the patient's histology at the same laboratory. Record the cause and outcome
(agreement, minor discrepancy or major discrepancy). List the patient's negative gynecologic cases
from the previous five years and record each review. Open an amendment for a significant
discrepancy that affects care. Add the figures defined by the [Cytotechnologist's
dashboard](#cytotechnologists-dashboard).

- **Basis:** 42 CFR §493.1274(c)(2) and (3) (comparison with histology; review of the previous 5
  years of negative specimens; notify and amend; United States).
- **Depends on:** Rescreening of negative gynecologic cases; Previous cases of the patient.
- **Patient information:** the lists show case numbers; identity by reveal (rule 1).
- **Leaves out:** cases from other laboratories.

### Annual cytology statistics

Show annual cytology statistics on a page and in a CSV. Count examined cases, specimens by type,
cases by category including unsatisfactory, high-grade or malignant gynecologic cases with
histology available, discrepant cases and rescreens that reclassified negative cases. Show each
screener's counts alongside the laboratory's.

- **Basis:** 42 CFR §493.1274(c)(5) and (6) (annual statistical evaluation; evaluation of each
  individual; United States).
- **Depends on:** Correlation with histology and the five-year look-back.
- **Patient information:** none: counts only.
- **Leaves out:** charts; corrective action records, which OpenBGA Lab Ops keeps.

### Consultation cases on outside material

Open a consultation case for slides, blocks or tissue from another laboratory. Record the
referring laboratory and pathologist, their case number and diagnosis as written, and each item
received. Assign and label local identifiers. Handle recuts and stains as for other cases, sign
and deliver the report to the referring laboratory, and record the return date, carrier and
custody.

- **Depends on:** Labels for containers, cassettes and slides; Locations and custody of parts,
  blocks and slides.
- **Patient information:** as for surgical cases; the referring laboratory's case number is an
  identifier of the case, not a patient identifier.
- **Leaves out:** consultations sent out by this laboratory, which are send-outs; second opinions
  within the laboratory (Exploring).

### Intraoperative consultations

Record a consultation on a part during surgery, including its type (frozen section, touch
preparation or gross only), receipt time, frozen blocks and slides, and preliminary diagnosis.
Flag frozen blocks in the part's sequence. Record who reported the diagnosis, to whom, when and
whether it was read back. Include the consultation in the final report.

Before sign-out, the signing pathologist records its correlation with the final diagnosis as
agreement, deferred, minor discrepancy or major discrepancy. Add Minutes for an intraoperative
report, unset by default, and the [Quality indicators for
supervisors](#quality-indicators-for-supervisors) figure.

- **Basis:** read the cited text again before building: accreditation checklist requirements on
  intraoperative consultation were read only in secondary copies. 42 CFR §493.1291(g) for urgent
  communication (United States).
- **Depends on:** Significant findings and the call log.
- **Patient information:** as for surgical cases; the surgeon called is a clinician (rule 3).
- **Leaves out:** operating-room screens; turnaround targets (Turnaround targets and overdue cases).

### Structured report templates

Let supervisors build versioned report templates for case types and procedures. Each has a name,
sections and items. For each item the laboratory writes the question, selects the answer type
(single choice, multiple choices, number with unit, text or date) and decides if an answer is
required. Record the protocol name and edition as text. Save each change as a new version and keep
the version used on the case. Ship only invented examples marked as demonstration content.

- **Basis:** College of American Pathologists, cancer protocol templates page (terms read
  2026-12-08): use of the protocols as discrete data fields in an information system needs a written
  licence, so no protocol content ships (United States).
- **Depends on:** Diagnosis by part.
- **Port from:** OpenBGA Veterinary LIMS `catalog/revisions.py` (frozen versions).
- **Patient information:** none.
- **Leaves out:** importing licensed protocol files (Exploring, [open decision](#open-decisions) 4);
  scripted logic between items beyond "shown when answer is".

### Structured findings on cases and reports

Choose a template for a part on the diagnosis page and record answers as question and answer
pairs. Refuse sign-out while any required item is unanswered. Print the findings together in the
report, one item per line. After sign-out use an addendum or amendment for changes. Count
completeness by template and month.

- **Basis:** Commission on Cancer, Optimal Resources for Cancer Care, 2020 Standards, Standard 5.1
  (synoptic format as diagnostic parameter pairs; binds accredited cancer programs, not the
  software; United States). Read the cited text again before building.
- **Depends on:** Structured report templates; Amended reports.
- **Patient information:** answers are clinical findings (rule 4).
- **Leaves out:** staging calculations; registry messages.

### Template files: export and import

Export a template version as documented JSON. Preview the import on another installation and
import all items or none. Record where the imported template came from.

- **Depends on:** Structured report templates.
- **Patient information:** none.
- **Leaves out:** files in a protocol publisher's format.

### Code systems the laboratory loads

Let supervisors record a code system's name, canonical address, version, licence note and who
loaded it. Load concepts from the laboratory's CSV and keep retired rows. Accessioning staff and
pathologists can code part sites and diagnoses alongside the original text, which remains the
record. Each coded value keeps the system, code, version and displayed text. List uncoded
diagnoses.

- **Depends on:** Diagnosis by part.
- **Patient information:** none.
- **Leaves out:** shipped content ([open decision](#open-decisions) 5); maps between systems;
  procedure code lists for charges (Charge lines and their export).

### Retention rules and retain-until dates

Let supervisors set retention rules for reports, requisitions, histopathology and cytology slides,
blocks and residual tissue. Each rule names the period, its starting event (examination, report or
collection) and the laboratory's source. Ship no defaults. Show each item's retain-until date
using the longest applicable rule. Keep residual tissue at least until sign-out and keep items
under a case hold regardless of date.

- **Basis:** 42 CFR §493.1105(a)(6) and (7) (United States); 10 NYCRR §58-1.11 (New York State);
  RCPath and IBMS G031 v6, a recommendation (United Kingdom): examples of periods a laboratory
  enters.
- **Depends on:** Locations and custody of parts, blocks and slides.
- **Port from:** OpenBGA Environmental LIMS `receipt/storage_models.py` (retention date and disposal
  hold).
- **Patient information:** none.
- **Leaves out:** shipped periods ([open decision](#open-decisions) 6); deletion of electronic
  records, which the application never does.

### Storage locations and filing

Scan signed-out blocks and slides into labelled archive boxes. Record room, cabinet, drawer and
box. Find each item's archive location by scan or case, and move a box and its contents together.

- **Depends on:** Retention rules and retain-until dates.
- **Port from:** OpenBGA Environmental LIMS `receipt/storage.py`.
- **Patient information:** none.
- **Leaves out:** off-site storage providers' systems.

### Loans and retrievals

Record requests to retrieve blocks or slides, including requester, purpose and due date. Record a
loan's borrower, written authorization and due date. Scan items out and back in, and record their
condition on return. List overdue loans and add Retrieval requests and overdue loans to the
Histotechnologist's page ([Dashboards by role, starting with the histology
bench](#dashboards-by-role-starting-with-the-histology-bench)).

- **Depends on:** Storage locations and filing.
- **Patient information:** the borrower is a person or organization (rule 3).
- **Leaves out:** patient requests for material, recorded as a loan with the purpose.

### Disposal with authorization

List items past their retain-until date that are neither held nor on loan. A holder of **Can
authorize disposal** (`authorize_disposal`) authorizes a batch and specifies the method. Record
who carried it out and when. Mark items disposed of and retain their records.

- **Basis:** 42 CFR §493.1105 (minimum periods; United States).
- **Depends on:** Loans and retrievals.
- **Port from:** OpenBGA Environmental LIMS `receipt/storage_models.py` (disposal reason and method).
- **Patient information:** none.
- **Leaves out:** disposal of electronic records.

### Turnaround targets and overdue cases

Set turnaround targets in working days by case type and priority. The laboratory sets its working
days and holidays and chooses receipt or collection as the start. Show due dates on cases and
Overdue and Due today on the affected dashboard figures and worklists as their tables specify. Add
turnaround within target to [Quality indicators for
supervisors](#quality-indicators-for-supervisors). Report turnaround by case type, pathologist and
month, with time in accessioning, grossing, histology and review.

- **Basis:** 42 CFR §493.1291(h) (deciding whether to notify when results are delayed; United
  States).
- **Depends on:** Pathologist assignment and worklist.
- **Port from:** OpenBGA Environmental LIMS `receipt/scheduling.py`.
- **Patient information:** none: counts and case numbers.
- **Leaves out:** notices to clients about delays; shipped targets.

### Bill-to and coverage details on a case

Let billing staff record who to bill (client, patient, payer or a laboratory-defined option) and
any coverage information from the requisition. All fields are optional, including payer, member
and group numbers, subscriber and relationship, effective dates, secondary coverage and
authorization reference. Every staff role can see whether details exist.

Give Billing (`billing`) a start page under the [dashboard rules](#dashboards). Cases without a
bill-to party appears under Work and counts open cases without a bill-to party, including how many
have priority ahead of the default. Show the oldest by receipt time and open Cases, Open,
Bill-to none.

- **Depends on:** Accession a case with its specimen parts (built).
- **Patient information:** member numbers and subscriber details are marked fields (rule 1);
  billing staff need Can view patient information to see them.
- **Leaves out:** eligibility checks; claims; payer lists.

### Charge lines and their export

Create charge lines from rules supervisors set for grossed parts, blocks, slides, stains,
procedures or case sign-out. Each line carries the laboratory's code and description, units,
component if used, and service date. Billing staff review the lines and give a reason to add or
void one. Export ready lines for a selected period to CSV for the billing system and record each
export. This item completes the first version.

Add Charge lines to review and Ready lines not exported to Billing's Work section. Count
unreviewed lines and reviewed lines in no export, respectively. Show the oldest by service date
and open Charge lines with To review or Ready. Under At risk, count cases signed out more than one
laboratory day ago with no non-voided charge, show the oldest by signing time and open Cases,
Signed out, No charge line.

- **Depends on:** Bill-to and coverage details on a case; Sign out a case and issue the report.
- **Port from:** OpenBGA Environmental LIMS `commercial/pricing.py` (charge lines from a rule at the
  price then in effect, as a pattern); OpenBGA Lab Ops `dataimport/importing.py` for loading the
  laboratory's code list.
- **Patient information:** the export holds patient and coverage details for the billing system:
  only billing may run it, with Can view patient information, and each export is an access record.
- **Leaves out:** shipped procedure codes or descriptions ([open decision](#open-decisions) 9);
  prices, claims and payments. This item completes the first version.

### Identifiers and links from other systems

Record case and patient identifiers from other systems, such as an order or encounter number,
exactly as written with their system and scheme. Administrators maintain external systems and
their HTTPS addresses. A slide can link to its image in the laboratory's image system and open it
in a new tab.

- **Depends on:** Patients and their identifiers (built); Cut slides and order stains on them (built).
- **Port from:** OpenBGA Lab Ops `links/models.py`, `links/identifiers.py` and `links/services.py`.
- **Patient information:** person-level identifiers are masked until revealed (rule 1).
- **Leaves out:** fetching anything from the other system; image viewing inside the application.

### Remote review records

Let a pathologist choose the laboratory's remote site code when signing out remotely. Print it on
the report, and list remote sites with who used them.

- **Basis:** CMS memorandum QSO-23-15-CLIA, revised 2026-10-14 (remote review of digital data and
  images; the report indicates the remote site location, a coding system allowed; glass slides and
  cytology images outside it; United States). Guidance with enforcement discretion, not a rule; the
  proposed rule CMS-3478-P (published 2026-10-08) is a proposal. Read the cited text again before
  building.
- **Depends on:** Sign out a case and issue the report.
- **Patient information:** none beyond the report.
- **Leaves out:** device and software version records, which only a proposal asks for.

### Machine-readable copy of each report version

Create downloadable JSON for each signed report version, from the same frozen record as the PDF.
Document and version the format. Each section uses a code the laboratory sets. Staff and portal
accounts can download it.

- **Depends on:** Sign out a case and issue the report.
- **Port from:** OpenBGA QM LIMS `reporting/certificate_data.py`.
- **Patient information:** the copy holds what the PDF holds; each download is an access record.
- **Leaves out:** shipped section codes ([open decision](#open-decisions) 5).

### Outbound message outbox and resend

Write an outbox entry for each administrator-configured export target in the same transaction as
the signed report version. Keep the kind, target, source version, payload checksum, state,
attempts, next attempt and last error class. Show sent and failed messages and require a reason to
resend. Add Outbound messages that failed to the [Administrator's
dashboard](#administrators-dashboard).

- **Depends on:** Machine-readable copy of each report version.
- **Port from:** the built outbox (`jobs/outbox.py`, `jobs/models.py`) for its states.
- **Patient information:** outbox rows hold identifiers and checksums, never content (rule 3).
- **Leaves out:** any message format, which comes with its own item.

### Reportable tumors list and registry queue

Queue signed cases matching the laboratory's list of reportable tumors. The laboratory keeps the
codes and code system or diagnosis text rules, its registry and its source. Show time since
sign-out. Record when and how a case was reported, or why it was not reportable. Queue amended
cases again.

- **Basis:** NAACCR, Laboratory Electronic Pathology Reporting Guidelines, version 5.1 (January
  2024, revised March 2024; HL7 v2.5.1; requirements vary by state and province; United States and
  Canada). Registry duties are state law; the product ships no list or deadline.
- **Depends on:** Outbound message outbox and resend; Code systems the laboratory loads.
- **Patient information:** the queue shows case numbers (rule 1).
- **Leaves out:** a shipped list; sending messages (next items).

### HL7 v2 reports to a clinician system

Send HL7 v2 result messages with embedded PDFs for signed versions to one health record system.
Use the outbox and OpenBGA Interface Engine, by file or MLLP.

- **Depends on:** Outbound message outbox and resend.
- **Patient information:** messages carry the report to an authorized destination; outbox rows hold
  identifiers only.
- **Leaves out:** orders from health record systems (Exploring).
- **Skip until:** a laboratory and its clinician system agree to test it with the project ([open
  decision](#open-decisions) 11).

### Registry pathology messages

Send NAACCR version 5.1 pathology messages from the registry queue to one state registry through
the outbox.

- **Depends on:** Reportable tumors list and registry queue.
- **Patient information:** as for the previous item.
- **Leaves out:** other registries; synoptic data in messages.
- **Skip until:** a state registry and a laboratory agree to test it with the project ([open
  decision](#open-decisions) 11).

### Single sign-on for staff

Let staff sign in through the laboratory's optional OpenID Connect provider after linking their
own accounts. The provider creates no accounts and assigns no roles. Second-factor rules and
password confirmations still apply.

- **Depends on:** nothing unbuilt.
- **Port from:** OpenBGA QM LIMS `accounts/single_sign_on.py`.
- **Patient information:** none.
- **Leaves out:** portal accounts; SAML.

### Import of clients, clinicians and the catalog

Preview an import of client organizations, clinicians, case types, procedures, fixatives or
stains, one CSV per kind. Import all rows or none and export in the same formats.

- **Depends on:** Ordering clinicians and their identifiers (built); Case types, procedures and
  fixatives (built); Stain and procedure catalog.
- **Port from:** OpenBGA Lab Ops `dataimport/importing.py`.
- **Patient information:** none: patients and cases are not imported here.
- **Leaves out:** importing patients or past cases (Exploring).

### Accessibility conformance review

Check every page for accessibility in automated browser journeys. Manually check keyboard use and
screen reader labels on the main journeys. Publish what passed review and any known problems.

- **Basis:** 28 CFR §35.200 (WCAG 2.1 Level AA for web content of state and local governments, from
  2027-04-26 or 2028-04-26 by population; United States): a buyer's obligation that sets the design
  target.
- **Depends on:** nothing unbuilt.
- **Patient information:** none.
- **Leaves out:** a conformance claim without an outside audit.

### Languages and regional formats

Prepare the interface for translation, with one additional language contributed as a worked
example. Let the laboratory choose report and label languages and formats for dates, times and
name order.

- **Depends on:** nothing unbuilt.
- **Patient information:** none.
- **Leaves out:** translated page help beyond the worked example; right-to-left layouts.
- **Skip until:** the maintainers choose the first further language and a reviewer for it ([open
  decision](#open-decisions) 12).

### Clinical sections and tests with result components

Set up clinical pathology sections such as chemistry, hematology, coagulation, urinalysis,
microbiology and serology under the laboratory's names. Keep specimen types with their containers,
units and versioned tests with numeric, choice or text result fields beside the stain catalog.

- **Depends on:** nothing unbuilt.
- **Port from:** OpenBGA Veterinary LIMS `catalog/models.py`, `catalog/revisions.py` and
  `catalog/services.py`.
- **Patient information:** none.
- **Leaves out:** orders and results (next item); reference intervals.

### Clinical specimens, orders and results

Use a clinical case type to record specimens and order tests from the catalog. Work from section
lists and record numeric, choice or text results with the laboratory's reference intervals by sex
and age. Keep the interval with the result. Have someone other than the entrant review it, then
print it in the case report.

- **Depends on:** Clinical sections and tests with result components.
- **Port from:** OpenBGA Environmental LIMS `analytical/` (results with revisions kept); OpenBGA
  Veterinary LIMS reference intervals once built there.
- **Patient information:** as for surgical cases; results are clinical data (rule 4).
- **Leaves out:** instrument interfaces, runs and quality control statistics, microbiology,
  critical values beyond the call log.

## Exploring

These ideas wait for a laboratory need or a decision before the project schedules work.

- Preliminary reports before sign-out.
- Second review and intradepartmental consultation records.
- Importing a laboratory's licensed electronic cancer protocol files ([open
  decision](#open-decisions) 4).
- Orders from health record systems (HL7 v2) and a documented API for client systems.
- Ordering from the client portal with a printable requisition.
- Direct printing to cassette and slide printers in their own printer languages.
- Rapid on-site evaluation of fine-needle aspirations.
- Autopsy and bone marrow cases.
- Working offline or on a poor connection.
- Importing patients and past cases from an earlier system.
- Equipment register, reagent and antibody lots, and quality events beside cases ([open
  decision](#open-decisions) 13).
- Device and software version records for remote review, if the proposed rule is adopted.

## Not planned

| Left out | Why |
| --- | --- |
| Interpreting slides, images or results, suggested diagnoses, automated scoring, automatic release of diagnoses | The product stores and presents what people record; a pathologist makes and signs every diagnosis |
| Whole-slide image viewing, storage and analysis | Image systems do this; the product links to them |
| Claims, payments, denials and collections | They belong in the laboratory's billing system; the product exports charge lines |
| Blood bank and transfusion | Out of scope for this product |
| Dictation and speech recognition | Other tools do this |
| Document control, training, competency, proficiency testing, internal audits and corrective action | OpenBGA Lab Ops keeps quality records for a laboratory |
| A patient portal | Reports go to authorized clients; patients' requests follow the laboratory's own process |
| AI features | Not asked for by evidence, and they would add a data processor |
| Several laboratories in one installation | One laboratory per installation |
| Hosting, backups, network controls and physical safeguards | They belong to whoever deploys. See [operations](operations.md) |

## Open decisions

Use the listed defaults until the maintainers decide.

| # | Decision | Default applied |
| --- | --- | --- |
| 1 | Case number format | The case type's prefix, a two-digit year, a hyphen and a six-digit sequence per prefix that starts again each year (`S26-000123`). Parts, blocks and slides extend it (`S26-000123-A1-2`), report versions too (`S26-000123-R2`) |
| 2 | Whether labels print the patient's name | No, until the laboratory turns it on per label kind; printing a named label needs Can view patient information |
| 3 | Whether reports travel by email | No: email carries a notice naming the case number and a portal link |
| 4 | Whether to ask the publisher of the cancer protocols for a licence or a written answer on importing a laboratory's own protocol files | No import; laboratories build their own templates; the item stays in Exploring |
| 5 | Whether the product ships any terminology content, such as report section codes | No, until a maintainer reads each licence in full; the laboratory loads its own |
| 6 | Whether the product ships retention periods, turnaround targets or workload limits | No. The laboratory enters its own; the demonstration's are marked |
| 7 | Whether a signed report can be held back before the client sees it | No hold by default; a later item may add a hold with a recorded reason |
| 8 | Whether patients get portal accounts | No; patients' requests for reports follow the laboratory's process |
| 9 | Whether charge codes from licensed code sets may appear in the demonstration and tests | No: only invented charge codes, marked as demonstration values |
| 10 | Whether a cytotechnologist may release negative gynecologic cases | The laboratory lists the categories a cytotechnologist may release; none until it does |
| 11 | Whether to pursue HL7 reports to clinician systems and registry messages | Later, each waiting for a partner willing to test it |
| 12 | Which further language comes first | None until chosen |
| 13 | Which OpenBGA product keeps nonconformance, equipment, competency and proficiency records for a pathology laboratory | OpenBGA Lab Ops; this product keeps holds, controls and the cytology program records |

## Sources

The sources are U.S. federal texts unless another jurisdiction is listed. They explain the basis
for the planned work. Each laboratory identifies the rules, accreditation requirements and
contracts that apply to it.

| Source | Read | Note |
| --- | --- | --- |
| [42 CFR §493.1105](https://www.ecfr.gov/current/title-42/part-493/section-493.1105), retention requirements | 2026-12-08 | eCFR text as of 2026-12-01. Pathology reports 10 years, histopathology slides 10, cytology slides 5, blocks 2 years; tissue remnants until a diagnosis is made |
| [42 CFR §493.1232](https://www.ecfr.gov/current/title-42/part-493/section-493.1232), specimen identification and integrity | 2026-12-08 | eCFR text as of 2026-12-01 |
| [42 CFR §493.1241](https://www.ecfr.gov/current/title-42/part-493/section-493.1241), test request | 2026-12-08 | eCFR text as of 2026-12-01. Requisition content; oral requests with written authorization solicited within 30 days; (c)(7) Pap smear history |
| [42 CFR §493.1242](https://www.ecfr.gov/current/title-42/part-493/section-493.1242), specimen submission, handling and referral | 2026-12-08 | eCFR text as of 2026-12-01. (b) date and time of receipt; (c) referral to certified laboratories |
| [42 CFR §493.1273](https://www.ecfr.gov/current/title-42/part-493/section-493.1273), histopathology | 2026-12-08 | eCFR text as of 2026-12-01, as amended 2023-12-28. Controls, remnants, signatures, nomenclature |
| [42 CFR §493.1274](https://www.ecfr.gov/current/title-42/part-493/section-493.1274), cytology | 2026-12-08 | eCFR text as of 2026-12-01. Rescreening, correlation, five-year review, statistics, workload limits |
| [42 CFR §493.1283](https://www.ecfr.gov/current/title-42/part-493/section-493.1283), test records | 2026-12-08 | eCFR text as of 2026-12-01 |
| [42 CFR §493.1291](https://www.ecfr.gov/current/title-42/part-493/section-493.1291), test report | 2026-12-08 | eCFR text as of 2026-12-01. Report content, release, alerts, referral, corrected reports, patient access |
| [45 CFR §164.312](https://www.ecfr.gov/current/title-45/part-164/section-164.312), technical safeguards (HIPAA Security Rule) | 2026-12-08 | eCFR text as of 2026-12-01, last amended 2013-01-25 |
| [ONC, information blocking FAQ on delays](https://healthit.gov/faq/when-would-delay-fulfilling-request-access-exchange-or-use-ehi-be-considered-interference-under/) | 2026-12-08 | Updated 2025-09-12. A policy delaying the release of laboratory results for clinician review is likely an interference |
| [21 U.S.C. §360j](https://www.law.cornell.edu/uscode/text/21/360j), subsection (o)(1)(D) | 2026-12-08 | Cornell LII copy. Software that transfers, stores, converts or displays laboratory data and findings is excluded from the device definition unless it interprets or analyzes them |
| [10 NYCRR §58-1.11](https://www.law.cornell.edu/regulations/new-york/10-NYCRR-58-1.11), reports and records (New York State) | 2026-12-08 | Cornell LII copy. Tissue pathology reports, tissue blocks and histopathology slides 20 years; cytology slides 7 years with an abnormality, 3 without |
| [RCPath and IBMS, G031 The retention and storage of pathological records and specimens](https://www.rcpath.org/static/049ea966-df5c-4a9f-9353ba24a69bb808/bd7ed2ba-8e77-4a2d-8c3ae7e74f3aaaa0/g031-The-retention-and-storage-of-pathological-records-and-specimens.pdf), version 6 (United Kingdom) | 2026-12-08 | October 2025, review October 2029. A recommendation, not law: 30 years for items forming part of the primary record, such as tissue blocks |
| [CMS, QSO-23-15-CLIA revised](https://www.cms.gov/files/document/qso-23-15-clia-revised-2026-10-14.pdf) | 2026-12-08 | Revised 2026-10-14. Guidance with enforcement discretion: remote review of digital data and images, the remote site on the report by address or code. Its cytology end date shows tracked changes; confirm with CMS |
| [Federal Register, CMS-3478-P](https://www.federalregister.gov/documents/2026/10/08/2026-20613/clinical-laboratory-improvement-amendments-of-1988-clia-virtual-access-gynecologic-cytology) | 2026-12-08 | Proposed rule published 2026-10-08, comments closed 2026-12-07. A proposal, not in force; read by the project's research, not relied on for any item |
| [College of American Pathologists, cancer protocol templates](https://www.cap.org/protocols-and-guidelines/cancer-reporting-tools/cancer-protocol-templates) | 2026-12-08 | Terms of use: computerized use only as a single text document, not as discrete data fields; any use in pathology information systems needs a written licence |
| [Commission on Cancer, Optimal Resources for Cancer Care, 2020 Standards](https://accreditation.facs.org/accreditationdocuments/CoC/Standards/Optimal_Resources_for_Cancer_Care.pdf) | 2026-12-08 | Effective January 2020, updated March 2026. Standard 5.1: each diagnostic parameter pair listed on its own line; binds accredited cancer programs |
| [NAACCR, Laboratory Electronic Pathology Reporting Guidelines, version 5.1](https://www.naaccr.org/wp-content/uploads/2024/04/NAACCR-EPath-Reporting-guide_v51_Revised_20240328.pdf) (United States and Canada) | 2026-12-08 | January 2024, revised March 2024. HL7 v2.5.1 |
| ISO 15189:2022, Medical laboratories: requirements for quality and competence (international) | 2026-12-09 | Read in the final draft (ISO/FDIS 15189, August 2022) only; the published text is sold by ISO. Clauses 3.30 (turnaround time), 5.5 d) and its note (quality indicators), 7.4.1.3 (critical result reports), 7.4.1.8 (amended results), 8.8.2 (monitoring quality indicators), 8.9.2 c) (indicators as management review input) |
| [The Royal College of Pathologists, Key performance indicators: proposals for implementation](https://www.rcpath.org/static/a428b2af-7ae9-42da-bf9343e184ee05cf/Key-Performance-Indicators-Proposals-for-implementation-Current-version.pdf) (United Kingdom) | 2026-12-09 | July 2013. KPI 6.4: share of cellular pathology cases reported within 7 and 10 calendar days of the procedure, published monthly; KPI 6.5: cases unreported after 20 calendar days. Later replaced by key assurance indicators; a recommendation, not law |
| [28 CFR §35.200](https://www.law.cornell.edu/cfr/text/28/35.200), web and mobile accessibility of state and local governments | 2026-12-08 | Cornell LII copy. WCAG 2.1 Level AA from 2027-04-26 for public entities of 50,000 people or more, from 2028-04-26 for smaller ones and special districts |
| Published requisition forms, specimen handling guides and user guides of pathology laboratories in the United States, Canada and the United Kingdom | 2026-12-08 | Read for the fields a requisition carries, labelling practice and bench steps. Not named here, since this page describes no particular laboratory; the maintainers' research notes list them |
