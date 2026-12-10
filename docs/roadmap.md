# OpenBGA Pathology LIMS roadmap

This roadmap is the one list of planned work. It lists what is built, what comes Next and Later in
the order the project intends to take it, and what is only being explored. It carries no dates, and
the order can change as laboratories use the software. Reviewed 2026-12-08.

[Product scope](product.md) describes what the application does and plans to do, and
[workflows](workflows.md) how staff and clients use it. This page holds only what is planned.

## What the planned work claims

OpenBGA Pathology LIMS records what people did and refuses steps taken out of order. It does not
make a laboratory accredited, compliant, certified or validated, it is not presented as a medical
device, and no planned item should be read, built or described that way. It stores and shows what
people record: it does not interpret slides, images or results, suggest a diagnosis, or release a
diagnosis no pathologist signed. Say what the software records or checks. Where an item cites a
standard or a rule, it says which clause the record supports, never that the laboratory meets it.

Retention periods, turnaround targets, workload limits, interpretation categories, reportable
lists, charge codes and prices are the laboratory's settings. The product ships none of them as a
default, and the demonstration's values are marked as demonstration values. Code sets and report
templates that need a licence (procedure codes, clinical terminologies, staging manuals, cancer
reporting protocols) are not shipped: the laboratory enters or loads its own under its own licence.
A proposal, or a rule that is not yet in force, is named as such.

## Patient information in every item

The product holds the protected health information of human patients. Everything in the
repository, the demonstration, tests and screenshots is synthetic. Every item that shows or stores
patient information follows these rules, and its **Patient information** line says what applies:

1. A patient's names, date of birth, identifiers, address and phone are fields marked with
   `core.patient_information.mark`. Staff see them only with **Can view patient information**
   (`view_patient_information`), one reveal at a time, through `core.reveal_confirmation.may_reveal`,
   and each reveal is an access record (`core.access.note`). A page shows the case number, the
   patient number, sex and the age as a range that stays the same across a birthday, to every
   reader; a clinical age is shown only through a reveal on these terms (`patients.ages`, the one
   age rule).
2. A client portal account sees the patient of its own organization's cases; each case page and
   report it opens is an access record in the client capacity.
3. Marked values never appear in audit payloads, logs, kept typing or email notices. A notice names
   a case number only. A clinician's name and contact details are kept out of audit payloads, logs
   and notices in the same way.
4. Narrative fields (clinical history, gross description, diagnosis, comments, reasons) are audited
   as written; their help says not to repeat a patient's name or identifiers there.
5. Lists and search results that would show a patient's name show it only to holders of the
   capability; search by an identifier matches its exact value only.
6. Demonstration patients are invented and marked as demonstration records wherever they appear.

## Dashboards

Each staff role and the client portal has a start page of its own. A dashboard item names the role
as the code does, the decisions its page supports, and a table of its figures with the item that
adds each one, so a page grows as the workflow is built and its whole design is decided now. A
step that adds figures to a page says so in its Delivers line and defines nothing again: the
dashboard item's table holds the definition. Every dashboard follows these rules.

1. A page answers, in this order: what is waiting for this person (Work), what is about to go
   wrong (At risk), and, only for roles that manage the laboratory's work, how the laboratory is
   doing (Performance). A section with no figures is left out. A page holds about seven figures,
   queues grouped by area as the built dashboard groups them; a role that needs more gets a
   dashboard and a separate page.
2. One page per role. A person with several roles sees the page of the first role they hold, in
   the order of `accounts.roles.ROLES`, that has a page, and can switch to another of theirs; the
   choice is kept as a preference (`core.preferences`) and never widens what they may see.
3. A work figure counts the rows of an existing list, read through the same selector with the
   same filter, and links to that list with the filter applied, so the count on the page equals
   the rows on the list at the moment of reading; a test opens every link and compares. Where the
   list lacks the filter, the dashboard item adds it to the list. Beside the count it shows how
   many rows are at a priority placed before the laboratory's default priority in its order (a
   filter the item adds to the list where missing) and how long the oldest has waited, from the
   stored time its definition names.
4. A figure counts only records the person may open, through the scope helpers the lists use
   (`cases.selectors.readable_cases` and the selectors built on it; `clients.portal.client_scope`
   and `current_access` in the portal). A role's page holds only the work that role does; the
   lists still authorize every request.
5. No patient identifier appears on a dashboard: no name, date of birth, patient number or
   identifier, and no narrative field (clinical history, notes, reasons), which can hold one in
   spite of its help. A list of the oldest items shows case numbers, part, block and slide
   identifiers and times. No figure is broken down by a patient's sex, age or diagnosis. Small
   counts are shown as they are: every count is over records the reader may already open, and no
   figure leaves the application by export, email or notice. A later figure that would leave the
   application, or count records the reader may not open, states its own rule for small counts
   first.
6. Figures come from stored times and events (received, grossed, created, cut, stained, checked,
   rejected, sent back, assigned, signed), never from when a record was last saved. A figure that
   needs a time the product does not store waits for the item that stores it.
7. Days are laboratory dates in the laboratory's time zone (`cases.days`). Working days and
   holidays arrive with Turnaround targets and overdue cases; until then ages are shown in hours
   and calendar days. Thresholds (time in fixative, days before a case counts as delayed) are
   laboratory settings with no default: a figure whose setting is empty is absent, and the
   demonstration's values are marked as demonstration values.
8. A performance figure states its numerator, denominator, clock, calendar and period, shows the
   previous period beside the current one, and leaves out cancelled cases and, outside the
   demonstration (a database `core.demo` recognizes as sealed), demonstration records. Work and
   risk figures count demonstration records like any other, marked as on the lists. The software
   counts; the laboratory judges what a figure means, and no figure is presented as compliance.
9. The page is calculated on each request and shows when. Its answer is `no-store` like every
   signed-in page, and no figure is kept in a server cache. Each figure is one aggregate query, and
   a test holds each role's page to a fixed number of queries with 1 case and with 40. Period
   figures are calculated on request over indexed stored times; storing monthly counts is a later
   change if a test shows the need.
10. States: a section with nothing waiting says so plainly, as good news; a section whose reading
    fails shows an error notice in its place while the others still draw, and the failure is logged
    without record content; a section whose step is not built, or whose setting is empty, is
    absent rather than empty. Pages are drawn by the server.
11. Presentation follows the [interface standards](ui-standards.md): both themes, phone and
    desktop, keyboard, a tone always with its words, and each figure's definition in the Queue
    definitions sheet. A trend is a small table of periods with the previous period beside each;
    the interface standards draw no charts and a dashboard adds none.
12. Left out of every dashboard: a dashboard builder, per-person arrangement of figures, real-time
    push or automatic refresh, export to business-intelligence tools, comparison between
    laboratories and forecasts.
