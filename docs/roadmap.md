# OpenBGA Pathology LIMS roadmap

A histotechnologist can trace a slide to its tissue block and see who checked it.
Once the case is ready for review and every part has a diagnosis, the assigned pathologist
with sign-out permission can [issue a signed report](workflows.md#sign-out-a-case-and-issue-the-report).

Referring practices can already [check their sites and contacts](workflows.md#what-a-portal-account-sees).
[Reading signed reports in the client portal](#reports-in-the-client-portal) is next.

Laboratory feedback can change the order of the work. There are no promised release dates.

## Built

When is a case ready for the pathologist? Staff must finish grossing every part and record a slide
for every active block. They must check or reject each slide that requires staining and complete
any requested recuts. Slides set aside unstained do not hold up the case.

The case then moves to **Ready for review**. If someone sends it back to histology with a reason,
bench staff must mark it ready again once the work is complete. Sign-out requires a diagnosis for
every part. Signed-out and cancelled cases leave the open queues and no longer accept changes to
slides, assignments, drafts or attached files.

| Area | What staff and clients can do today |
| --- | --- |
| [Case accessioning](workflows.md#accession-a-case-with-its-specimen-parts) | Staff register the requisition for a new or existing patient and the organization that sent it. The system assigns a case number and a permanent letter to each specimen part. Staff can attach a scan and find the case by number, the sender's reference or receipt details. The case keeps the patient's sex and age at collection. |
| [Grossing and tissue blocks](workflows.md#gross-description-and-blocks-submitted) | The grossing queue puts higher priorities first, then the oldest receipts. For each part, staff record the gross description, how they submitted it and whether they kept tissue. They can also record inking, decalcification and photographs. The record names who grossed it and when. Blocks A1 and A2 belong to part A. Each block keeps its contents, creator and time. Staff can add blocks without renumbering earlier ones. Withdrawing an unused block requires a reason and leaves its number reserved. |
| [Slide cutting and stains](workflows.md#cut-slides-and-order-stains-on-them) | The microtomy queue lists blocks waiting for slides by priority and receipt time. Staff can record slides for one block or the first slides for a whole case. Slides `A1-1` and `A1-2` come from block A1. A touch preparation or smear made directly from part A starts at `A-1`. Each record keeps the slide type, who cut it and when, and the stain revision in use. The laboratory's default stain is preselected. A block with slides cannot be withdrawn. |
| [Slide checks and recuts](workflows.md#record-stained-slides-and-mark-the-case-ready) | Staff record staining and checks against the block, in groups or one slide at a time. They can type or scan a slide identifier. The queue follows priority and receipt time. Each step records who did it and when. If a section folds, staff can reject the slide with a reason and request a recut. The replacement gets its own number and stays linked to the rejected slide. |
| [Diagnosis by specimen part](workflows.md#draft-the-diagnosis-by-part) | The assigned pathologist can draft a separate diagnosis for each part or cover parts A and B together. Each part belongs to one draft at a time. The pathologist can add a microscopic description and comment alongside the clinical history, gross descriptions, blocks and slides. The preview shows which parts still need a diagnosis. Each save or removal stays in the draft history. Pathologists, pathologists' assistants and supervisors can read drafts. The laboratory chooses the wording (42 CFR §493.1273(e), United States). |
| [Sign-out and PDF reports](workflows.md#sign-out-a-case-and-issue-the-report) | Only the assigned pathologist with **Can sign out cases** can sign. If another pathologist will sign, staff first reassign the case. The signer enters their password again and a code if they use an authenticator. Sign-out closes the case and creates the first report version, for example `S26-000123-R1`. The content and PDF stay as signed, each with a SHA-256 checksum. Staff with **Can view patient information** can read and download the report. The system records each read and download. Other staff see the version number, signer and time. |
| [Pathologist assignment and worklists](workflows.md#assign-a-case-to-a-pathologist) | Supervisors and pathologists' assistants assign cases. Pathologists can take an unassigned case or take over a colleague's with a reason. The history keeps each assignment, who made it, when and why it changed. Worklists show cases ready for review first, then those still in histology, ordered by priority and receipt. Each row shows the case type, client, parts, days since receipt, patient number, sex and age range. Staff with permission can reveal a name one row at a time. The Unassigned cases list also flags a case when its pathologist loses the role or has an inactive account. |
| [Case corrections and cancellations](workflows.md#correct-move-or-cancel-a-case) | Before sign-out, accessioning staff and supervisors can correct case and part details or cancel a case. Each change needs a reason and preserves the original entry. A cancelled case keeps its number and leaves the work queues. Only a supervisor or administrator can move a case to another patient. Both patient histories record the move by number. Corrections after sign-out require [amendments](#amended-reports), which are planned. |
| [Client portal](workflows.md#what-a-portal-account-sees) | A referring practice can check the sites and contacts on file and find the laboratory's contact details. Each account belongs to one organization. Staff can limit access to selected sites or set an end date. [Case and report access](#reports-in-the-client-portal) is planned. |
| [Dashboards by role](workflows.md#the-dashboard) | Staff can switch between dashboards for their roles. Each count in Work or At risk opens the matching records. It shows how long the oldest has waited and how many have a priority above the laboratory default. Histotechnologists see blocks to cut, slides to stain, check or cut again, and cases sent back to histology. Pathologists and their assistants see cases to gross. An administrator sets a time limit for specimens in fixative. The dashboard flags any that exceed it before grossing. |
| Staff dashboards | Supervisors see work by stage and cases sent back to histology. They can compare the share of slides rejected in the last 28 laboratory days with the preceding 28 days. Supervisors and histotechnologists can look up rejected slides by date. Accessioning staff see open cases missing a requisition file or ordering clinician, clinicians missing an urgent contact, organizations without active contacts and new clients. The case list can show only open cases and filter for missing files or ordering clinicians. Administrators see emergency access reviews, scheduled jobs and email notices needing attention, accounts missing a required second factor and certificates due for renewal. |
| Pathologist's dashboard | Pathologists can check which of their cases are ready for review and which are still in histology. They also see how many cases are ready but unassigned. Pathologists' assistants and supervisors see that count too. Staff can filter both worklists and unassigned cases by priorities above the laboratory default. |
| [Client organizations](workflows.md#client-organizations-and-portal-access) | Record a client's specialty, parent organization, account numbers, sites and each contact's responsibilities. The organization record includes a timeline. Clients can include practices, clinics, surgery centers, hospitals, health systems, referring laboratories, research institutions, public health agencies and internal departments. |
| [Ordering clinicians](workflows.md#ordering-clinicians) | Accessioning staff and supervisors record credentials, phone, fax, email and a preferred contact for urgent findings. They can find a clinician by name or exact identifier, or open the organization's Clinicians panel. Ending or restoring a link to a site or organization preserves its history. The system keeps identifiers as entered. Staff confirm duplicates within a scheme. Supervisors maintain the schemes from a starter list. The audit history records changes to names and contact details without copying the values. |
| [Patient records](workflows.md#patients) | Accessioning staff and supervisors can find a patient by permanent number, such as `PT-000123`, or by exact identifier. They record names, date of birth (estimated if staff enter age), sex from the laboratory's list, contact details and identifiers. Each identifier can have an issuer. Staff confirm duplicates within a scheme. Searching by name and date of birth requires **Can view patient information**. Staff give a reason for corrections. Deactivating a patient keeps the record. |
| [Patient information](safeguards.md) | Staff see a patient number, sex and age range. Each identifying detail opens separately and leaves an access record that the database protects from changes and deletion. No staff role grants **Can view patient information** automatically. The laboratory can require a second factor and confirmation before the first reveal in a session. The Security settings page lists the protections in effect. The software tells browsers to discard signed-in pages after use. Marked values stay out of saved form entries, email, logs and audit data. |
| Emergency access | Staff who lack routine access can receive the separate **Can use emergency access** permission. They must choose a reason, explain the need and confirm their identity. Access covers one case for the time the laboratory sets. It excludes signed reports and PDFs. Without a time limit, emergency access stays off. The system records each reveal. Notices identify the case only by number. Administrators review each use and cannot review their own. [Emergency access workflow](workflows.md#emergency-access-to-a-cases-patient-information) |
| Audit and access records | The append-only change history records who made a change and its request ID. Access records track what readers opened. Sign-offs keep the exact signed content and a checksum. |
| Reference data | Supervisors maintain case types and number prefixes, procedures, fixatives, ordered priorities with a default, and patient sex values including unknown. Keep codes fixed and retire entries while retaining them. The audit records each change and its reason. `setup_lab` loads a small starter list for each. |
| Stain and procedure catalog | Keep routine and special stains, immunohistochemistry, in situ hybridization and other procedures. Record whether each needs a control slide and add a staff note. Choose one default stain for new blocks. Changes to name, kind, required control and note create permanent numbered revisions with checksums. Slides and orders keep the revision they used. Retire entries while retaining them. |
| [Code systems](workflows.md#code-systems) | Supervisors record each code system the laboratory loads under its own licence: its name, canonical address and licence note. They load its concepts from the laboratory's CSV file under a version. Each load keeps who made it, when, the file's name and SHA-256 and what it added, changed, retired or restored. A concept a later load leaves out is retired and kept. Every staff role can look up the concepts. The product ships no code system. |
| [Coded part sites and diagnoses](workflows.md#code-part-sites-and-diagnoses) | Accessioning staff, supervisors and pathologists code a part's site, and the case's pathologist codes each diagnosis draft, with active concepts of the loaded code systems. The text stays the record. Each code keeps the code system, version, code and display text as chosen, and a diagnosis code names the draft revision. Removing a code takes a reason and keeps it. Codes stop changing at sign-out. Uncoded diagnoses lists the drafts of open cases with no code. |
| [Turnaround targets and due dates](workflows.md#turnaround-targets-and-due-dates) | Supervisors set the laboratory's working days and holidays, and a target in working days for each case type and priority, counted from receipt or collection. Open cases show their due date on the case page and in the case list, worklist and unassigned list, with a Due filter for overdue cases and those due today. The Pathologist's and Laboratory supervisor's dashboards count them. No working week or target ships. |
| Laboratory profile | An administrator keeps the laboratory's name, address, contacts, logo, certificates, director, security and privacy contacts, and retention statement. |
| Accounts and sign-in | Administrators create staff and portal accounts. Require an authenticator with recovery codes if needed. The system enforces password and failed sign-in limits, warns before session limits, and lists sessions and sign-in history. Administrators can mark a password as compromised and deactivate an account, keeping a record of its access at deactivation. |
| Roles and capabilities | The server checks eight staff roles: Administrator, Laboratory supervisor, Accessioning and client services, Pathologist, Pathologists' assistant, Histotechnologist, Cytotechnologist and Billing. Grant the explicit Can view patient information capability to a person or group. A grant can have an end date. |
| Work queues and navigation | Use role-based work queues, sidebar navigation and lists with filters, saved layouts and page sizes. Forms and dialogs support light and dark themes. At phone widths, the main actions sit in a thumb bar with 44 px targets. |
| Platform | The application has help on each page, announcements, What's new and a changelog. Attachments get format checks and a checksum. One command runs scheduled jobs, including email retries. The demo resets its invented records. |
| Release checks | Pull requests run linting, formatting, unit and browser tests, migration and deployment checks, page-help coverage, static analysis, dependency auditing and a secrets scan. |

## Why this order

The laboratory can already issue a signed surgical pathology report. The next step is to let
the referring practice retrieve it. The portal needs to check which cases each person can open
before it can count unread reports or send notices.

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

[Dashboards](#dashboards) follow each workflow. For example, the laboratory can count rejected
slides today. Counting cases held for incomplete requisitions depends on
[recording the hold](#requisition-deficiencies-and-acceptance).

See the [product scope](product.md) for the boundaries of the first version and the
[workflow guide](workflows.md) for steps staff and clients can try now. The project reviews
[dependencies and open decisions](#how-work-is-taken-from-this-list) before starting each item.
Reviewed 2026-12-08.

## Next

### Reports in the client portal

A referring practice could look up a case by its number, the practice's reference or the patient's
name. Each result would show the case number, patient name, reference, collection
date and status (received, in progress or signed out).

Only signed reports would be available to read or download, with the current version marked.
On a phone, results would stack vertically and a tap would open the report. A person with access
to one clinic would see only its cases. A case from another organization would appear missing.

- **Basis:** 42 CFR §493.1291(f) (results released only to authorized persons; United States).
- **Depends on:** Sign out a case and issue the report (built).
- **Port from:** OpenBGA Environmental LIMS `reporting/portal_views.py` (every query starts from the
  signed-in client); the built `clients/portal.py`.
- **Patient information:** rule 2: each case page and download is an access record in the client
  capacity; the portal never shows drafts, notes or staff names beyond the signer.
- **Leaves out:** copy-to organizations, results shown as data on the page,
  [portal orders](#surgical-pathology-orders-in-the-client-portal) and patient accounts
  ([open decision](#open-decisions) 8).

### Client portal home with its cases and reports

A client with active access could open a list of reports they have not yet read, or check which
cases are still in progress. Each count would lead to the matching cases. These counts would
appear above the practice's sites and contacts, following the [dashboard rules](#dashboards).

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

After sign-out, the laboratory could email a notice with its name, the case number and a portal
link. The report would stay in the portal. The notice would go to portal users at the ordering
organization who have access to the case and have left notices on. Contacts with an email
address and the Results and reports responsibility would also receive it. The demo would keep
email off and mark these notices as unsent.

- **Depends on:** Reports in the client portal.
- **Port from:** the built outbox (`jobs/outbox.py`, `jobs/registry.py` `NOTICE_TOPICS`).
- **Patient information:** rule 3: the notice carries no patient name, identifier, diagnosis or
  clinician name; the outbox refuses data naming a marked field.
- **Leaves out:** the report attached to the email ([open decision](#open-decisions) 3); text
  messages; fax.

## Later

The project plans to add these workflows before completing the first version with
[charge capture and export](#charge-lines-and-their-export).

- At receipt, staff could [hold a case for a mismatched label](#requisition-deficiencies-and-acceptance)
  and record how the laboratory resolved it with the sender.
- At the histology bench, [barcode checks](#scanning-at-the-stations) would match a cassette to its
  specimen part. [Custody records](#locations-and-custody-of-parts-blocks-and-slides) would show
  where a block or slide went and who handled it.
- After sign-out, an [addendum](#addenda) would record new findings. An
  [amendment](#amended-reports) would correct an earlier report and keep the original readable.
- Pathologists could [request deeper sections or special stains](#further-work-ordered-from-the-microscope)
  and use [structured report templates](#structured-report-templates) the laboratory creates.
- Cytology plans cover [screening](#gynecologic-screening-and-release) and
  [workload records](#screening-workload-limits-and-records). The archive would track
  [storage locations](#storage-locations-and-filing) and [loans](#loans-and-retrievals).

After the first version, [second review](#second-review-before-sign-out) comes first because
the pathologist's worklist, draft history and sign-out are already in place. Referring practices
could then [submit an order](#surgical-pathology-orders-in-the-client-portal) before specimens
arrive. Staff could [trace a reagent lot to slides](#reagent-and-antibody-lots-on-stain-runs)
and [match paper receipts to cases after an outage](#paper-receipts-after-an-outage).

Further plans include exchange with other systems, [remote review
records](#remote-review-records), [multiple languages](#multiple-languages) and
[clinical pathology](#clinical-sections-and-tests-with-result-components).
[HL7 v2 reports](#hl7-v2-reports-to-a-clinician-system) and
[registry messages](#registry-pathology-messages) each need a testing partner.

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
dashboard](#dashboards), [Laboratory supervisor's
dashboard](#dashboards) and [client portal
home](#client-portal-home-with-its-cases-and-reports).

- **Basis:** 42 CFR §493.1241(b) (oral requests and written authorization within 30 days),
  §493.1283(a)(3) and §493.1291(c)(7) (condition and disposition of unacceptable specimens)
  (United States).
- **Depends on:** Sign out a case and issue the report (built).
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
dashboard](#dashboards).

- **Basis:** ISO 15189:2022, clauses 5.5 d) (quality indicators across pre-examination,
  examination and post-examination; its note names unacceptable samples, registration and receipt
  errors, corrected reports and turnaround) and 8.8.2 (monitoring planned and indicators reviewed)
  (international); The Royal College of Pathologists, Key performance indicators, proposals for
  implementation (July 2013), KPI 6.4 and 6.5 (reporting within calendar days of the procedure;
  cases unreported after 20 calendar days; a recommendation since replaced; United Kingdom). Read
  the cited text again before building.
- **Depends on:** Requisition deficiencies and acceptance; Laboratory supervisor's dashboard (built).
- **Patient information:** none: counts, and case numbers on the lists they open.
- **Leaves out:** shipped objectives or benchmarks; per-person figures, except turnaround by
  pathologist in Turnaround report by case type, pathologist and month; cytology program
  statistics (Annual cytology statistics); export.

| Indicator | What it counts | Clock and period | Added by |
| --- | --- | --- | --- |
| Delayed cases | Cases whose first report version was signed more than the laboratory's delayed-case days after receipt, as a share of cases whose first version was signed in the month; and open cases past those days at the month's end | Calendar days in the laboratory's time zone from received to first version signed; month of signing | This item |
| Requisition deficiencies | Deficiencies raised in the month for every 100 cases received in the month, by reason | Month of raising and of receipt | This item |
| Slides rejected | As on the Laboratory supervisor's dashboard, by month | Month of checking or rejection | This item |
| Turnaround within target | Cases whose first version was signed within the target for their case type and priority, as a share of cases signed in the month that have a target; cases without a target counted apart | Working days on the laboratory's calendar, from receipt or collection as the laboratory sets each target; month of signing | [Turnaround report by case type, pathologist and month](#turnaround-report-by-case-type-pathologist-and-month) |
| Amended reports | Amended versions signed in the month for every 1,000 cases whose first version was signed in the month, by reason kind | Month of signing | [Amended reports](#amended-reports) |
| Significant findings communicated | Flags raised in the month with a call recorded, the median hours from flag to call, and flags with no call at the month's end | Hours from flag to the call's recorded time; month of flagging | [Significant findings and the call log](#significant-findings-and-the-call-log) |
| Intraoperative consultations | Consultations reported within the laboratory's minutes, as a share of consultations in the month; and the correlation outcomes with the final diagnosis (agree, deferred, minor or major discrepancy) | Minutes from received to reported; month of receipt | [Intraoperative consultations](#intraoperative-consultations) |

### Duplicate patients and merging

Find possible duplicates by exact identifier or by matching name and date of birth. Limit the list
to staff with Can view patient information. A supervisor can merge the cases and identifiers under
one patient number with a reason. Keep the other record marked as merged and linked to the record
kept. List the merge on both patients and in the merge list.

- **Depends on:** Correct, move or cancel a case (built).
- **Patient information:** the duplicate list and the merge form reveal identity only to holders of
  the capability, each an access record; the audit records patient numbers only.
- **Leaves out:** undoing a merge, which is a further move of cases with a reason; a master patient
  index shared with other systems.

### Access review

Let holders of **Can review access records** (`review_access_records`) review access records,
emergency access and changes across records. Filter by person, record, kind of read and date.
Provide reports by patient or by person and let reviewers sign their findings as text.

- **Basis:** 45 CFR §164.312(b) (audit controls: record and examine activity; United States).
- **Depends on:** Emergency access to a case's patient information (built).
- **Port from:** OpenBGA Lab Ops `audit_review/access_views.py`, `audit_review/access_report.py`,
  `audit_review/access_reviews.py` and `audit_review/reviews.py`.
- **Patient information:** the workspace shows patient numbers; the per-patient report reveals the
  patient only to holders of both capabilities, each reveal an access record.
- **Leaves out:** automated alerts on unusual access; export to a security information system.

### Assistant access (MCP), part 1: connections

Add a Model Context Protocol server inside the application, off until an administrator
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

Add look-ups an assistant makes as the person, each with fixed wording, a described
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

Add two further settings for an assistant that already has case work, each off at the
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
again after a control to the Histotechnologist's [dashboard](#dashboards) page.

- **Basis:** 42 CFR §493.1273(a) and (f) (controls each time of use and with each special stain
  slide or group, reactions documented; United States).
- **Depends on:** Scanning at the stations; Stain and procedure catalog.
- **Port from:** OpenBGA Environmental LIMS `analytical/qc.py` (the evaluation pattern only).
- **Patient information:** none.
- **Leaves out:** [reagent and antibody lots](#reagent-and-antibody-lots-on-stain-runs),
  stainer interfaces and control material inventory.

### Copy-to clinicians and report delivery records

Let staff add copy-to clinicians, their organizations and delivery methods (portal, print, fax or,
later, interface). Give organizations designated for portal delivery access to the case and send
them the notice. Staff record each printed or faxed version they deliver, the recipient, who sent
it and when. List versions awaiting manual delivery and count them on the [Accessioning and client
services dashboard](#dashboards).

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
Add the figures defined by the [Pathologist's dashboard](#dashboards), [Accessioning
and client services dashboard](#dashboards), [client portal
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
report. Add the figures defined by the [Pathologist's dashboard](#dashboards),
[Laboratory supervisor's dashboard](#dashboards) and [Quality indicators for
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

- **Depends on:** Diagnosis by part (built).
- **Patient information:** the list follows rule 1; opening an earlier case is an access record.
- **Leaves out:** cases from other laboratories; correlation records (Correlation with histology
  and the five-year look-back).

### Text snippets for gross and diagnosis

Insert snippets into gross descriptions, diagnoses, microscopic descriptions or comments by typing
a short code. Pathologists keep personal snippets and supervisors maintain shared snippets,
including gross descriptions by procedure.

- **Depends on:** Diagnosis by part (built).
- **Patient information:** none; help says snippets must not hold patient details.
- **Leaves out:** fields inside snippets that fill from the case; structured templates (Structured
  report templates).

### Further work ordered from the microscope

Let pathologists order and give a reason for levels, recuts, deeper sections, unstained slides and
special stains from the catalog for a block or slide. Send orders to histology to cut and stain.
Block sign-out while orders are open and return the case to the ready list once they're complete.
Report work requested after sign-out in an addendum. Require a reason for cancellation.

Add Further work as a case status and show it in the supervisor's Work in progress by stage. Add
the figures defined by the [Pathologist's dashboard](#dashboards) and the
Histotechnologist's [dashboard](#dashboards) page.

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
- **Leaves out:** image analysis and automated scoring,
  [reagent lots](#reagent-and-antibody-lots-on-stain-runs) and predictive marker reporting
  templates (Structured report templates).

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

- **Depends on:** Sign out a case and issue the report (built).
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
  with the histology bench (built).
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
- **Leaves out:** [send-outs](#send-out-tests-to-another-laboratory) and
  [second opinions within the laboratory](#second-review-before-sign-out).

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
- **Leaves out:** operating-room screens; turnaround targets (Turnaround targets and due dates, built).

### Structured report templates

Let supervisors build versioned report templates for case types and procedures. Each has a name,
sections and items. For each item the laboratory writes the question, selects the answer type
(single choice, multiple choices, number with unit, text or date) and decides if an answer is
required. Record the protocol name and edition as text. Save each change as a new version and keep
the version used on the case. Ship only invented examples marked as demonstration content.

- **Basis:** College of American Pathologists, cancer protocol templates page (terms read
  2026-12-08): use of the protocols as discrete data fields in an information system needs a written
  licence, so no protocol content ships (United States).
- **Depends on:** Diagnosis by part (built).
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
Histotechnologist's [dashboard](#dashboards) page.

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

### Turnaround report by case type, pathologist and month

Report turnaround by case type, pathologist and month, in the laboratory's working days, with time
in accessioning, grossing, histology and review. Add turnaround within target to [Quality
indicators for supervisors](#quality-indicators-for-supervisors) and Turnaround within target to
the Laboratory supervisor's [dashboard](#dashboards) Performance section.

- **Basis:** 42 CFR §493.1291(h) (deciding whether to notify when results are delayed; United
  States).
- **Depends on:** Turnaround targets and due dates (built); a recorded time a case became ready for
  review, which the product does not store yet, so time in histology and in review can be told
  apart ([dashboard](#dashboards) rule 6).
- **Port from:** OpenBGA Environmental LIMS `receipt/scheduling.py`.
- **Patient information:** none: counts and case numbers.
- **Leaves out:** notices to clients about delays; shipped targets.
- **Acceptance:** with a target of 2 working days from receipt for routine surgical cases, a case
  received on a Friday and first signed on the Tuesday after counts as within target for that
  month, one signed on the Wednesday as outside it, and each figure opens the cases it counts.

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

- **Depends on:** Bill-to and coverage details on a case; Sign out a case and issue the report (built).
- **Port from:** OpenBGA Environmental LIMS `commercial/pricing.py` (charge lines from a rule at the
  price then in effect, as a pattern); OpenBGA Lab Ops `dataimport/importing.py` for loading the
  laboratory's code list.
- **Patient information:** the export holds patient and coverage details for the billing system:
  only billing may run it, with Can view patient information, and each export is an access record.
- **Leaves out:** shipped procedure codes or descriptions ([open decision](#open-decisions) 9);
  prices, claims and payments. This item completes the first version.

### Second review before sign-out

Let the assigned pathologist ask another pathologist in the laboratory to review one or more
parts. Show the request on the reviewer's worklist. Record who asked and who replied, when
and which draft revisions they reviewed. Keep the question and reply with those revisions.
If a draft changes, flag the earlier opinion and let the pathologist request another review.

Before signing, the assigned pathologist records how they resolved the question or why they
withdrew the request. Asking for a review leaves the assignment and signing authority unchanged.

- **Basis:** CAP and ADASP guidance on timely case review and documenting outcomes (United
  States, 2026). The laboratory chooses which cases to review.
- **Depends on:** [assignment](workflows.md#assign-a-case-to-a-pathologist),
  [diagnosis drafts](workflows.md#draft-the-diagnosis-by-part) and
  [sign-out](workflows.md#sign-out-a-case-and-issue-the-report) (all built).
- **Patient information:** limit the exchange to staff who can read drafts. Apply
  [rules 1 and 4](#patient-information-in-every-item). Keep it out of reports and the portal.
- **Leaves out:** automatic selection, a second signature and review after sign-out.

### Surgical pathology orders in the client portal

Let the laboratory enable ordering for a portal account linked to an authorized clinician at a
permitted site. Report access alone grants no ordering rights. The practice enters patient
details, the requested examination, specimen sources, collection details and history. Keep the
original request, sender and submission time. Print a requisition with its own request number
to accompany the specimens.

At receipt, accessioning staff check the patient and containers against the request, record the
actual receipt time and raise any discrepancies as deficiencies. Count the linked requisition as
on file. Issue a case number only at accessioning. If two staff members accession the same
request at once, create just one case.

- **Basis:** 42 CFR §§493.2, 493.1241(a), (c) and (e), and 493.1242(b) (United States).
  State law determines who may order. A portal is one way to record an electronic request.
- **Depends on:** [Reports in the client portal](#reports-in-the-client-portal) and
  [Requisition deficiencies and acceptance](#requisition-deficiencies-and-acceptance).
- **Patient information:** recheck organization, site and ordering rights on submission, viewing
  and reprint. Staff need Can view patient information to read the requisition. Record every
  view and download. Keep patient details out of saved typing, audit payloads, logs and email.
- **Leaves out:** client searches of laboratory patients, automatic accession, orders from
  other systems and specimen labels.

### Reagent and antibody lots on stain runs

For each reagent or antibody on a stain run, a histotechnologist records its name, manufacturer,
lot number and expiry date. Keep each lot with the run and its control result. A supervisor can
look up a material and lot to find the runs, slides and cases involved, including signed cases.
From a slide, show the lots used on each run, including a repeat after a failed control.

- **Basis:** 42 CFR §§493.1252(c)–(d) and 493.1256(e) and (g) (United States) cover labelling,
  expiry and documented checks. Linking each run to its lots is a project design choice.
- **Depends on:** [Stain runs with control slides](#stain-runs-with-control-slides).
- **Patient information:** show only slide and case numbers for cases the reader may open.
- **Leaves out:** stock control, equipment registers, quality investigations
  ([open decision](#open-decisions) 13) and automatic changes to signed reports.

### Paper receipts after an outage

When service returns, let accessioning staff enter the temporary numbers from the laboratory's
paper receipt log. For each receipt, find the existing case or accession a new one. Record who
received the specimens and when, as well as who entered the record and when.

Show unmatched receipts and conflicting matches to a supervisor. A repeat entry of the same
number in the same outage must show the existing match. Record a reason for any correction and
keep the earlier match. Before closing the list, the supervisor checks the total against the
paper log and resolves every unmatched or conflicting entry.

- **Basis:** the U.S. SAFER Guide on contingency planning recommends reconciling paper records
  after electronic health records become available again. This applies that idea to accessioning.
- **Depends on:** [Case accessioning](workflows.md#accession-a-case-with-its-specimen-parts)
  (built) and [Requisition deficiencies and acceptance](#requisition-deficiencies-and-acceptance).
- **Patient information:** use temporary numbers without patient details on the list. Identifying
  a patient requires Can view patient information and leaves an access record.
- **Leaves out:** storing records in the browser, offline sign-out and restoring the service
  itself (see [operations](operations.md)).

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
- **Depends on:** Sign out a case and issue the report (built).
- **Patient information:** none beyond the report.
- **Leaves out:** device and software version records, which only a proposal asks for.

### Machine-readable copy of each report version

Create downloadable JSON for each signed report version, from the same frozen record as the PDF.
Document and version the format. Each section uses a code the laboratory sets. Staff and portal
accounts can download it.

- **Depends on:** Sign out a case and issue the report (built).
- **Port from:** OpenBGA QM LIMS `reporting/certificate_data.py`.
- **Patient information:** the copy holds what the PDF holds; each download is an access record.
- **Leaves out:** shipped section codes ([open decision](#open-decisions) 5).

### Outbound message outbox and resend

Write an outbox entry for each administrator-configured export target in the same transaction as
the signed report version. Keep the kind, target, source version, payload checksum, state,
attempts, next attempt and last error class. Show sent and failed messages and require a reason to
resend. Add Outbound messages that failed to the [Administrator's
dashboard](#dashboards).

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
- **Depends on:** Outbound message outbox and resend; Coded part sites and diagnoses (built).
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

### Multiple languages

The application is in English today. Offer the staff interface, the client portal, reports and
notifications in the ten most widely spoken languages: English, Mandarin Chinese, Hindi, Spanish,
Standard Arabic, French, Bengali, Portuguese, Indonesian and Urdu, with right-to-left layout for
Arabic and Urdu. Let the laboratory choose report and label languages and formats for dates, times
and name order.

- **Basis:** [Ethnologue 200](https://www.ethnologue.com/insights/ethnologue200/), 2026 edition
  (languages ranked by total speakers).
- **Depends on:** nothing unbuilt.
- **Patient information:** none.
- **Leaves out:** translating what the laboratory enters, such as its lists, snippets and
  diagnoses.
- **Skip until:** the maintainers choose the order of the languages and a reviewer for each ([open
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

These ideas remain unscheduled. Use invented examples to answer the questions below before
moving an idea to [Later](#later). Reviewed 2026-12-12.

| Idea | What would help the project decide |
| --- | --- |
| Preliminary reports | When would a delay warrant a signed interim report alongside a [call](#significant-findings-and-the-call-log)? Identify the signer, recipients of corrections and who tracks the case until the final report. See RCPath G133 in [Sources](#sources). |
| Rapid on-site evaluation of fine-needle aspirations | Beyond the [part's adequacy and preparations](#non-gynecologic-cytology-cases-and-preparations), who records each assessment and who hears it? Trace an adequacy note through sign-out separately from any preliminary diagnosis. |
| Orders from health record systems | Ask a testing partner for synthetic HL7 v2 orders. What case history should a duplicate, change or cancellation leave before and after receipt? |
| Documented API for client systems | Which task needs more than the portal or [report downloads](#machine-readable-copy-of-each-report-version)? Specify one operation, its minimum fields, organization and site permissions and access record. |
| Importing patients and past cases | Can staff reconcile a synthetic export with duplicate identifiers and a corrected report? Check totals, resolve uncertain matches and preserve the original signer and versions. |
| Direct cassette and slide printing | Where do [PDF labels](#labels-for-containers-cassettes-and-slides) fail? Try one printer on the laboratory's stock. Check that identifiers scan and staff can distinguish a failed job from a reprint. |
| Offline work and poor connections | Which tasks besides [recording receipts](#paper-receipts-after-an-outage) cannot wait? Test an interrupted save and a concurrent edit without storing patient information in the browser. |
| Autopsy cases | Who authorizes the examination and who may receive the report? Map authorization, release and retention with a laboratory in one jurisdiction. |
| Bone marrow cases | Which findings arrive separately and which need one signature? Trace a late result to the responsible reviewer and decide when an addendum is needed. |
| Equipment and quality events | What needs tracing beyond the [lots on a run](#reagent-and-antibody-lots-on-stain-runs)? Test a reference to an event in OpenBGA Lab Ops that keeps patient details out of its registers ([decision 13](#open-decisions)). |
| Licensed electronic cancer protocol files | Where do [laboratory-built templates](#structured-report-templates) fall short? Obtain written terms covering import and use before revisiting [decision 4](#open-decisions). |
| Devices and software versions for remote review | Check whether a final U.S. rule requires records beyond the [remote site code](#remote-review-records) and when it takes effect. CMS-3478-P is a proposal. |
| More assistant access | Would client portal accounts connect their own assistant, and who answers for it? Would report files or images go to an assistant, or approval come through the laboratory's identity provider instead of one person at a time? |

## Not planned

| Left out | Why |
| --- | --- |
| Interpreting slides, images or results, suggested diagnoses, automated scoring, automatic release of diagnoses | The product stores and presents what people record; a pathologist makes and signs every diagnosis |
| Whole-slide image viewing, storage and analysis | A separate image system handles these tasks. [Links to slide images](#identifiers-and-links-from-other-systems) are planned |
| Claims, payments, denials and collections | The laboratory handles these in its billing system. [Charge export](#charge-lines-and-their-export) is planned |
| Blood bank and transfusion | Out of scope for this product |
| Dictation and speech recognition | Other tools do this |
| Document control, training, competency, proficiency testing, internal audits and corrective action | OpenBGA Lab Ops keeps quality records for a laboratory |
| A patient portal | The planned portal reports are for authorized clients. The laboratory handles patients' requests through its own process |
| AI features inside the application, where it would call a model to draft, summarize, sort or decide | Not asked for by evidence, and they would add a data processor the laboratory did not choose. [Assistant access](#assistant-access-mcp-part-1-connections) differs: the application calls no model, and the laboratory chooses which assistant, if any, connects |
| Diagnosing, signing out, reviewing or releasing through an assistant | A diagnosis and a sign-out are a pathologist's acts in the application; an assistant changes nothing |
| Several laboratories in one installation | One laboratory per installation |
| Hosting, backups, network controls and physical safeguards | They belong to whoever deploys. See [operations](operations.md) |

## What the planned work claims

OpenBGA Pathology LIMS records staff actions and blocks steps taken out of order. The pathologist
interprets slides, images and results and makes the diagnosis. Diagnosis release requires the
pathologist's signature. The software provides no interpretation or suggested diagnosis. The laboratory is responsible for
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
2. Limit [portal reports](#reports-in-the-client-portal) and
   [requisitions](#surgical-pathology-orders-in-the-client-portal) to the account's own
   organization and permitted sites. Record each case page, requisition view and document
   download as access by the client account.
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
7. Use dates in the laboratory's time zone (`cases.days`). Show waiting times in hours and
   calendar days; count due dates in the laboratory's working days and holidays
   (`cases.turnaround`). The laboratory sets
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

Later items add these figures to the dashboard pages that are built:

| Figure | Page and section | What it counts | Opens | Added by |
| --- | --- | --- | --- | --- |
| My cases waiting for further work | Pathologist: Work | My cases with an open further-work order; the oldest by ordered time | Worklist, further work | [Further work ordered from the microscope](#further-work-ordered-from-the-microscope) |
| My amendments not signed | Pathologist: Work | Amendments I opened and have not signed; the oldest by opened time | Worklist, amendments | [Amended reports](#amended-reports) |
| My significant findings without a call | Pathologist: At risk | My cases flagged with a significant finding and no call recorded; the oldest by flag time | The call log's list, mine | [Significant findings and the call log](#significant-findings-and-the-call-log) |
| Cytology supervision | Pathologist: Work, for holders of Can supervise cytology | As on the [Cytotechnologist's dashboard](#cytotechnologists-dashboard) | As there | [Gynecologic screening and release](#gynecologic-screening-and-release) and the items after it |
| Further work to cut and stain | Histotechnologist: Work | Open further-work orders by kind (levels and recuts, special stains, immunohistochemistry and in situ hybridization); the oldest by its ordered time | The further-work queue, by kind | [Further work ordered from the microscope](#further-work-ordered-from-the-microscope) |
| Slides to stain again after a control | Histotechnologist: At risk | Patient slides on a stain run whose control was not acceptable or missing and that are not yet on a new run; the oldest by the run's end | Stain runs, Control not acceptable | [Stain runs with control slides](#stain-runs-with-control-slides) |
| Retrieval requests and overdue loans | Histotechnologist: Work | Open retrieval requests, the oldest by the date asked for; loans past their due date, the oldest by due date | Loans and retrievals, with that filter | [Loans and retrievals](#loans-and-retrievals) |
| Requisition holds | Laboratory supervisor: At risk | Cases with an open deficiency that holds the case or a part; the oldest by when the deficiency was raised | Deficiencies, open and holding | [Requisition deficiencies and acceptance](#requisition-deficiencies-and-acceptance) |
| Delayed cases | Laboratory supervisor: Work in progress by stage, a column | Open cases received more than the laboratory's delayed-case days ago, by stage | Cases, with that status, received before that day | [Quality indicators for supervisors](#quality-indicators-for-supervisors) |
| Significant findings without a call | Laboratory supervisor: At risk | Cases flagged with a significant finding and no call recorded; the oldest by flag time | The call log's list of flagged cases | [Significant findings and the call log](#significant-findings-and-the-call-log) |
| Turnaround within target | Laboratory supervisor: Performance | The last complete month and the one before, as on [Quality indicators for supervisors](#quality-indicators-for-supervisors) | Quality indicators | [Turnaround report by case type, pathologist and month](#turnaround-report-by-case-type-pathologist-and-month) |
| Open deficiencies | Accessioning and client services: Work | Deficiencies not resolved, how many hold a case or part; the oldest by when raised | Deficiencies, open | [Requisition deficiencies and acceptance](#requisition-deficiencies-and-acceptance) |
| Oral requests past the laboratory's limit | Accessioning and client services: At risk | Cases from an oral request without the written authorization attached, older than the laboratory's limit; the oldest by received time | The item's list of oral requests | [Requisition deficiencies and acceptance](#requisition-deficiencies-and-acceptance) |
| Report versions not delivered | Accessioning and client services: Work | Signed versions with a print or fax recipient and no delivery record; the oldest by signed time | Versions not yet delivered by hand | [Copy-to clinicians and report delivery records](#copy-to-clinicians-and-report-delivery-records) |
| Amended reports without a client notice | Accessioning and client services: At risk | Amended versions with no record of who at the client was told; the oldest by signed time | Amended reports, client not told | [Amended reports](#amended-reports) |
| Outbound messages that failed | Administrator: At risk | Outbox messages in a failed state; the oldest by first attempt | The outbox page, failed | [Outbound message outbox and resend](#outbound-message-outbox-and-resend) |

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
| 12 | Which of the planned languages comes after English, and who reviews each | English only until chosen |
| 13 | Which OpenBGA product keeps nonconformance, equipment, competency and proficiency records for a pathology laboratory | OpenBGA Lab Ops; this product keeps holds, controls and the cytology program records |
| 14 | Whether an AI assistant may connect to the application | Decided 2026-12-09: yes, through a Model Context Protocol server that is off until the laboratory switches it on and acts as the signed-in person. The application still calls no model itself |
| 15 | Where assistant access sits in the order | Three items in Later, after access review. The maintainers can move them |
| 16 | Patient information through an assistant | None until the laboratory records, for one assistant, that an agreement covers it and switches case work on. Clinical text and patient identity are further settings, off at the start. The maintainers can drop part 3 |
| 17 | Whether an assistant may change anything | No. Every change stays in the application |

## Sources

The sources are U.S. federal texts unless another jurisdiction is listed. They explain the basis
for the planned work. Each laboratory identifies the rules, accreditation requirements and
contracts that apply to it.

| Source | Read | Note |
| --- | --- | --- |
| [42 CFR §493.2](https://www.ecfr.gov/current/title-42/part-493/section-493.2), authorized person | 2026-12-12 | eCFR text as of 2026-12-10. State law determines who may order, receive results or do both. |
| [42 CFR §493.1105](https://www.ecfr.gov/current/title-42/part-493/section-493.1105), retention requirements | 2026-12-12 | eCFR text as of 2026-12-10. Paragraph (a)(6) includes preliminary reports. Minimum periods include 10 years for pathology reports and histopathology slides, 5 for cytology slides and 2 for blocks. Keep tissue remnants until diagnosis. |
| [42 CFR §493.1232](https://www.ecfr.gov/current/title-42/part-493/section-493.1232), specimen identification and integrity | 2026-12-08 | eCFR text as of 2026-12-01 |
| [42 CFR §493.1241](https://www.ecfr.gov/current/title-42/part-493/section-493.1241), test request | 2026-12-12 | eCFR text as of 2026-12-10. Written or electronic requests, requisition fields including Pap smear history, and accurate entry. For oral requests, seek written or electronic authorization within 30 days and keep it or document the attempts. |
| [42 CFR §493.1242](https://www.ecfr.gov/current/title-42/part-493/section-493.1242), specimen submission, handling and referral | 2026-12-12 | eCFR text as of 2026-12-10. Paragraph (b) covers receipt date and time. Paragraph (c) covers referral to certified laboratories or those meeting equivalent requirements as determined by CMS. |
| [42 CFR §493.1252](https://www.ecfr.gov/current/title-42/part-493/section-493.1252) and [§493.1256](https://www.ecfr.gov/current/title-42/part-493/section-493.1256), reagents and controls | 2026-12-12 | eCFR text as of 2026-12-10. Reagent identification and expiry, checks by batch, lot and shipment, and documentation of controls. |
| [42 CFR §493.1273](https://www.ecfr.gov/current/title-42/part-493/section-493.1273), histopathology | 2026-12-08 | eCFR text as of 2026-12-01, as amended 2023-12-28. Controls, remnants, signatures, nomenclature |
| [42 CFR §493.1274](https://www.ecfr.gov/current/title-42/part-493/section-493.1274), cytology | 2026-12-08 | eCFR text as of 2026-12-01. Rescreening, correlation, five-year review, statistics, workload limits |
| [42 CFR §493.1283](https://www.ecfr.gov/current/title-42/part-493/section-493.1283), test records | 2026-12-08 | eCFR text as of 2026-12-01 |
| [42 CFR §493.1291](https://www.ecfr.gov/current/title-42/part-493/section-493.1291), test report | 2026-12-08 | eCFR text as of 2026-12-01. Report content, release, alerts, referral, corrected reports, patient access |
| [45 CFR §164.312](https://www.ecfr.gov/current/title-45/part-164/section-164.312), technical safeguards (HIPAA Security Rule) | 2026-12-08 | eCFR text as of 2026-12-01, last amended 2013-01-25 |
| For assistant access: the [Model Context Protocol specification](https://modelcontextprotocol.io/specification/2026-07-28), revision 2026-07-28, with its [changes](https://modelcontextprotocol.io/specification/2026-07-28/changelog), [transport](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http), [authorization](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization) and [tools](https://modelcontextprotocol.io/specification/2026-07-28/server/tools) pages and its [security guidance](https://modelcontextprotocol.io/docs/2026-07-28/tutorials/security/security_best_practices); [RFC 9728](https://www.rfc-editor.org/rfc/rfc9728.html), [RFC 8414](https://www.rfc-editor.org/rfc/rfc8414.html), [RFC 8707](https://www.rfc-editor.org/rfc/rfc8707.html), [RFC 9207](https://www.rfc-editor.org/rfc/rfc9207.html) and the Internet-Drafts [draft-ietf-oauth-v2-1](https://datatracker.ietf.org/doc/draft-ietf-oauth-v2-1/) and [draft-ietf-oauth-client-id-metadata-document](https://datatracker.ietf.org/doc/draft-ietf-oauth-client-id-metadata-document/) | 2026-12-09 | A specification that changes: the revision before it, 2025-11-25, opened with a handshake and kept sessions. The RFCs were read as the specification cites them, not in full. Read the current revision again before building |
| For assistant access: 45 CFR [§160.103](https://www.law.cornell.edu/cfr/text/45/160.103), [§164.502](https://www.law.cornell.edu/cfr/text/45/164.502), [§164.514](https://www.law.cornell.edu/cfr/text/45/164.514) and [§164.312](https://www.law.cornell.edu/cfr/text/45/164.312) | 2026-12-09 | Cornell LII copy. It links amendments to §160.103, §164.502 and §164.514 published on 2026-11-19 (91 FR 74962 to 74964), whose text was not read. No guidance from the Office for Civil Rights on AI assistants was found |
| [ONC, information blocking FAQ on delays](https://healthit.gov/faq/when-would-delay-fulfilling-request-access-exchange-or-use-ehi-be-considered-interference-under/) | 2026-12-08 | Updated 2025-09-12. A policy delaying the release of laboratory results for clinician review is likely an interference |
| [21 U.S.C. §360j](https://www.law.cornell.edu/uscode/text/21/360j), subsection (o)(1)(D) | 2026-12-08 | Cornell LII copy. Software that transfers, stores, converts or displays laboratory data and findings is excluded from the device definition unless it interprets or analyzes them |
| [10 NYCRR §58-1.11](https://www.law.cornell.edu/regulations/new-york/10-NYCRR-58-1.11), reports and records (New York State) | 2026-12-08 | Cornell LII copy. Tissue pathology reports, tissue blocks and histopathology slides 20 years; cytology slides 7 years with an abnormality, 3 without |
| [RCPath and IBMS, G031 The retention and storage of pathological records and specimens](https://www.rcpath.org/static/049ea966-df5c-4a9f-9353ba24a69bb808/bd7ed2ba-8e77-4a2d-8c3ae7e74f3aaaa0/g031-The-retention-and-storage-of-pathological-records-and-specimens.pdf), version 6 (United Kingdom) | 2026-12-08 | October 2025, review October 2029. A recommendation, not law: 30 years for items forming part of the primary record, such as tissue blocks |
| [CMS, QSO-23-15-CLIA revised](https://www.cms.gov/files/document/qso-23-15-clia-revised-2026-10-14.pdf) | 2026-12-08 | Revised 2026-10-14. Guidance with enforcement discretion: remote review of digital data and images, the remote site on the report by address or code. Its cytology end date shows tracked changes; confirm with CMS |
| [Federal Register, CMS-3478-P](https://www.govinfo.gov/content/pkg/FR-2026-10-08/html/2026-20613.htm) | 2026-12-12 | Published 2026-10-08. Proposed §493.1283(a)(5) covers the person, device and applicable software version for virtual access. The roadmap treats these fields as a proposal. |
| [CAP and ADASP, Interpretive Diagnostic Error Reduction](https://documents.cap.org/documents/ider_2026_summary_recommendations.pdf) (United States) | 2026-12-12 | 2026 guideline update, recommendations 1, 2 and 4. Review cases promptly to identify disagreements and document review outcomes. A second review before sign-out is one way to do this. |
| [Royal College of Pathologists, G133](https://www.rcpath.org/static/f5b53c2a-44aa-484b-ad76f80c36d73228/a705b54a-1283-4931-84124e67fcd64744/Communication-of-unexpected-findings-urgent-reports-delayed-reports-and-the-use-of-Alert-systems.pdf) (United Kingdom) | 2026-12-12 | February 2026, version 2, §5. Guidance on interim reports for significant delays and tracking cases until final reporting. |
| [CAP, thoracic biopsy and cytology guidance FAQ](https://documents.cap.org/documents/thoracic-faq.pdf) (United States) | 2026-12-12 | May 2020. Discusses on-site assessment of adequacy and allocation of material for further tests in thoracic cases. Its scope does not cover every aspiration. |
| [ONC, SAFER Guide on contingency planning](https://healthit.gov/wp-content/uploads/2025/01/SAFER-Guide-2.-Contingency-Planning-Final.pdf#page=12) (United States) | 2026-12-12 | August 2024, practice 1.3. Guidance on reconciling records kept on paper during an electronic health record outage. |
| [College of American Pathologists, cancer protocol templates](https://www.cap.org/protocols-and-guidelines/cancer-reporting-tools/cancer-protocol-templates) | 2026-12-08 | Terms of use: computerized use only as a single text document, not as discrete data fields; any use in pathology information systems needs a written licence |
| [Commission on Cancer, Optimal Resources for Cancer Care, 2020 Standards](https://accreditation.facs.org/accreditationdocuments/CoC/Standards/Optimal_Resources_for_Cancer_Care.pdf) | 2026-12-08 | Effective January 2020, updated March 2026. Standard 5.1: each diagnostic parameter pair listed on its own line; binds accredited cancer programs |
| [NAACCR, Laboratory Electronic Pathology Reporting Guidelines, version 5.1](https://www.naaccr.org/wp-content/uploads/2024/04/NAACCR-EPath-Reporting-guide_v51_Revised_20240328.pdf) (United States and Canada) | 2026-12-08 | January 2024, revised March 2024. HL7 v2.5.1 |
| ISO 15189:2022, Medical laboratories: requirements for quality and competence (international) | 2026-12-09; 5.5 d) and 8.8.2 again 2026-12-10 | Read in the final draft (ISO/FDIS 15189, August 2022) only, both times; the published text is sold by ISO. Clauses 3.30 (turnaround time), 5.5 d) and its note (quality indicators), 7.4.1.3 (critical result reports), 7.4.1.8 (amended results), 8.8.2 (monitoring quality indicators), 8.9.2 c) (indicators as management review input) |
| [The Royal College of Pathologists, Key performance indicators: proposals for implementation](https://www.rcpath.org/static/a428b2af-7ae9-42da-bf9343e184ee05cf/Key-Performance-Indicators-Proposals-for-implementation-Current-version.pdf) (United Kingdom) | 2026-12-09 | July 2013. KPI 6.4: share of cellular pathology cases reported within 7 and 10 calendar days of the procedure, published monthly; KPI 6.5: cases unreported after 20 calendar days. Later replaced by key assurance indicators; a recommendation, not law |
| [28 CFR §35.200](https://www.law.cornell.edu/cfr/text/28/35.200), web and mobile accessibility of state and local governments | 2026-12-08 | Cornell LII copy. WCAG 2.1 Level AA from 2027-04-26 for public entities of 50,000 people or more, from 2028-04-26 for smaller ones and special districts |
| [Ethnologue 200](https://www.ethnologue.com/insights/ethnologue200/) (SIL International) | 2026-12-13 | 2026 edition. The ten most widely spoken languages by total speakers are English, Mandarin Chinese, Hindi, Spanish, Standard Arabic, French, Bengali, Portuguese, Indonesian and Urdu. |
| Published requisition forms, specimen handling guides and user guides of pathology laboratories in the United States, Canada and the United Kingdom | 2026-12-08 | Read for the fields a requisition carries, labelling practice and bench steps. Not named here, since this page describes no particular laboratory; the maintainers' research notes list them |
