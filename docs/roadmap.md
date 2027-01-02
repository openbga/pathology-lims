# OpenBGA Pathology LIMS roadmap

A histotechnologist can trace a slide to its tissue block and see who checked it and which
stain run and control result were recorded.
Once the case is ready for review and every part has a diagnosis, the assigned pathologist
with sign-out permission can [issue a signed report](workflows.md#sign-out-a-case-and-issue-the-report).
A pathologist with that permission can also [sign an addendum](workflows.md#sign-an-addendum)
or [amend a report](workflows.md#amend-a-signed-report) on a case they can access.

Referring practices can [find cases, download signed reports and check their
work](workflows.md#what-a-portal-account-sees) in the client portal. With email configured,
eligible recipients can receive a [report-ready notice](workflows.md#report-ready-notices).

Laboratory feedback can change the order of the work. There are no promised release dates.

## Built

On the Grossing and Slides workflow, staff finish grossing every remaining part and
record a slide for each active block. They check or reject each slide that requires
staining and complete any requested recuts. Slides set aside unstained do not hold up the case.
On the [non-gynecologic cytology workflow](#non-gynecologic-cytology-cases-and-preparations),
each remaining part needs a preparation and every active preparation needs current screening.
Grossing is optional on that route.

On those two workflows, the case then moves to **Ready for review**. If someone sends it back to histology with a reason,
bench staff must mark it ready again once the work is complete. An open order placed before
sign-out puts the case in **Further work**. First sign-out requires all orders to be resolved,
a diagnosis for each remaining part and resolution of all requisition holds. Signed-out and
cancelled cases leave open casework queues. Administrative requisition follow-up and
authorization for an existing oral request can continue after sign-out. The
[gynecologic workflow](#gynecologic-screening-and-release) uses its own screening and release checks.
[Outside consultations](#consultation-cases-on-outside-material) check the received inventory
and requested local work before review.

| Area | What staff and clients can do today |
| --- | --- |
| [Case accessioning](workflows.md#accession-a-case-with-its-specimen-parts) | Staff register the requisition for a new or existing patient and the organization that sent it. The system assigns a case number and a permanent letter to each specimen part. Staff can attach a scan and find the case by number, the sender's reference or receipt details. The case keeps the patient's sex and age at collection. |
| [Requisition deficiencies and acceptance](workflows.md#record-requisition-deficiencies-and-oral-requests) | Accessioning and client services staff, supervisors and administrators can record case or part problems, contact the sender and document acceptance, confirmed relabelling or rejection. A hold stops affected grossing and block work and prevents sign-out. A signed report includes the condition and disposition of failed or rejected specimens. Staff follow up on written authorization for recorded oral requests, including after sign-out. Clients can see holds and reason labels for cases within their grant. |
| [Grossing and tissue blocks](workflows.md#gross-description-and-blocks-submitted) | The grossing queue puts higher priorities first, then the oldest receipts. For each part, staff record the gross description, how they submitted it and whether they kept tissue. They can also record inking, decalcification and photographs. The record names who grossed it and when. Blocks A1 and A2 belong to part A. Each block keeps its contents, creator and time. Staff can add blocks without renumbering earlier ones. Withdrawing an unused block requires a reason and leaves its number reserved. |
| [Slide cutting and stains](workflows.md#cut-slides-and-order-stains-on-them) | The microtomy queue lists blocks waiting for slides by priority and receipt time. Staff can record slides for one block or the first slides for a whole case. Slides `A1-1` and `A1-2` come from block A1. A touch preparation or smear made directly from part A starts at `A-1`. Each record keeps the slide type, who cut it and when, and the stain revision in use. The laboratory's default stain is preselected. A block with slides cannot be withdrawn. |
| [Labels for containers, cassettes and slides](workflows.md#print-specimen-labels) | Supervisors set the stock and barcode for each type. Bench staff open a PDF for one open case at a time from Grossing or Microtomy. The barcode contains only the full item identifier. Slides include the stain code or Unstained. Names start off, and printing with a name requires permission and records access. Each reprint needs a reason. The laboratory sets its identification procedure (42 CFR §493.1232, United States). |
| [Slide checks and recuts](workflows.md#record-stained-slides-and-mark-the-case-ready) | Staff record staining and checks against the block, in groups or one slide at a time. They can type or scan a slide identifier. The queue follows priority and receipt time. Each step records who did it and when. If a section folds, staff can reject the slide with a reason and request a recut. The replacement gets its own number and stays linked to the rejected slide. |
| [Scanning at the stations](workflows.md#scan-labels-at-the-bench) | Staff open records by full label identifier. Bench staff verify material at grossing, embedding, microtomy, staining and case assembly. The page shows mismatches and records who scanned and when. At assembly, it counts each expected slide once and shows what is missing. Positive identification basis (42 CFR §493.1232 and §493.1283(a)(1), United States). |
| [Processing runs](workflows.md#record-processing-runs-and-embedding) | Histotechnologists, laboratory supervisors and administrators review and start a run with a fixed list of cassettes and the laboratory's processor and program names. Matching scans count each cassette once. The roster shows missing cassettes, repeats and other runs that counted the same cassette. Staff review the roster before ending the run and record embedding separately by block. |
| [Stain runs with control slides](workflows.md#record-stain-runs-and-controls) | Histotechnologists, laboratory supervisors and administrators review a roster for one stain revision, count matching slides, record the control result and open the repeat queue. Missing or unacceptable required controls block checking. Case readers can see the result and history on each slide. Stainer interfaces and control material inventory stay with the laboratory. Control documentation basis (42 CFR §493.1273(a) and (f), United States). |
| [Locations and custody of parts, blocks and slides](workflows.md#track-material-custody) | Staff see each item's last recorded location and handler on the case. A station match records handling and can confirm a location. Staff who can gross or cut can record moves, handovers and reasoned corrections. Accessioning staff can do the same for parts. Supervisors set up locations and can retire them while keeping their codes and history. |
| [Send-out tracking and returns](workflows.md#track-send-outs-and-returns) | Authorized staff record the destination revision, test, transport details and exact material sent. Staff can see which items are still out and record each return by its full identifier. The dispatch and custody histories stay readable. |
| [Original send-out report receipt](workflows.md#receive-original-send-out-reports) | Authorized staff keep the outside PDF unchanged with its exact report number and ordered performing locations. Receipt, replacement, review and withdrawal leave attributed history. Opening the number or PDF requires protected staff access and records each read separately. |
| [Diagnosis by specimen part](workflows.md#draft-the-diagnosis-by-part) | The assigned pathologist can draft a separate diagnosis for each part or cover parts A and B together. Each part belongs to one draft at a time. The pathologist can add a microscopic description and comment alongside the clinical history, gross descriptions, blocks and slides. The preview shows which parts still need a diagnosis. Each save or removal stays in the draft history. Pathologists, pathologists' assistants and supervisors can read drafts. The laboratory chooses the wording (42 CFR §493.1273(e), United States). |
| [Text snippets for gross and diagnosis](workflows.md#text-snippets-for-gross-and-diagnosis) | Authorized editors can insert reusable wording in gross descriptions, diagnoses, microscopic descriptions and comments. Pathologists keep personal snippets. Supervisors and administrators maintain shared snippets, including gross text for a procedure. Editors save the wording they review as part of the case narrative. |
| [Sign-out and PDF reports](workflows.md#sign-out-a-case-and-issue-the-report) | Only the assigned pathologist with **Can sign out cases** can sign. If another pathologist will sign, staff first reassign the case. The signer enters their password again and a code if they use an authenticator. Sign-out closes the case and creates the first report version, for example `S26-000123-R1`. The content and PDF stay as signed, each with a SHA-256 checksum. Staff with **Can view patient information** can read and download the report. The system records each read and download. Other staff see the version number, signer and time. |
| [Pathologist assignment and worklists](workflows.md#assign-a-case-to-a-pathologist) | Supervisors and pathologists' assistants assign cases. Pathologists can take an unassigned case or take over a colleague's with a reason. The history keeps each assignment, who made it, when and why it changed. Worklists show cases ready for review first, then those still in histology, ordered by priority and receipt. Each row shows the case type, client, parts, days since receipt, patient number, sex and age range. Staff with permission can reveal a name one row at a time. The Unassigned cases list also flags a case when its pathologist loses the role or has an inactive account. |
| [Case corrections and cancellations](workflows.md#correct-move-or-cancel-a-case) | Before sign-out, accessioning staff and supervisors can correct case and part details or cancel a case. Each change needs a reason and preserves the original entry. A cancelled case keeps its number and leaves the work queues. Only a supervisor or administrator can move a case to another patient. Both patient histories record the move by number. Corrections to a signed report use [amendments](#amended-reports). |
| [Client portal](workflows.md#what-a-portal-account-sees) | Referring practices can check the sites and contacts on file and find the laboratory's contact details. The laboratory can grant whole-organization or selected-site access and set an optional last day. |
| [Reports in the client portal](workflows.md#find-cases-and-download-signed-reports) | A portal account can search cases its organization ordered or was explicitly given as a Portal copy, within its current grant. Only access through the order includes search by the organization's reference. Each signed version is available as a PDF. The system records access to patient names, cases and versions. Basis: 42 CFR §493.1291(f), release only to authorized persons (United States). |
| [Client portal home with its cases and reports](workflows.md#check-work-on-portal-home) | New reports counts signed versions the account has yet to open from today and the preceding 29 dates in the laboratory's time zone. Cases in progress counts received cases still open, including held cases. Cases held for a requisition problem counts each held case once. Addenda and amended reports counts recent addenda and amendments the account can access, including ones already opened. Each count leads to the matching Cases queue. |
| [Report-ready notices](workflows.md#report-ready-notices) | With email configured, eligible portal accounts and Results and reports contacts at the ordering organization or a Portal copy destination can get the laboratory name, case number and a portal link. Portal users can turn notices off. The signed report stays in the portal. |
| [Dashboards by role](workflows.md#the-dashboard) | Staff can switch between dashboards for their roles. Each count in Work or At risk opens the matching records. It shows how long the oldest has waited and how many have a priority above the laboratory default. Histotechnologists see blocks to cut, slides to stain, check or cut again, and cases sent back to histology. Pathologists and their assistants see cases to gross. An administrator sets a time limit for specimens in fixative. The dashboard flags any that exceed it before grossing. |
| [Quality indicators for supervisors](workflows.md#review-monthly-quality-indicators) | Supervisors and administrators can compare monthly requisition deficiencies, slide rejections, report amendment rates, case delays, turnaround within target and agreement on second reviews. Each count opens its records. A month of turnaround opens by case type and by the pathologist who signed, with the median working days and the median time in accessioning, grossing, histology and review. An optional limit also shows delayed cases by stage on the supervisor dashboard. See [how the figures are counted](#quality-indicators-for-supervisors). |
| Staff dashboards | Supervisors see work by stage and cases sent back to histology. They can compare the share of slides rejected in the last 28 laboratory days with the preceding 28 days. Supervisors and histotechnologists can look up rejected slides by date. Accessioning staff see open cases missing a requisition file or ordering clinician, clinicians missing an urgent contact, organizations without active contacts and new clients. The case list can show only open cases and filter for missing files or ordering clinicians. Administrators see emergency access reviews, scheduled jobs and email notices needing attention, accounts missing a required second factor and certificates due for renewal. |
| Pathologist's dashboard | Pathologists can check which of their cases are ready for review and which are still in histology. They also see how many cases are ready but unassigned. Pathologists' assistants and supervisors see that count too. Staff can filter both worklists and unassigned cases by priorities above the laboratory default. |
| [Client organizations](workflows.md#client-organizations-and-portal-access) | Record a client's specialty, parent organization, account numbers, sites and each contact's responsibilities. The organization record includes a timeline. Clients can include practices, clinics, surgery centers, hospitals, health systems, referring laboratories, research institutions, public health agencies and internal departments. |
| [Ordering clinicians](workflows.md#ordering-clinicians) | Accessioning staff and supervisors record credentials, phone, fax, email and a preferred contact for urgent findings. They can find a clinician by name or exact identifier, or open the organization's Clinicians panel. Ending or restoring a link to a site or organization preserves its history. The system keeps identifiers as entered. Staff confirm duplicates within a scheme. Supervisors maintain the schemes from a starter list. The audit history records changes to names and contact details without copying the values. |
| [Patient records](workflows.md#patients) | Accessioning staff and supervisors can find a patient by permanent number, such as `PT-000123`, or by exact identifier. They record names, date of birth (estimated if staff enter age), sex from the laboratory's list, contact details and identifiers. Each identifier can have an issuer. Staff confirm duplicates within a scheme. Searching by name and date of birth requires **Can view patient information**. Staff give a reason for corrections. Deactivating a patient keeps the record. |
| [Duplicate patients and merging](workflows.md#duplicate-patients-and-merging) | Staff with **Can view patient information** can review possible matches by shared identifier or by name and date of birth. Each patient shown leaves an access record. Supervisors with that grant can confirm a pair and merge it with a reason. Open cases move to the patient kept. Closed cases and issued reports stay with their original patient, and both patient histories record the permanent link. |
| [Patient information](safeguards.md) | Staff see a patient number, sex and age range. Each identifying detail opens separately and leaves an access record that the database protects from changes and deletion. No staff role grants **Can view patient information** automatically. The laboratory can require a second factor and confirmation before the first reveal in a session. The Security settings page lists the protections in effect. The software tells browsers to discard signed-in pages after use. Marked values stay out of saved form entries, email, logs and audit data. |
| Emergency access | Staff who lack routine access can receive the separate **Can use emergency access** permission. They must choose a reason, explain the need and confirm their identity. Access covers one case for the time the laboratory sets. It excludes signed reports and PDFs. Without a time limit, emergency access stays off. The system records each reveal. Notices identify the case only by number. Administrators review each use and cannot review their own. [Emergency access workflow](workflows.md#emergency-access-to-a-cases-patient-information) |
| Audit and access records | The append-only change history records who made a change and its request ID. Access records track what readers opened. Sign-offs keep the exact signed content and a checksum. |
| [Access review](workflows.md#review-access-and-sign-findings) | Staff with **Can review access records** trace reads, emergency uses and changes across the laboratory. They can open activity by person or patient number and sign the entries on one page with their findings. Revealing the patient's name requires a separate grant. Administrators review emergency uses separately. Basis is 45 CFR §164.312(b) (audit controls, United States). Automated alerts and export to a security information system are outside scope. |
| [Assistant access (MCP), part 1: connections](assistant-access.md) | Off until an administrator switches it on and names the staff roles and the assistants that may connect, each change confirmed and given a reason. A person approves a connection in the browser after signing in and confirming it is them; the assistant then acts as that person and, in this part, could ask only whom it acts for. The application is the OAuth authorization server for its one protocol address (PKCE S256 only, exact return addresses, tokens kept as digests, access tokens for at most 15 minutes, refresh tokens replaced at each use). Each call is checked against the account as it stands. People end their own connections; administrators end any with a reason. Every approval, refusal, renewal, ending and call is in Access review, Assistants, without its content. Nothing about a case or a patient leaves. Ported from OpenBGA Lab Ops. Basis is the Model Context Protocol, revision 2026-07-28, and 45 CFR §164.312(a)(2)(i), (b), (d) and (e)(1) (United States). |
| [Assistant access (MCP), part 2: laboratory set-up look-ups](assistant-access.md#look-ups) | A newly approved connection can list the laboratory's case types, procedures, fixatives, priorities, stains and client organizations, by the rule of the page that shows them, in pages of at most 50 rows in a stated order, each row with the address of its page. Every field a look-up returns is declared with a class, a field with no class is never returned, and a test fails the build when a look-up would return one. Assistant access lists each look-up's fields and classes from the same declarations. Each call's entry in Access review, Assistants adds the rows returned and the classes sent, never the input or the answer. A connection keeps the look-ups it was approved for. No patient information. Ported from OpenBGA Lab Ops. |
| [Assistant access (MCP), part 2: finding and opening cases](assistant-access.md#case-work) | Case work starts off. An administrator switches it on for one registered assistant after recording, with a reason, that the laboratory has a written agreement covering patient information sent to the service behind it; the statement is kept with who recorded it and when, and judged by nobody but the laboratory. A person approves case work separately for their connection, on a page that says it is patient information. Each call checks that the assistant still allows it; clearing the setting or changing the statement ends those connections. `find_cases` finds cases by number, the submitter's exact reference, case type, stage, priority, assignment and the days received; `open_case` opens one with its parts, blocks, slides with their stains and states, assigned pathologist and report versions. The patient appears only as the patient number, sex and age range, and no narrative is returned. Each case opened is an access record marked with the assistant, shown in Access review as Read through assistant. Ported from OpenBGA Lab Ops. Basis is 45 CFR §164.514(b)(2)(i), §164.502(b) and (e) and §164.312(b) (United States). |
| [Assistant access (MCP), part 2: the bench queues and the worklist](assistant-access.md#case-work) | Behind the same case-work setting and approval, `grossing_queue` and `microtomy_queue` read the Grossing and Microtomy queues and `read_worklist` reads the cases assigned to the person now, each with the records and order of its page, some of its filters and the address of the page. The queues return no patient number, sex or age, as their pages show none; the worklist returns the patient number, sex and age range, as the page does. Only an account that holds the Pathologist role is offered or listed the worklist, and only its own. Each list is recorded with the call by its count and class, never as a read of each case. Basis is 45 CFR §164.502(b) and §164.514(d)(2) (minimum necessary; United States). |
| [Assistant access (MCP), part 3: clinical text of one case](assistant-access.md#clinical-text) | A further setting on top of case work, off at the start, for one registered assistant at a time, with a reason; clearing case work or Active clears it, and clearing it ends the connections approved for it. A person approves clinical text separately, with case work, on a page that says what it sends. `read_case_text` returns one case's clinical history, clinical diagnosis and each part's site and gross description, as the case's page and its grossing page show every staff role, never in a list; a cancelled case comes without gross descriptions. Each call checks the setting again, and each case read is an access record marked with the assistant. The signed diagnosis and report text come with signed text, below. Basis is 45 CFR §164.502(b) and §164.514(d)(2) (minimum necessary; United States). |
| [Assistant access (MCP), part 3: patient identity of one case](assistant-access.md#patient-identity) | A further setting on top of case work, off at the start, for one registered assistant at a time, with a reason; clearing case work or Active clears it, and clearing it ends the connections approved for it. Only a holder of Can view patient information, within the grant's end date, is offered it on the approval page, which says so and asks the person to confirm it is them; that confirmation stands for the laboratory's first-reveal confirmation. `read_case_patient` reveals one detail, asked for by name, of one case's patient: the name, other names, date of birth with the age today, address, phone or active identifiers, as the patient's page reveals them. `read_collection_age` reveals one case's clinical age at collection and `read_container_label` one part's container label, as the case's page reveals them, a consultation case's parts having none. `find_patient` finds one patient by patient number or an identifier's exact value, never by name, as Find a patient does, and sends nothing when the value matches several patients. Each call checks the setting and the capability again; emergency access never applies. Each value sent is recorded as a reveal of the patient, of each identifier or of the part, with a read of the case, and each patient found as a read or a find, marked with the assistant; Access review shows them by person and by patient beside what the application showed. Basis is 45 CFR §164.502(b) and §164.514(d)(2) (minimum necessary; United States). |
| [Assistant access (MCP), part 3: signed text of one report version](assistant-access.md#signed-text) | Comes with approving both clinical text and patient identity, for an assistant that allows both, and only to a holder of Can view patient information, within the grant's end date; a connection approved before it never gains it. `read_report_version` returns one signed version by its number, as the version's page shows it to such a reader: who signed it and the findings it carries, each diagnosis with its parts, microscopic description and comment, the clinical history and gross descriptions as signed, and an addendum's or amendment's own text, never the patient's names, identifier or age, and never in a list. It names the sections it does not send, refuses content that fails its checksum, and records a read and a reveal of the version marked with the assistant. Each call checks both settings and the capability again; emergency access never applies. Basis is 45 CFR §164.502(b) and §164.514(d)(2) (minimum necessary; United States). |
| Reference data | Supervisors maintain case types and number prefixes, procedures, fixatives, ordered priorities with a default, and patient sex values including unknown. Keep codes fixed and retire entries while retaining them. The audit records each change and its reason. `setup_lab` loads a small starter list for each. |
| Stain and procedure catalog | Keep routine and special stains, immunohistochemistry, in situ hybridization and other procedures. Record whether each needs a control slide and add a staff note. Choose one default stain for new blocks. Changes to name, kind, required control and note create permanent numbered revisions with checksums. Slides and orders keep the revision they used. Retire entries while retaining them. |
| [Marker reference data](workflows.md#set-up-marker-reference-data) | Supervisors and administrators can enter internal clone, supplier and protocol notes on IHC and ISH stains, define result choices and save ordered panels. Staff can read the lists and their revision history. Active panels need review when a member's revision or availability changes. |
| [Clinical tests](workflows.md#clinical-tests) | Supervisors and administrators set up clinical sections, specimen types with their containers, units, and tests with number, choice or text result fields. Numbers can have reference intervals by sex and age. Staff can read them. Each saved change to a test keeps a numbered version. |
| [Clinical cases and their specimens](workflows.md#accession-a-clinical-case) | Accessioning staff open a case of a clinical case type for chemistry, hematology and similar work. Each specimen names its type from the laboratory's list and keeps a permanent letter. Custody, container labels, requisition follow-up, corrections and cancellation work as for other cases. Tissue work is refused. |
| [Clinical test orders](workflows.md#order-clinical-tests) | Accessioning staff order tests from the catalog on the specimens of a clinical case. Each order keeps the version of the test it was placed at, and is cancelled with a reason. |
| [Clinical test results](workflows.md#record-clinical-test-results) | Staff the laboratory names work from a list of ordered tests by section and record a number, choice or text for each result field of the ordered version. A correction takes a reason and keeps the earlier result. Someone other than the person who recorded a result [reviews it](workflows.md#review-clinical-test-results). |
| [Reports of clinical results](workflows.md#sign-out-a-clinical-case) | A clinical case is Ready for review once every test has a reviewed result. A pathologist who may sign out cases signs a report of the results by specimen, which closes the case and reaches the client like any other report. Later versions keep the results as signed. |
| [Corrections of signed clinical results](workflows.md#correct-a-signed-clinical-result) | A wrong result of a signed clinical case is corrected with a reason and reviewed by a second person. A pathologist chooses the reviewed result in an amendment, and the amended report prints it with the values it replaces. |
| [Calls about clinical results](workflows.md#call-about-a-clinical-result) | Staff the laboratory names flag a clinical result that needs a call to the client, before or after its review and the signature, and record the call. Clinical cases without a recorded call are listed, the oldest flag first, and counted on the Pathologist dashboard. A person decides which results to flag. |
| [Code systems](workflows.md#code-systems) | Supervisors record each code system the laboratory loads under its own licence: its name, canonical address and licence note. They load its concepts from the laboratory's CSV file under a version. Each load keeps who made it, when, the file's name and SHA-256 and what it added, changed, retired or restored. A concept a later load leaves out is retired and kept. Every staff role can look up the concepts. The product ships no code system. |
| [Coded part sites and diagnoses](workflows.md#code-part-sites-and-diagnoses) | Accessioning staff, supervisors and pathologists code a part's site, and the case's pathologist codes each diagnosis draft, with active concepts of the loaded code systems. The text stays the record. Each code keeps the code system, version, code and display text as chosen, and a diagnosis code names the draft revision. Removing a code takes a reason and keeps it. Codes stop changing at sign-out. Uncoded diagnoses lists the drafts of open cases with no code. |
| [Turnaround targets and due dates](workflows.md#turnaround-targets-and-due-dates) | Supervisors set the laboratory's working days and holidays, and a target in working days for each case type and priority, counted from receipt or collection. Open cases show their due date on the case page and in the case list, worklist and unassigned list, with a Due filter for overdue cases and those due today. The Pathologist's and Laboratory supervisor's dashboards count them. No working week or target ships. |
| [Retention rules and retain-until dates](workflows.md#retention-rules-and-retain-until-dates) | Supervisors set how long the laboratory keeps reports, requisitions, histopathology and cytology slides, blocks, residual tissue and clinical specimens, counted from collection, receipt or the signed report, each with the laboratory's source. Each case lists every item's retain-until date, the latest date its active rules give, residual tissue a rule covers at least until sign-out. Supervisors place and release a retention hold on a case with a reason; held items are kept whatever the date. No period ships, and nothing is deleted. |
| [Storage locations and filing](workflows.md#file-blocks-and-slides-in-the-archive) | Histotechnologists and supervisors add archive boxes with a permanent code and a room, cabinet and drawer, and scan signed-out blocks and slides into them. Moving a box moves its contents. Every staff role finds an item's box by scanning its label or a case number, and the case page lists each block and slide with its box. Filings are kept; an item leaves a box by being filed in another or removed with a reason. |
| [Loans and retrievals](workflows.md#lend-blocks-and-slides) | Histotechnologists and supervisors record a request to retrieve a case's blocks or slides, then the loan: borrower, written authorization and return date. Signed-out items are scanned out and back in with their condition. An item on loan stays filed and cannot be filed again, lent twice, sent to another laboratory or used for further work. An item an outstanding order needs is not lent. Loans and retrievals lists each loan's status, overdue ones included, and the Histotechnologist's dashboard counts open requests and overdue loans. |
| [Bill-to and coverage details](workflows.md#record-bill-to-and-coverage-details) | Billing staff record who a case is billed to and the coverage details from its requisition, all optional, and change them with a reason. Member numbers, subscriber details and the authorization reference need Can view patient information. Every staff role sees whether a case has details, and Billing's dashboard counts open cases without a bill-to party. |
| Laboratory profile | An administrator keeps the laboratory's name, address, contacts, logo, certificates, director, security and privacy contacts, and retention statement. |
| Accounts and sign-in | Administrators create staff and portal accounts. Require an authenticator with recovery codes if needed. The system enforces password and failed sign-in limits, warns before session limits, and lists sessions and sign-in history. Administrators can mark a password as compromised and deactivate an account, keeping a record of its access at deactivation. |
| Roles and capabilities | The server checks eight staff roles: Administrator, Laboratory supervisor, Accessioning and client services, Pathologist, Pathologists' assistant, Histotechnologist, Cytotechnologist and Billing. Grant the explicit Can view patient information capability to a person or group. A grant can have an end date. |
| Work queues and navigation | Use role-based work queues, sidebar navigation and lists with filters, saved layouts and page sizes. Forms and dialogs support light and dark themes. At phone widths, the main actions sit in a thumb bar with 44 px targets. |
| Platform | The application has help on each page, announcements, What's new and a changelog. Attachments get format checks and a checksum. One command runs scheduled jobs, including email retries. The demo resets its invented records. |
| Release checks | Pull requests run linting, formatting, unit and browser tests, migration and deployment checks, page-help coverage, static analysis, dependency auditing and a secrets scan. |

The design for requisition follow-up draws on 42 CFR §493.1241(b) (oral requests and written
authorization within 30 days), §493.1283(a)(3) and §493.1291(c)(7) (condition and disposition
of unacceptable specimens) (United States). [Sources](#sources) records the dates and text
consulted. The laboratory sets its own oral authorization limit. Clients contact the laboratory
about holds. Staff record confirmation outside the portal.

### Copy-to clinicians and report delivery records

Staff can [choose copy recipients and record delivery](workflows.md#copy-to-clinicians-and-report-delivery-records).
Confirming a Portal copy shares the case immediately with accounts whose grant covers the
chosen organization and site. Signing fixes those destinations for the version. Staff record
which print or fax copy they delivered, who sent it, where it went and when. The
[Accessioning and client services dashboard](#dashboards) counts versions still waiting.

The laboratory decides who may receive a copy. Staff handle print and fax outside the
application. An [export target](#outbound-message-outbox-and-resend) receives every signed report, not
one recipient's copy. See [Open decisions](#open-decisions) for
reports by email.

### Addenda

A pathologist with **Can sign out cases** can [sign an addendum](workflows.md#sign-an-addendum)
to an unreplaced signed version, including an earlier addendum or an amendment. The new version
identifies what it supplements, uses the latest shared findings and signs only the new addition.
Every earlier signature and PDF stays as issued. Portal accounts can find recent addenda within
their grant. With email configured, eligible recipients can receive an **Addendum ready** notice.

Addendum signing keeps the original destinations still in effect. Staff handle each new Print
or Fax copy [outside the application](workflows.md#record-a-print-or-fax-delivery).

### Amended reports

A pathologist with **Can sign out cases** can [amend an unreplaced report](workflows.md#amend-a-signed-report)
on a case they can access. The signed replacement names the exact version, category, reason and
changed fields. It uses the latest corrected shared findings and preserves any added findings
on the version being replaced. Earlier reports, signatures and PDFs stay available within current
access. Corrections to printed patient identification require **Can view patient information** and
any confirmation the laboratory requires.

Supervisors and administrators maintain [amendment categories](workflows.md#set-amendment-categories-for-your-laboratory).
The laboratory supplies its own. The demo includes invented categories and an unsigned case
ready to sign. Drafts appear in the opener's Worklist until signed or superseded. Clients can find
amended reports and follow replacement links in the portal. Eligible recipients can receive a
**Report amended** email. Staff use [Amendment contacts](workflows.md#record-who-was-told-about-an-amendment)
to record who at the ordering client was told, by whom, when and how.

See the [dashboard figures](#dashboards) and [monthly amendment rates](#quality-indicators-for-supervisors).
The design draws on 42 CFR §493.1291(k) (notify promptly, issue corrected reports promptly and
keep duplicates of both reports; United States). See [Sources](#sources). A list of reports
affected by a problem and a setting for the label “Corrected report” are separate from this
roadmap item.

### Significant findings and the call log

Pathologists can flag individual findings. Pathologists, accessioning and client services staff,
supervisors and administrators can [record completed communications](workflows.md#record-significant-findings-and-communications)
on cases they can access. Each record names who spoke and who received it, when and how,
what they communicated and whether the recipient read it back. A linked communication answers
its finding. Staff can also record an ordinary communication without a flag.

The [Pathologist and Laboratory supervisor dashboards](#dashboards) count cases with findings
still awaiting a recorded communication. [Monthly quality indicators](#quality-indicators-for-supervisors)
count flags and check which had a linked communication at the cutoff. The administrator can
choose **After diagnoses** or **Before signature** for future report issues. **Do not print**
is the default. The signer reviews the section before issuing a report, addendum or amendment.

- **Basis:** 42 CFR §493.1291(g) (immediate alert for imminently life-threatening findings) and
  (h) (notifying delays, United States). See [Sources](#sources) for the date consulted.
- **Depends on:** [Amended reports](#amended-reports) (built).
- **Patient information:** the call record's recipient is a clinician or contact (rule 3).
  What was communicated is narrative (rule 4).
- **Leaves out:** which findings are significant, which is the laboratory's policy, along with
  paging alerts, text alerts and deadlines for calls.
- **Related:** [Calls about clinical results](#calls-about-clinical-results).

### Previous cases of the patient

The assigned pathologist can [review earlier cases while drafting](workflows.md#review-and-link-previous-cases).
The list covers earlier cases at this laboratory, including cases on locally merged patient
records. Each case number opens the regular case review. With **Can view patient information**
and any required confirmation, the editor shows the current signed diagnosis and any surviving
supplemental findings. Case and signed version reads leave access records.

The assigned pathologist with that permission can link an eligible earlier surgical pathology
or cytology case to the open case and withdraw a link with a reason. Link history remains
available within the same patient and staff scope after sign-out. [Correlation and the
five-year look-back](#correlation-with-histology-and-the-five-year-look-back) have a separate
queue for issued reports.

### Further work ordered from the microscope

The assigned pathologist can [order a new output](workflows.md#order-and-complete-further-work)
from an active block or slide on a surgical case at **Ready for review** or **Further work**.
Requests cover levels, deeper sections, recuts, unstained slides, special stains,
immunohistochemistry and in situ hybridization. Each order keeps the source, applicable catalog
revision and reason. Before sign-out, histology records a new slide and uses the usual staining
and checking steps. Open orders prevent first sign-out. Completing or cancelling the last one
lets the case return to its ordinary stage.

On an accessible signed case, a pathologist with **Can sign out cases** chooses an unreplaced
report version. Histology records a separate output on the order. A qualified pathologist can
report a completed order in an addendum. The original casework and earlier reports stay as
recorded. The [dashboard figures](#dashboards) open the pathologist's waiting cases, the bench
orders by request group and the supervisor's cases at **Further work**, including the delayed
subset when a limit is set.

- **Depends on:** [Addenda](#addenda) and [stain runs with control slides](workflows.md#record-stain-runs-and-controls) (built).
- **Patient information:** further-work lists show case and order identifiers, request, priority,
  mode and order time. Patient details and narrative stay off those lists.
- **Leaves out:** [Send-out tracking](workflows.md#track-send-outs-and-returns) is a separate workflow. See
  [Immunohistochemistry and in situ hybridization](#immunohistochemistry-and-in-situ-hybridization)
  for panel orders and marker results.

### Immunohistochemistry and in situ hybridization

Supervisors and administrators [set up marker reference data](workflows.md#set-up-marker-reference-data).
Pathologists can [order a reviewed panel](workflows.md#order-a-marker-panel) from one source and
follow its member orders before or after sign-out. Each order keeps the stain revision used.

The assigned pathologist can [record a marker result](workflows.md#record-marker-results) for an
eligible checked IHC or ISH slide on an open case. A pathologist with **Can sign out cases** can
record one for an eligible completion awaiting an addendum on a signed case they can access.
Reports and linked addenda freeze the reviewed results. Amendments can correct a printed result
and keep earlier signed values and attribution.

- **Depends on:** [Further work ordered from the microscope](#further-work-ordered-from-the-microscope) (built).
- **Patient information:** as for diagnoses ([rules 3 and 4](#patient-information-in-every-item)).
  Staff reads follow case access and draft permissions. Signed content follows report access rules.
- **Leaves out:** image analysis and automated scoring,
  [reagent lots](#reagent-and-antibody-lots-on-stain-runs) and predictive marker reporting
  in structured findings ([Structured findings on cases and reports](#structured-findings-on-cases-and-reports)).

### Send-out tests to another laboratory

Staff can [set up referral laboratories](workflows.md#set-up-referral-laboratories),
[track dispatches and individual returns](workflows.md#track-send-outs-and-returns) and
[receive the original report unchanged](workflows.md#receive-original-send-out-reports).
A Pathologist with **Can sign out cases** and **Can view patient information** can
[sign a local summary](workflows.md#sign-a-local-send-out-summary) naming the test and every
performing location with its address. A replacement original, withdrawal or changed test
wording flags the current summary for review. A signed amendment preserves the earlier
summary and signature and records the correction with its own attribution.

- **Basis:** 42 CFR §493.1242(c) (referral to a CLIA-certified laboratory or one meeting
  requirements CMS determines equivalent) and §493.1291(i) (preserve the testing laboratory's
  results, keep an exact duplicate and tell the orderer where testing was done). United States,
  eCFR texts as of 2026-12-10 and 2026-12-01 respectively. See [Sources](#sources).
- **Depends on:** [Immunohistochemistry and in situ hybridization](#immunohistochemistry-and-in-situ-hybridization); [Locations and custody of parts, blocks and slides](workflows.md#track-material-custody) (built).
- **Port from:** OpenBGA Environmental LIMS `receipt/subcontracts.py` and
  `receipt/subcontract_models.py`.
- **Patient information:** the original's number and PDF stay in the staff workspace. Each
  protected read requires Can view patient information and leaves its own access record.
  The signed summary follows the current signed report access rules.
- **Leaves out:** electronic exchange with the referral laboratory; send-out fees.

### Non-gynecologic cytology cases and preparations

New cases accessioned with a non-gynecologic cytology case type use the Cytology workflow.
Earlier cases keep their original Grossing and Slides workflow and history. Cytotechnologists
[record part details and preparations](workflows.md#record-and-review-non-gynecologic-cytology)
and screen each direct slide or cell block against its checked slides. Changes to part details
or material can require fresh screening. The assigned Pathologist with **Can sign out cases**
reviews the preparations, drafts the diagnoses and signs the report. The report keeps the reviewed
preparation identifiers, each part's adequacy and the original review signature. A signed
amendment can correct printed adequacy. Volume and private screening notes stay in staff history.

- **Depends on:** [Sign out a case and issue the report](workflows.md#sign-out-a-case-and-issue-the-report) (built).
- **Patient information:** case and report access rules apply. Cytology reads leave access records.
  Keep patient names and identifiers out of notes and reasons.
- **Continues in:** [Screening workload limits and records](#screening-workload-limits-and-records).
- **Leaves out:** [rapid on-site evaluation](#exploring).

### Cytotechnologist's dashboard

Cytotechnologists and administrators can open the **Screening** queue from the dashboard or
menu. The dashboard's ahead count opens the queue filtered to priorities before the laboratory
default. Case links open the preparations in **Cytology** or the case's **Gynecologic screening**.
Staff with **Can rescreen gynecologic cytology** see their waiting cases and own workload
on their role's dashboard.

- **Depends on:** [Non-gynecologic cytology cases and preparations](#non-gynecologic-cytology-cases-and-preparations)
  and [Gynecologic screening and release](#gynecologic-screening-and-release), with
  [Dashboards by role](#dashboards).
- **Patient information:** see [dashboard rule 5](#dashboards). The queue shows case number,
  priority, receipt time and the demonstration mark where applicable.
- **See also:** [cytology supervision figures](#planned-cytology-dashboard-figures).

| Figure | Section | What it counts | Opens |
| --- | --- | --- | --- |
| Non-gynecologic cases to screen | Work | Each open non-gynecologic Cytology case with an active preparation that needs screening, including blocked preparations. Shows the number ahead of the default priority and the oldest receipt. | [Screening](workflows.md#find-cases-that-need-screening) |
| Gynecologic cases to screen | Work | Each open gynecologic workflow case without current screening, including blocked cases. Shows the number ahead of the default priority and the oldest receipt. | [Screening, Gynecologic](workflows.md#find-gynecologic-screening-work) |
| Negative cases to rescreen | Work, Screening | Each open case awaiting independent review, excluding cases where the reader recorded the first negative screening or the current primary screening. Requires Can rescreen gynecologic cytology. Shows the count ahead of the default priority and the oldest selection. | [Rescreening, Waiting](workflows.md#find-and-record-rescreens-and-decisions) |
| My slides in the current 24 hours | At risk | The reader's slides recorded as new screening or rescreening in the previous 24 elapsed hours. Shows the prorated limit when today's hours and both limits are available and the laboratory time zone matches. | [My workload, Slides in 24 hours](workflows.md#review-daily-hours-and-rolling-totals) |
| My days without hours entered | At risk | Dates with screening or rescreening and no hours in the latest entry, from 13 laboratory dates ago through today. | [My workload, Days without hours](workflows.md#record-or-correct-screening-hours) |

### Gynecologic cytology cases with their history

New cases accessioned under a gynecologic cytology case type, including types the laboratory
creates, enter the gynecologic workflow. Earlier cases keep their original route and reports.

[Record gynecologic history and slides](workflows.md#record-gynecologic-history-and-slides)
covers last menstrual period, prior abnormal reports, treatment, biopsy, additional questions
from the laboratory and requested adjunct tests as requisition text. Blanks stay unanswered.
Each part uses its recorded site as the source and has a conventional or liquid-based
preparation. Staff review earlier entries and their attribution after a reasoned correction.
Cytotechnologists and administrators record numbered slides directly from the part. The first
active slide moves the case into histology for staining and checking.

- **Basis:** The test requisition solicits last menstrual period and prior abnormal reports,
  treatment or biopsy for Pap smears. United States, checked 2026-12-15.
  [42 CFR §493.1241(c)(7)](https://www.ecfr.gov/current/title-42/section-493.1241).
- **Depends on:** [Non-gynecologic cytology cases and preparations](#non-gynecologic-cytology-cases-and-preparations).
- **Patient information:** Staff access to the case covers its clinical history. Keep patient
  names and identifiers out of narrative fields. Audit text and correction reasons as written
  under [rule 4](#patient-information-in-every-item).
- **Continues in:** [Gynecologic screening and release](#gynecologic-screening-and-release).

### Gynecologic screening and release

Cytotechnologists and administrators [record screening](workflows.md#record-and-release-gynecologic-screening)
with one interpretation for the case and adequacy for each remaining part. Each entry keeps
the checked slides, selected revisions, screener and time. Later entries need a reason. The
current author can correct or void an entry, and another screener can record new work.

Laboratory supervisors and administrators maintain revisioned lists of adequacy and interpretation
wording and record personal release decisions. An interpretation must be explicitly negative and
allow release before the original screener can sign it. That person also needs current direct
Cytotechnologist membership and a current personal authorization. Otherwise a different,
assigned direct Pathologist with **Can sign out cases** and **Can supervise cytology** confirms
and signs. The issued report keeps the reviewed result and the original screener and signer.
A signed amendment with both capabilities can correct a finding while preserving earlier versions.

- **Depends on:** [Gynecologic cytology cases with their history](#gynecologic-cytology-cases-with-their-history).
- **Patient information:** Screening and report reads leave access records. The signing preview
  masks identifiers, and private requisition answers and screening reasons stay in staff history.
- **Continues in:** [Screening workload limits and records](#screening-workload-limits-and-records).
- **Leaves out:** Shipped category lists and automated screening devices.

### Screening workload limits and records

The laboratory administrator sets a maximum and a calendar-month reassessment period in
**Setup > Workload policy**. Staff with **Can supervise cytology** set dated limits for active
screeners. Screeners enter their own hours for each laboratory date. A new installation or
upgrade starts without a policy. Saving the first policy activates checks for new screening
and includes slides already recorded in the previous 24 hours.

Both cytology workflows count each captured slide on a new screening entry. A new gynecologic
rescreen counts its checked slides for the independent reviewer. **My workload**
shows the latest 24 elapsed hours, using today's declared hours to prorate the lower of the
personal limit and laboratory maximum. Once the policy is active, new screening requires
both limits and today's hours and must fit the remaining allowance. See [Record and review
screening workload](workflows.md#record-and-review-screening-workload) for daily records,
history and reassessment, and [the upgrade](operations.md#upgrade-for-screening-workload)
for activation and reversal.

- **Depends on:** [Non-gynecologic cytology cases and preparations](#non-gynecologic-cytology-cases-and-preparations)
  and [Gynecologic screening and release](#gynecologic-screening-and-release).
- **Basis:** Individual limits, reassessment and workload records in the United States.
  [42 CFR §493.1274(d), 1 October 2025 edition, p. 766](https://www.govinfo.gov/content/pkg/CFR-2025-title42-vol5/pdf/CFR-2025-title42-vol5-part493.pdf#page=80).
- **Patient information:** The work lists show case numbers, recording times and slide counts.
- **Leaves out:** Work outside this deployment and scheduling. Screeners can record half-slide
  circumstances in a daily note. Every captured slide still counts as one.

### Rescreening of negative gynecologic cases

The laboratory [sets its selection percentage](workflows.md#rescreen-negative-gynecologic-cases).
The system holds negative gynecologic cases with pending selection or review before either
signature. It draws from groups of first negatives using the set percentage and includes
cases staff mark higher risk. The first policy selects outstanding cases with a recorded
negative. See [Upgrade for rescreening](operations.md#upgrade-for-rescreening) for cutover
and the scheduled job.

Staff with **Can rescreen gynecologic cytology** record independent reviews and see their
work in **My workload**. Staff with **Can supervise cytology** record decisions when the
category changes. An eligible assigned pathologist other than the current primary screener
confirms and signs after a decision under the existing signing rules. The report uses the
selected interpretation.
Review and decision records remain attributable in staff history.

- **Basis:** 42 CFR §493.1274(c)(1) and (4) (review of at least 10 percent of negative gynecologic
  cases, randomly selected, completed before reporting, with records of rescreening, United States).
  [Source checked 2026-12-15](https://www.ecfr.gov/current/title-42/chapter-IV/subchapter-G/part-493/subpart-K#p-493.1274(c)).
- **Depends on:** [Screening workload limits and records](#screening-workload-limits-and-records).
- **Patient information:** Queues show case numbers without patient identifiers. Protected case
  reads leave access records. Risk, reasons and internal review history stay in staff records.
- **Continues in:** [Correlation with histology and the five-year look-back](#correlation-with-histology-and-the-five-year-look-back).
- **Leaves out:** [Annual cytology statistics](#annual-cytology-statistics).

### Correlation with histology and the five-year look-back

Staff with **Can supervise cytology** can [record reviews of issued findings](workflows.md#correlate-gynecologic-findings-and-review-prior-cases)
when a gynecologic report is issued with an interpretation the laboratory marked **High-grade
or malignant**. The classification in effect when that interpretation was issued stays
with the finding. Reordering choices leaves their classification intact, and later catalog
edits do not change the classification of issued findings.

For cases within the reader's scope, **Correlations and look-back reviews** lists signed
local surgical cases for the same patient for staff to assess for association. It also lists
prior signed gynecologic cases with a negative interpretation that were received in the
five-year window. Staff record each review and its outcome. A staff member with the direct
Pathologist role and both **Can supervise cytology** and **Can sign out cases** can open or
resume an amendment for a discrepancy that affects current care.
The laboratory remains responsible for notifying the physician and reviewing material
held outside the application. See [the upgrade](operations.md#upgrade-for-correlation-and-look-back).

- **Basis:** 42 CFR §493.1274(c)(2) and (3) (histology comparison, five-year review, notification
  and amendment, United States). [Source checked 2026-12-15](https://www.ecfr.gov/current/title-42/chapter-IV/subchapter-G/part-493/subpart-K#p-493.1274(c)(2)).
- **Depends on:** [Rescreening of negative gynecologic cases](#rescreening-of-negative-gynecologic-cases) and
  [Previous cases of the patient](#previous-cases-of-the-patient).
- **Patient information:** Queues show case and timing references. Identity and signed content
  follow existing protected access rules. Private decisions and reasons stay in review history.
- **Continues in:** [Annual cytology statistics](#annual-cytology-statistics).

### Annual cytology statistics

Staff with **Can supervise cytology** can [compare annual counts](workflows.md#review-annual-cytology-statistics)
on a page and in CSV. The page separates recorded work from cases grouped by first issue year.
It shows each screener's figures beside distinct laboratory totals and identifies missing
historical classifications. The laboratory can set an unsatisfactory mark on future
gynecologic interpretations. See [the upgrade](operations.md#upgrade-for-annual-cytology-statistics).

- **Basis:** 42 CFR §493.1274(c)(5) and (6), United States, covers annual laboratory figures, individual comparisons and documentation of deviations and appropriate follow-up. [eCFR text through 2026-12-10, checked 2026-12-15](https://www.ecfr.gov/current/title-42/section-493.1274#p-493.1274(c)(5)).
- **Counting choices:** The application uses accessioned parts grouped by case type as a proxy for specimens processed by type. Its rescreen count covers an accepted change to any different non-negative interpretation. The federal measure names a narrower set of destinations. Earlier reports and free-text findings limit coverage.
- **Depends on:** [Correlation with histology and the five-year look-back](#correlation-with-histology-and-the-five-year-look-back).
- **Patient information:** Grouped counts with screener names and category labels. No case or patient details.
- **Leaves out:** Charts and corrective action records.

### Consultation cases on outside material

Staff can [accession an outside consultation](workflows.md#record-a-consultation-on-outside-material)
for tissue containers, blocks or slides. They record the referring order and exact source wording,
assign and label local identifiers, handle eligible local work and sign the consultation report.
The reviewed referring party, outside case number and local inventory appear on the signed report.
Staff track original material owed to the referring laboratory and record full or partial returns
with the date, carrier and custody. The [upgrade](operations.md#upgrade-for-outside-consultations)
keeps earlier cases on their original route.

- **Depends on:** Labels for containers, cassettes and slides; [Locations and custody of parts, blocks and slides](workflows.md#track-material-custody) (built).
- **Patient information:** Outside item wording follows protected reveal controls. The referring case number is the order reference and is printed on the signed report. Its diagnosis transcription stays in staff history.
- **Separate workflows:** [Send-outs](#send-out-tests-to-another-laboratory) track material sent out for testing. [Second opinions within the laboratory](#second-review-before-sign-out) have their own workflow.

### Intraoperative consultations

Staff can [record and review consultations](workflows.md#record-intraoperative-consultations)
on local surgical cases as frozen section, touch preparation or gross only. Each numbered
receipt keeps the receiving staff and actual time. The assigned pathologist links the
preliminary wording to the exact eligible clinician communication and records the applicable
local blocks and slides. The block sequence shows the Frozen marker.

The assigned signer compares each consultation with the covering diagnosis or recorded rejection.
Sign-out freezes the consultation and comparison in the final report. Corrections after issue
use an amendment. [Quality indicators](#quality-indicators-for-supervisors) shows the signed
outcomes by receipt month and reporting time when the laboratory sets its target.

- **Depends on:** [Significant findings and the call log](#significant-findings-and-the-call-log) (built).
- **Patient information:** The person receiving the call is a clinician (rule 3). Preliminary diagnosis and correction reasons are narrative (rule 4). Communication details use separate call-log access.
- **Leaves out:** Operating-room screens. The separate [turnaround targets and due dates](workflows.md#turnaround-targets-and-due-dates) apply to cases.
- **Related:** [Upgrade for intraoperative consultations](operations.md#upgrade-for-intraoperative-consultations).

### Structured report templates

Supervisors and administrators can [set up report templates](workflows.md#set-up-report-templates)
with ordered sections and questions, a permanent code and optional protocol name and edition.
They select one or more active case types and can restrict eligibility to particular procedures.
Each question can accept single choice, multiple choices, a number with unit, text or a date.
A question can be required when shown and can depend on an option from an earlier choice question.
Staff can preview saved definitions and open their immutable history. A
[fresh demonstration](workflows.md#try-report-templates-in-the-demonstration) shows all five types
with invented paper shapes.

- **Depends on:** [Diagnosis by specimen part](workflows.md#draft-the-diagnosis-by-part) (built).
- **Patient information:** none. Template definitions contain reusable laboratory wording.
- **Leaves out:** [Case answers and signed findings](#structured-findings-on-cases-and-reports),
  scripted logic and publisher files. No licensed protocol content ships. See [Sources](#sources)
  and [open decision 4](#open-decisions).
- **Related:** [Upgrade for report templates](operations.md#upgrade-for-report-templates).

### Template files: export and import

Staff can [download a template version as a documented JSON file](workflows.md#move-a-template-to-another-installation).
A laboratory supervisor or administrator on another installation previews the file, with its case
types and procedures matched by code, and imports it whole or not at all as a new template. The
new version's reason records the file's SHA-256 and the source the file names.

- **Depends on:** [Structured report templates](#structured-report-templates) (built).
- **Patient information:** none.
- **Leaves out:** files in a protocol publisher's format; importing into an existing template or
  under another code; mapping a code to a different case type or procedure.

### Retention rules and retain-until dates

Supervisors [set retention rules](workflows.md#retention-rules-and-retain-until-dates) for
reports, requisitions, histopathology and cytology slides, blocks and residual tissue. Each rule
names the period, its starting event (collection, receipt in the laboratory or the signed report)
and the laboratory's source. No period ships. Each case lists every item's retain-until date from
the latest date its active rules give. Residual tissue a rule covers is kept at least until the
case closes, and a cancelled case without a signed report counts from its cancellation. A
supervisor places and releases a retention hold on a case, each with a reason, and held items are
kept whatever the date.

- **Basis:** 42 CFR §493.1105(a)(6) and (7) (United States); 10 NYCRR §58-1.11 (New York State);
  RCPath and IBMS G031 v6, a recommendation (United Kingdom): examples of periods a laboratory
  enters. The federal text counts reports from the date of reporting and slides and blocks from
  the date of examination, which it does not define: the laboratory chooses receipt or the signed
  report for it.
- **Depends on:** [Locations and custody of parts, blocks and slides](workflows.md#track-material-custody) (built).
- **Patient information:** none. Hold reasons are kept as written; staff leave patient names and
  identifiers out of them.
- **Leaves out:** shipped periods ([open decision](#open-decisions) 6); conditions within an item
  type (a cytology slide with or without an abnormality); deletion of electronic records, which the
  application never does.

### Storage locations and filing

Histotechnologists and supervisors [add archive boxes and file blocks and
slides](workflows.md#file-blocks-and-slides-in-the-archive) by scanning each label into a box. A
box has a permanent code, the code on its label, and a position: room, cabinet and drawer. Only
blocks and slides of signed-out cases are filed; a withdrawn block, a rejected slide and an item
out of the laboratory are refused. Scanning an item into another box moves it there, and moving a
box moves everything filed in it. Every staff role finds an item's box and position by scanning
its label or a case number, and the case page lists each block and slide with its box. An item
leaves a box when it is filed in another or removed with a reason; filings are kept.

- **Depends on:** [Retention rules and retain-until dates](#retention-rules-and-retain-until-dates) (built).
- **Patient information:** none: identifiers and positions. Removal reasons are kept as written;
  staff leave patient names and identifiers out of them.
- **Leaves out:** off-site storage providers' systems; printed box labels (the laboratory labels its
  boxes with their codes); filing of residual tissue; [loans and
  retrievals](#loans-and-retrievals) and [disposal](#disposal-with-authorization) (built).

### Loans and retrievals

Histotechnologists and supervisors [record requests to retrieve blocks and
slides](workflows.md#lend-blocks-and-slides) of one case, with the requester, purpose and the date
needed, then the loan that answers it: the borrower, the written authorization and the date it is
due back. Blocks and slides of the signed-out case are scanned out, and back in with their
condition (as sent, damaged, tissue used up or other, with a note). An item on loan stays filed in
its box and shows on loan there; it is neither filed again nor lent twice until it is back. A
request is cancelled with a reason until something is sent. Loans and retrievals lists every loan
by status, and a loan is overdue from the day after its return date while an item is out. The
Histotechnologist's [dashboard](#dashboards) counts open retrieval requests and overdue loans.

- **Depends on:** [Storage locations and filing](#storage-locations-and-filing) (built).
- **Patient information:** the requester and the borrower may be people: they stay on the loan and
  out of audit details (rule 3), with the purpose and the written authorization. Cancellation
  reasons and return notes are kept as written; staff leave patient names and identifiers out.
- **Leaves out:** patient requests for material, recorded as a loan with the purpose; a loan of
  several cases (one request per case); lost material; custody locations for loaned items. [Later
  work on lent material](#later-work-on-lent-or-disposed-of-material) is refused (built).

### Disposal with authorization

Every staff role sees [the blocks and slides due for
disposal](workflows.md#dispose-of-blocks-and-slides): those of a signed-out or cancelled case past
their retain-until date, unless the case is on a retention hold or the item is on loan, out on a
send-out, received from a referring laboratory or already in a disposal. A holder of **Can authorize
disposal** (`authorize_disposal`) authorizes a batch of up to 100 cases with the method, and cancels
one with a reason until it is carried out. A histotechnologist or supervisor records the day they
carried it out; each item is checked again, its filing ends, it shows as disposed of and it is
neither filed nor lent again. Its records stay.

- **Basis:** 42 CFR §493.1105 (minimum periods; United States).
- **Depends on:** [Loans and retrievals](#loans-and-retrievals) (built).
- **Ported from:** OpenBGA Environmental LIMS `receipt/storage_models.py` at `c97dfc7d`
  (the disposal method, and who disposed of the item and when).
- **Patient information:** none: identifiers, dates and the method. Cancellation reasons are kept
  as written; staff leave patient names and identifiers out of them.
- **Leaves out:** disposal of electronic records; residual tissue and paper requisitions; withdrawn
  blocks and rejected slides; holding material authorized for disposal back from bench work, filing
  or loans until the disposal is recorded (the record then refuses an item lent or ordered from
  meanwhile). [Later work on material already disposed
  of](#later-work-on-lent-or-disposed-of-material) is refused (built).

### Later work on lent or disposed-of material

A block or slide that is on loan or was disposed of is [left out of new send-outs](workflows.md#record-the-dispatch),
orders for further work and consultation returns, and refused when submitted. The pages say **On loan** or **Disposed
of**. A slide needs its block too, because the new output is cut from it. An item that an outstanding [order for further
work](workflows.md#order-and-complete-further-work) needs is [not lent](workflows.md#lend-blocks-and-slides), with a
refusal that names the order, and is not due for disposal. A completed order that waits for its addendum still keeps
the item from disposal. Once a loan return is recorded the item is available again, whatever its condition. Orders,
send-outs and loans that already conflicted can still be closed, and the database refuses new conflicts.

- **Basis:** 42 CFR §493.1232 (United States): written policies and procedures ensure positive
  identification and optimum integrity of a patient's specimen from its collection or receipt through
  completion of testing and reporting of results. The rule names neither loans nor disposal. It binds the
  laboratory, not the software.
- **Depends on:** [Loans and retrievals](#loans-and-retrievals), [Disposal with
  authorization](#disposal-with-authorization), [Send-out tests to another
  laboratory](#send-out-tests-to-another-laboratory), [Further work ordered from the
  microscope](#further-work-ordered-from-the-microscope) and [Consultation cases on outside
  material](#consultation-cases-on-outside-material) (all built).
- **Patient information:** none new. The pages never show the borrower, the requester or the purpose.
- **Leaves out:** custody moves and work at the stations, which a signed-out or cancelled case already
  refuses; a record of material fetched for the laboratory's own work, which needs no loan; retiring an
  item that came back damaged or with its tissue used up; lost material; a dashboard figure; a list of
  records that already conflict; new roles or permissions.

### Bill-to and coverage details on a case

Billing staff [record who a case is billed
to](workflows.md#record-bill-to-and-coverage-details) (its client organization, the patient, a payer
or the laboratory's own option) and the coverage details from its requisition: payer, member and
group numbers, subscriber and relationship, effective dates, a secondary coverage and an
authorization reference. All are optional; a change needs a reason and each save is kept in the
page's history. Every staff role sees on the case page whether details exist. Billing's start page
counts Cases without a bill-to party under Work, with how many are ahead of the default priority
and the oldest by receipt, and opens Cases, Open, Bill-to party None.

- **Depends on:** Accession a case with its specimen parts (built).
- **Patient information:** member numbers, subscriber details and the authorization reference are
  marked fields (rule 1). Only staff with Can view patient information see or change them; opening
  them is a reveal with an access record. Others see whether each is recorded.
- **Leaves out:** eligibility checks; claims; payer lists; emergency access to coverage details.

### Charge lines and their export

Supervisors set [charge rules](workflows.md#charge-lines-and-their-export) for each part grossed,
block, slide, slide of a stain, part obtained by a procedure, or a case once signed out, with the
laboratory's code, description, units and an optional component; no code ships. On a case's
Charge lines page billing staff make the lines from the active rules (one per rule and item, never
again once voided), add a line with a reason, mark the lines reviewed and void one with a reason.
Billing staff with Can view patient information export every ready line of a period of service
dates once, to a CSV file with the patient's and the case's bill-to and coverage details, and each
export is recorded. Billing's start page counts Charge lines to review and Ready lines not exported
under Work, and Signed-out cases without a charge line a laboratory day after sign-out under At
risk.

- **Depends on:** [Bill-to and coverage details on a case](#bill-to-and-coverage-details-on-a-case) (built); Sign out a case and issue the report (built).
- **Patient information:** each download of an export file is a reveal of every case's patient
  with an access record, after Confirm it is you where the laboratory asks for it; the lines and
  their audit events name case numbers and item identifiers only.
- **Leaves out:** shipped procedure codes or descriptions ([open decision](#open-decisions) 9);
  prices, claims and payments; voiding a line once exported (the billing system corrects it);
  making lines without a person pressing Make lines from rules.

### Second review before sign-out

The case's pathologist [asks another pathologist](workflows.md#ask-for-a-second-review) of the
laboratory to review one or more drafted parts, with a question. The request appears on the
reviewer's worklist, and the reviewer replies once. The question and the reply are kept with the
draft revisions they were about, with who asked and replied and when. A reply is marked as given on
an earlier draft when the drafts of its parts change afterwards, and the pathologist can ask again.
Before signing, the case's pathologist resolves each request after its reply, or withdraws it, with
a note: an open request holds the sign-out. Asking leaves the assignment and signing authority
unchanged, and nothing of the exchange is changed or deleted.

- **Basis:** CAP and ADASP guidance on timely case review and documenting outcomes (United
  States, 2026). The laboratory chooses which cases to review.
- **Depends on:** [assignment](workflows.md#assign-a-case-to-a-pathologist),
  [diagnosis drafts](workflows.md#draft-the-diagnosis-by-part) and
  [sign-out](workflows.md#sign-out-a-case-and-issue-the-report) (all built).
- **Patient information:** only staff who read drafts see the exchange; it stays out of reports
  and the portal. Questions, replies and notes are narrative, audited as written; their help says
  not to repeat a patient's name or identifiers.
- **Leaves out:** automatic selection, a second signature, review after sign-out and the
  gynecologic route (which has its own screening review).

### Surgical pathology orders in the client portal

The laboratory [lets a portal account order](workflows.md#submit-an-order-in-the-portal) for one
clinician linked to its organization. Report access alone gives no right to order. The practice
enters the patient, the requested examination, the specimens and their sources, the collection
details and history, and submits the order. The order gets its own request number and keeps the
original request, who submitted it and when; nobody can change or delete it. The practice prints
a requisition to send with the specimens, and accessioning staff can open the order and its
requisition.

- **Basis:** 42 CFR §§493.2, 493.1241(a), (c) and (e) (United States). State law determines who may
  order. A portal is one way to record an electronic request.
- **Depends on:** [Reports in the client portal](workflows.md#find-cases-and-download-signed-reports)
  (built).
- **Patient information:** the account's organization, site and clinician are checked again on
  submission, viewing and printing. Staff need Can view patient information to open the
  requisition. Every order opened, name listed and requisition downloaded is recorded. Patient
  details stay out of kept typing, audit payloads, logs and email.
- **Leaves out:** changing or withdrawing an order in the portal;
  client searches of laboratory patients, orders from other systems and specimen labels.

### Accession from a portal order

Staff [accession the case from the order](workflows.md#accession-a-case-from-a-portal-order) when
the specimens arrive. The form starts from the request. Staff find or record the patient, compare
the patient and containers with the order, enter the actual receipt and raise differences as
deficiencies. The case number is given only when they save. An order has one case, even when two
people accession it at once, and can be accessioned again only after that case is cancelled. Its
requisition counts as on file for the case, and the practice sees the case number on the order.

- **Basis:** 42 CFR §§493.1241(a), (c) and (e), and 493.1242(b) (United States).
- **Depends on:** [Surgical pathology orders in the client portal](#surgical-pathology-orders-in-the-client-portal)
  and [Requisition deficiencies and acceptance](workflows.md#record-requisition-deficiencies-and-oral-requests)
  (both built).
- **Patient information:** staff need Can view patient information. Each page that shows the order's
  patient and each reveal of the patient record is recorded. The order keeps what the practice wrote.
- **Leaves out:** automatic accession, matching a patient without a person deciding, orders from
  other systems and specimen labels.

### Reagent and antibody lots on stain runs

Histotechnologists, supervisors and administrators
[record each lot a run used](workflows.md#record-and-trace-reagent-and-antibody-lots) with its
manufacturer and expiry date. A lot that had expired before the run is marked. A correction or
removal needs a reason and keeps the earlier entry. An entry made after the run ended also needs a
reason.
**Stain runs > Lots** leads from a material and lot number to the runs, slides and cases involved,
signed cases included. Each slide shows the lots used on each of its runs.

- **Basis:** 42 CFR §§493.1252(c)–(d) and 493.1256(e) and (g) (United States) cover labelling,
  expiry and documented checks. Linking each run to its lots is a project design choice.
- **Depends on:** [Stain runs with control slides](workflows.md#record-stain-runs-and-controls) (built).
- **Patient information:** the lists show slide and case numbers, for cases the reader may open.
- **Leaves out:** stock control, equipment registers, quality investigations
  ([open decision](#open-decisions) 13) and automatic changes to signed reports.

### Paper receipts after an outage

When service returns, accessioning staff
[enter the temporary numbers from the paper receipt log](workflows.md#enter-paper-receipts-after-an-outage)
and match each to its case or accession a new one from it. Each receipt records who received the
specimens and when, and who entered it and when. A repeat of a number on the same list shows the
existing match and saves nothing. A correction needs a reason and keeps the earlier match.

Two receipts that name one case, or a matched case cancelled later, show as conflicts. A supervisor
confirms or corrects them, records why a receipt has no case, and closes the list only when nothing
is left and the count agrees with the paper log.

- **Basis:** the U.S. SAFER Guide on contingency planning recommends reconciling paper records
  after electronic health records become available again. This applies that idea to accessioning.
- **Depends on:** [Case accessioning](workflows.md#accession-a-case-with-its-specimen-parts) and
  [Requisition deficiencies and acceptance](workflows.md#record-requisition-deficiencies-and-oral-requests) (both built).
- **Patient information:** the lists show temporary numbers and case numbers, never a patient.
  Opening the receipt of a matched case leaves an access record of the case.
- **Leaves out:** storing records in the browser, offline sign-out, dashboard figures and restoring
  the service itself (see [operations](operations.md)).

### External systems and slide image links

Administrators [keep a register of the laboratory's other systems](workflows.md#link-slides-to-their-images)
with their HTTPS addresses. The staff who cut, stain and check slides link a slide to its image in
the laboratory's image system. The pathologist opens it in a new tab from the case's review page or
a diagnosis draft. A slide has one link at a time. A wrong link is removed with a reason and stays
in the case's image history. A link opens only while its system is active and the link is on that
system's current host.

- **Depends on:** [Slide cutting and stains](workflows.md#cut-slides-and-order-stains-on-them) (built).
- **Ported from:** OpenBGA Lab Ops, `links/identifiers.py` and `links/services.py`.
- **Patient information:** none is shown or sent. Opening a case's Slide images page leaves an access
  record of the case. The image system keeps its own record of who opened an image.
- **Leaves out:** fetching anything from the image system, and viewing images inside the application.

### Case identifiers from other systems

Staff who accession cases [record the numbers other systems give a case](workflows.md#record-identifiers-from-other-systems),
such as an order or encounter number, exactly as written with the system and a scheme from the
laboratory's list. A wrong one is removed with a reason and kept.

- **Depends on:** External systems and slide image links (built).
- **Ported from:** OpenBGA Lab Ops, `links/models.py`, `links/identifiers.py` and `links/services.py`.
- **Patient information:** an order or encounter number can lead to the patient in the other system,
  and every staff role that can open the case reads it here. A number that names the patient, such as a
  medical record or patient account number, goes on the patient, masked until revealed. Opening the
  page leaves an access record of the case, and audit events leave out the identifier.
- **Leaves out:** fetching anything from the other system.

### Patient identifiers from other systems

Staff who record patients [name the external system](workflows.md#patients) an identifier comes from,
beside its scheme and issuer. A correction can add, change or clear the system. Search, the check for
other patients with the same number and Possible duplicates still match when only one record names the
system or the two name different ones. A [merge](workflows.md#duplicate-patients-and-merging) retires a
copy only when both name the same system or neither names one. Otherwise one patient holds a number
twice only from two systems named.

- **Depends on:** [Patients](workflows.md#patients) and External systems and slide image links (both built).
- **Ported from:** OpenBGA Lab Ops, `links/models.py` and `links/services.py`.
- **Patient information:** the identifier stays masked until revealed (rule 1). The system's name is shown
  beside it, to staff who can view patient information, and kept in the change history.
- **Leaves out:** fetching anything from the other system, searching by system, and the system's name on
  reports and in assistant answers.

### Remote review records

Laboratory supervisors and administrators
[keep a list of remote sites](workflows.md#record-where-a-report-was-reviewed), each with a code, a
name and the location the code stands for. Whoever signs a report, addendum or amendment away from
the laboratory chooses the site. The report prints its code, and later versions
repeat the codes of the versions they build on. The list shows who signed from each site.

- **Basis:** CMS memorandum QSO-23-15-CLIA, revised 2026-10-14 (remote review of digital data and
  images; the report indicates the remote site location, a coding system allowed and available on
  request; glass slides and cytology images outside it; United States). Guidance with enforcement
  discretion, not a rule. The laboratory decides which work may be reviewed remotely.
- **Depends on:** [Sign out a case and issue the report](workflows.md#sign-out-a-case-and-issue-the-report) (built).
- **Patient information:** none beyond the report. A site's location can be a home address, so only
  those who keep the list read it.
- **Leaves out:** device and software version records, which only a proposal asks for, work other than
  signing, and changing the site after a report is signed.

### Machine-readable copy of each report version

Staff who can read a signed report version, and the portal accounts that can download its PDF, can
[download it as JSON](workflows.md#download-a-report-as-data) too. The file holds what the PDF
prints, from the same frozen record, in a [documented and versioned format](report-data.md).
Laboratory supervisors and administrators set a code for each section. A version keeps the codes in
force when it was signed.

- **Depends on:** [Sign out a case and issue the report](workflows.md#sign-out-a-case-and-issue-the-report) (built).
- **Ported from:** OpenBGA QM LIMS `reporting/certificate_data.py`.
- **Patient information:** the copy holds what the PDF holds; each download is an access record.
- **Leaves out:** shipped section codes ([open decision](#open-decisions) 5). An
  [export target](#outbound-message-outbox-and-resend) sends the file to another system.

### Outbound message outbox and resend

Administrators can [set export targets](workflows.md#send-signed-reports-to-another-system): folders
on the server that another system collects files from. Each report version signed while a target is
active is queued for it in the signing transaction, and a scheduled job writes its
[data file](#machine-readable-copy-of-each-report-version) to the folder. Failed attempts are retried
for about 16 hours. Administrators see every message and resend one with a reason. The
[Administrator's dashboard](#dashboards) counts those that failed.

- **Depends on:** [Machine-readable copy of each report version](#machine-readable-copy-of-each-report-version) (built).
- **Ported from:** the notification outbox (`jobs/outbox.py`, `jobs/models.py`) for its states and
  retries.
- **Patient information:** outbox rows hold identifiers and checksums, never content (rule 3). The
  files hold what the PDF holds and go only to a folder the deployment provides.
- **Leaves out:** any other message format, which comes with its own item; delivery over a network
  protocol; confirmation that the other system read a file; reports signed before a target existed.

### Reportable tumors list and registry queue

Supervisors [keep a list of reportable tumors](workflows.md#queue-reportable-tumors-for-a-registry) for
each registry: its source, and rules that match a diagnosis code, the start of a code or the diagnosis
text. Signing matches the report with the active lists and queues the case for each registry it
concerns. Later addenda and amended reports of a queued case are queued again. Staff
record when and how a case was reported, or why it was not reportable. The
[Laboratory supervisor's dashboard](#dashboards) counts the cases still to report.

- **Basis:** NAACCR, Laboratory Electronic Pathology Reporting Guidelines, version 5.1 (January
  2024, revised March 2024): sections 1.5.1.3 and 1.5.1.4 on addenda and amended reports. What is
  reportable varies by state and province, which publish their own definitions (United States and
  Canada).
- **Depends on:** [Outbound message outbox and resend](#outbound-message-outbox-and-resend) and
  [coded part sites and diagnoses](workflows.md#code-part-sites-and-diagnoses) (both built).
- **Patient information:** the queue shows case and report numbers and the rules that matched, never
  the patient or the report (rule 1). Opening an entry is an access record of its case.
- **Leaves out:** a shipped list or deadline; [sending messages](#registry-pathology-messages);
  reports signed before a rule existed; adding a case by hand.

### Single sign-on for staff

Staff can [sign in through the laboratory's OpenID Connect
provider](operations.md#single-sign-on) once the deployment configures it. Each person links their
own account after confirming it is them. The provider creates no accounts and assigns no roles.
The account's authenticator app is still asked for unless the deployment states that its provider
asks for a second factor. Pages that ask for the password, signing a report included, still ask
for it. The public demonstration has no provider, so it shows single sign-on as not configured.

- **Depends on:** nothing unbuilt.
- **Ported from:** OpenBGA Veterinary LIMS `accounts/single_sign_on.py`, which came from OpenBGA QM LIMS.
- **Patient information:** none.
- **Leaves out:** portal accounts; SAML.

### Import of clients, clinicians and the catalog

Staff can [import and export](workflows.md#import-and-export-setup-records) client organizations,
clinicians, case types, procedures, fixatives and stains, one CSV file for each. A preview shows
what every row would add or change. The import saves all rows or none, and only while the records
are as the preview showed them. An exported file has the import's columns.

- **Depends on:** [Client organizations](workflows.md#client-organizations-and-portal-access),
  [ordering clinicians](workflows.md#ordering-clinicians) and [reference
  data](workflows.md#reference-data) (all built).
- **Ported from:** OpenBGA Lab Ops `dataimport/importing.py`.
- **Patient information:** none: patients and cases are not imported here.
- **Leaves out:** sites, contacts, account owners and the default stain; ending a clinician's
  link or identifier; [importing patients or past cases](#exploring).

### Clinical sections and tests with result components

Supervisors [set up clinical sections](workflows.md#clinical-tests) such as chemistry or hematology
under the laboratory's names, specimen types with their containers, and units. A test names its
section and specimen types and has numeric, choice or text result fields. Each saved change to a
test keeps a numbered version with its checksum.

- **Depends on:** nothing unbuilt.
- **Ported from:** OpenBGA Veterinary LIMS `catalog/models.py`, `catalog/revisions.py` and
  `catalog/services.py`.
- **Patient information:** none.
- **Leaves out:** [orders](#clinical-test-orders); [results](#clinical-test-results); [reference
  intervals](#reference-intervals-by-sex-and-age); shipped tests, units or codes; importing tests
  from a file.

### Reference intervals by sex and age

Supervisors [add the laboratory's limits](workflows.md#clinical-tests) to a number in a clinical test,
for every patient or for one sex, an age range or both, with the source they come from. Two active
intervals of a field cannot cover the same sex and age. An interval never changes: it is retired with
a reason and another added.

- **Depends on:** [Clinical sections and tests](#clinical-sections-and-tests-with-result-components)
  (built).
- **Ported from:** OpenBGA Veterinary LIMS `catalog/intervals.py` and `catalog/interval_models.py`,
  without species, breeds, dates in use and an order of precedence.
- **Patient information:** none.
- **Leaves out:** [comparing a result with its interval](#results-with-their-reference-intervals);
  critical limits; shipped intervals; ages in hours; intervals by specimen type.

### Clinical cases and their specimens

Accessioning staff [open a case of a clinical case type](workflows.md#accession-a-clinical-case) and
record each specimen with its type from the laboratory's list, site when given, container label and
number of containers. The case keeps its number, history, custody, labels, requisition follow-up and corrections
like any other. It takes no grossing, blocks, slides or diagnosis.

- **Depends on:** [Clinical sections and tests](#clinical-sections-and-tests-with-result-components)
  (built).
- **Patient information:** as for surgical cases.
- **Leaves out:** [test orders](#clinical-test-orders); [results](#clinical-test-results); [their
  report](#report-of-clinical-results) (all built); clinical specimens on portal orders; [retention
  rules](#retention-of-clinical-specimens) (built).

### Clinical test orders

Accessioning staff [order tests](workflows.md#order-clinical-tests) on the specimens of a clinical
case, from the active tests that accept the specimen's type. An order keeps the version of the test
it was placed at. It never changes: a wrong one is cancelled with a reason and another placed.

- **Depends on:** [Clinical sections and tests](#clinical-sections-and-tests-with-result-components)
  and [Clinical cases](#clinical-cases-and-their-specimens) (both built).
- **Patient information:** as for surgical cases.
- **Leaves out:** [section lists and results](#clinical-test-results); tests on portal orders; panels
  of tests ordered together.

### Clinical test results

Staff who hold **Can record clinical results** [work through the ordered
tests](workflows.md#record-clinical-test-results) of a section and record every result field of the
version ordered. A result never changes: a correction is recorded after it with a reason. A
requisition hold stops a first result. Supervisors, pathologists and the staff who record
results read the values on the case.

- **Depends on:** [Clinical test orders](#clinical-test-orders) (built).
- **Ported from:** OpenBGA Environmental LIMS `analytical/` (results with revisions kept).
- **Patient information:** as for surgical cases; results are clinical data (rule 4) and stay out of
  audit payloads.
- **Leaves out:** [review](#review-of-clinical-results); [intervals](#results-with-their-reference-intervals);
  [the report](#report-of-clinical-results) (built); a dashboard figure.

### Review of clinical results

Staff who hold **Can review clinical results** [review each recorded
result](workflows.md#review-clinical-test-results) from a list and mark it reviewed. Nobody reviews a
result they recorded. A correction waits for a review of its own. An open requisition hold stops the
review.

- **Depends on:** [Clinical test results](#clinical-test-results) (built).
- **Patient information:** as for clinical test results.
- **Leaves out:** [the report](#report-of-clinical-results) (built); [returning a result to be checked
  again](#returned-clinical-results) (built); reviewing several results at once; a dashboard figure.

### Limits and missing clinical results

Staff who record results can [enter a result below or above a
limit](workflows.md#record-clinical-test-results), such as less than 5, and say why a result cannot
be given. The case and the review show both in words.

- **Depends on:** [Clinical test results](#clinical-test-results) and [Review of clinical
  results](#review-of-clinical-results) (both built).
- **Patient information:** as for clinical test results.
- **Leaves out:** a list of the laboratory's own reasons; a limit set on the test itself; a separate
  reason for each result of one recording.

### Retention of clinical specimens

Supervisors [set retention rules](workflows.md#retention-rules-and-retain-until-dates) for clinical
specimens, counted from collection or receipt. A clinical case lists each specimen's retain-until
date, and a retention hold keeps them like any other item.

- **Depends on:** [Retention rules](#retention-rules-and-retain-until-dates) and [Clinical
  cases](#clinical-cases-and-their-specimens) (both built).
- **Patient information:** none: identifiers and dates.
- **Leaves out:** rules by specimen type; a date that waits for the results of the specimen's tests;
  a list of specimens past their date; recording their disposal.

### Report of clinical results

A pathologist who may sign out cases [signs the report of a clinical
case](workflows.md#sign-out-a-clinical-case) once every test has a reviewed result. The report gives the
latest reviewed results by specimen, with limits and reasons as recorded, and closes the case. Later
versions keep the results as signed until one is [corrected](#correction-of-a-signed-clinical-result).

- **Depends on:** [Review of clinical results](#review-of-clinical-results) and
  [Limits and missing results](#limits-and-missing-clinical-results) (both built).
- **Patient information:** as for surgical cases; results are clinical data (rule 4).
- **Leaves out:** [reference intervals](#results-with-their-reference-intervals); reporting some tests
  while others wait; [a list of clinical cases ready to sign](#clinical-cases-ready-to-sign).

### Correction of a signed clinical result

Staff who record results [correct one on a signed case](workflows.md#correct-a-signed-clinical-result) with a
reason, and a second person reviews the new value. A pathologist then chooses the reviewed result in an
amendment. The amended report prints it with the values it replaces and the version that corrected it.

- **Depends on:** [Report of clinical results](#report-of-clinical-results) (built).
- **Patient information:** as for clinical test results.
- **Leaves out:** adding a test to a signed case; [a list of signed cases with a correction that waits
  for an amendment](#corrected-results-waiting-for-an-amendment).

### Corrected results waiting for an amendment

Pathologists [find the signed clinical cases](workflows.md#find-corrected-results-that-wait-for-an-amendment)
whose report still gives a result that has since been corrected and reviewed, with how many tests wait
and since when. A figure on their dashboard counts the same cases.

- **Basis:** 42 CFR §493.1291(k)(2) (United States): when an error in a reported result is found, the
  laboratory promptly issues a corrected report. It binds the laboratory, not the software.
- **Depends on:** [Correction of a signed clinical result](#correction-of-a-signed-clinical-result) and
  [Amended reports](#amended-reports) (both built).
- **Patient information:** report numbers, priorities, counts and times. The list and the figure show no
  result and no reason for a correction. Only pathologists who can amend the report see them.
- **Leaves out:** corrections still waiting for a review, which are in [Clinical results to
  review](workflows.md#review-clinical-test-results); closing a row without an amendment; email notices;
  a figure for supervisors.

### Clinical cases ready to sign

Pathologists [find the clinical cases that wait for a signature](workflows.md#find-clinical-cases-to-sign),
with their priority, receipt, due date and any requisition hold. A figure on their dashboard counts the
same cases.

- **Basis:** 42 CFR §493.1291(a) (United States): the laboratory has an adequate system to ensure that
  results are sent accurately, reliably and in a timely manner from entry to their final report
  destination. It binds the laboratory, not the software.
- **Depends on:** [Report of clinical results](#report-of-clinical-results) (built).
- **Patient information:** case numbers, case types, priorities, dates and holds. The list and the
  figure show no result and nothing about the patient. Only accounts that hold the Pathologist role and
  **Can sign out cases** see them.
- **Leaves out:** assigning clinical cases; cases that still wait for a result or a review, which are in
  [Clinical tests to perform](workflows.md#record-clinical-test-results) and [Clinical results to
  review](workflows.md#review-clinical-test-results); cases where all that is missing is a test on a
  specimen, or with no test left, which only **Cases** shows, as Accessioned; overdue and due today
  counts on the figure; signing several cases at once; email notices; a figure for supervisors, whose
  stage counts already include these cases.

### Calls about clinical results

Staff who record or review clinical results, and pathologists who may sign out cases, [flag a result that
needs a call](workflows.md#call-about-a-clinical-result) before or after its review and the signature, and
record the call. **Outstanding findings** lists the clinical cases that still need one, and a figure on the
Pathologist dashboard counts them.

- **Basis:** 42 CFR §493.1291(g) (United States): the laboratory immediately alerts whoever requested the
  test, and whoever is responsible for using the result if applicable, when a result indicates an
  imminently life-threatening condition, or panic or alert values. It binds the laboratory, not the
  software.
- **Depends on:** [Clinical test results](#clinical-test-results), [Review of clinical
  results](#review-of-clinical-results) and [Significant findings and the call
  log](#significant-findings-and-the-call-log) (all built).
- **Patient information:** the flag names the specimen and the test, never the value. The list shows case
  numbers, priorities and times, and the figure is a count. What was communicated is narrative (rule 4)
  and may give the value. It is audited as written, unlike the result itself. Everyone who can open the
  call log reads it, including accessioning and client services staff, who do not read results on the
  case. Where the laboratory prints the call log, these communications print on the clinical report like
  any other, so a value told before its review, or corrected since, can appear there. The signer sees the
  section before signing.
- **Leaves out:** critical limits and any comparison of a result with one, so a person decides what to
  flag; alerts, messages and deadlines for calls; a hold on review or sign-out; a new flag made by a
  correction; a figure for other roles; changes to the [monthly
  indicator](#quality-indicators-for-supervisors), which counts these flags like any other.

### Returned clinical results

The person who reviews a clinical result can [return it with a
reason](workflows.md#return-a-clinical-result) instead of marking it reviewed. Until someone who records
results corrects it or confirms it unchanged, nobody can review it, and **Clinical tests to perform** lists
it as returned. The answer waits for a review again.

- **Basis:** 42 CFR §493.1282(a) and (b) (United States): corrective action policies are available and
  followed as necessary to keep the laboratory testing in a manner that ensures accurate and reliable
  results and reports, and the laboratory documents all corrective actions taken. The rule does not name a
  reviewer's return. It binds the laboratory, not the software.
- **Depends on:** [Clinical test results](#clinical-test-results) and [Review of clinical
  results](#review-of-clinical-results) (both built).
- **Patient information:** the reasons are narrative (rule 4) and may give a value. They are audited as
  written, as the reason of a correction is. Only staff who read clinical results see them. Other staff
  who open the case see that a result was returned and answered, by whom and when.
- **Leaves out:** returning a result that was already reviewed, which staff who record results correct;
  withdrawing a return; returning a result to a named person; a list of the laboratory's own reasons;
  deadlines and email notices; a dashboard figure; a count of returns, by person or as a quality
  indicator; records of nonconformance and corrective action, which OpenBGA Lab Ops keeps ([open
  decision](#open-decisions) 13 and [Not planned](#not-planned)).

### Every case change in patient activity

A reviewer who opens a patient's report in [Access review](workflows.md#review-access-and-sign-findings)
finds the changes that later workflows record on the patient's cases: filing and loans, retention holds,
billing details and charge lines, codes, slide images and case identifiers, second reviews, registry
entries, sent reports, paper receipts and the case made from a portal order. A disposal or a charge export
is in the report of every patient it covers, with that patient's case numbers only. Older entries are
linked too.

- **Basis:** 45 CFR §164.312(b) (United States): mechanisms that record and examine activity in
  information systems that contain or use electronic protected health information; and
  §164.308(a)(1)(ii)(D): procedures to regularly review records of information system activity, such as
  audit logs and access reports. Neither names a report by patient. They bind the laboratory, not the
  software.
- **Depends on:** the workflows that record the changes (all built).
- **Patient information:** none new. An entry shows the action, the record type and key, the case number and
  the patient number. It never shows a borrower or a purpose, a reason, a bill-to party or coverage detail,
  a charge or clinical code, another system's identifier or address, or the question and reply of a second
  review.
- **Leaves out:** changes that name no case: set-up records, opening, correcting, closing or reopening an
  outage, creating or moving an archive box, the start or end of a processing run, the start of a stain run,
  one abandoned with no slide counted, and the lots on a run; signing a review; selection for rescreening,
  which is kept out of patient reports on purpose; the submission of a portal order, and opening the order
  itself, whose access record names no case or patient; alerts; new roles or permissions.

### Finding a case by another system's number

Staff [find a case in **Cases**](workflows.md#record-identifiers-from-other-systems) by a whole number another
system gave it, such as the order or encounter number a hospital quotes when it calls about a specimen.
Capitals do not matter. Signed-out, cancelled and clinical cases are found too, and a removed identifier no
longer finds its case.

- **Depends on:** [Case identifiers from other systems](#case-identifiers-from-other-systems) (built).
- **Patient information:** an order or encounter number can lead to the patient in the other system. Every
  staff role that can open the case already reads it there, except on a cancelled case, whose identifiers
  page does not open. A search can therefore show that a cancelled case carries the number typed. The rows
  do not show an identifier or say that one matched. The typed text is in the page's address, as a search by
  reference is, so the browser's history and a hosting provider's log can hold it.
- **Leaves out:** the patient's identifiers, which staff look up under [Patients](workflows.md#patients);
  search by part of an identifier; a filter by system or scheme; a warning when two cases carry one
  identifier; the client portal; assistant look-ups; new roles or permissions.

### Second reviews that wait for a pathologist

Each pathologist [sees the second reviews that wait for
them](workflows.md#find-the-second-reviews-that-wait-for-you). **Second reviews asked of me** on the
dashboard opens the requests waiting for their reply. **My second reviews to close** opens a panel on their
**Worklist** with the requests on their cases that have a reply or can no longer get one, for example because
the reviewer's account was deactivated. An open request holds the sign-out, and it is never in two people's
counts.

- **Basis:** RCPath G133 §5 (United Kingdom, a recommendation): when a final report is significantly
  delayed, for example by referral to another colleague, the laboratory tracks the case to flag that the
  report is still outstanding. CAP and ADASP (United States, 2026) recommend that case reviews finish in
  time to help the patient's care. Neither asks for a dashboard figure.
- **Depends on:** [Second review before sign-out](#second-review-before-sign-out) (built).
- **Patient information:** none new. The figures give counts and ages. The panel gives case numbers, part
  letters, people and times, never the question, the reply, a diagnosis or anything about the patient.
- **Demonstration:** it has one pathologist and nobody to ask, so both figures read 0 there ([open
  decision](#open-decisions) 20).
- **Leaves out:** requests still waiting for a colleague's reply, which the case shows; a mark on Worklist
  rows; a figure for supervisors; deadlines, reminders and email notices; naming another reviewer on an open
  request; changes to who may ask, reply, close or sign; new roles or permissions.

### Closing a portal order that will not be accessioned

Staff [close a portal order](workflows.md#close-or-reopen-a-portal-order) when the practice withdraws it or
sends another in its place, and can reopen it, for example when the specimens arrive after all. A closed
order takes no case and leaves the orders still waiting. For a replacement the form shows the other order
before anything is saved. The practice sees Withdrawn or Replaced and the date. The order as submitted, and
each closing and reopening with its person, time and reason, are never changed or deleted.

- **Basis:** the ONC SAFER guide on test results (United States, August 2024, a recommendation), practice
  2.1: an electronic health record can track the status of every test-related order, which helps to detect
  problems in processing orders. It does not mention withdrawn orders.
- **Depends on:** [Accession from a portal order](#accession-from-a-portal-order) (built).
- **Patient information:** none new. The staff pages for orders still show no patient. The form asks staff to
  keep patient details out of the reason. The practice never sees the reason, which may hold staff notes.
- **Demonstration:** an earlier order for the same invented patient, replaced by one of the two the
  demonstration had. A demonstration that already exists gains no order.
- **Leaves out:** the practice closing or changing its own order ([open decision](#open-decisions) 21);
  [linking an order to a case accessioned without
  it](#linking-a-portal-order-to-a-case-accessioned-without-it) (built); [a figure and list for orders that
  wait too long](#portal-orders-past-the-laboratorys-limit) (built); closing an order automatically or
  several at once; email notices; new roles or permissions.

### Linking a portal order to a case accessioned without it

Staff [link a portal order to a case accessioned without
it](workflows.md#link-a-portal-order-to-a-case-accessioned-without-it), open or signed out, for example one
accessioned from a [paper receipt](#paper-receipts-after-an-outage). The form shows the order beside the
case before anything is saved, and nothing on the case changes. The order then counts as accessioned and its
requisition as on file, and the practice sees the case number. A wrong link is removed with a reason, also
after sign-out. The order, each link and each removal are never changed or deleted.

- **Basis:** the ONC SAFER guide on test results (United States, August 2024, a recommendation), practice
  2.1: an electronic health record can show whether orders were received and specimens collected. 42 CFR
  §493.1241(a) (United States): the laboratory has a written or electronic request for patient testing.
  Neither mentions linking a request afterwards.
- **Depends on:** [Accession from a portal order](#accession-from-a-portal-order) and [Closing a portal
  order](#closing-a-portal-order-that-will-not-be-accessioned) (both built).
- **Patient information:** the comparison shows the patient on the order and the patient on the case, so
  it needs Can view patient information and any required confirmation. It leaves an access record for the
  order and for the case's patient. The form asks staff to keep patient details out of the reason.
- **Demonstration:** one more order, for the invented patient of a demonstration case accessioned without
  it, linked to that case. A demonstration that already exists gains no order.
- **Leaves out:** suggesting a case for an order; linking while accessioning from a paper receipt; removing
  the link of a case accessioned from its order; several orders for one case; clinical, cytology and
  consultation cases; email notices; new roles or permissions.

### Portal orders past the laboratory's limit

Staff [see the portal orders that have waited too long for a
case](workflows.md#follow-up-on-late-portal-orders). A practice submits an order after it collects the
specimens, so an order without a case can mean that they were lost, left at the practice or accessioned
without it. An administrator sets how many calendar days from collection an order may wait. The Accessioning
and client services dashboard then counts the late orders and opens them in **Portal orders**, which can be
filtered to them and shows how long each order has waited.

- **Basis:** the AHRQ WebM&M commentary "Specimen Almost Lost" (United States, November 2017, a
  recommendation): reconciling specimens between high-volume ordering providers and the laboratory alerts
  staff to pending specimens and identifies missing ones in a timely manner. The Pennsylvania Patient Safety
  Advisory (United States, September 2005, a recommendation) suggests comparing the specimens expected from
  operating room schedules with those received. The ONC SAFER guide on test results (United States, August
  2024, a recommendation), practice 2.1: tracking orders helps to detect problems in processing them. None
  of these passages names a number of days, so the laboratory sets its own.
- **Depends on:** [Accession from a portal order](#accession-from-a-portal-order), [Closing a portal
  order](#closing-a-portal-order-that-will-not-be-accessioned) and [Linking a portal
  order](#linking-a-portal-order-to-a-case-accessioned-without-it) (all built).
- **Patient information:** none new. The figure gives a count and a date, and the list and the order's page
  show days and whether the order is late. None of them shows the patient.
- **Demonstration:** a marked limit of 7 days and one more order for an invented patient, collected 12 days
  before. A demonstration that already exists gains neither.
- **Leaves out:** recording a call to the practice about an order; anything new in the client portal; email
  notices and reminders; a limit for each organization or priority; a figure for other roles; a quality
  indicator; orders other than surgical pathology; new roles or permissions.

### Reports the ordering practice has not opened

Staff [see the signed reports that nobody at the ordering practice has opened in the
portal](workflows.md#follow-up-on-unopened-reports). Each portal account sees its own unopened reports for 30
days, but if a report-ready notice is missed, or the one person who reads reports is away, the laboratory did
not find out. An administrator sets how many calendar days from signing a report may wait. The Accessioning
and client services dashboard then counts the late versions, and **Reports not opened** lists every version
that waits until the practice opens it, an amendment replaces it, or its print or fax delivery to the
practice is recorded.

- **Basis:** the ONC SAFER guide on test results (United States, August 2024, a recommendation written for
  electronic health records). Practice 3.1: organizations monitor whether clinicians acknowledge test
  results. Practice 2.5, on workflows where results, especially critical ones, are easily mishandled: when the
  ordering provider does not acknowledge a result, a responsible clinician in the ordering practice is
  notified. A hospital laboratory in Spain (Biochemia Medica, 2016, a study) found in its own system that
  7,924 of 319,064 emergency requests (2.5%) were never reviewed. Those were biochemistry and hematology
  requests, not pathology. The guide's example periods, two business days and one week, are not defaults here:
  the laboratory sets its own.
- **Depends on:** [Copy-to clinicians and report delivery
  records](#copy-to-clinicians-and-report-delivery-records) and the portal's signed reports (both built).
- **Patient information:** none new. The list shows version numbers, the ordering organization and site,
  priority and times, never the patient or the report's text. Whether and when a report was first opened comes
  from the access records. Staff do not see which account opened it ([open decision](#open-decisions) 22).
- **Demonstration:** a marked limit of 3 days. The sealed demonstration starts each day without signed
  reports, so a visitor sees a report they sign in the list, and the figure reads 0.
- **Leaves out:** reports that no account of the ordering organization could open at signing, other than the
  amendments of a version still listed; reports signed before this was built; Portal copies to other
  organizations; whether another system that receives [outbound
  messages](#outbound-message-outbox-and-resend) showed the report to anyone; dismissing a version, or a call
  record that does so; reminders and email to the practice; a limit for each organization or priority; a
  quality indicator; anything new in the client portal; new roles or permissions.

### Agreement on second reviews

A reviewer who replies to a [second review](#second-review-before-sign-out) [says whether they agree with the
drafted diagnosis](workflows.md#ask-for-a-second-review): **Agreement**, **Minor discrepancy**, **Major
discrepancy** or **Opinion only**. The case shows the answer with the reply. **Second review agreement** in
**Quality indicators** [counts the answers by month](workflows.md#review-monthly-quality-indicators), with the
share in agreement, and each count opens its replies. The laboratory decides what makes a discrepancy minor or
major. The answer changes nothing about who may reply, close or sign, and nobody can change it once given.

- **Basis:** CAP and ADASP (United States, 2026, good practice statements). Statement 4: anatomic pathologists
  should periodically monitor and document the results of case review. Statement 5: when reviews show poor
  agreement within a defined area, they should take steps to improve it. The guideline's page says that
  laboratories are not required to follow it but are encouraged to. Neither statement names categories or an
  acceptable rate.
- **Depends on:** [Second review before sign-out](#second-review-before-sign-out) and [Quality indicators for
  supervisors](#quality-indicators-for-supervisors) (both built).
- **Patient information:** none new. The staff who read diagnosis drafts see the answer beside the reply. The
  monthly table and its lists show case numbers, case types, part letters, request numbers, times and the
  answer, never the question, the reply, a diagnosis, who asked or replied, or anything about the patient.
- **Demonstration:** it has one pathologist and nobody to ask, so every month reads 0 there ([open
  decision](#open-decisions) 20).
- **Leaves out:** a breakdown by reviewer or pathologist, and any comparison between people; a breakdown by case
  type on its own page; a target or an acceptable rate; the share of cases that were reviewed; correcting an
  answer once given; review after sign-out; choosing cases for review; [cytology
  rescreening](#rescreening-of-negative-gynecologic-cases),
  [correlation](#correlation-with-histology-and-the-five-year-look-back) and [intraoperative
  consultations](#intraoperative-consultations), which have their own outcomes; a dashboard figure; export; new
  roles or permissions.

### Accessibility conformance review

[Accessibility](accessibility.md) says what was checked with an automated tool and with the keyboard,
what was corrected and which problems are known. A browser journey checks every page the
demonstration leads to, at a desktop and a phone width in both themes, and other journeys can check
the pages they open.

- **Basis:** 28 CFR §35.200 (WCAG 2.1 Level AA for web content of state and local governments, from
  2027-04-26 or 2028-04-26 by population; United States): a buyer's obligation that sets the design
  target.
- **Depends on:** nothing unbuilt.
- **Patient information:** none.
- **Leaves out:** a conformance claim without an outside audit; a trial with a screen reader; the
  accessibility of report PDFs.

## Why this order

The laboratory can issue a signed surgical pathology report, and the referring practice can
retrieve it in the portal. Staff can also record requisition problems, contact the sender and hold
affected work. [Dashboards](#dashboards) show current work. Supervisors can also open the
records behind [monthly quality indicators](#quality-indicators-for-supervisors).

Assistant access was added on 2026-12-09 ([open decision](#open-decisions) 14). People who use an AI
assistant for their work want it to look up where a case stands without copying text by hand, and
the Model Context Protocol is the common way an assistant connects to an application. The server is
part of the application, is off until the laboratory switches it on, and acts as the signed-in
person with that person's permissions. Its three items, for staff accounts, came after access
review ([open decision](#open-decisions) 15), so that sign-out, reports and the workspace where
reviewers read access records exist first. Connections, the set-up look-ups and case work are
built: an assistant the laboratory allows can find and open a case and read the grossing queue,
the microtomy queue and a pathologist's own worklist, and, behind further settings, one case's
clinical text, one detail at a time of its patient's identity, one patient found by number or
identifier, a case's clinical age at collection, a part's container label and, with both, one
signed report version's text. In this product nearly
every answer is patient information: a case number with its dates points to one patient's record
whether or not a name is sent. So nothing about a case reaches an assistant until the laboratory has
recorded, for that assistant, that an agreement covers it, and each further kind of content is a
setting that starts off. Each call is checked as the person stands at that moment, by the rules of
the page that shows the same record. Nothing is accessioned, grossed, diagnosed, signed out or
released through an assistant, and assistant access adds no figure of its own.

See the [product scope](product.md) for the boundaries of the first version and the
[workflow guide](workflows.md) for steps staff and clients can try now. The project reviews
[dependencies and open decisions](#how-work-is-taken-from-this-list) before starting each item.
Reviewed 2026-12-08.

## Next

### Structured findings on cases and reports

Choose a template version for a part on the diagnosis page and record answers as question and
answer pairs. Keep the selected version with the part. Refuse sign-out while any required item
is unanswered. Print the findings together in the report, one item per line. After sign-out use
an addendum or amendment for changes. Count completeness by template and month.

- **Basis:** Commission on Cancer, Optimal Resources for Cancer Care, 2020 Standards, Standard 5.1
  (synoptic format as diagnostic parameter pairs; binds accredited cancer programs, not the
  software; United States). Read the cited text again before building.
- **Depends on:** [Structured report templates](#structured-report-templates) and [Amended reports](#amended-reports) (both built).
- **Patient information:** answers are clinical findings (rule 4).
- **Leaves out:** staging calculations; registry messages.

## Later

After the first version, [second review](#second-review-before-sign-out) came first because
the pathologist's worklist, draft history and sign-out were already in place. Referring practices
can now [submit an order](#surgical-pathology-orders-in-the-client-portal) before specimens
arrive, and staff [accession the case from it](#accession-from-a-portal-order). They can also
[trace a reagent lot to slides](#reagent-and-antibody-lots-on-stain-runs),
[match paper receipts to cases after an outage](#paper-receipts-after-an-outage),
[open a slide's image from its case](#external-systems-and-slide-image-links),
[record the numbers other systems give a case](#case-identifiers-from-other-systems),
[name the system a patient's identifier comes from](#patient-identifiers-from-other-systems),
[print the site of a remote review on the report](#remote-review-records),
[download a signed report as data](#machine-readable-copy-of-each-report-version),
[send it to another system](#outbound-message-outbox-and-resend),
[queue reportable tumors for a registry](#reportable-tumors-list-and-registry-queue),
[sign in through the laboratory's own provider](#single-sign-on-for-staff) and
[import setup records from files](#import-of-clients-clinicians-and-the-catalog). Supervisors can
[set up clinical sections and tests](#clinical-sections-and-tests-with-result-components) with
[reference intervals](#reference-intervals-by-sex-and-age), and accessioning staff can
[record clinical cases with their specimens](#clinical-cases-and-their-specimens) and
[order tests on them](#clinical-test-orders). Staff the laboratory names
[record the results](#clinical-test-results), and a second person
[reviews them](#review-of-clinical-results). The laboratory's rules say [how long clinical specimens
are kept](#retention-of-clinical-specimens), and a pathologist [signs the
report](#report-of-clinical-results) and [amends it when a result was
wrong](#correction-of-a-signed-clinical-result). The project has also [reviewed the pages for accessibility](#accessibility-conformance-review).

Pathologists [find the clinical cases ready to sign](#clinical-cases-ready-to-sign) and [the
corrected results that wait for an amendment](#corrected-results-waiting-for-an-amendment). Staff [flag a
clinical result that needs a call](#calls-about-clinical-results) and record the call. A reviewer can
[return a clinical result to be checked again](#returned-clinical-results). Send-outs, further work and
consultation returns [leave out material that is lent or disposed
of](#later-work-on-lent-or-disposed-of-material). Reviewers [find every change to a patient's cases in the
patient's activity report](#every-case-change-in-patient-activity). Staff [find a case by the number another
system gave it](#finding-a-case-by-another-systems-number). Pathologists [see the second reviews that wait
for them](#second-reviews-that-wait-for-a-pathologist). Staff [close a portal
order](#closing-a-portal-order-that-will-not-be-accessioned) the practice withdrew or replaced, and [link one
to a case accessioned without it](#linking-a-portal-order-to-a-case-accessioned-without-it). They also [see which
orders have waited too long](#portal-orders-past-the-laboratorys-limit), and [which signed reports the
ordering practice has not opened](#reports-the-ordering-practice-has-not-opened). Second reviewers [record
whether they agree with the draft](#agreement-on-second-reviews), and supervisors see the answers by month.

The plans below start with [send-outs that wait for a report](#send-outs-that-wait-for-a-report). They
include exchange with other systems,
[multiple languages](#multiple-languages) and [showing results with their reference
intervals](#results-with-their-reference-intervals).
[HL7 v2 reports](#hl7-v2-reports-to-a-clinician-system) and
[registry messages](#registry-pathology-messages) each need a testing partner.

### Send-outs that wait for a report

Show staff which send-outs still wait for the other laboratory's report, and which have waited too long.
[Send-outs](#send-out-tests-to-another-laboratory) are listed only on their own case today. No page lists them
across cases, no limit says when a report is late and no dashboard figure counts them. If a report never
arrives, staff find out only when someone opens that case or asks.

- **Basis:** 42 CFR §493.1291(h) (United States): when a laboratory cannot report results within its
  established time frames, it must determine, based on the urgency of the tests, the need to notify the
  appropriate individuals of the delay. The WHO laboratory quality handbook (international, 2011, guidance)
  says to keep a record of all samples referred, to record the results received for each and to monitor
  turnaround times. The Royal College of Pathologists' G133 (United Kingdom, February 2026, a
  recommendation) names referral to another centre as an example of a delay, and says to track the case so
  that an outstanding final report is flagged. None of these passages names a number of days, so the
  laboratory sets its own.
- **Depends on:** [Send-out tests to another laboratory](#send-out-tests-to-another-laboratory) (built).
- **Patient information:** none new. The list shows the send-out number, destination, **Test as written**, dates,
  priority and counts, which every staff role already reads on the case. It never shows the patient, the
  outside report's number or its PDF.
- **Acceptance, waiting:** a send-out has a current original when its latest original is not withdrawn, including
  one that needs review after a patient move. It waits for a report while its request is open, its case is not
  cancelled, it has no current original and nobody has stopped the wait for the withdrawal of its latest original
  (below). Returned material changes nothing. The wait counts from **Date sent** as last corrected, also after a
  withdrawal. It is worked out when read, so send-outs recorded before the upgrade count too.
- **Acceptance, limit:** an administrator sets **Days before a send-out report counts as late** in **Laboratory
  profile**, in whole calendar days, with a reason, as for the other time limits. It starts unset and the
  software ships no value. A waiting send-out is late when more than that many days have passed since the date
  sent, by the laboratory's calendar. On the last day of the limit it is not late yet. A change of the limit
  applies at once.
- **Acceptance, list:** **Send-outs** in the sidebar, shown to every staff role, lists the send-outs of every case
  the reader can open: the waiting ones first, oldest date sent first, then the others, latest date sent first.
  Each row shows one report state. It is **Waiting**, as above, with **Original withdrawn** where that is why;
  **Received** when there is a current original, even on a cancelled case; and otherwise **No longer expected**:
  the request was cancelled or voided, the case was cancelled, or the wait was stopped. Waiting rows show the
  days waited, and **Past limit** in words when late. Every row shows how many items are still out. The list can
  be filtered by report state, limit, items still out, destination, date sent and priorities ahead of the
  default. Each row opens the send-out, which shows the same state, days and words.
- **Acceptance, figure:** the Accessioning and client services dashboard shows **Send-out reports past the
  laboratory's limit** under **At risk**, with the earliest date sent and the count ahead of the default
  priority. Each count opens **Send-outs** with exactly the records it counted. Demonstration records are
  counted and marked, as in the list. While no limit is set the figure is hidden, **Queue definitions** says
  where to set it, and the list works but marks nothing late and does not offer the limit filter.
- **Acceptance, ending a wait:** a wait ends when an original is received, or when the report request is cancelled
  or voided under today's rules. Once any original was recorded a request can no longer be cancelled or voided,
  so a send-out whose only original was withdrawn for good would stay late forever. For a send-out that waits because
  its latest original was withdrawn, supervisors and administrators get **Stop waiting**, with a reason. It does not
  need **Can view patient information**, because it shows nothing about the patient. The record is attributed,
  audited and never changed or deleted, and the send-out shows who stopped the wait, when and why. It belongs to
  that one withdrawal. It changes nothing else: the request stays open, another original can still be received,
  and signed summaries and their review keep their rules. If a later original is withdrawn too, the send-out
  waits again. The service and the database refuse the record when the latest original is not withdrawn, when
  that withdrawal already has one and when the case is cancelled.
- **Acceptance, help:** the page help and the workflow guide say what to do about a late report: ask the other
  laboratory, decide whether the client should be told of the delay, then receive the report or cancel the
  request. They say that receiving the original needs **Can view patient information**, and that a received
  original still needs its [local summary](workflows.md#sign-a-local-send-out-summary). They say who can cancel a
  request, because accessioning staff cannot, and that a cancelled request cannot be reopened and takes no
  later original. For a withdrawn original that will not be replaced, they say that a supervisor or
  administrator can use **Stop waiting**, and that it cannot be undone.
- **Acceptance, tests:** PostgreSQL tests cover the last day of the limit and the day after in the laboratory's
  time zone, a corrected date sent, a replaced original, a withdrawn one with an earlier one behind it, a
  patient move, a cancelled request with an item still out, a voided send-out, and a cancelled case with and
  without an original. For **Stop waiting** they cover each refusal, a role that may not use it, an original
  received at the same moment, one received afterwards and then withdrawn, an earlier original withdrawn
  after the wait was stopped, which changes nothing, and a signed summary that still asks for its review. The
  figure and the list give the same number, and the list runs the same number of queries with 1 send-out and 40.
- **Acceptance, journey:** at phone and desktop widths, a browser journey sets the limit, opens the figure, opens
  a late send-out from the list and receives its original, and the figure goes down by one.
- **Demonstration:** in the sealed demonstration, a limit of 7 days marked as a demonstration value, and one more
  invented case received 12 days before, with a block sent out that day and no report. The cases seeded today are
  either too recent or used by a walkthrough. A demonstration that already exists gains neither.
- **Leaves out:** any change to who can cancel or void, or when; undoing **Stop waiting**; a limit for material that
  has not come back; originals that wait for a local summary; a limit for each destination, test or priority; an
  expected date for each send-out; turnaround figures for a referral laboratory and a quality indicator; a record
  of the call to the other laboratory or the client; email notices and reminders; electronic exchange; anything in
  the client portal or for an assistant; new roles or permissions.

### HL7 v2 reports to a clinician system

Send HL7 v2 result messages with embedded PDFs for signed versions to one health record system.
Use the outbox and OpenBGA Interface Engine, by file or MLLP.

- **Depends on:** [Outbound message outbox and resend](#outbound-message-outbox-and-resend) (built).
- **Patient information:** messages carry the report to an authorized destination; outbox rows hold
  identifiers only.
- **Leaves out:** orders from health record systems (Exploring).
- **Skip until:** a laboratory and its clinician system agree to test it with the project ([open
  decision](#open-decisions) 11).

### Registry pathology messages

Send NAACCR version 5.1 pathology messages from the registry queue to one state registry through
the outbox.

- **Depends on:** [Reportable tumors list and registry queue](#reportable-tumors-list-and-registry-queue) (built).
- **Patient information:** as for the previous item.
- **Leaves out:** other registries; synoptic data in messages.
- **Skip until:** a state registry and a laboratory agree to test it with the project ([open
  decision](#open-decisions) 11).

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

### Results with their reference intervals

Show a [recorded result](#clinical-test-results) with the laboratory's reference interval for the
patient's sex and age. Keep the interval with the result and print it in the report.

- **Depends on:** [Reference intervals](#reference-intervals-by-sex-and-age) and
  [Report of clinical results](#report-of-clinical-results) (both built).
- **Patient information:** as for surgical cases; results are clinical data (rule 4). An interval's
  age range can narrow the patient's age below the range every reader sees.
- **Leaves out:** instrument interfaces, runs and quality control statistics, microbiology,
  critical values beyond the call log.
- **Skip until:** the maintainers decide who sees an interval's age range ([open
  decision](#open-decisions) 18).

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
| Direct cassette and slide printing | Where do [PDF labels](workflows.md#print-specimen-labels) fail? Try one printer on the laboratory's stock. Check that identifiers scan and staff can distinguish a failed job from a reprint. |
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
| Whole-slide image viewing, storage and analysis | A separate image system handles these tasks. [Links to slide images](#external-systems-and-slide-image-links) are built |
| Claims, payments, denials and collections | The laboratory handles these in its billing system. [Charge export](#charge-lines-and-their-export) is built |
| Blood bank and transfusion | Out of scope for this product |
| Dictation and speech recognition | Other tools do this |
| Document control, training, competency, proficiency testing, internal audits and corrective action | OpenBGA Lab Ops keeps quality records for a laboratory |
| A patient portal | Portal reports are for authorized clients. The laboratory handles patients' requests through its own process |
| AI features inside the application, where it would call a model to draft, summarize, sort or decide | Not asked for by evidence, and they would add a data processor the laboratory did not choose. [Assistant access](assistant-access.md) differs: the application calls no model, and the laboratory chooses which assistant, if any, connects |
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
2. Limit [portal reports](workflows.md#find-cases-and-download-signed-reports) and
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

The dashboards include these figures for [requisition follow-up](workflows.md#record-requisition-deficiencies-and-oral-requests),
[case delays](workflows.md#review-monthly-quality-indicators), [report delivery](workflows.md#find-report-versions-awaiting-delivery),
[stain controls](workflows.md#record-stain-runs-and-controls),
[amended reports](#amended-reports),
[clinical cases ready to sign](#clinical-cases-ready-to-sign),
[second reviews](#second-reviews-that-wait-for-a-pathologist),
[corrected results](#corrected-results-waiting-for-an-amendment), [significant findings](#significant-findings-and-the-call-log),
[further work](#further-work-ordered-from-the-microscope),
[cytology screening and workload](#cytotechnologists-dashboard),
[loans](#loans-and-retrievals),
[outbound messages](#outbound-message-outbox-and-resend) and
[reportable tumors](#reportable-tumors-list-and-registry-queue).

| Figure | Page and section | What it counts | Opens |
| --- | --- | --- | --- |
| Delayed cases | Laboratory supervisor, Work in progress by stage | Open cases past the laboratory's limit in calendar days since receipt. Hidden until the laboratory sets its limit. | Delayed cases in that stage, received before the date shown |
| Further work | Laboratory supervisor, Work in progress by stage | One open case with at least one outstanding order placed before sign-out. Age starts at case receipt. The delayed subset uses the laboratory's case delay limit. | Cases at Further work, with the corresponding receipt cutoff for Delayed cases |
| Requisition holds | Laboratory supervisor, At risk | Each case with a hold on the case or a part counts once. Age starts at the earliest hold still open. | Requisition holds |
| Open deficiencies | Accessioning and client services, Work | Each unresolved issue, including administrative follow-up after sign-out. The holding count covers issues that hold the case or a part. Age starts when the issue was raised. | Deficiencies |
| Oral requests past the laboratory's limit | Accessioning and client services, At risk | Requests awaiting written authorization beyond the laboratory's limit, including signed cases. Age starts at receipt in laboratory calendar days. The figure is hidden until the laboratory sets its limit. | Oral requests, Past the limit |
| Portal orders past the laboratory's limit | Accessioning and client services, At risk | Each portal order without a case, and not closed, beyond the laboratory's limit. Age starts at the collection date in laboratory calendar days. No priority count, because an order has no priority. The figure is hidden until the laboratory sets its limit. | Portal orders, Past the limit |
| Reports not opened past the laboratory's limit | Accessioning and client services, At risk | Each signed version that no portal account of the ordering organization has opened, beyond the laboratory's limit. Age starts at signing, or at the signing of the unopened version it amends, in laboratory calendar days. The figure is hidden until the laboratory sets its limit. | Reports not opened, Past the limit |
| Addenda and amended reports | Portal Home, Work | Each addendum or amendment the account can access, signed today or in the preceding 29 dates in the laboratory's time zone through calculation time, including opened versions. Age starts at signing. | Cases, Addendum or amended |
| Cases held for a requisition problem | Portal Home, At risk | Each case within the account's grant with a hold on the case or a part counts once. Age starts at the earliest hold still open. | Cases, On hold |
| Report versions not delivered | Accessioning and client services, Work | Each signed version with a print or fax destination still waiting counts once. Age starts at signing. | Versions not yet delivered by hand |
| Slides to stain again after a control | Histotechnologist: At risk | Eligible slides whose latest counted run, excluding abandoned runs, ended with a missing or unacceptable result. Each slide counts once. The wait starts at that run's end. | Stain runs, Control not acceptable. The priority count opens the same list filtered ahead of the laboratory default. |
| My amendments not signed | Pathologist, Work | Each draft the pathologist opened on a version that still has no replacement, while they have signing authority and case access. Drafts with saved identification corrections also require Can view patient information. Drafts with saved gynecologic findings corrections also require Can supervise cytology. Age starts at opening. | Worklist, Amendments |
| Second reviews asked of me | Pathologist, Work | Each open second review waiting for the reader's reply on a case in review. Age starts at the request. The priority count has no link, because the panel has no filter. | Worklist, Second reviews asked of you |
| My second reviews to close | Pathologist, Work | Each open second review, on a case in review assigned to the reader, that has its reply or can no longer get one. Age starts at the reply, or at the request when no reply can come. The priority count has no link, because the panel has no filter. | Worklist, Second reviews to close |
| Clinical cases ready to sign | Pathologist, Work | Each clinical case at Ready for review, on hold or not, while the reader holds Can sign out cases. Age starts at case receipt. | Worklist, Clinical cases |
| Amended reports without a client notice | Accessioning and client services, At risk | Each amended version with no current record of who at the ordering client was told, including replaced versions. Age starts at signing. | Amended reports, Client not told |
| Corrected results waiting for an amendment | Pathologist, At risk | Each signed clinical case the pathologist can amend whose latest original or amended report gives a result since corrected and reviewed. Age starts at the earliest review among the latest results that wait. | Worklist, Corrected results |
| My significant findings without a call | Pathologist, At risk | Each assigned case with at least one active finding without a current linked communication. Age starts at the earliest such flag. | Outstanding findings, Mine |
| Clinical findings without a call | Pathologist, At risk | Each clinical case with at least one active finding, on a result or in words, without a current linked communication, while the reader holds Can sign out cases. Age starts at the earliest such flag. | Outstanding findings, Clinical |
| Significant findings without a call | Laboratory supervisor, At risk | Each laboratory case with at least one active finding without a current linked communication. Age starts at the earliest such flag. | Outstanding findings, All |
| My cases waiting for further work | Pathologist, Work | Each case assigned to the reader with an open order before sign-out, or each signed case with an open order placed by the reader while they hold Can sign out cases. Age starts at the earliest qualifying order. | Worklist, Further work |
| Further work to cut and stain | Histotechnologist, Work | Each outstanding order before or after sign-out, grouped into Levels and recuts, Special stains, Immunohistochemistry and In situ hybridization. Age starts at the earliest order in the group. | Further work to cut and stain, filtered by request group |
| Gynecologic cases to confirm | Pathologist, Work > Cytology supervision | Each open case with a current gynecologic screening that is clear for confirmation, including cases needing assignment or reassignment. Shows the number ahead of the default priority and the oldest current screening. Requires direct Pathologist membership and both signing and cytology supervision capabilities. | [Screening, Awaiting confirmation](workflows.md#find-gynecologic-screening-work) |
| Rescreens that changed the category | Staff with Can supervise cytology, Work > Cytology supervision | Each open case with a current rescreen awaiting a decision, including a prior unresolved category change followed by a matching rescreen. Shows the number ahead of the default priority and the oldest current rescreen. | [Rescreening, Changed](workflows.md#find-and-record-rescreens-and-decisions) |
| Correlations and look-back reviews open | Staff with Can supervise cytology, Work > Cytology supervision | Each pending case pair within the reader's scope. Shows the number ahead of the default priority and the oldest finding signature, both based on the case that opened the review. A pair counts as demonstration work if either case is marked. | [Correlations and look-back reviews, Open](workflows.md#find-correlations-and-look-back-reviews) |
| Workload limits due for reassessment | Staff with Can supervise cytology, Work > Cytology supervision | Active screeners and rescreeners whose assessed limit is overdue or due through 14 laboratory dates from today. Shows the configured reassessment period. | [Workload limits, Due for reassessment](workflows.md#assess-and-review-personal-limits) |
| Retrieval requests | Histotechnologist, Work | Each request with no loan recorded and not cancelled. Age starts when the request was recorded. | Loans and retrievals, Requested |
| Overdue loans | Histotechnologist, Work | Each loan with a block or slide still out after its return date, in laboratory dates. Age starts at the return date. | Loans and retrievals, Overdue |
| Cases without a bill-to party | Billing, Work | Each open case with no bill-to party recorded, including a case with coverage details but no party. Age starts at receipt. | Cases, Open, Bill-to party None |
| Charge lines to review | Billing, Work | Each charge line neither reviewed nor voided. Age starts at the oldest service date. | Charge lines, To review |
| Ready lines not exported | Billing, Work | Each reviewed charge line not voided that no export has taken. Age starts at the oldest service date. | Charge lines, Ready |
| Signed-out cases without a charge line | Billing, At risk | Each case signed out before the laboratory's working day before today (yesterday while the working week is not set) with no charge line that is not voided. Age starts at the earliest signing. | Cases, Signed out, Charge line None a laboratory day after sign-out |
| Reportable cases to report | Laboratory supervisor, Work | Each signed case waiting for an outcome, once for each registry. Age starts when its report was signed, or the earlier one it replaced in the queue. | Reportable cases, To report |
| Outbound messages that failed | Administrator, At risk | Each message to an export target that failed for good and was not resent. Age starts at the first attempt. | Outbound messages, Failed |
| Turnaround within target | Laboratory supervisor, Performance | Cases first signed in the last complete month on or before their due date, as a share of cases first signed that month with a target, beside the month before. Hidden until the working days are set and a target is active. | First reports signed within target, for that month |

Later items added these figures to the dashboard pages that are built:

| Figure | Page and section | What it counts | Opens | Added by |
| --- | --- | --- | --- | --- |
| Overdue and due today | Pathologist: Columns of my work figures | My cases past their due date, and due today | Worklist, with that due state | [Turnaround targets and due dates](workflows.md#turnaround-targets-and-due-dates) (built) |
| Overdue and due today | Laboratory supervisor: Work in progress by stage, columns | Cases past their due date, and due today, by stage | Cases, with that status and due state | [Turnaround targets and due dates](workflows.md#turnaround-targets-and-due-dates) (built) |

### Planned cytology dashboard figures

The [correlation workflow](#correlation-with-histology-and-the-five-year-look-back) now has
its open review figure under **Work > Cytology supervision**. Comparisons between screeners
belong to [Annual cytology statistics](#annual-cytology-statistics).

### Quality indicators for supervisors

Supervisors and administrators can [review the monthly figures](workflows.md#review-monthly-quality-indicators)
for this month to date and the previous 12 complete months. Each count opens its records.
The laboratory chooses its objectives and interprets the figures.

An administrator can set **Days before a case counts as delayed** in **Laboratory profile**.
The limit starts unset. The demo uses 20 calendar days as an example. The current limit applies
to every month and to **Delayed cases** on the supervisor dashboard. The figures and lists
exclude patient details. They include no benchmarks, cytology program statistics or export. Only
Turnaround within target compares people: a month opens
[by case type and by the pathologist who signed](workflows.md#see-a-month-by-case-type-and-pathologist).

The final draft of ISO 15189:2022 (international, clauses 5.5 d and 8.8.2) informed the
choice and review of indicators across the testing process.
The Royal College of Pathologists' July 2013 proposals (United Kingdom, KPIs 6.4 and 6.5)
used calendar days from the procedure and covered cases still unreported after 20 days.
The College has since replaced those proposals. The laboratory measures delays here from receipt.
See [Sources](#sources) for the editions and dates consulted.

| Indicator | What it counts | Clock and period | Status or planned workflow |
| --- | --- | --- | --- |
| Delayed cases | Share of first sign-outs past the limit and number of open cases past the limit | Calendar days from receipt to first signing, month end or the current calculation, in the laboratory's time zone | Built |
| Requisition deficiencies | Issues raised per 100 cases received, by reason | Issues raised and cases received in the same month, counted independently | Built |
| Slides rejected | Share of checked or rejected slides that were rejected | Month of checking or rejection, counting each eligible slide once per month | Built |
| Turnaround within target | Cases whose first version was signed within the target for their case type and priority, as a share of cases signed in the month that have a target; cases without a target counted apart | Working days on the laboratory's calendar, from receipt or collection as the laboratory sets each target; month of signing | Built, with a [breakdown by case type and pathologist](workflows.md#see-a-month-by-case-type-and-pathologist). The breakdown also shows the median time in each stage. |
| Amended reports | Amended versions signed in the month for every 1,000 cases whose first version was signed in the month, by category | Month of signing. Several amendments can count for one case, including a case first signed in an earlier month. | Built |
| Significant findings communicated | Unretracted flags raised in the month, with and without a current linked communication at the cutoff, and the median hours to the first recording that still counts | From flag to first recording. Use the start of the next laboratory month or the calculation time for the current month. | Built. See [Significant findings and the call log](#significant-findings-and-the-call-log). |
| Second review agreement | Replies to second reviews given in the month, by whether the reviewer agreed with the draft, and agreement as a share of the replies that compared a diagnosis | Month of the reply, in the laboratory's time zone | Built. See [Agreement on second reviews](#agreement-on-second-reviews). |
| Intraoperative consultations | Reports within the laboratory's optional target as a share of all consultations, including pending. Shows signed agreement, deferred, minor and major outcomes, with pending shown separately. | Exact elapsed time from receipt to reporting. Uses laboratory month of receipt and the same calculation instant for every month. | Built. See [Intraoperative consultations](#intraoperative-consultations). |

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
| 4 | Whether to ask the publisher of the cancer protocols for a licence or a written answer on importing a laboratory's own protocol files | Laboratories build their own templates. Importing publisher files stays in Exploring. |
| 5 | Whether the product ships any terminology content, such as report section codes | No, until a maintainer reads each licence in full; the laboratory loads its own |
| 6 | Whether the product ships retention periods, turnaround targets or workload limits | No. The laboratory enters its own; the demonstration's are marked |
| 7 | Whether a signed report can be held back before the client sees it | No hold by default; a later item may add a hold with a recorded reason |
| 8 | Whether patients get portal accounts | No; patients' requests for reports follow the laboratory's process |
| 9 | Whether charge codes from licensed code sets may appear in the demonstration and tests | No: only invented charge codes, marked as demonstration values |
| 10 | Whether a cytotechnologist may release negative gynecologic cases | The laboratory sets eligible negative categories and authorizes each cytotechnologist. Both start empty |
| 11 | Whether to pursue HL7 reports to clinician systems and registry messages | Later, each waiting for a partner willing to test it |
| 12 | Which of the planned languages comes after English, and who reviews each | English only until chosen |
| 13 | Which OpenBGA product keeps nonconformance, equipment, competency and proficiency records for a pathology laboratory | OpenBGA Lab Ops; this product keeps holds, controls and the cytology program records |
| 14 | Whether an AI assistant may connect to the application | Decided 2026-12-09: yes, through a Model Context Protocol server that is off until the laboratory switches it on and acts as the signed-in person. The application still calls no model itself |
| 15 | Where assistant access sits in the order | Three items in Later, after access review. The maintainers can move them |
| 16 | Patient information through an assistant | None until the laboratory records, for one assistant, that an agreement covers it and switches case work on. Clinical text and patient identity are further settings, off at the start. The maintainers can drop part 3 |
| 17 | Whether an assistant may change anything | No. Every change stays in the application |
| 18 | Who sees the age range of the reference interval that applies to a patient | Nobody: a result shows no interval until this is decided |
| 19 | Who may flag a clinical result that needs a call, and record the call | Staff who hold Can record clinical results or Can review clinical results, and pathologists who hold Can sign out cases. Staff who can already record calls keep doing so |
| 20 | Whether the demonstration gets a second pathologist, so that a visitor can ask for a second review | No: it keeps one account for each staff role, and tests make the second account |
| 21 | Whether a portal account may withdraw its own order before the specimens arrive | No: the practice contacts the laboratory, as the portal says today, and staff close the order |
| 22 | Whether staff who follow up on unopened reports see which portal account opened one | No: they see whether and when the ordering organization first opened it. Who opened it stays in Access review |
| 23 | Who records whether a second review agreed with the draft | The reviewer, with the reply. The case's pathologist sees the answer and cannot change it |
| 24 | Which dashboard counts the send-out reports that are late | Accessioning and client services, whose staff receive the originals. Every staff role can open the list |
| 25 | Who may stop the wait for a send-out report after its original was withdrawn | Supervisors and administrators, the roles that can withdraw an original |

## Sources

The sources are U.S. federal texts unless another jurisdiction is listed. They explain the basis
for the planned work. Each laboratory identifies the rules, accreditation requirements and
contracts that apply to it.

| Source | Read | Note |
| --- | --- | --- |
| [42 CFR §493.2](https://www.ecfr.gov/current/title-42/part-493/section-493.2), authorized person | 2026-12-12 | eCFR text as of 2026-12-10. State law determines who may order, receive results or do both. |
| [42 CFR §493.1105](https://www.ecfr.gov/current/title-42/part-493/section-493.1105), retention requirements | 2026-12-12 | eCFR text as of 2026-12-10. Paragraph (a)(6) includes preliminary reports. Minimum periods include 10 years for pathology reports and histopathology slides, 5 for cytology slides and 2 for blocks. Keep tissue remnants until diagnosis. Read again on 2026-12-19 (govinfo, CFR as of 2025-10-01) before retention rules were built: reports count from the date of reporting, slides and blocks from the date of examination. |
| [42 CFR §493.1232](https://www.ecfr.gov/current/title-42/part-493/section-493.1232), specimen identification and integrity | 2026-12-08 | eCFR text as of 2026-12-01. Read again on 2026-12-29 (eCFR text as of 2026-12-23) before later work on lent or disposed-of material was planned: positive identification and optimum integrity from collection or receipt through completion of testing and reporting. |
| [42 CFR §493.1241](https://www.ecfr.gov/current/title-42/part-493/section-493.1241), test request | 2026-12-12 | eCFR text as of 2026-12-10. Written or electronic requests, requisition fields including Pap smear history, and accurate entry. For oral requests, seek written or electronic authorization within 30 days and keep it or document the attempts. Paragraph (a) was read again on 2027-01-01 (eCFR text as of 2026-12-30) before linking a portal order to an existing case was planned: the laboratory must have a written or electronic request from an authorized person. |
| [42 CFR §493.1242](https://www.ecfr.gov/current/title-42/part-493/section-493.1242), specimen submission, handling and referral | 2026-12-12 | eCFR text as of 2026-12-10. Paragraph (b) covers receipt date and time. Paragraph (c) covers referral to certified laboratories or those meeting equivalent requirements as determined by CMS. |
| [42 CFR §493.1252](https://www.ecfr.gov/current/title-42/part-493/section-493.1252) and [§493.1256](https://www.ecfr.gov/current/title-42/part-493/section-493.1256), reagents and controls | 2026-12-12 | eCFR text as of 2026-12-10. Reagent identification and expiry, checks by batch, lot and shipment, and documentation of controls. Paragraphs 493.1252(c) to (e) were read again on 2026-12-23 (govinfo, CFR as of 2025-10-01) before lots on stain runs were built. |
| [42 CFR §493.1273](https://www.ecfr.gov/current/title-42/part-493/section-493.1273), histopathology | 2026-12-08 | eCFR text as of 2026-12-01, as amended 2023-12-28. Controls, remnants, signatures, nomenclature |
| [42 CFR §493.1274](https://www.ecfr.gov/current/title-42/part-493/section-493.1274), cytology | 2026-12-08 | eCFR text as of 2026-12-01. Rescreening, correlation, five-year review, statistics, workload limits |
| [42 CFR §493.1282](https://www.ecfr.gov/current/title-42/part-493/section-493.1282), corrective actions | 2026-12-29 | eCFR text as of 2026-12-23. Corrective action policies are available and followed as necessary to keep the laboratory testing in a manner that ensures accurate and reliable results and reports, and all corrective actions taken are documented. The examples listed are about test systems, controls and storage. Read before returned clinical results were planned. |
| [42 CFR §493.1283](https://www.ecfr.gov/current/title-42/part-493/section-493.1283), test records | 2026-12-08 | eCFR text as of 2026-12-01 |
| [42 CFR §493.1291](https://www.ecfr.gov/current/title-42/part-493/section-493.1291), test report | 2026-12-08 | eCFR text as of 2026-12-01. Report content, release, alerts, referral, corrected reports, patient access. Paragraph (k) was read again on 2026-12-28 (eCFR text as of 2026-12-22) before the list of corrected results was planned: notify and issue corrected reports promptly, and keep both reports. Paragraph (a) was read again on 2026-12-28 (same text) before the list of clinical cases ready to sign was planned: an adequate system ensures that results are sent accurately, reliably and in a timely manner to the final report destination. Paragraph (g) was read again on 2026-12-28 (same text) before calls about clinical results were planned: immediately alert the requester and, if applicable, whoever is responsible for using the result when it indicates an imminently life-threatening condition, or panic or alert values. Paragraph (h) was read on 2027-01-02 (eCFR text as of 2026-12-30) before send-outs that wait for a report were planned: when results cannot be reported within the laboratory's established time frames, determine from the urgency of the tests the need to notify the appropriate individuals of the delay. |
| [45 CFR §164.312](https://www.ecfr.gov/current/title-45/part-164/section-164.312), technical safeguards (HIPAA Security Rule) | 2026-12-08 | eCFR text as of 2026-12-01, last amended 2013-01-25. Paragraph (b) was read again on 2026-12-30 (eCFR text as of 2026-12-28) before the change to patient activity was planned. |
| [45 CFR §164.308](https://www.ecfr.gov/current/title-45/part-164/section-164.308), administrative safeguards (HIPAA Security Rule) | 2026-12-30 | eCFR text as of 2026-12-28, last amended 2013-01-25. Paragraph (a)(1)(ii)(D) covers the regular review of records of information system activity. |
| For assistant access: the [Model Context Protocol specification](https://modelcontextprotocol.io/specification/2026-07-28), revision 2026-07-28, with its [changes](https://modelcontextprotocol.io/specification/2026-07-28/changelog), [transport](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http), [authorization](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization) and [tools](https://modelcontextprotocol.io/specification/2026-07-28/server/tools) pages and its [security guidance](https://modelcontextprotocol.io/docs/2026-07-28/tutorials/security/security_best_practices); [RFC 9728](https://www.rfc-editor.org/rfc/rfc9728.html), [RFC 8414](https://www.rfc-editor.org/rfc/rfc8414.html), [RFC 8707](https://www.rfc-editor.org/rfc/rfc8707.html), [RFC 9207](https://www.rfc-editor.org/rfc/rfc9207.html) and the Internet-Drafts [draft-ietf-oauth-v2-1](https://datatracker.ietf.org/doc/draft-ietf-oauth-v2-1/) and [draft-ietf-oauth-client-id-metadata-document](https://datatracker.ietf.org/doc/draft-ietf-oauth-client-id-metadata-document/) | 2026-12-09 | A specification that changes: the revision before it, 2025-11-25, opened with a handshake and kept sessions. The RFCs were read as the specification cites them, not in full. The transport page was read again on 2026-12-17 before part 1 was built: one POST endpoint, a single JSON answer allowed, no sessions, `MCP-Protocol-Version`, `Mcp-Method` and `Mcp-Name` headers matched against the body (400, -32020), `Origin` checked (403). The tools page was read again on 2026-12-17 before the set-up look-ups: names of letters, digits, `_`, `-` and `.`; `structuredContent` must conform to a declared `outputSchema`, with the same JSON in a text block for older clients; an unknown tool is a protocol error (-32602) and invalid arguments a tool error (`isError`). Read it again before case work |
| For assistant access: 45 CFR [§160.103](https://www.law.cornell.edu/cfr/text/45/160.103), [§164.502](https://www.law.cornell.edu/cfr/text/45/164.502), [§164.514](https://www.law.cornell.edu/cfr/text/45/164.514) and [§164.312](https://www.law.cornell.edu/cfr/text/45/164.312) | 2026-12-09 | Cornell LII copy. It links amendments to §160.103, §164.502 and §164.514 published on 2026-11-19 (91 FR 74962 to 74964), whose text was not read. No guidance from the Office for Civil Rights on AI assistants was found |
| [ONC, information blocking FAQ on delays](https://healthit.gov/faq/when-would-delay-fulfilling-request-access-exchange-or-use-ehi-be-considered-interference-under/) | 2026-12-08 | Updated 2025-09-12. A policy delaying the release of laboratory results for clinician review is likely an interference |
| [21 U.S.C. §360j](https://www.law.cornell.edu/uscode/text/21/360j), subsection (o)(1)(D) | 2026-12-08 | Cornell LII copy. Software that transfers, stores, converts or displays laboratory data and findings is excluded from the device definition unless it interprets or analyzes them |
| [10 NYCRR §58-1.11](https://www.law.cornell.edu/regulations/new-york/10-NYCRR-58-1.11), reports and records (New York State) | 2026-12-08 | Cornell LII copy. Tissue pathology reports, tissue blocks and histopathology slides 20 years; cytology slides 7 years with an abnormality, 3 without |
| [RCPath and IBMS, G031 The retention and storage of pathological records and specimens](https://www.rcpath.org/static/049ea966-df5c-4a9f-9353ba24a69bb808/bd7ed2ba-8e77-4a2d-8c3ae7e74f3aaaa0/g031-The-retention-and-storage-of-pathological-records-and-specimens.pdf), version 6 (United Kingdom) | 2026-12-08 | October 2025, review October 2029. A recommendation, not law: 30 years for items forming part of the primary record, such as tissue blocks |
| [CMS, QSO-23-15-CLIA revised](https://www.cms.gov/files/document/qso-23-15-clia-revised-2026-10-14.pdf) | 2026-12-24 | Revised 2026-10-14. Guidance with enforcement discretion: remote review of digital data and images, the remote site on the report by address or code. Its cytology end date shows tracked changes; confirm with CMS |
| [Federal Register, CMS-3478-P](https://www.govinfo.gov/content/pkg/FR-2026-10-08/html/2026-20613.htm) | 2026-12-12 | Published 2026-10-08. Proposed §493.1283(a)(5) covers the person, device and applicable software version for virtual access. The roadmap treats these fields as a proposal. |
| [CAP and ADASP, Interpretive Diagnostic Error Reduction](https://www.cap.org/wp-content/uploads/2026/09/ider_2026_summary_recommendations.pdf) (United States) | 2026-12-12 | 2026 guideline update, recommendations 1 and 2 and good practice statements 4 and 5. Review cases promptly to identify disagreements and document review outcomes. A second review before sign-out is one way to do this. The document's earlier address did not resolve on 2026-12-31. The [CAP news release](https://www.cap.org/news/guideline-updates-target-diagnostic-errors-with-structured-review/) of 2026-05-27 was read instead before the figures for second reviews were planned: reviews should be completed in time to benefit patient management. The summary was read again at its new address on 2027-01-01 before agreement on second reviews was planned: statement 4, periodically monitor and document the results of case review, and statement 5, take steps to improve poor agreement within a defined area. The [guideline's page](https://www.cap.org/protocols-and-guidelines/cap-guidelines/current-cap-guidelines/interpretive-diagnostic-error-reduction), read the same day, says that laboratories are not required to follow the recommendations but are encouraged to. |
| [Royal College of Pathologists, G133](https://www.rcpath.org/static/f5b53c2a-44aa-484b-ad76f80c36d73228/a705b54a-1283-4931-84124e67fcd64744/Communication-of-unexpected-findings-urgent-reports-delayed-reports-and-the-use-of-Alert-systems.pdf) (United Kingdom) | 2026-12-12 | February 2026, version 2, §5. Guidance on interim reports for significant delays and tracking cases until final reporting. Read again on 2026-12-31 before the figures for second reviews were planned: referral to another colleague is one of its examples of a delay. Read again on 2027-01-02 before send-outs that wait for a report were planned: referral to another centre is another example, and the case should be tracked in the laboratory to flag that a final report is still outstanding. |
| [CAP, thoracic biopsy and cytology guidance FAQ](https://documents.cap.org/documents/thoracic-faq.pdf) (United States) | 2026-12-12 | May 2020. Discusses on-site assessment of adequacy and allocation of material for further tests in thoracic cases. Its scope does not cover every aspiration. |
| [ONC, SAFER Guide on contingency planning](https://healthit.gov/wp-content/uploads/2025/01/SAFER-Guide-2.-Contingency-Planning-Final.pdf#page=12) (United States) | 2026-12-12 | August 2024, practice 1.3. Guidance on reconciling records kept on paper during an electronic health record outage. |
| [ONC, SAFER Guide on test results reporting and follow-up](https://healthit.gov/wp-content/uploads/2025/06/SAFER-Guide-8.-Test-Results-Reporting-Final.pdf#page=12) (United States) | 2026-12-31 | August 2024, practice 2.1. A recommendation written for electronic health records: track the status of all test-related orders, such as whether orders were received and specimens collected. Read before closing portal orders was planned, and again on 2027-01-01 before linking an order to an existing case and the limit for portal orders were planned. Practices 2.5 (page 16) and 3.1 (page 24) were read on 2027-01-01 before reports the ordering practice has not opened was planned: in its guidance on vulnerable workflows, especially for critical results, notify a responsible clinician in the ordering practice when the ordering provider does not acknowledge a result; and monitor acknowledgment. Practice 2.1 was read again on 2027-01-02 before send-outs that wait for a report were planned: its guidance names the tracking of send-out tests, but at the point of ordering in a health record, so it is not cited as a basis for the laboratory's own list. |
| [WHO, Laboratory Quality Management System: Handbook](https://www.accab.org/wp-content/uploads/2020/10/lqms_en-handbook.pdf#page=68) (international) | 2027-01-02 | 2011, ISBN 978 92 4 154827 4, page 66, read in a copy hosted by an accreditation body. Guidance on samples referred to other laboratories: keep a record of all tests and samples referred with the date and the person, record and report the results received for each, monitor turnaround times and record any problems. Read before send-outs that wait for a report were planned. |
| [Clinica Chimica Acta, A prospective tool for risk assessment of sendout testing](https://doi.org/10.1016/j.cca.2014.03.028) (United States) | 2027-01-02 | 2014, volume 434, pages 1 to 5. Abstract only. It calls send-out testing particularly high risk for patient harm, because of more hand-offs, manual processes and rare tests. The tool was piloted at nine sites. It gives no rate of reports that never arrive. |
| [Biochemia Medica, Failure to review STAT clinical laboratory requests and its economical impact](https://doi.org/10.11613/BM.2016.005) (Spain) | 2027-01-01 | 2016, volume 26, number 1, pages 61 to 67. One hospital's emergency biochemistry and hematology laboratory checked its own system for requests from July 2011 to June 2014 and found 7,924 of 319,064 (2.5%) never reviewed, which means not within six months. Requests with a critical result reported by phone were excluded. It did not study what happened to the patients. Read before reports the ordering practice has not opened was planned. |
| [AHRQ, WebM&M: Specimen Almost Lost](https://psnet.ahrq.gov/web-mm/specimen-almost-lost) (United States) | 2027-01-01 | Commentary of 2017-11-01 on a biopsy that reached the laboratory without a printed copy of its order. The laboratory could not see the order in the health record. Less costly safeguards include manual or automated specimen reconciliation between high-volume ordering providers and the laboratory, which alerts staff to pending specimens and identifies missing ones in a timely manner. Read before the limit for portal orders was planned. |
| [Pennsylvania Patient Safety Advisory, Lost Surgical Specimens, Lost Opportunities](https://patientsafety.pa.gov/ADVISORIES/Pages/200509_01b.aspx) (United States) | 2027-01-01 | September 2005, volume 2, number 3. At least 30 reports of surgical pathology specimens lost between retrieval and processing in the laboratory. Suggests that pathology compare the specimens expected, from operating room schedules, with those received. Read before the limit for portal orders was planned. |
| [College of American Pathologists, Current Cancer Protocols terms of use](https://www.cap.org/protocols-and-guidelines/cancer-protocols/current-cancer-protocols/) (United States) | 2026-12-15 | The computerized text exception permits certain uses of intact documents. Storing protocol content as discrete fields requires a written licence from the publisher, as does public distribution of originals or modified protocols. |
| [Commission on Cancer, Optimal Resources for Cancer Care, 2020 Standards](https://accreditation.facs.org/accreditationdocuments/CoC/Standards/Optimal_Resources_for_Cancer_Care.pdf) | 2026-12-08 | Effective January 2020, updated March 2026. Standard 5.1: each diagnostic parameter pair listed on its own line; binds accredited cancer programs |
| [NAACCR, Laboratory Electronic Pathology Reporting Guidelines, version 5.1](https://www.naaccr.org/wp-content/uploads/2024/04/NAACCR-EPath-Reporting-guide_v51_Revised_20240328.pdf) (United States and Canada) | 2026-12-08 | January 2024, revised March 2024. HL7 v2.5.1. Sections 1.2 and 1.5.1 were read again on 2026-12-25 before the reportable tumors list was built: registries define what is reportable, and an addendum can be reportable too. |
| ISO 15189:2022, Medical laboratories: requirements for quality and competence (international) | 2026-12-09, with 5.5 d) and 8.8.2 reviewed again on 2026-12-10 and 2026-12-12 | Reviewed the [August 2022 final draft](https://nata.com.au/files/2022/09/ISO_FDIS_15189_E.pdf) and [NATA's Australian assessment worksheet](https://nata.com.au/files/2023/06/15189-Assessment-Worksheet-2022.pdf). The published text was unavailable for review. Clauses 3.30 (turnaround time), 5.5 d) and its note (quality indicators), 7.4.1.3 (critical result reports), 7.4.1.8 (amended results), 8.8.2 (monitoring quality indicators), 8.9.2 c) (indicators as management review input) |
| [The Royal College of Pathologists, Key performance indicators: proposals for implementation](https://www.rcpath.org/static/a428b2af-7ae9-42da-bf9343e184ee05cf/Key-Performance-Indicators-Proposals-for-implementation-Current-version.pdf) (United Kingdom) | 2026-12-09 and 2026-12-12 | July 2013. KPI 6.4 covered the monthly share of cellular pathology cases reported within 7 and 10 calendar days of the procedure. KPI 6.5 covered cases unreported after 20 calendar days. The College [replaced this guidance](https://www.rcpath.org/profession/guidelines/kpis-for-laboratory-services.html) with key assurance indicators in November 2019. |
| [28 CFR §35.200](https://www.law.cornell.edu/cfr/text/28/35.200), web and mobile accessibility of state and local governments | 2026-12-08 | Cornell LII copy. WCAG 2.1 Level AA from 2027-04-26 for public entities of 50,000 people or more, from 2028-04-26 for smaller ones and special districts |
| [Ethnologue 200](https://www.ethnologue.com/insights/ethnologue200/) (SIL International) | 2026-12-13 | 2026 edition. The ten most widely spoken languages by total speakers are English, Mandarin Chinese, Hindi, Spanish, Standard Arabic, French, Bengali, Portuguese, Indonesian and Urdu. |
| Published requisition forms, specimen handling guides and user guides of pathology laboratories in the United States, Canada and the United Kingdom | 2026-12-08 | Read for the fields a requisition carries, labelling practice and bench steps. Not named here, since this page describes no particular laboratory; the maintainers' research notes list them |