13. A dashboard item is done when, besides what
    [How work is taken](#how-work-is-taken-from-this-list) asks, the demonstration seed makes every section of each page it touches show something, the
    count and query tests pass, a browser journey opens each role's page and one link from each
    section, and the dashboard's page help (`docs/pages/core/dashboard.json`) defines every figure.

## How work is taken from this list

Each item is one journey a person can complete. It says what it delivers, what it depends on, what
it deliberately leaves out, and which code in a sibling OpenBGA project it can port from. Where a
rule, a standard or a published recommendation is the reason for an item, a Basis line names it with
its jurisdiction, and [Sources](#sources) gives the texts and the dates they were read. Read the
cited text again before building, because rules change. An item marked "read the cited text again
before building" rests on a text the project read only second-hand or in part.

An item is ready when everything under "Depends on" is built and it carries no "Skip until" line.
Take the first ready item in Next, then in Later, and never an Exploring item. A "Skip until" line
means the whole item waits for something only the maintainers or a real laboratory can supply: a
policy decision, real-world input, a licence, new spending or new access. Skip it and go on to the
next ready one. Where an [open decision](#open-decisions) has a default, build to the default.

An item is done when what it delivers works on the public demonstration with synthetic data, at
desktop and phone widths and in both themes, with the server checking who may do each step, an
audit event for each change, tests, a browser journey, page help, a changelog entry and
demonstration records that show it. Bench and sign-out pages are desktop work, and they still hold
on a phone: no sideways scroll, 44 px targets, the main action in the thumb bar. Things under
"Leaves out" are not part of it. Where a port is named, read the sibling's code from its Git ref,
take the mechanism and rewrite the domain: do not copy another product's vocabulary or rules. When
an item ships, move it to Built in the same change, and update [product scope](product.md) and
[workflows](workflows.md) where they mark it planned.

## Built

| Area | What is in place |
| --- | --- |
| Application shell | Sidebar navigation, a dashboard with work queues by role, lists with filters, saved layouts and page sizes, dialogs and forms that work on a phone with a thumb bar and 44 px targets, and light and dark themes |
| Laboratory profile | The laboratory's name, address, contacts, logo, certificates, director, security and privacy contacts and a retention statement, kept by an administrator |
| Accounts and sign-in | Staff and client portal accounts, closed sign-up, authenticator sign-in with recovery codes and a rule that can require it, password rules, limits on failed sign-ins, session limits with a warning, a list of each person's sessions, sign-in history, compromised-password marking, deactivation with a record of what the account held |
| Roles and capabilities | Staff roles Administrator, Laboratory supervisor, Accessioning and client services, Pathologist, Pathologists' assistant, Histotechnologist, Cytotechnologist and Billing, checked on the server; capabilities as explicit grants to a person or a group, with an optional last day; one capability defined, Can view patient information |
| Patient-information safeguards | The capability Can view patient information, which no role implies; a second-factor rule that can cover its holders; an optional confirmation before the first reveal in a session; patient facts on Security settings; access records the database refuses to change or delete; answers to signed-in sessions never stored by browsers; fields marked as patient information kept out of kept typing, email, logs and audit payloads ([safeguards](safeguards.md)) |
| Client organizations | Organizations of a pathology laboratory's kinds (physician and specialty practices, clinics, surgery centers, hospitals and health systems, referring laboratories, research institutions, public health agencies, internal departments) with a specialty, parents, account numbers, sites, contacts with responsibilities, and a timeline |
| Ordering clinicians | Clinicians kept by accessioning and client services or a supervisor, with credentials, phone, fax, email and the preferred contact for urgent findings; the client organizations and sites each works at, ended and restored rather than deleted; identifiers stored exactly as written under a scheme from the laboratory's list, a duplicate within a scheme confirmed by the person who saves it; search by name or exact identifier; a Clinicians panel on each organization's page; names and contact details recorded in the history only as given or changed. Identifier schemes are kept by a supervisor, with a starter that setup loads |
| Patients | Patients recorded by accessioning and client services or a supervisor and numbered `PT-000123` from a counter that never reuses a number, with names, date of birth (or an age, recorded as an estimated date), sex from the laboratory's list, address and phone, and any number of identifiers under the laboratory's patient schemes with an optional issuer, a duplicate within a scheme confirmed by the person who saves it; found by patient number or exact identifier, or by name and date of birth by holders of Can view patient information; every staff role sees the number, sex and age (as a range), and holders reveal each identifying detail one at a time, each an access record; corrections with a reason; deactivated, never deleted ([safeguards](safeguards.md)) |
| Cases and specimen parts | Accession a requisition for a recorded or new patient and a client organization, number the case and its lettered parts, attach the scan, and find the case by number, submitter’s reference or receipt details. The case keeps the patient’s sex and age at collection. [Accessioning workflow](workflows.md#accession-a-case-with-its-specimen-parts) |
| Grossing and blocks | A grossing queue by priority and receipt; for each part the gross description, how it was submitted, whether tissue is kept, inking and decalcification notes, gross photographs, and who grossed it when; blocks numbered in order within their part (`A1`, `A2`) with a note of what each holds and who created it when, added later without renumbering, withdrawn with a reason and never renumbered or reused. [Grossing workflow](workflows.md#gross-description-and-blocks-submitted) |
| Slides and their stains | A microtomy queue of blocks without slides by priority and receipt; slides cut from a block numbered in order (`A1-1`, `A1-2`), or made from a part directly for touch and smear preparations (`A-1`), each with its kind and its stain from the catalog (the default stain filled in), the stain's catalog revision kept on the slide, and who cut it when; one block or the first slides of a whole case at a time; a block with slides can no longer be withdrawn. [Microtomy workflow](workflows.md#cut-slides-and-order-stains-on-them) |
| Staining and checking | A staining and checking queue by priority and receipt; slides recorded stained and checked against their block, each step once with who and when, several at a time or one by its identifier typed or scanned; a slide rejected with a reason and, where asked, cut again in its place from the same block; the case Ready for review, worked out, once every part is grossed, every block has a slide and every stained slide is checked, leaving the histology queues; a ready case sent back to histology with a reason and marked ready again. [Staining and checking workflow](workflows.md#record-stained-slides-and-mark-the-case-ready) |
| Client portal | Portal accounts that belong to one organization, with access to the whole organization or to listed sites and an optional last day |
| Reference data | The laboratory's case types with the prefix of their case numbers, procedures, fixatives, priorities in order with one default, and patient sex values with one that means unknown, kept by a supervisor under Reference data with codes that never change, retired instead of deleted, every change audited with its reason; `setup_lab` loads a small starter of each |
| Stain and procedure catalog | The stains and procedures the laboratory performs (routine, special stains, immunohistochemistry, in situ hybridization, other procedures) with whether each run needs a control slide, a note for staff and one stain marked as the default for new blocks; every change of what a stain is (name, kind, control slide, note) kept as a numbered revision that never changes, with its checksum, so slides and orders keep what they were made against; retired, not deleted |
| Audit and access records | An attributed, append-only change history with request identifiers; access records of what a person opened; sign-offs that keep exactly what was signed with a checksum |
| Platform | Page help on every page, announcements, What's new and the changelog, attachments inspected and given a checksum, scheduled jobs run by one command with an email outbox that retries, and a synthetic demonstration with a reset |
| Release checks | Linting, formatting, unit and browser tests, migration and deployment checks, page-help coverage, static analysis, a dependency audit and a secrets scan on every pull request |

## Why this order

Next builds one complete journey before anything is widened: a client organization and its
ordering clinician, a patient, a case accessioned with its specimen parts, the gross description
and the blocks submitted, slides and the stains ordered on them, the case handed to its
pathologist, the diagnosis, sign-out, a versioned report, the client reading it in the portal and
a notice that it is there. Each item adds one step of that journey, so the demonstration shows a
working surgical pathology laboratory after the last of them.

The [dashboards](#dashboards) come early, once a case can be handed to its pathologist, because
each role starts its day from its own page. The first dashboard items count the work that is
built (grossing, microtomy, staining and checking, accessioning, the installation's upkeep), and
each dashboard that needs a later step sits after it. Every later step that adds figures to a
page says so, and the dashboard's table names them all, so no page waits for the end of the list
and none is designed twice.

Later widens the journey in the order the research found laboratories need it. First the
safeguards and corrections that real patient records need (emergency access, deficiencies,
corrections, merging, access review), then labels and barcode tracking at each station with runs
and controls, then what follows a report (copy-to recipients, addenda, amendments, the call log),
then further work ordered from the microscope, cytology with its screening, workload and rescreen
records, consultation and intraoperative cases, structured reporting with templates the laboratory
builds, storage and retention of blocks and slides, and charge capture. The item "Charge lines and
their export" completes the first version. Exchange with other systems follows (identifiers from
other systems and slide image links, remote review records, a machine-readable report, an outbox,
registry lists and messages that wait for a partner), then what other markets need, and last the
clinical pathology sections.

Assistant access was added on 2026-12-09 ([open decision](#open-decisions) 14). People who use an AI
assistant for their work want it to look up where a case stands without copying text by hand, and
the Model Context Protocol is the common way an assistant connects to an application. The server is
part of the application, is off until the laboratory switches it on, and acts as the signed-in
person with that person's permissions. Its three items, for staff accounts, sit in Later after
access review ([open decision](#open-decisions) 15), so that sign-out, reports and the workspace
where reviewers read access records exist first. Connections come first, with nothing about a case
leaving. Case look-ups follow, and then clinical text and patient identity. In this product nearly
every answer is patient information: a case number with its dates points to one patient's record
whether or not a name is sent. So nothing about a case reaches an assistant until the laboratory has
recorded, for that assistant, that an agreement covers it, and each further kind of content is a
setting that starts off. Each call is checked as the person stands at that moment, by the rules of
the page that shows the same record. Nothing is accessioned, grossed, diagnosed, signed out or
released through an assistant, and assistant access adds no figure of its own.

## Next

### Pathologist assignment and worklist

- **Delivers:** assignment of a case to a pathologist by a supervisor or a pathologists' assistant,
  or by a pathologist taking it, each recorded with who and when; reassignment with a reason. Each
  pathologist's worklist lists their cases ready for review, then those still in histology, by
  priority and received time, with the case type, client, parts and days since receipt; an
  unassigned list for supervisors. On a phone the worklist reads as stacked rows.
- **Depends on:** Record stained slides and mark the case ready (built).
- **Patient information:** worklist rows show the case number, patient number, sex and age; the
  patient's name for holders of the capability (rule 5).
- **Leaves out:** assignment rules by specialty or client; workload counts; second review
  (Exploring).

### Dashboards by role, starting with the histology bench

- **Delivers:** the frame the [dashboard rules](#dashboards) describe (a page per role, the role
  switch, the Work, At risk and Performance sections, the time of calculation, the error and absent
  states, and the count and query tests for every figure), with the pages of the Pathologists'
  assistant (`pathologists_assistant`) and the Histotechnologist (`histotechnologist`). The
  Pathologists' assistant's page answers which case to gross next and which specimens have waited
  in fixative too long; the Histotechnologist's page answers what to cut, stain or check next and
  which slides or cases came back. The Pathologist (`pathologist`) page shows the grossing figures
  until [Pathologist's dashboard](#pathologists-dashboard). The queue Active organizations without
  an active contact and the Recently added organizations panel stay on the pages of the roles that
  see them today. A role with no figures yet sees the announcements and a line saying that no work
  is counted for its role on this page. The lists gain the filters the figures open: a priority
  choice for any priority before the default on the grossing, microtomy and staining queues;
  Waiting for (staining, checking, cutting again, sent back) on the staining queue; and In fixative
  longer than the limit on the grossing queue, with the setting Longest time in fixative before
  grossing, in hours, kept by an administrator on the laboratory profile, empty by default.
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

- **Delivers:** the Laboratory supervisor (`supervisor`) page on the [dashboard rules](#dashboards),
  for three decisions: where work is piling up and where to move people, which cases are stuck or
  came back, and whether slide rework is rising. Adds a Rejected slides list under Staining and
  checking, for supervisors and histotechnologists: each rejected slide with its case number, its
  stain, who rejected it when and the reason, filtered by dates; and an Open choice (any status
  before sign-out) on the case list's status filter.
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

- **Delivers:** the Accessioning and client services (`client_services`) page on the [dashboard
  rules](#dashboards), for two decisions: which open cases lack what their report and its
  delivery need, and whose details to complete so that urgent findings and reports reach someone.
  The built queue Active organizations without an active contact and the Recently added
  organizations panel move to this page and leave the other roles' pages. The case list gains
  the filters Files (none) and Ordering clinician (none), and the clinician list Urgent contact
  (not recorded).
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

- **Delivers:** the Administrator (`admin`) page on the [dashboard rules](#dashboards), opened
  first by an Administrator, who switches to the page of any operational role. It answers what in
  the installation needs fixing today, which accounts do not meet the laboratory's second-factor
  rule, and which of the laboratory's certificates to renew.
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

- **Delivers:** the Pathologist (`pathologist`) page on the [dashboard rules](#dashboards), for
  three decisions: which case to review next, what still holds the pathologist's cases, and what
  they owe clinicians (calls and amendments). Adds Unassigned cases ready for review to the
  Pathologists' assistant's and the Laboratory supervisor's pages. "My" means assigned to the
  signed-in pathologist. Waiting times run from receipt, because the product works out when a case
  became ready rather than storing it.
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

- **Delivers:** the diagnosis page for the assigned pathologist: the clinical history, the parts
  with their gross descriptions, blocks and slides on one side; on the other, a diagnosis for each
  part, or one diagnosis covering several parts, an optional microscopic description and a
  comment, saved as a draft that the pathologist can return to. A preview shows the report as it
  will read. Drafts keep their history. Pathologists without Can sign out cases can prepare drafts
  for a holder.
- **Basis:** 42 CFR §493.1273(e) (acceptable terminology of a recognized system of disease
  nomenclature; the wording is the laboratory's; United States).
- **Depends on:** Pathologist assignment and worklist.
- **Patient information:** the page reveals the patient's identity to holders of the capability
  for identification at review (rule 1); rule 4 for diagnoses and comments.
- **Leaves out:** coded diagnoses (Code systems the laboratory loads); structured findings
  (Structured findings on cases and reports); snippets; previous cases (Previous cases of the
  patient).

### Sign out a case and issue the report

- **Delivers:** the capability **Can sign out cases** (`sign_out_cases`), with its migration. A
  holder with the Pathologist role signs out a case assigned to them by entering their password
  again (a sign-off with the meaning Signed out). Sign-out is refused while a part has no diagnosis
  or a slide is not checked, and to anyone else. Signing issues the first report version
  (`S26-000123-R1`): a frozen copy of what it reports, a PDF made from that copy and its SHA-256
  checksum, never changed. The PDF carries the laboratory's name and address where the work was
  done, the case number and page numbers on every page, the patient's name and an identifier, sex and
  age, the client and ordering clinician, collected and received dates, the clinical history, each
  part with its source, gross description, microscopic description, diagnosis and comment, who signed
  and when, and a clear end of report. The case becomes signed out. Staff read and download the
  version from the case. The report is released at sign-out; nothing holds it back
  ([open decision](#open-decisions) 7).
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

- **Delivers:** in the client portal, a list of the cases the portal account may see (its
  organization's cases as the ordering client, narrowed to its sites when its access is narrowed),
  with the case number, the patient's name, the submitter's reference, collected date and status
  (received, in progress, signed out), searchable by case number, reference or patient name; each
  case's signed report versions to read and download, the current one marked. Nothing unsigned is
  shown. Another organization's case answers as not found. Phone first: the list reads as stacked
  rows and the report opens in one tap.
- **Basis:** 42 CFR §493.1291(f) (results released only to authorized persons; United States).
- **Depends on:** Sign out a case and issue the report.
- **Port from:** OpenBGA Environmental LIMS `reporting/portal_views.py` (every query starts from the
  signed-in client); the built `clients/portal.py`.
- **Patient information:** rule 2: each case page and download is an access record in the client
  capacity; the portal never shows drafts, notes or staff names beyond the signer.
- **Leaves out:** copy-to organizations; results shown as data on the page; ordering from the
  portal; patient accounts ([open decision](#open-decisions) 8).

### Client portal home with its cases and reports

- **Delivers:** on the portal home, above the organization's sites and contacts, the figures below
  on the [dashboard rules](#dashboards), for two decisions: which reports to read now, and which
  cases are still with the laboratory. The portal case list gains the filters the figures open. An
  account without a portal grant in force sees no figures, as it sees no cases.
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

- **Delivers:** when a version is signed, an email notice through the outbox to each portal account
  of the ordering organization that may see the case and has not turned the notice off, and to
  contacts with the Results and reports responsibility who have an email address. The notice names
  the laboratory and the case number and links to the portal. The demonstration keeps email off and
  shows the notices as not sent.
- **Depends on:** Reports in the client portal.
- **Port from:** the built outbox (`jobs/outbox.py`, `jobs/registry.py` `NOTICE_TOPICS`).
- **Patient information:** rule 3: the notice carries no patient name, identifier, diagnosis or
  clinician name; the outbox refuses data naming a marked field.
- **Leaves out:** the report attached to the email ([open decision](#open-decisions) 3); text
  messages; fax.

## Later

### Emergency access to a case's patient information

- **Delivers:** the capability **Can use emergency access** (`use_emergency_access`). On a case
  whose patient information is hidden from them, its holder starts emergency access with a reason
  from a list and in their own words, confirms it is them, and for a limited time the laboratory
  sets can reveal that case's patient information. Each use is recorded, sends a notice to the
  people the laboratory names, and waits for another person's review on a list of uses. Adds
  Emergency access uses awaiting review to the [Administrator's
  dashboard](#administrators-dashboard).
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

- **Delivers:** deficiency reasons as a supervisor's list; a deficiency raised on a case or a part
  (unlabelled or mislabelled container, container and requisition do not match, missing requisition
  or clinical history, fixative problem, leaked container, and the laboratory's own) with a note; a
  held case or part cannot be grossed or signed out until the deficiency is resolved: accepted with
  a note, relabelled after the client confirmed, or rejected. Each contact with the client is
  recorded (whom, by whom, when, how). An oral request is flagged until the written authorization is
  attached, and a list shows oral requests older than the laboratory's limit. A rejected part takes
  no blocks. The report states the condition and disposition of each part that did not meet the
  laboratory's criteria. Adds the figures the [Accessioning and client services
  dashboard](#accessioning-and-client-services-dashboard), the [Laboratory supervisor's
  dashboard](#laboratory-supervisors-dashboard) and the [client portal
  home](#client-portal-home-with-its-cases-and-reports) name for this item.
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

- **Delivers:** a Quality indicators page for supervisors and administrators, on the [dashboard
  rules](#dashboards) for performance figures: each indicator below for the current month so far
  and each of the 12 months before, as a table with its numerator and denominator, every number
  opening the records behind it. It supports deciding which process to look into and whether a
  change helped; the laboratory sets its objectives and limits and judges the figures, which feed
  its own management review. Adds the setting Days before a case counts as delayed (calendar days,
  empty by default; the demonstration uses 20, marked as a demonstration value), and the Delayed
  cases column of the [Laboratory supervisor's dashboard](#laboratory-supervisors-dashboard).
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

- **Delivers:** corrections of accessioning details after the case is opened, each with a reason
  and the earlier value kept; a case moved to another patient by a supervisor, with a reason, both
  patients' histories showing the move; a part's site or procedure corrected before sign-out;
  cancellation with a reason before sign-out, the number kept. After sign-out the same corrections
  are made through an amendment.
- **Depends on:** Accession a case with its specimen parts (built).
- **Port from:** OpenBGA Environmental LIMS `receipt/corrections.py` (corrections as records with a
  reason).
- **Patient information:** the move records both patient numbers, never names (rule 3); the move
  form shows both patients' identity to holders of the capability only.
- **Leaves out:** splitting or merging cases; changes after sign-out (Amended reports).

### Duplicate patients and merging

- **Delivers:** a list of possible duplicate patients (the same exact identifier, or the same name
  and date of birth) for holders of Can view patient information, and a merge by a supervisor that
  keeps one patient number, moves the cases and identifiers to it with a reason, and leaves the
  other as merged, pointing to the one kept. Merges are listed and shown on both patients.
- **Depends on:** Correct, move or cancel a case.
- **Patient information:** the duplicate list and the merge form reveal identity only to holders of
  the capability, each an access record; the audit records patient numbers only.
- **Leaves out:** undoing a merge, which is a further move of cases with a reason; a master patient
  index shared with other systems.

### Access review

- **Delivers:** the capability **Can review access records** (`review_access_records`). Its holders
  open a workspace of access records, emergency access uses and change events across records,
  filtered by person, record, kind of read and dates; an access report per patient or per person;
  and a signed review with findings as text.
- **Basis:** 45 CFR §164.312(b) (audit controls: record and examine activity; United States).
- **Depends on:** Emergency access to a case's patient information.
- **Port from:** OpenBGA Lab Ops `audit_review/access_views.py`, `audit_review/access_report.py`,
  `audit_review/access_reviews.py` and `audit_review/reviews.py`.
- **Patient information:** the workspace shows patient numbers; the per-patient report reveals the
  patient only to holders of both capabilities, each reveal an access record.
- **Leaves out:** automated alerts on unusual access; export to a security information system.

### Assistant access (MCP), part 1: connections

- **Delivers:** a Model Context Protocol server inside the application, off until an administrator
  switches it on, through which a person connects an AI assistant that then acts as that person and
  as nobody else. An Assistant access page for administrators holds the switch; the staff roles that
  may connect, none at the start; the assistants allowed, as hosts whose client metadata documents
  are accepted and as clients registered by hand with their redirect addresses, also none at the
  start, so nobody connects until the laboratory names a role and an assistant; the longest life of
  a connection, 1 to 90 days and 30 at the start; the days without use after which a connection
  ends, 1 to 30 and 7 at the start; and the calls a connection may make in a minute, 60 at the
  start. Each change asks again who is making it, takes a reason and is recorded. While the switch
  is off, the server's address and its discovery addresses answer as not found, and switching it off
  ends every connection. To connect, a person signs in as they always do, with the second factor
  their account needs, confirms it is them, and approves a page that names the assistant, the host
  they will be sent back to, with a warning when that is their own computer, and what the assistant
  will be able to read. The application is the authorization server for this one address:
  authorization code with PKCE (S256) only, redirect addresses matched exactly, the issuer returned
  with the code, tokens issued for this deployment's address and refused when issued for another,
  kept only as digests, an access token good for at most 15 minutes and a refresh token replaced at
  each use, where a replaced one presented again ends the connection. A client's metadata document
  is fetched over HTTPS, from public addresses only, without following redirects, within a size and
  a time limit. Each person sees their connections on their account pages, with the assistant, the
  day approved, the last use and the end, and ends any of them; administrators see every connection
  and end one with a reason. The server speaks the current revision of the protocol over HTTPS with
  one JSON answer to each request, no session and no stream, checks the request's headers against
  its body and its origin against the deployment's hosts, and also answers clients of the earlier
  revisions that open with a handshake. Each call is checked as the person stands at that moment: an
  account that is deactivated, no longer holds a role allowed to connect, has a password marked as
  compromised or lacks a second factor its rule requires gets no answer, and the application's
  session cookies are never accepted at this address. In this part an assistant can ask one thing,
  whom it acts for: the person's name and roles, the laboratory's name and which kinds of look-up
  the connection may use. Each approval, refusal, renewal, ended connection and call is recorded,
  append-only, with the account, the connection and its assistant, what was asked for by name, the
  outcome and the request identifier, never the content of a request or of an answer; the access
  review workspace lists them with its filters. The Security settings page states whether assistant
  access is on and who set it, and the safeguards reference says what the application does.
- **Basis:** the Model Context Protocol specification, revision 2026-07-28: one address that accepts
  POST and answers in JSON, no session, a discovery call every server answers, request headers that
  match the body, and authorization as an OAuth 2.1 resource server with protected resource metadata
  (RFC 9728), authorization server metadata (RFC 8414), resource indicators (RFC 8707), the issuer
  in the authorization response (RFC 9207) and client ID metadata documents (an Internet-Draft, not
  yet a standard); the same revision deprecates registration of clients by the clients themselves.
  45 CFR §164.312(a)(2)(i) (unique user identification), §164.312(b) (audit controls), §164.312(d)
  (person or entity authentication) and §164.312(e)(1) (transmission security; United States).
- **Depends on:** Access review, for the workspace that lists the records. The public demonstration
  allows no assistant unless its operator names one in a deployment setting, so the tests stand in
  for a connection.
- **Port from:** OpenBGA Lab Ops, assistant access, part 1, where it is built. Where it is not,
  build it here to the behaviour its roadmap states, so that one product can port from the other.
- **Patient information:** none leaves in this part. A record of a connection or of a call names the
  account and the assistant, never a case or a patient.
- **Leaves out:** look-ups of records, which are part 2; connections for client portal accounts,
  which are being explored; registration of clients by the clients themselves; tokens a person
  copies into a client by hand; the protocol's resources, prompts, subscriptions and streams;
  assistants approved through the laboratory's identity provider, which is being explored; and a
  model the application calls itself, which is [not planned](#not-planned).

### Assistant access (MCP), part 2: case look-ups

- **Delivers:** look-ups an assistant makes as the person, each with fixed wording, a described
  input and a described answer, in two groups. Laboratory set-up carries no patient information:
  case types, procedures, fixatives, priorities and stains, and client organizations by name and
  code. Case work is patient information and is off at the start: find cases by case number, the
  exact reference a submitter gave, case type, stage, priority, assigned pathologist and dates; open
  one case with its parts by letter, procedure and fixative, its blocks, its slides with their
  stains and states, its assigned pathologist and its report versions with their status; and read
  the grossing queue, the microtomy queue and a pathologist's worklist. An administrator switches
  case work on for one allowed assistant at a time, after recording for that assistant, with a
  reason, that the laboratory has a written agreement covering patient information sent to the
  service behind it. The application records the statement, who made it and when, and judges
  nothing. A connection then reaches case work only while the setting is on for its assistant and
  the person approved case work for this connection, on a consent page that says it is patient
  information, after confirming it is them. The list of look-ups an assistant is given is the list
  that person may use at that moment, and every look-up applies the rules of the page that shows the
  same record. A record the person may not open answers as not found. Answers come in pages of at
  most 50 rows in a stated order, and each record carries the address of its page in the
  application. Every field a look-up can return is declared in a class, a field with no class is
  never returned, and a test fails the build when a look-up would return one. The Assistant access
  page lists, for every look-up, the fields it returns under the settings as they stand, from the
  declarations the server itself uses. The wording of a look-up and the server's instructions to an
  assistant are fixed text in the code and never contain anything from a record. Each look-up is
  recorded as in part 1, with the record opened or the number of rows returned and the classes
  included, never the search text or what was returned.
- **Basis:** 45 CFR §164.514(b)(2)(i) (the identifiers whose removal the safe harbor asks include
  all elements of dates except the year, record numbers and any other unique identifying number or
  code, so a case number with its dates is patient information without a name; United States);
  §160.103 (a person who creates, receives, maintains or transmits protected health information for
  a covered entity is its business associate) and §164.502(e)(1) and (2) (disclosure on satisfactory
  assurance, documented in a written contract); §164.502(b) and §164.514(d)(2) (minimum necessary);
  §164.312(b). Whether an agreement is needed, and whether one is adequate, is the laboratory's
  judgement.
- **Depends on:** assistant access, part 1; Sign out a case and issue the report, for report
  versions.
- **Port from:** OpenBGA Lab Ops, assistant access, part 2, where it is built, for the declaration
  of fields in classes, the settings and the record of each look-up.
- **Patient information:** every case-work answer is patient information, with or without a name. It
  shows the patient as the pages show them to every reader: the patient number, sex and the age as a
  range. Marked values, a clinical age, a container label and narrative fields are never returned in
  this part, and no look-up searches by a name or an identifier. Each case opened through an
  assistant is an access record in the person's capacity, marked with the assistant; a list is
  recorded by its count.
- **Leaves out:** requisition scans, photographs and report files; report text; clinical text and
  patient identity, which are part 3; the history of a record and the records of who opened it;
  accounts, roles and settings; counts and indicators, which belong to the pages that define them,
  so assistant access adds no figure of its own; and every change, which stays in the application
  ([open decision](#open-decisions) 17). As later items add record types, each says which look-up
  and class it adds.

### Assistant access (MCP), part 3: clinical text and patient identity

- **Delivers:** two further settings for an assistant that already has case work, each off at the
  start and each switched on for one assistant at a time ([open decision](#open-decisions) 16).
  Clinical text: the clinical history, the clinical diagnosis, the site of each part, the gross
  description and, once it is signed, the diagnosis and the text of a report version, returned only
  when one case is opened, never in a list, to the staff roles that read them on the case's page.
  Patient identity: names, date of birth, identifiers, address and telephone, the clinical age and a
  container's label, returned only to a holder of Can view patient information, within the
  capability's end date, who approved patient identity for this connection on a consent page that
  says so, after confirming it is them. Identity is asked for by name, for one patient or one case
  to a call, and each value returned writes the access record a reveal on the page writes, marked
  with the assistant it was sent to. The confirmation a laboratory requires before the first reveal
  of a session is the one given when the connection was approved. A patient is found through an
  assistant by patient number or by the exact value of an identifier, each match an access record,
  and never by name. Emergency access never applies through an assistant. Removing the capability,
  the agreement statement or a setting stops it at the next call. The access review workspace
  reports, by person and by patient, what was sent to assistants beside what was shown.
- **Basis:** 45 CFR §164.502(b) and §164.514(d)(2) (minimum necessary: which people need which
  categories of information); §164.502(e)(1) and (2); §164.312(a)(2)(i) and §164.312(b) (United
  States).
- **Depends on:** assistant access, part 2.
- **Patient information:** this part sends marked values and narrative to an assistant the
  laboratory named. A marked value still never appears in an audit payload, a log or a notice; the
  record of a call names the patient by number and the kind of value, never the value.
- **Leaves out:** requisition scans, photographs and report files; several patients in one answer;
  search by name; removing identifiers from text; and judging an agreement or a provider.

### Labels for containers, cassettes and slides

- **Delivers:** label layouts a supervisor sets per kind (container, cassette, slide): the stock
  size, the code (two-dimensional or Code 128) holding exactly the item's identifier, the readable
  identifier, for slides the stain, and whether the patient's name prints ([open
  decision](#open-decisions) 2: off by default). Labels are PDFs printed through the computer's print
  dialog, one case at a time from the grossing and microtomy pages, with reprints counted and their
  reason recorded.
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

- **Delivers:** a scan field on the grossing, embedding, microtomy, staining and case assembly pages
  that a scanner typing into it, or a phone's camera, fills; a Scan page that opens any part, block,
  slide or case by its identifier. At each station the scan checks the item against what the page
  expects (the part being grossed and then its cassette; the block and then each slide cut from it)
  and refuses a mismatch with a message naming both identifiers. Case assembly lists slides
  expected and scanned. Each scan records the station, the person and the time.
- **Basis:** 42 CFR §493.1232 and §493.1283(a)(1) (positive identification; United States).
- **Depends on:** Labels for containers, cassettes and slides; Record stained slides and mark the
  case ready (built).
- **Port from:** OpenBGA QM LIMS `labels/views.py` (the scan page).
- **Patient information:** scanning shows identifiers only; the opened item follows rule 1.
- **Leaves out:** where items are between stations (next item); RFID; offline scanning.

### Locations and custody of parts, blocks and slides

- **Delivers:** locations a supervisor keeps (grossing benches, processors, embedding, microtomy,
  staining, the pathologist's office, the file room, outside the laboratory); a custody event for
  each scan and each handover of a part, block or slide, with from and to, the person and the time;
  each item's page shows where it is now and who last handled it; a case shows where all its items
  are. Events are append-only.
- **Depends on:** Scanning at the stations.
- **Port from:** OpenBGA Environmental LIMS `receipt/models.py` (`CustodyEvent` with from and to
  locations, relinquished and received by, occurred and recorded times).
- **Patient information:** none beyond the case number.
- **Leaves out:** archive storage and loans (Storage locations and filing; Loans and retrievals);
  legal chain of custody with seals.

### Processing runs

- **Delivers:** a processing run started by a histotechnologist: the processor and program as the
  laboratory names them, the cassettes scanned into it, start and end, the operator; cassettes
  missing from a run or run twice are flagged; embedding recorded per block with who and when.
- **Depends on:** Scanning at the stations.
- **Port from:** OpenBGA Environmental LIMS `analytical/run_lists.py` (a run gathering items).
- **Patient information:** none.
- **Leaves out:** reagent lots and changes; processor interfaces.

### Stain runs with control slides

- **Delivers:** a stain run for special stains, immunohistochemistry or in situ hybridization:
  the stain and its revision, the slides scanned into it, the stainer as named, the operator, and
  for stains whose catalog entry needs one, the control slide used with its reaction recorded as
  acceptable or not, positive and negative for immunohistochemical and fluorescent stains. A run
  whose control is not acceptable, or that has no control where one is needed, cannot have its
  patient slides marked checked; its slides are stained again on a new run. The control and its
  result are shown on each patient slide. Adds Slides to stain again after a control to the
  Histotechnologist's page ([Dashboards by role, starting with the histology
  bench](#dashboards-by-role-starting-with-the-histology-bench)).
- **Basis:** 42 CFR §493.1273(a) and (f) (controls each time of use and with each special stain
  slide or group, reactions documented; United States).
- **Depends on:** Scanning at the stations; Stain and procedure catalog.
- **Port from:** OpenBGA Environmental LIMS `analytical/qc.py` (the evaluation pattern only).
- **Patient information:** none.
- **Leaves out:** reagent and antibody lots; stainer interfaces; control material inventory.

### Copy-to clinicians and report delivery records

- **Delivers:** copy-to clinicians on a case, each with the organization the report goes to and a
  delivery method (portal, print, fax, interface later); organizations named for portal delivery
  see the case in their portal and get the notice; a delivery record per version and recipient,
  where staff record a printed or faxed report sent by hand with who and when; a list of versions
  not yet delivered by hand, also counted on the [Accessioning and client services
  dashboard](#accessioning-and-client-services-dashboard).
- **Depends on:** Report-ready notices.
- **Patient information:** rule 2 for each copy-to organization's portal; rule 3 for clinician
  names in the delivery record's audit.
- **Leaves out:** sending fax from the application; reports by email ([open
  decision](#open-decisions) 3).

### Addenda

- **Delivers:** an addendum on a signed-out case by a holder of Can sign out cases: text and,
  where further work was done, the results it reports; signed with the password and issued as the
  next version, headed as an addendum to the version it supplements, which stays current for what
  it reported. The portal and staff show both, marked. The report-ready notice says an addendum was
  issued. Adds addenda to the figure Addenda and amended reports on the [client portal
  home](#client-portal-home-with-its-cases-and-reports).
- **Depends on:** Copy-to clinicians and report delivery records.
- **Port from:** OpenBGA Environmental LIMS `reporting/models.py` (versions with a reason and a
  change list, a check that only later versions carry one).
- **Patient information:** as for report versions (Sign out a case and issue the report).
- **Leaves out:** changing what was reported (next item).

### Amended reports

- **Delivers:** an amendment of a signed-out case, opened by a holder of Can sign out cases with a
  reason: diagnoses, comments, part sites and the case's accessioning details can be corrected, each
  keeping the original; signed and issued as the next version headed "Amended report" with the
  reason and the version it replaces, which stays readable and is marked as replaced. Who at the
  client was told, by whom, when and how is recorded. The notice says a report was amended. The
  reason also has a kind from a list a supervisor keeps (none shipped; the demonstration's
  invented kinds include patient identification, diagnosis, and other information that matters
  for care). Adds the figures the [Pathologist's dashboard](#pathologists-dashboard), the
  [Accessioning and client services dashboard](#accessioning-and-client-services-dashboard), the
  [client portal home](#client-portal-home-with-its-cases-and-reports) and [Quality indicators for
  supervisors](#quality-indicators-for-supervisors) name for this item.
- **Basis:** 42 CFR §493.1291(k) (notify promptly, issue corrected reports promptly, keep duplicates
  of the original and the corrected report; United States).
- **Depends on:** Addenda.
- **Patient information:** a correction of the patient's identification keeps the earlier values
  as marked fields (rule 3).
- **Leaves out:** lists of reports affected by a problem; the label "corrected" instead of
  "amended", which is a setting a later item can add.

### Significant findings and the call log

- **Delivers:** a call log on a case for findings given by telephone or in person: to whom, by
  whom, when, what was given, and whether it was read back; a significant finding flagged by the
  pathologist lists the case until a call is recorded; the log prints in the report where the
  laboratory chooses. Adds the figures the [Pathologist's dashboard](#pathologists-dashboard), the
  [Laboratory supervisor's dashboard](#laboratory-supervisors-dashboard) and [Quality indicators
  for supervisors](#quality-indicators-for-supervisors) name for this item.
- **Basis:** 42 CFR §493.1291(g) (immediate alert for imminently life-threatening findings) and
  (h) (notifying delays; United States).
- **Depends on:** Amended reports.
- **Patient information:** the call record's person is a clinician or contact (rule 3); what was
  given is narrative (rule 4).
- **Leaves out:** which findings are significant, which is the laboratory's policy; paging or text
  alerts; deadlines for calls.

### Previous cases of the patient

- **Delivers:** the patient's earlier cases at this laboratory listed on the diagnosis page with
  their signed diagnoses, each opened in one step; links between cases (previous case, related
  cytology or histology case) recorded with a reason.
- **Depends on:** Diagnosis by part.
- **Patient information:** the list follows rule 1; opening an earlier case is an access record.
- **Leaves out:** cases from other laboratories; correlation records (Correlation with histology
  and the five-year look-back).

### Text snippets for gross and diagnosis

- **Delivers:** snippets a pathologist keeps for themself and a supervisor keeps for the laboratory:
  a short code and text, inserted into a gross description, diagnosis, microscopic description or
  comment by typing the code; shared snippets by procedure for gross descriptions.
- **Depends on:** Diagnosis by part.
- **Patient information:** none; help says snippets must not hold patient details.
- **Leaves out:** fields inside snippets that fill from the case; structured templates (Structured
  report templates).

### Further work ordered from the microscope

- **Delivers:** work orders by the pathologist on a block or slide: levels, recuts, deeper
  sections, unstained slides and special stains from the catalog, with a reason; the orders go to a
  histology queue, are cut and stained like the first slides, and the case returns to the
  pathologist's ready list when they are done; while any is open the case shows further work and
  cannot be signed out. Work ordered after sign-out is reported in an addendum. Cancelled with a
  reason. The case statuses gain Further work, so the supervisor's Work in progress by stage shows
  it. Adds the figures the [Pathologist's dashboard](#pathologists-dashboard) and the
  Histotechnologist's page ([Dashboards by role, starting with the histology
  bench](#dashboards-by-role-starting-with-the-histology-bench)) name for this item.
- **Depends on:** Addenda; Stain runs with control slides.
- **Patient information:** queue rows show identifiers only (rule 1).
- **Leaves out:** immunohistochemistry results by marker (next item); send-outs.

### Immunohistochemistry and in situ hybridization

- **Delivers:** marker details on immunohistochemistry and in situ hybridization stains in the
  catalog (clone, supplier as text, the laboratory's protocol note); panels of markers ordered
  together; the pathologist's result per marker (the laboratory's result list, intensity and
  proportion where the laboratory uses them, and text) entered on the diagnosis page and printed in
  the report or an addendum.
- **Depends on:** Further work ordered from the microscope.
- **Patient information:** as for diagnoses (rule 4).
- **Leaves out:** image analysis or automated scoring, which is not planned; reagent lots;
  predictive marker reporting templates (Structured report templates).

### Send-out tests to another laboratory

- **Delivers:** a register of referral laboratories with their address; a send-out on a case
  naming the laboratory, the test as written, the blocks or slides sent with the date, carrier and
  tracking number, each item's custody showing it out; the returned items scanned back in; the
  referral laboratory's report attached unchanged with its own number, and its result summarized in
  an addendum that names the laboratory that performed the test.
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

- **Delivers:** cases of a non-gynecologic cytology type: the source and volume per part, the
  preparations made (smear, cytospin, liquid-based preparation, cell block), slides numbered from
  the part (`A-1`), cell blocks as blocks of the part; adequacy recorded; screening by a
  cytotechnologist with notes; diagnosis and sign-out by a holder of Can sign out cases through the
  same report.
- **Depends on:** Sign out a case and issue the report.
- **Patient information:** as for surgical cases.
- **Leaves out:** rapid on-site evaluation (Exploring); workload records (Screening workload limits
  and records).

### Cytotechnologist's dashboard

- **Delivers:** the Cytotechnologist (`cytotechnologist`) page on the [dashboard
  rules](#dashboards), for three decisions: which cytology case to screen next, how close the
  screener is to their workload limit, and which negative cases wait for a rescreen. Holders of Can
  supervise cytology see a Cytology supervision group on the page of each role they hold, for
  deciding which cases to confirm and which screeners' limits to reassess. "My" means the signed-in
  screener's own records. The screening list gains the filters the figures open.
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

- **Delivers:** cases of a gynecologic cytology type: the requisition adds the last menstrual
  period and previous abnormal reports, treatment or biopsy, and the laboratory's other history
  fields; the preparation (conventional or liquid-based) and the specimen source; slides from the
  part; adjunct tests asked for, as text.
- **Basis:** 42 CFR §493.1241(c)(7) (for Pap smears, the last menstrual period and previous abnormal
  report, treatment or biopsy; United States).
- **Depends on:** Non-gynecologic cytology cases and preparations.
- **Patient information:** the gynecologic history is clinical detail shown with the case, not a
  marked identifier; rule 4 for its text.
- **Leaves out:** screening and release (next item).

### Gynecologic screening and release

- **Delivers:** the laboratory's interpretation categories and adequacy values as lists it keeps
  (none shipped), each category marked negative or not and whether a cytotechnologist may release
  it ([open decision](#open-decisions) 10: none until set); primary screening by a cytotechnologist
  with adequacy and category; cases a cytotechnologist may release are signed by them with their
  password; other cases go to holders of **Can supervise cytology** (`supervise_cytology`, with
  its migration), who confirm and sign. The
  report prints the screener and the confirming pathologist. Adds the figures the
  [Cytotechnologist's dashboard](#cytotechnologists-dashboard) names for this item.
- **Basis:** 42 CFR §493.1274(e) (a technical supervisor confirms gynecologic preparations with
  reactive or reparative changes or the listed epithelial cell abnormalities, and the report is
  signed to reflect that review; all non-gynecologic preparations reviewed by a technical
  supervisor; unsatisfactory specimens reported as such; United States).
- **Depends on:** Gynecologic cytology cases with their history.
- **Patient information:** as for surgical cases.
- **Leaves out:** shipped category lists; automated screening devices; rescreening (below).

### Screening workload limits and records

- **Delivers:** holders of Can supervise cytology set each
  screener's workload limit with the date, reassessment reminded after the laboratory's period; the
  laboratory's absolute maximum per 24 hours as a setting (the demonstration uses 100, marked as a
  demonstration value); each screener's slides counted per 24 hours from their screening records,
  with hours worked entered per day and the limit prorated for shorter days by the formula in the
  rule; a screening record beyond the screener's limit is refused; a workload page per screener and
  day. Adds the figures the [Cytotechnologist's dashboard](#cytotechnologists-dashboard) names for
  this item.
- **Basis:** 42 CFR §493.1274(d) (workload limit per individual reassessed at least every 6 months;
  100 slides in 24 hours as an absolute maximum in no less than an 8-hour workday, prorated; records
  of slides and hours per individual; United States).
- **Depends on:** Gynecologic screening and release.
- **Patient information:** none: workload records hold counts and case numbers.
- **Leaves out:** half-slide counting of some liquid-based non-gynecologic preparations, which the
  laboratory records as a note; scheduling.

### Rescreening of negative gynecologic cases

- **Delivers:** the capability **Can rescreen gynecologic cytology**
  (`rescreen_gynecologic_cytology`); at least the laboratory's percentage (10 or more) of
  gynecologic cases screened negative selected at random, plus those the screener marks as higher
  risk, held from release until a holder records the rescreen; a rescreen that changes the category
  sends the case to a holder of Can supervise cytology; selection and results recorded per screener.
  Adds the figures the [Cytotechnologist's dashboard](#cytotechnologists-dashboard) names for this
  item.
- **Basis:** 42 CFR §493.1274(c)(1) and (4) (review of at least 10 percent of negative gynecologic
  cases, randomly selected, completed before reporting; records of rescreening; United States).
- **Depends on:** Screening workload limits and records.
- **Patient information:** as for surgical cases.
- **Leaves out:** statistics (Annual cytology statistics).

### Correlation with histology and the five-year look-back

- **Delivers:** for a gynecologic case signed with a category the laboratory marks as high-grade or
  malignant, a correlation record against the patient's histology cases at the laboratory, with the
  outcome (agree, minor, major discrepancy) and cause; and a look-back list of that patient's
  negative gynecologic cases from the previous five years, each reviewed and recorded, with an
  amendment opened where a significant discrepancy affects care. Adds the figures the
  [Cytotechnologist's dashboard](#cytotechnologists-dashboard) names for this item.
- **Basis:** 42 CFR §493.1274(c)(2) and (3) (comparison with histology; review of the previous 5
  years of negative specimens; notify and amend; United States).
- **Depends on:** Rescreening of negative gynecologic cases; Previous cases of the patient.
- **Patient information:** the lists show case numbers; identity by reveal (rule 1).
- **Leaves out:** cases from other laboratories.

### Annual cytology statistics

- **Delivers:** counts for a chosen year: cytology cases examined, specimens by type, cases by
  category including unsatisfactory, high-grade or malignant gynecologic cases with histology
  available, discrepant cases, and rescreens that reclassified a negative case; each screener's
  counts against the laboratory's; as a page and a CSV.
- **Basis:** 42 CFR §493.1274(c)(5) and (6) (annual statistical evaluation; evaluation of each
  individual; United States).
- **Depends on:** Correlation with histology and the five-year look-back.
- **Patient information:** none: counts only.
- **Leaves out:** charts; corrective action records, which OpenBGA Lab Ops keeps.

### Consultation cases on outside material

- **Delivers:** cases of a consultation type for slides, blocks or tissue from another laboratory:
  the referring laboratory and pathologist, their case number and diagnosis as written, the items
  received, each given an identifier of this laboratory and labelled; recuts and stains as for any
  case; the consultation report signed and delivered to the referring laboratory; the return of the
  material with the date, carrier and custody.
- **Depends on:** Labels for containers, cassettes and slides; Locations and custody of parts,
  blocks and slides.
- **Patient information:** as for surgical cases; the referring laboratory's case number is an
  identifier of the case, not a patient identifier.
- **Leaves out:** consultations sent out by this laboratory, which are send-outs; second opinions
  within the laboratory (Exploring).

### Intraoperative consultations

- **Delivers:** an intraoperative consultation on a part: its kind (frozen section, touch
  preparation, gross only), received at, the frozen-section blocks and slides (blocks flagged frozen
  in the part's sequence), the preliminary diagnosis, who reported it to whom and when, with read
  back; printed in the final report; and correlation with the final diagnosis (agree, deferred,
  minor or major discrepancy) recorded by the signing pathologist before sign-out. Adds the
  setting Minutes for an intraoperative report (empty by default) and the indicator the [Quality
  indicators for supervisors](#quality-indicators-for-supervisors) page names for this item.
- **Basis:** read the cited text again before building: accreditation checklist requirements on
  intraoperative consultation were read only in secondary copies. 42 CFR §493.1291(g) for urgent
  communication (United States).
- **Depends on:** Significant findings and the call log.
- **Patient information:** as for surgical cases; the surgeon called is a clinician (rule 3).
- **Leaves out:** operating-room screens; turnaround targets (Turnaround targets and overdue cases).

### Structured report templates

- **Delivers:** templates a supervisor builds: a name, the case types and procedures it applies to,
  sections, and items, each with a question as the laboratory writes it, an answer kind (choice from
  a list, several choices, number with a unit, text, date), whether it is required, and the
  protocol name and edition the laboratory says it follows, as text. Each saved change is a new
  template version; cases keep the version they used. The product ships only invented examples,
  marked as demonstration content.
- **Basis:** College of American Pathologists, cancer protocol templates page (terms read
  2026-12-08): use of the protocols as discrete data fields in an information system needs a written
  licence, so no protocol content ships (United States).
- **Depends on:** Diagnosis by part.
- **Port from:** OpenBGA Veterinary LIMS `catalog/revisions.py` (frozen versions).
- **Patient information:** none.
- **Leaves out:** importing licensed protocol files (Exploring, [open decision](#open-decisions) 4);
  scripted logic between items beyond "shown when answer is".

### Structured findings on cases and reports

- **Delivers:** a template chosen for a part on the diagnosis page and its answers recorded as
  question and answer pairs; sign-out refused while a required item is unanswered; the findings
  printed in the report as one block, one item per line; changes after sign-out through an addendum
  or amendment; a completeness count per template and month.
- **Basis:** Commission on Cancer, Optimal Resources for Cancer Care, 2020 Standards, Standard 5.1
  (synoptic format as diagnostic parameter pairs; binds accredited cancer programs, not the
  software; United States). Read the cited text again before building.
- **Depends on:** Structured report templates; Amended reports.
- **Patient information:** answers are clinical findings (rule 4).
- **Leaves out:** staging calculations; registry messages.

### Template files: export and import

- **Delivers:** a template version exported as a documented JSON file and imported into another
  installation with a preview, all items or none; an imported template records where it came from.
- **Depends on:** Structured report templates.
- **Patient information:** none.
- **Leaves out:** files in a protocol publisher's format.

### Code systems the laboratory loads

- **Delivers:** code systems kept by a supervisor (name, canonical address, version, licence note,
  who loaded it), concepts loaded from a CSV the laboratory prepares, retired rows kept; coded values
  stored as system, code, version and the text shown; diagnoses and part sites coded by the
  pathologist or accessioning staff alongside the text, which stays the record; lists of uncoded
  diagnoses.
- **Depends on:** Diagnosis by part.
- **Patient information:** none.
- **Leaves out:** shipped content ([open decision](#open-decisions) 5); maps between systems;
  procedure code lists for charges (Charge lines and their export).

### Retention rules and retain-until dates

- **Delivers:** retention rules a supervisor keeps by item type (reports, requisitions,
  histopathology slides, cytology slides, blocks, residual tissue), each a period from a stated
  event (examination, report, collection) and the source the laboratory cites, with no default;
  every retained item shows its retain-until date from the longest rule that applies; residual
  tissue is held at least until sign-out; a hold for a case keeps its items regardless.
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

- **Delivers:** archive locations (room, cabinet, drawer, box) with their own labels; blocks and
  slides filed by scanning them into a box after sign-out; each item's archive location shown and
  found by scanning or by case; boxes moved as a whole.
- **Depends on:** Retention rules and retain-until dates.
- **Port from:** OpenBGA Environmental LIMS `receipt/storage.py`.
- **Patient information:** none.
- **Leaves out:** off-site storage providers' systems.

### Loans and retrievals

- **Delivers:** a retrieval request for blocks or slides (who asks, for what purpose, by when); a
  loan recorded with the borrower (a pathologist, clinician or laboratory), the authorization as
  text, the due date and the items scanned out; overdue loans listed; the return scanned in with
  the condition. Adds Retrieval requests and overdue loans to the Histotechnologist's page
  ([Dashboards by role, starting with the histology
  bench](#dashboards-by-role-starting-with-the-histology-bench)).
- **Depends on:** Storage locations and filing.
- **Patient information:** the borrower is a person or organization (rule 3).
- **Leaves out:** patient requests for material, recorded as a loan with the purpose.

### Disposal with authorization

- **Delivers:** the capability **Can authorize disposal** (`authorize_disposal`); a list of items
  past their retain-until date and not held or on loan; a disposal batch authorized by a holder,
  with the method, then recorded as done with who and when; the items marked disposed of and their
  records kept.
- **Basis:** 42 CFR §493.1105 (minimum periods; United States).
- **Depends on:** Loans and retrievals.
- **Port from:** OpenBGA Environmental LIMS `receipt/storage_models.py` (disposal reason and method).
- **Patient information:** none.
- **Leaves out:** disposal of electronic records.

### Turnaround targets and overdue cases

- **Delivers:** the laboratory's working days and holidays; targets in working days by case type
  and priority, measured from receipt or collection as the laboratory chooses; due dates on cases;
  Overdue and Due today as parts of the dashboard figures whose rows belong to a case with a due
  date, and on worklists, as each dashboard's table names; turnaround within target on [Quality
  indicators for supervisors](#quality-indicators-for-supervisors); turnaround counts by case type,
  pathologist and month, with time at each stage (accessioning, grossing, histology, review).
- **Basis:** 42 CFR §493.1291(h) (deciding whether to notify when results are delayed; United
  States).
- **Depends on:** Pathologist assignment and worklist.
- **Port from:** OpenBGA Environmental LIMS `receipt/scheduling.py`.
- **Patient information:** none: counts and case numbers.
- **Leaves out:** notices to clients about delays; shipped targets.

### Bill-to and coverage details on a case

- **Delivers:** the bill-to party on a case (the client, the patient, a payer, or the laboratory's
  own options), and coverage details as entered from the requisition: payer name, member and group
  numbers, subscriber and relationship, effective dates, secondary coverage and an authorization
  reference; none required. Billing records them; every staff role sees that they exist. Adds the
  Billing (`billing`) page on the [dashboard rules](#dashboards), which answers which cases still
  need their bill-to details: Cases without a bill-to party (Work: open cases with no bill-to
  party; how many are before the default priority; the oldest by received time; opens Cases,
  Open, Bill-to none).
- **Depends on:** Accession a case with its specimen parts (built).
- **Patient information:** member numbers and subscriber details are marked fields (rule 1);
  billing staff need Can view patient information to see them.
- **Leaves out:** eligibility checks; claims; payer lists.

### Charge lines and their export

- **Delivers:** charge rules a supervisor keeps that write a charge line when a part is grossed, a
  block or slide is made, a stain or procedure is done or a case is signed, each with the
  laboratory's charge code and description as entered, units, a component where the laboratory uses
  one, and the date of service; charge lines on the case for billing to review, add to with a
  reason or void with a reason; and an export of ready lines for a period as CSV for the billing
  system, each export recorded. Adds to the Billing page, which then answers what to review and
  export and which signed cases may have missed a charge: Charge lines to review (Work: lines
  not yet reviewed; the oldest by date of service; opens Charge lines, To review), Ready lines not
  exported (Work: reviewed lines in no export; the oldest by date of service; opens Charge lines,
  Ready) and Signed-out cases without a charge line (At risk: cases signed out more than one
  laboratory day ago with no charge line that is not voided; the oldest by signed time; opens
  Cases, Signed out, No charge line).
- **Depends on:** Bill-to and coverage details on a case; Sign out a case and issue the report.
- **Port from:** OpenBGA Environmental LIMS `commercial/pricing.py` (charge lines from a rule at the
  price then in effect, as a pattern); OpenBGA Lab Ops `dataimport/importing.py` for loading the
  laboratory's code list.
- **Patient information:** the export holds patient and coverage details for the billing system:
  only billing may run it, with Can view patient information, and each export is an access record.
- **Leaves out:** shipped procedure codes or descriptions ([open decision](#open-decisions) 9);
  prices, claims and payments. This item completes the first version.

### Identifiers and links from other systems

- **Delivers:** identifiers from other systems (a health record's order number, a hospital's
  encounter number) on cases and patients, each with its system and scheme and stored exactly as
  written; external systems an administrator keeps with an https address; a link from a slide to
  its image in the laboratory's image system, opened in a new tab.
- **Depends on:** Patients and their identifiers (built); Cut slides and order stains on them (built).
- **Port from:** OpenBGA Lab Ops `links/models.py`, `links/identifiers.py` and `links/services.py`.
- **Patient information:** person-level identifiers are masked until revealed (rule 1).
- **Leaves out:** fetching anything from the other system; image viewing inside the application.

### Remote review records

- **Delivers:** the laboratory's remote site codes as a list; a pathologist signing out from a
  remote site chooses its code, which prints on the report; a list of remote sites and who used
  them.
- **Basis:** CMS memorandum QSO-23-15-CLIA, revised 2026-10-14 (remote review of digital data and
  images; the report indicates the remote site location, a coding system allowed; glass slides and
  cytology images outside it; United States). Guidance with enforcement discretion, not a rule; the
  proposed rule CMS-3478-P (published 2026-10-08) is a proposal. Read the cited text again before
  building.
- **Depends on:** Sign out a case and issue the report.
- **Patient information:** none beyond the report.
- **Leaves out:** device and software version records, which only a proposal asks for.

### Machine-readable copy of each report version

- **Delivers:** a JSON copy of each signed version, made from the same frozen copy as its PDF, in a
  documented and versioned format, with each report section carrying a section code the laboratory
  sets; downloadable by staff and in the portal.
- **Depends on:** Sign out a case and issue the report.
- **Port from:** OpenBGA QM LIMS `reporting/certificate_data.py`.
- **Patient information:** the copy holds what the PDF holds; each download is an access record.
- **Leaves out:** shipped section codes ([open decision](#open-decisions) 5).

### Outbound message outbox and resend

- **Delivers:** an outbox written in the same transaction as a signed version, for each export
  target an administrator sets up: message kind, target, the version it is built from, the payload's
  checksum, state, attempts, next attempt, last error class; resend with a reason; and a page of what
  was sent and what failed. Adds Outbound messages that failed to the [Administrator's
  dashboard](#administrators-dashboard).
- **Depends on:** Machine-readable copy of each report version.
- **Port from:** the built outbox (`jobs/outbox.py`, `jobs/models.py`) for its states.
- **Patient information:** outbox rows hold identifiers and checksums, never content (rule 3).
- **Leaves out:** any message format, which comes with its own item.

### Reportable tumors list and registry queue

- **Delivers:** the laboratory's reportable list (code system and codes, or diagnosis text rules),
  the registry it reports to and the source it cites; signed cases that match placed on a queue with
  the time since sign-out; each case marked reported with how and when, or not reportable with a
  reason; amended cases placed again.
- **Basis:** NAACCR, Laboratory Electronic Pathology Reporting Guidelines, version 5.1 (January
  2024, revised March 2024; HL7 v2.5.1; requirements vary by state and province; United States and
  Canada). Registry duties are state law; the product ships no list or deadline.
- **Depends on:** Outbound message outbox and resend; Code systems the laboratory loads.
- **Patient information:** the queue shows case numbers (rule 1).
- **Leaves out:** a shipped list; sending messages (next items).

### HL7 v2 reports to a clinician system

- **Delivers:** HL7 v2 results messages for signed versions, with the PDF embedded, to one health
  record system through the outbox and OpenBGA Interface Engine, by file or MLLP.
- **Depends on:** Outbound message outbox and resend.
- **Patient information:** messages carry the report to an authorized destination; outbox rows hold
  identifiers only.
- **Leaves out:** orders from health record systems (Exploring).
- **Skip until:** a laboratory and its clinician system agree to test it with the project ([open
  decision](#open-decisions) 11).

### Registry pathology messages

- **Delivers:** NAACCR version 5.1 pathology messages for cases on the registry queue, through the
  outbox, to one state registry.
- **Depends on:** Reportable tumors list and registry queue.
- **Patient information:** as for the previous item.
- **Leaves out:** other registries; synoptic data in messages.
- **Skip until:** a state registry and a laboratory agree to test it with the project ([open
  decision](#open-decisions) 11).

### Single sign-on for staff

- **Delivers:** optional sign-in through the laboratory's OpenID Connect provider for staff accounts
  their owner has linked; no account is created or given roles by the provider; the second-factor
  rule and password confirmations still apply.
- **Depends on:** nothing unbuilt.
- **Port from:** OpenBGA QM LIMS `accounts/single_sign_on.py`.
- **Patient information:** none.
- **Leaves out:** portal accounts; SAML.

### Import of clients, clinicians and the catalog

- **Delivers:** client organizations, clinicians, case types, procedures, fixatives and the stain
  catalog loaded from one CSV per kind, all rows or none, with a preview; the same files exported.
- **Depends on:** Ordering clinicians and their identifiers (built); Case types, procedures and
  fixatives (built); Stain and procedure catalog.
- **Port from:** OpenBGA Lab Ops `dataimport/importing.py`.
- **Patient information:** none: patients and cases are not imported here.
- **Leaves out:** importing patients or past cases (Exploring).

### Accessibility conformance review

- **Delivers:** automated accessibility checks in the browser journeys of every page, a manual check
  of keyboard use and screen reader labels on the main journeys, and a public statement of what was
  checked and what is known not to work.
- **Basis:** 28 CFR §35.200 (WCAG 2.1 Level AA for web content of state and local governments, from
  2027-04-26 or 2028-04-26 by population; United States): a buyer's obligation that sets the design
  target.
- **Depends on:** nothing unbuilt.
- **Patient information:** none.
- **Leaves out:** a conformance claim without an outside audit.

### Languages and regional formats

- **Delivers:** the interface prepared for translation, with one further language as a worked
  example from a contributor; the report language and label language as laboratory settings; date,
  time and name order shown in the laboratory's format.
- **Depends on:** nothing unbuilt.
- **Patient information:** none.
- **Leaves out:** translated page help beyond the worked example; right-to-left layouts.
- **Skip until:** the maintainers choose the first further language and a reviewer for it ([open
  decision](#open-decisions) 12).

### Clinical sections and tests with result components

- **Delivers:** sections for clinical pathology (chemistry, hematology, coagulation, urinalysis,
  microbiology, serology as the laboratory names them), specimen types with containers, units, and
  tests with result components (numeric, choice, text) kept as numbered revisions, beside the stain
  catalog.
- **Depends on:** nothing unbuilt.
- **Port from:** OpenBGA Veterinary LIMS `catalog/models.py`, `catalog/revisions.py` and
  `catalog/services.py`.
- **Patient information:** none.
- **Leaves out:** orders and results (next item); reference intervals.

### Clinical specimens, orders and results

- **Delivers:** a clinical case type whose case holds specimens and tests ordered from the catalog;
  section worklists; numeric, choice and text results with the laboratory's reference intervals by
  sex and age, kept with the result; results reviewed by someone other than the entrant and printed
  in the case report.
- **Depends on:** Clinical sections and tests with result components.
- **Port from:** OpenBGA Environmental LIMS `analytical/` (results with revisions kept); OpenBGA
  Veterinary LIMS reference intervals once built there.
- **Patient information:** as for surgical cases; results are clinical data (rule 4).
- **Leaves out:** instrument interfaces, runs and quality control statistics, microbiology,
  critical values beyond the call log.

## Exploring

Not ready to build. Each waits for evidence that laboratories want it, or for a decision.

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
- For assistant access: connections for client portal accounts, whose assistant is the client's own
  to answer for; report files and images sent to an assistant; and assistants approved through the
  laboratory's identity provider instead of one person at a time.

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
| AI features inside the application, where it would call a model to draft, summarize, sort or decide | Not asked for by evidence, and they would add a data processor the laboratory did not choose. Assistant access is a different thing: the application calls no model, and the laboratory chooses which assistant, if any, may connect |
| Diagnosing, signing out, reviewing or releasing through an assistant | A diagnosis and a sign-out are a pathologist's acts in the application. No look-up reaches them, and an assistant changes nothing |
| Several laboratories in one installation | One laboratory per installation |
| Hosting, backups, network controls and physical safeguards | They belong to whoever deploys. See [operations](operations.md) |

## Open decisions

Each changes the order or a design. Until the maintainers decide, the default applies.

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
| 14 | Whether an AI assistant may connect to the application | Decided 2026-12-09: yes, through a Model Context Protocol server that is off until the laboratory switches it on and acts as the signed-in person. The application still calls no model itself |
| 15 | Where assistant access sits in the order | Three items in Later, after access review. The maintainers can move them |
| 16 | Patient information through an assistant | None until the laboratory records, for one assistant, that an agreement covers it and switches case work on. Clinical text and patient identity are further settings, off at the start. The maintainers can drop part 3 |
| 17 | Whether an assistant may change anything | No. Every change stays in the application |

## Sources

Regulatory texts are United States federal sources unless a row names another. They explain why an
item exists and say nothing about what a particular laboratory must do. Each laboratory identifies
the rules, accreditation and contracts that apply to it.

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
| For assistant access: the [Model Context Protocol specification](https://modelcontextprotocol.io/specification/2026-07-28), revision 2026-07-28, with its [changes](https://modelcontextprotocol.io/specification/2026-07-28/changelog), [transport](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http), [authorization](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization) and [tools](https://modelcontextprotocol.io/specification/2026-07-28/server/tools) pages and its [security guidance](https://modelcontextprotocol.io/docs/2026-07-28/tutorials/security/security_best_practices); [RFC 9728](https://www.rfc-editor.org/rfc/rfc9728.html), [RFC 8414](https://www.rfc-editor.org/rfc/rfc8414.html), [RFC 8707](https://www.rfc-editor.org/rfc/rfc8707.html), [RFC 9207](https://www.rfc-editor.org/rfc/rfc9207.html) and the Internet-Drafts [draft-ietf-oauth-v2-1](https://datatracker.ietf.org/doc/draft-ietf-oauth-v2-1/) and [draft-ietf-oauth-client-id-metadata-document](https://datatracker.ietf.org/doc/draft-ietf-oauth-client-id-metadata-document/) | 2026-12-09 | A specification that changes: the revision before it, 2025-11-25, opened with a handshake and kept sessions. The RFCs were read as the specification cites them, not in full. Read the current revision again before building |
| For assistant access: 45 CFR [§160.103](https://www.law.cornell.edu/cfr/text/45/160.103), [§164.502](https://www.law.cornell.edu/cfr/text/45/164.502), [§164.514](https://www.law.cornell.edu/cfr/text/45/164.514) and [§164.312](https://www.law.cornell.edu/cfr/text/45/164.312) | 2026-12-09 | Cornell LII copy. It links amendments to §160.103, §164.502 and §164.514 published on 2026-11-19 (91 FR 74962 to 74964), whose text was not read. No guidance from the Office for Civil Rights on AI assistants was found |
