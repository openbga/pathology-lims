# OpenBGA Pathology LIMS product scope

OpenBGA Pathology LIMS is a laboratory information management system for pathology laboratories.
Each installation serves one laboratory and its clients: physician and specialty practices,
clinics, surgery centers, hospitals and other laboratories that send it specimens. Anatomic
pathology comes first. Staff accession a case for one patient with its specimen parts, describe
the gross specimen and submit blocks, cut and stain slides, and hand the case to a pathologist, who
records the diagnosis by part and signs the case out. The signed report is kept in numbered
versions, with addenda and amendments, and the client reads it in a portal. Every part, block and
slide has its own identifier and label, and the system records where each is and who last
handled it. Staff can also set up [clinical sections and their tests](workflows.md#clinical-tests) and
[accession clinical cases](workflows.md#accession-a-clinical-case) with their specimens, and
[order those tests](workflows.md#order-clinical-tests) on them. Staff the laboratory names [record
the results](workflows.md#record-clinical-test-results) and a second person [reviews
them](workflows.md#review-clinical-test-results). A pathologist then [signs the
report](workflows.md#sign-out-a-clinical-case) of the results.

Today the application is the frame the laboratory work is built into: accounts with roles and
capabilities, client organizations with their sites, contacts and portal accounts, patients with
their identifiers, cases with their specimen parts and material custody, patient-information safeguards, audit and access
records, page help, announcements, What's new, scheduled jobs, attachments and a synthetic
demonstration. Sections and paragraphs marked **Planned** describe work in the
[roadmap](roadmap.md), with the item that builds it. Everything else on this page exists. See the
[workflow guide](workflows.md) for how staff and clients use it.

## Who it is for

Pathology laboratories of small and medium size:

- independent pathology groups and reference laboratories that take work from client practices;
- specialty laboratories, such as dermatopathology, gastrointestinal, urological and
  gynecologic cytology services;
- the pathology department of a small hospital, where wards and clinics are the clients;
- histology laboratories inside a physician practice, with one client and few roles.

Nothing hard-codes an identifier, payer, code set, date format, name format or retention period of
one country, and patient and clinician identifiers are stored as a scheme and a value. The first
version serves a surgical pathology and cytology laboratory from requisition to signed report, and leaves electronic exchange with health record systems and registries to
later items, each waiting for a partner who will test it.

## Scope and non-goals

In scope: ordering clinicians and patients; the case with its requisition and specimen parts;
acceptance and deficiencies; grossing, blocks, slides and stains, with labels, scanning and custody
at each station; stain runs and controls; further work ordered from the microscope; the
pathologist's worklist, diagnosis and sign-out; significant findings and case communications;
versioned reports with addenda and amendments;
the client portal with [orders submitted before the specimens arrive](workflows.md#submit-an-order-in-the-portal) and accessioned by staff; cytology screening with its workload and rescreen records; consultation
cases on outside material; intraoperative consultations; [laboratory-authored report templates](workflows.md#set-up-report-templates)
and planned [structured findings on cases and reports](roadmap.md#structured-findings-on-cases-and-reports);
storage, retention, loans and disposal of blocks and slides;
charge capture; and the records a laboratory needs to show what was done, by whom and when.

Not in scope:

| Left out | Why |
| --- | --- |
| Interpreting slides, images or results, suggesting a diagnosis, or automatically signing a report | The software stores and presents what people record. Each issue needs a signature from an authorized person |
| Whole-slide image viewing, storage and image analysis | Image systems do this; the product [links to them](workflows.md#link-slides-to-their-images) |
| Instrument control and stainer or processor interfaces | Bench instruments keep their own software; the product records runs and controls |
| Claims, payments, denials and collections | They stay in the laboratory's billing system; the product exports charge lines |
| Blood bank and transfusion | Out of scope for this product |
| Dictation and speech recognition | The product offers large text areas and the laboratory's text snippets; dictation tools stay outside |
| Document control, training, competency, proficiency testing and corrective action | OpenBGA Lab Ops keeps a laboratory's quality records |
| A patient portal | Reports go to authorized clients; a patient's request for a report is handled by the laboratory's own process |
| Several laboratories in one installation | One laboratory per installation |
| Any statement that a laboratory is accredited, certified, compliant or validated, or that the software is a medical device | The product records what people did and refuses steps taken out of order; the laboratory answers for its own status |

## People and roles

Staff accounts hold one or more roles, checked on the server. A client portal account holds no
role. Superuser status alone grants no role.

| Role | Group name | Work |
| --- | --- | --- |
| Administrator | `admin` | Laboratory settings, accounts and roles, security settings, external systems, scheduled jobs, announcements and routine work across roles. Pathologist sign-out requires direct membership and the sign-out capability |
| Laboratory supervisor | `supervisor` | Keeps client organizations, sites, contacts, portal access, ordering clinicians, patients, identifier schemes, reference lists (case types, procedures, fixatives, priorities and patient sex values) and the stain and procedure catalog, one by one or from a file. Sets up [clinical sections and tests](workflows.md#clinical-tests). Maintains deficiency reasons, amendment categories, remote sites, report section codes, gynecologic choices and personal release authority, accessions cases and records requisition follow-up. Resolves conflicting paper receipts and closes each outage list. Reviews outstanding significant findings, monthly quality indicators and delayed cases by stage, including Further work. Grosses parts and submits blocks. Records processing runs and embedding. Cuts, stains and checks slides, links them to their images, completes further-work orders, rejects a slide and sends a case ready for review back to histology. Assigns and reassigns cases to pathologists. Corrects a case's accessioning details and its parts, cancels a case and moves a case to another patient, each with a reason. Sets label layouts. Codes part sites with the laboratory's code systems. Keeps the working days, holidays and turnaround targets that give open cases their due dates. Keeps the lists of reportable tumors and records what became of each queued case. Keeps the retention rules and places and releases a retention hold on a case. Adds and moves archive boxes, files blocks and slides, and records retrieval requests and loans |
| Accessioning and client services | `client_services` | Keeps client organizations, sites, contacts, portal access, ordering clinicians and patients, and imports organizations and clinicians from a file. Accessions cases and their parts, including from a portal order or a paper receipt, corrects their accessioning details and parts and cancels a case, each with a reason. Closes and reopens portal orders, and links one to a case accessioned without it, also with a reason. Records deficiencies and decisions, client contacts and oral authorization follow-up. Selects copy recipients, records print and fax delivery and records who was told about an amended report. Records case communications. Codes part sites with the laboratory's code systems |
| Pathologist | `pathologist` | Reads client organizations, clinicians and patients (their number, sex and age; identifying details only with Can view patient information). Grosses parts, submits blocks, corrects a gross description and withdraws a block. Sends a case ready for review back to histology with a reason. Takes a case from the unassigned list, or takes over a colleague's case with a reason, and works from a worklist. Drafts the diagnosis of a case assigned to them, part by part, with a microscopic description and comment, and previews the report. Asks another pathologist for a second review of drafted parts before sign-out, replies to second reviews asked of them and says whether they agree with the draft, and resolves or withdraws each request on a case assigned to them; the dashboard and worklist show both kinds waiting. Flags significant findings, records case communications and reviews outstanding findings on assigned cases. Signs out the case assigned to them, with the capability Can sign out cases and the password entered again, which issues its report, and reads and downloads report versions with Can view patient information. Orders further work on cases assigned to them before sign-out. With Can sign out cases, orders work after sign-out and signs addenda and amendments on cases they can access, including reports signed by a colleague. Codes part sites, and the diagnoses of the cases assigned to them, with the laboratory's code systems. Records what became of reportable cases. Planned: reviews slides and records structured findings |
| Pathologists' assistant | `pathologists_assistant` | Reads client organizations, clinicians and patients (their number, sex and age; identifying details only with Can view patient information). Grosses parts, submits blocks, corrects a gross description and withdraws a block. Sends a case ready for review back to histology with a reason. Assigns and reassigns cases to pathologists. Records what became of reportable cases |
| Histotechnologist | `histotechnologist` | Reads client organizations, clinicians and patients (their number, sex and age; identifying details only with Can view patient information). Cuts slides from blocks and makes touch and smear preparations from parts. Records slides stained and checked against their block, rejects a slide and cuts it again, and marks a case sent back ready again. Links slides to their images in the laboratory's image system. Verifies labels at embedding, microtomy and staining, counts cassettes on processing runs and slides at case assembly, and records embedding. Counts slides on stain runs, records their control results and completes further-work orders. Adds and moves archive boxes and files signed-out blocks and slides in them. Records retrieval requests and loans and scans blocks and slides out and back in |
| Cytotechnologist | `cytotechnologist` | Reads client organizations, clinicians and patients. Patient details include number, sex and age. Identifying details require Can view patient information. Finds open non-gynecologic cases in Screening and records their part details, direct slides, cell blocks and screening. Records direct slides and screening on the gynecologic workflow and signs eligible cases with personal release authority. [Records their own screening hours and reviews workload](workflows.md#record-and-review-screening-workload). |
| Billing | `billing` | Reads client organizations, clinicians and patients (their number, sex and age; identifying details only with Can view patient information). Records a case's bill-to party and coverage details; member numbers, subscriber details and the authorization reference only with Can view patient information. Makes, adds, reviews and voids a case's charge lines; exports ready lines only with Can view patient information |
| Client portal account | none | Finds cases its organization ordered or received as explicit Portal copies within its current grant, checks holds, downloads signed report versions and manages its own report notices. Submits surgical pathology orders and prints their requisitions when the laboratory chose the clinician it orders for |

Which person may gross which specimen, screen which slides or sign which case is the laboratory's
decision. Roles open the work; capabilities name the people for the steps a rule ties to a named,
qualified person. The product does not verify anyone's qualifications.

## Capabilities

A capability is an explicit grant to a person or a group, effective only with a staff role. No role
implies one, the Administrator role included, and nobody holds one until it is given. A grant to a
person can have a last day.

| Capability | Code name | Status | What it permits |
| --- | --- | --- | --- |
| Can view patient information | `view_patient_information` | Built | See a patient's identifying details (names, date of birth, identifiers, address and phone), one reveal at a time, each recorded; search patients by name and review possible duplicates. Staff with a keeping role can correct patient details. Supervisors can merge duplicate records. Its holders can be required to have a second factor |
| Can use emergency access | `use_emergency_access` | Built | Reveal one case's patient information for the laboratory's time limit, with a reason from its list and in the person's own words and Confirm it is you; each reveal recorded as emergency access and each use reviewed by an administrator other than the person. Holders of Can view patient information need none |
| Can review access records | `review_access_records` | Built ([Access review](workflows.md#review-access-and-sign-findings)) | Staff with this grant can examine laboratory-wide reads, emergency uses and changes and sign findings for one page of entries. Revealing a patient's name requires Can view patient information as well |
| Can sign out cases | `sign_out_cases` | Built ([Sign out a case and issue the report](workflows.md#sign-out-a-case-and-issue-the-report)) | Requires direct Pathologist membership. Sign out an assigned case, or any [clinical case](workflows.md#sign-out-a-clinical-case) whose results are reviewed. [Flag a clinical result that needs a call](workflows.md#call-about-a-clinical-result). On the non-gynecologic cytology workflow, add, change or remove the diagnosis of an assigned case. On an accessible signed case, [sign an addendum](workflows.md#sign-an-addendum) or [amend an issued report](workflows.md#amend-a-signed-report). Each signature requires the password again and an authenticator or recovery code where the account has an authenticator |
| Can supervise cytology | `supervise_cytology` | Built | Review [screening workload and set personal limits](workflows.md#assess-and-review-personal-limits). Record [decisions on changed rescreens](workflows.md#find-and-record-rescreens-and-decisions) and review [annual cytology statistics](workflows.md#review-annual-cytology-statistics). With direct Pathologist membership and Can sign out cases, [confirm and sign](workflows.md#record-and-release-gynecologic-screening) another person's screening on an assigned case and amend gynecologic findings on accessible issued reports |
| Can rescreen gynecologic cytology | `rescreen_gynecologic_cytology` | Built | Independently [review selected gynecologic cases](workflows.md#rescreen-negative-gynecologic-cases) within case scope and record personal workload. The grant covers the rescreening review. Primary screening, diagnosis drafting, patient identity and signing retain their own access checks |
| Can authorize disposal | `authorize_disposal` | Built ([Dispose of blocks and slides](workflows.md#dispose-of-blocks-and-slides)) | Authorize the disposal of blocks and slides past their retain-until date, with the method, and cancel a disposal not yet carried out. Recording that it was carried out is histotechnologists' and supervisors' work |
| Can record clinical results | `record_clinical_results` | Built ([Record clinical test results](workflows.md#record-clinical-test-results)) | Record the results of tests ordered on clinical cases, correct them with a reason, also [after the report is signed](workflows.md#correct-a-signed-clinical-result), [confirm a returned one](workflows.md#return-a-clinical-result), and read them. [Flag a result that needs a call](workflows.md#call-about-a-clinical-result) and record communications on clinical cases. No role includes it. Laboratory supervisors, pathologists and administrators read results without it |
| Can review clinical results | `review_clinical_results` | Built ([Review clinical test results](workflows.md#review-clinical-test-results)) | Read the results of clinical tests and mark one reviewed or [return it to be checked again](workflows.md#return-a-clinical-result), unless the same person recorded or confirmed it. [Flag a result that needs a call](workflows.md#call-about-a-clinical-result) and record communications on clinical cases. No role includes it |

On the Grossing and Slides workflow, a pathologist without **Can sign out cases** can prepare
diagnoses for an assigned case. On the non-gynecologic cytology workflow, diagnosis changes
require the same grant as signature.

## Client records

Staff keep each organization's name, type, specialty, account number, parent, address, contacts
and sites. Types cover a pathology laboratory's clients: physician or specialty practices, clinics
or health centers, ambulatory surgery centers, hospitals or health systems, referring
laboratories, research or academic institutions, public health agencies and internal departments.
A site is a practice office or clinic, a hospital or one of its departments, a surgery center, a
laboratory, a specimen collection site or an administrative office. A contact has
responsibilities (ordering, results and reports, billing, logistics, quality, technical, general)
and can be linked to sites. A contact and a sign-in account are separate records. Organizations,
sites and contacts are deactivated, never deleted, and each organization has a timeline of its
changes.

An ordering clinician is a person the laboratory keeps once: family and given names, credentials,
phone, fax, email and how to reach them first about an urgent finding. A clinician works at one or
more client organizations, as a whole or at listed sites; a link that ends is kept, marked ended,
and can be restored. Identifiers are stored exactly as written, each under a scheme from the
laboratory's list (a national provider number, a professional registration number, the client's
own number, and the laboratory's own); none is required, and a value never changes: a wrong one is
deactivated and the right one added. An identifier another active clinician holds under the same
scheme is saved only when the person confirms it is a different clinician, since two clients may
give their clinicians the same number. Staff find a clinician by the words of the name or by an
identifier's exact value, and each organization's page lists its clinicians. A clinician's names
and contact details are personal: the history records that they were given or changed, never the
values. Clinicians are deactivated, never deleted. `setup_lab` loads a starter list of schemes; a
supervisor renames, retires and adds schemes, and a scheme's code never changes.

The order and its clinician stay separate from copy recipients. Accessioning and client
services staff, supervisors and administrators choose each copy clinician, exact organization
and site, and delivery method. Signing fixes each destination for that version. Staff can
record a print or fax delivery and add reasoned corrections without changing the signed
version. See [Copy-to clinicians and report delivery records](workflows.md#copy-to-clinicians-and-report-delivery-records).

## Client portal rules

A portal account belongs to one organization and has no staff roles or capabilities. An active
grant covers the whole organization or selected active sites, with an optional last day in the
laboratory's time zone. Without a current grant the account can see its organization and active
contacts who serve the whole organization. It has no case or report access.

Within the grant, the account can see non-cancelled cases its organization ordered or received
as an explicit Portal copy. A grant for selected sites must cover the exact active site on that
route. A route without a site requires whole-organization access. A Portal copy shares the case
immediately and can be withdrawn after signing. Within current access it covers later addenda
and amendments, including corrections to printed patient identification. Cases shows the
patient name, collection date and status (Received, In progress, On hold or Signed out). The client's reference is visible only
through the ordering route. An open hold on the case or any of its parts shows the laboratory's
reason label and asks the client to contact the laboratory. A case outside the grant appears missing. Its portal page
lists signed versions, each available as a PDF and as a [data file](report-data.md) as soon as it is issued. It shows replacement
and supplementation links between visible versions. Drafts, preliminary
findings, internal notes, contact and decision history, and oral authorization files stay private.
The system keeps access records in the client capacity for the patient names shown, the cases and
versions opened, and the PDFs and data files downloaded.

An account submits surgical pathology orders only when its grant also names the clinician it orders
for, who must be active and linked to the organization. It orders from the active sites the grant
covers where that clinician works, and without a site only when both cover the whole organization.
The same rule decides which orders it reads and prints. An order gets a request number, not a case
number, and is never changed or deleted. Supervisors, accessioning staff and administrators read
orders without the patient's details; the requisition holds them and needs **Can view patient
information**. They close an order the practice withdrew or replaced, and can reopen it. The practice
then sees Withdrawn or Replaced and the date. Once an administrator sets a limit, staff see [which orders
have waited too long for a case](workflows.md#follow-up-on-late-portal-orders).

Staff who follow up on reports see [which signed versions no account of the ordering organization has
opened](workflows.md#follow-up-on-unopened-reports), and when the organization first opened a version. They
do not see which account opened it.

Portal Home shows cases still open, cases with a requisition hold and new reports the account
has yet to open. Held cases count as open. **New reports** counts each signed version from today
and the preceding 29 dates in the laboratory's time zone, through the calculation time. Opening a case marks the versions on that page as opened.
Downloading a PDF or data file marks that version as opened. **Addenda and amended reports** counts both
kinds in the same window, including opened versions. The Home counts contain no patient information.

With email configured, signing records a report-ready notice for eligible recipients at the
ordering organization and any current Portal copy destinations. Recipients include active
portal accounts in scope with notices on and active Results and reports contacts serving the
destination's site or the whole organization. The email gives the laboratory name, case number
and a link to the portal. Contacts need separate portal access
to download. Portal accounts can turn their notices off on Home. See the
[portal workflow](workflows.md#what-a-portal-account-sees) for delivery and opt-out rules.

## Entities and relationships

The diagram includes both built and planned relationships. The build order below records
which workflows are available.

```
Client organization --< Site, --< Contact, --< Portal account
Clinician --< Clinician identifier (scheme, value); Clinician >--< Client organization (or site)
Patient --< Patient identifier (scheme, issuer, external system, value), --< Patient correction (the details it replaced)
Case >-- Patient, Case type, Client organization (and site), Ordering clinician
Case --< Copy-to clinician, --< Deficiency, --< Case link
Case --< Part --< Block --< Slide --< Stain (from the catalog)
Part --< Slide (direct preparations and independent received slides)
Case --> Consultation (at most one) --< Outside source revision
Consultation --< Received item --< Received wording revision
Consultation --< Outside return --< Return revision
Outside return --< Returned item >-- Received item and Custody event
Case --< Further-work order on a block or slide --< Order event
Case --< Diagnosis (per part, or covering several parts), --< Structured findings
Checked slide or further-work completion --< Marker result revision
Case --< Report --< Report version (original, addendum, amendment) >-- Sign-off
Part, Block, Slide --< Custody event >-- Location
Processing run --< Expected cassette >-- Block
Block --> Embedding (at most one)
Expected cassette --< Scan attempt (first match counts)
Stain run --< Expected slide >-- Slide
Expected slide --< Scan attempt (first match counts)
Stain run --> Control result (at most one)
Stain run --< Lot
Retained item (block, slide, tissue) --< Loan, --> Disposal
Case --< Charge line
```

| Entity | Fields that matter | Rules |
| --- | --- | --- |
| Clinician | Family and given names, credentials, identifiers (scheme, value), client organizations, phone, fax, email, preferred contact for urgent findings | Names and contact details stay out of audit payloads, logs and notices; deactivated, never deleted |
| Patient | Number `PT-000123`, family name, given names, other names, date of birth (or an estimate from an age), sex from the laboratory's list, identifiers (scheme, issuer, the external system each comes from, value), optional address and phone | Identifying fields are marked as patient information; a family name or an identifier is required; no identifier scheme is required, so no national identifier is ever compulsory; a correction keeps the details it replaced; deactivated or merged, never deleted |
| Case type (built) | Code, name, prefix for case numbers (one to three capital letters), kind (surgical, gynecologic cytology, non-gynecologic cytology, consultation, clinical pathology) | The code is permanent. The prefix is unique and becomes permanent at first use. A type in use cannot switch into or out of either cytology kind or the clinical kind. You can switch between Surgical pathology and Consultation only until any case of that type has a signed report, a consultation accessioned with outside material or an intraoperative consultation receipt. An intraoperative consultation receipt fixes the surgical kind even before sign-out and after the receipt is voided. Renaming and retirement remain available. |
| Procedure, fixative (built) | Code, name | Code never changes once saved; retired, not deleted |
| Priority (built) | Code, name, order, default for new cases | One active priority is the default; code never changes; retired, not deleted |
| Sex value (built) | Code, name, order, means unknown | One value means unknown and stays active, so every patient names a value; code never changes; retired, not deleted |
| Case | Number, case type, patient, sex and age at collection (kept), client organization and site, ordering clinician, submitter's reference, priority, collected date and time, received at, by and how, clinical history, clinical diagnosis as written, diagnosis codes as written on the requisition, status, assigned pathologist (its latest assignment) | Number never reused; cancelled with a reason, never deleted; moved to another patient only through an audited correction |
| Part | Designator (A, B, C), container label as received, site as written, laterality (optional), procedure, fixative, number of pieces or containers, times removed from the patient and placed in fixative (optional), gross description, submitted entirely or representative, residual tissue kept, coded site values the laboratory adds (built: [coding](workflows.md#code-part-sites-and-diagnoses)) | Designators never change and are never reused within the case |
| Clinical specimen (built) | A part of a clinical case with its specimen type, site as written (optional), container label as received and number of containers | Every part of a clinical case has one and no other part does. The type changes only through a correction with a reason. It takes no gross description, block or slide |
| Block | Identifier (part and number, `A1`), content as written, frozen-section flag, decalcified flag, created by and when | Never renumbered; added after grossing as needed; withdrawn with a reason while it has no slide, keeping its number |
| Slide | Identifier (block and number, `A1-2`, or part and number, `A-1`), level or recut kind, stain, cut by and when, stained by and when, checked by and when, rejected by and when with the reason and whether it is cut again, the slide it was cut again in place of, counted runs and their control results | Never renumbered; each slide step is recorded once and is never undone |
| Stain and procedure (built) | Code, name, kind (routine, special stain, immunohistochemistry, in situ hybridization, other procedure), whether a control slide is needed with each run, staff note, default for new blocks and optional internal marker details for IHC and ISH | Permanent numbered revisions with checksums. Slides and orders keep the revision they used. One active stain is the default. Stains can be retired |
| Marker reference data (built) | Laboratory result choices and their display order, named panels with ordered IHC and ISH stain revisions | Choice and panel changes keep permanent attributed revisions. Active panels require roster review after a member changes revision, is retired or is restored |
| Clinical section, specimen type and unit (built) | Code and name, with the container of a specimen type and the symbol of a unit | Codes and symbols never change. Entries can be retired |
| Clinical test (built) | Code, name, section, accepted specimen types and result fields: a number with its unit and decimal places, a choice from the laboratory's list, or text | Permanent numbered versions with checksums. A result field keeps its code and type. Tests and fields can be retired |
| Clinical test order (built) | Specimen, test at the version it was ordered at, ordered by and when, cancelled by and when with the reason | One open order of a test on a specimen. Never edited or deleted; cancelled once with a reason |
| Clinical test result (built) | Order, a number (or a limit the result is below or above), choice or text for each result field of the ordered version, or why the field has no result, recorded by and when, the reason of a correction | Never edited or deleted. A correction is the order's next result. Each result has every field of the ordered version |
| Review of a clinical test result (built) | Result, reviewed by and when | One for each result, by someone who neither recorded nor confirmed it. Refused while a return waits. Never edited or deleted. A correction needs its own |
| Return of a clinical test result (built) | Result, returned by and when with the reason, and confirmed by and when with the reason if it stands | One waiting for each result, before its review. Answered by a correction or by one confirmation from someone else. Never otherwise edited, never deleted |
| Reference interval (built) | Numeric result field, its unit, sex or every sex, age range or every age, lower limit, upper limit, source | Never changes; retired, not deleted. Two active intervals of a field never cover the same sex and age |
| Stain run (built) | Stainer, frozen stain revision, expected slides, scan attempts, counted slides, control reference and applicable reactions, operators and times | One final result or reasoned abandonment. A new run keeps the earlier evidence in history |
| Lot on a stain run (built) | Material, manufacturer, lot number, expiry date, who recorded it and when | A run lists each material and lot number once. A correction or removal is a new entry with a reason and keeps the earlier one. An entry after the run ended needs a reason. There is no stock or reagent register |
| External system (built) | Name, HTTPS address and active or retired status | Administrators maintain it. Each edit requires a reason. Retiring a system stops its links opening |
| Slide image link (built) | Slide, external system, address, who added it and when | A slide has one link at a time. A link never changes: it is removed with a reason and kept. It can be added after sign-out and is no part of the report |
| Case identifier from another system (built) | Case, external system, case scheme, identifier exactly as written, who added it and when | Staff who accession cases add and remove it. It never changes: it is removed with a reason and kept. It can be added after sign-out and is no part of the report. The search in Cases finds the case by the whole identifier until it is removed. A number that names the patient is recorded on the patient |
| Assignment (built) | Case, pathologist, assigned by and when, the assignment it replaces, reason for a reassignment | The case's pathologist is its latest assignment; each reassignment keeps the earlier ones and gives a reason; never changed or deleted |
| Further-work order (built) | Case, part, source block or slide, kind, stain revision when applicable, orderer, time, reason, original assignment or signed target, and recorded output history | One new output per order. Before first sign-out, checks use the case's slide history. After sign-out, results for a completed output can be linked to an addendum. Cancellation and withdrawal of an unreported completion add attributed events with reasons |
| Marker panel order (built) | One case, source, recorded part and procedure, panel revision, one reason and one unreplaced report target after sign-out | All members are placed together in the reviewed sequence. Each remains an individual further-work order |
| Marker result (built) | Part, checked IHC or ISH output, stain and optional result choice revisions, text, exact intensity and proportion with optional units, recorder and time | Corrections and withdrawals keep earlier revisions and a reason. Signing freezes eligible results. Amendments keep the earlier report and attribute the correction. |
| Diagnosis (drafts built) | Case, parts it covers, diagnosis text, microscopic description, comment, coded values the laboratory adds (built: [coding](workflows.md#code-part-sites-and-diagnoses)) | A part is covered by one draft at a time; drafts change freely until sign-out and each save is kept as a revision; signed text changes only through an amendment |
| Significant finding and communication (built) | Case, flag description, flagged clinical result if any, linking finding if any, speaker, recipient, method, actual time, message, read-back, recorder and recording time | Corrections, voids and retractions add attributed entries with reasons. Each communication keeps the patient and ordering site context in effect when recorded |
| Report version (built) | Number, kind, exact supplemented or replaced version, frozen content, PDF, checksums of the content and PDF, signer and time | Each version stays as signed. Staff need Can view patient information to read or download the contents. Clients can download versions within their current grant |
| Location (built) | Permanent code, name, kind and active or retired status | Supervisors maintain the catalog. Each edit requires a reason and preserves earlier versions. |
| [Referral laboratory register](workflows.md#set-up-referral-laboratories) (built) | Permanent local code, site name and address, one outside custody location, its reviewed revision and active or retired status | Staff read the register. Supervisors and administrators maintain it. Edits append attributed revisions with reasons. The laboratory determines eligibility. |
| [Send-out and return](workflows.md#track-send-outs-and-returns) (built) | Case-local send-out number, original referral laboratory and location revisions, exact blocks or slides, test wording, sent date, carrier and tracking number, and per-item return attempts | Staff read the dispatch and custody histories. Authorized roles record handovers and returns before or after signing. Corrections, cancellations and voids append attributed decisions. The outstanding count follows the recorded material. |
| [Send-out report follow-up](workflows.md#follow-up-on-send-out-reports) (built) | The laboratory's limit in days, and for a withdrawn original that will not be replaced who stopped the wait, when and why | Every staff role reads which send-outs wait, have a report or no longer expect one. Accessioning and client services staff follow up on those past the limit. Supervisors and administrators can stop a wait, with a reason that stays on the send-out. |
| [Original send-out report receipt](workflows.md#receive-original-send-out-reports) (built) | Numbered receipt on the send-out, unchanged PDF, exact report number, ordered performing location revisions, recorder, time and patient at receipt | Staff with case access read receipt history. The two protected reads require **Can view patient information** and record the patient at receipt. Authorized staff add reasoned replacements, reviews after a patient move or withdrawals. Earlier receipts and PDFs are retained. |
| [Signed send-out summary](workflows.md#sign-a-local-send-out-summary) (built) | Local wording, the test, performing laboratory names and addresses, linked original receipt, signed version and attribution | A Pathologist with both grants issues one summary per send-out. Corrections and explanations of withdrawal use the current signed summary's replacement history. The original report and receipt stay in the staff workspace. |
| Custody event (built) | Item, action or scan outcome, from and to location as recorded, recorder and times, and any recorded handler or handover parties | Append-only. Corrections to the last handling entry require a reason and preserve the original event and handling time. |
| Processing run (built) | Processor and program names, expected cassettes, scan attempts and first matches, and who started and ended the run and when | The roster is fixed at start. Each cassette counts once per run. Ending preserves the roster, scans and counts, including any missing cassettes. |
| Embedding (built) | Block, staff member and time | One explicit record per block. The block can be recorded without a processing run. |
| [Retention rule](workflows.md#retention-rules-and-retain-until-dates) (built) | Item type, period in days, months or years, counted from collection, receipt or the signed report, and the laboratory's source | Supervisors and administrators maintain the rules. Each change requires a reason and is recorded. A rule keeps its item type and is retired, never deleted. |
| Retention hold (built) | Case, reason, who placed it and when, and its release with its own reason | Supervisors and administrators place and release holds. A hold is never deleted and its release is written once. |
| [Archive box and filing](workflows.md#file-blocks-and-slides-in-the-archive) (built) | Box code, room, cabinet and drawer; each block or slide filed, who filed it and when, and how it left (filed in another box, or removed with a reason) | Histotechnologists, supervisors and administrators add and move boxes and file items. A box keeps its code and is never deleted; a filing is never deleted and its end is written once. |
| [Loan](workflows.md#lend-blocks-and-slides) (built) | Case, requester, purpose and date needed; borrower, written authorization and return date; each block or slide sent, who sent it and when, and its return with the condition | Histotechnologists, supervisors and administrators record requests and loans and scan items. The request, the loan's details, each item sent and each return are written once; nothing is deleted. A request is cancelled with a reason until something is sent. |
| Retained item | Item, retention rule, retain-until date, location, state (kept, on loan, due for review, disposed of) | The retain-until date, the archive box, whether an item is on loan and the disposal of blocks and slides are built and worked out from the rules, the filings, the loans and the disposals. Disposal needs an authorization and is recorded; nothing is deleted automatically |

## Life cycle of a case

Accessioned, At grossing, In histology, Ready for review, Further work, Signed out and Cancelled are available.
See the [roadmap](roadmap.md#next) for planned workflows. Signed out and
Cancelled are closed to changes to the original casework. Signed cases can still have
administrative follow-up, written authorization for an existing oral request, further work through
separate orders and [send-outs and returns](workflows.md#track-send-outs-and-returns).
Signed and cancelled outside consultations retain their
[original material return obligations](workflows.md#return-outside-material-to-the-referrer).

| Status | Meaning |
| --- | --- |
| Accessioned | The case is open; parts are recorded |
| At grossing | Grossing has begun and some parts have no gross description yet |
| In histology | The case was sent back, every remaining part requiring grossing on the Grossing and Slides or outside consultation workflow is grossed, or a remaining part has an active non-gynecologic preparation or gynecologic slide. Bench work may still be pending |
| Ready for review | The case meets the readiness checks for [Grossing and Slides](workflows.md#record-stained-slides-and-mark-the-case-ready), [non-gynecologic cytology](workflows.md#review-and-issue-the-cytology-report) or [outside consultation](workflows.md#complete-local-work-and-issue-the-consultation-report). An open send-back blocks readiness |
| Further work | An order placed before first sign-out is still open. The case returns to its ordinary stage when the last open order is resolved |
| Signed out | The case's original report version is signed. The case leaves ordinary worklists and bench queues. Its diagnosis, assignment, histology, original case files and report are frozen |
| Cancelled | Cancelled with a reason before sign-out. The case is closed, as a signed-out one is, and its work pages answer as missing |

The application derives status from parts, blocks, slides, screenings and work orders.
After an addendum or amendment, the case stays signed out and shows its newest version alongside the original sign-out.

### Requisition and accessioning

Accessioning staff open the case when the specimens arrive, and it takes its number at once. They
record the patient (chosen or created), the case type, the client organization and site, the
ordering clinician, the submitter's reference, the priority, the collected date and time, when and
how the specimens were received and by whom, the clinical history and clinical diagnosis as
written, and each part with its container label, site, procedure and fixative. The case keeps the
patient's sex and age at collection. The requisition scan is attached to the case. New gynecologic
cases also take [gynecologic history and preparation by part](workflows.md#record-gynecologic-history-and-slides).

### Acceptance and deficiencies

Accessioning and client services staff, supervisors and administrators can record a case or part
deficiency and note using a reason from the laboratory's list. Administrative follow-up leaves
work open. A hold stops grossing and block additions for the affected material and prevents
sign-out until resolved. Staff record each contact and the decision to accept, relabel with a
current confirmation from the client, or reject the material. A rejected part stays in the record
and takes no new work. Rejecting every remaining part also cancels the case. The report states
the condition and disposition of each failed or rejected part. The internal note stays in staff
intake history. Correcting any received item's wording on an outside consultation requires
fresh client confirmation on the same deficiency before relabelling.

Staff can record an oral request and track their attempts to obtain written or electronic
authorization. They can attach authorization after sign-out for a request already recorded.
The administrator can set a target in calendar days from case receipt. The target starts unset.
See the [requisition follow-up workflow](workflows.md#record-requisition-deficiencies-and-oral-requests).

### Grossing and blocks

The person grossing writes the gross description of each part, records whether it was submitted
entirely or in representative sections and whether tissue is kept, and submits blocks: each block
is numbered within its part (`A1`, `A2`) with a short note of what it holds. Blocks can be added
later and are never renumbered; a block with no slide yet can be withdrawn with a reason and keeps
its number. A part can also be recorded as not submitted, for a gross examination only. Who grossed
each part and who created each block, and when, are stored with them. A grossing queue lists cases
with parts not yet grossed, by priority and then by receipt. Bench staff can print labels for one open case at a time
([Print specimen labels](workflows.md#print-specimen-labels)).

### Slides and stains

Slides are cut from a block (`A1-1`, `A1-2`) or made from a part directly (`A-1`), each with its
kind (initial, level, deeper, recut, unstained) and its stain from the catalog. Who cut, who
stained and who checked each slide against its block is recorded with the time, each step once. A
slide is rejected with a reason and, where asked, cut again from the same block in its place. A
case is ready for its pathologist when every expected slide is checked; one sent back to histology
with a reason stays there until histology marks it ready again. Bench staff can record runs for
special stains, immunohistochemistry, in situ hybridization and any other stain requiring a
control. The frozen stain revision determines the requirement. A missing or unacceptable
required result keeps a slide from checking until a completed repeat has an acceptable result.
[Record stain runs and controls](workflows.md#record-stain-runs-and-controls)

### Consultation cases on outside material

New consultations record the active referring laboratory, its site when named and the
clinician's current affiliation. The exact outside case number is the ordering reference.
The original source transcription and each reasoned correction stay in staff history.
Each physical receipt keeps its own local number, original identity, custody and protected
wording history. A logical group organizes received blocks and slides without representing
a physical container. A received slide can be independent or linked to its actual received
block. Earlier cases keep their original workflow.

The report gives the local diagnosis, the reviewed referring party, outside case number,
local received inventory and recorded dispositions. Later versions keep the original
consultation section and referring party. The outside diagnosis and received wording remain
in staff history. Authorized portal accounts and copy recipients use the ordinary signed
report and delivery rules.

The return inventory identifies original physical receipts still owed to the referrer
after case closure or rejection. Staff can record an authorized full or partial shipment
and its custody evidence, correct its date or carrier, or void a mistaken entry with a
reason. The case retains the records of both the original shipment entry and its changes.
See [Record a consultation on outside material](workflows.md#record-a-consultation-on-outside-material).

### Intraoperative consultations

Accessioning staff and the assigned pathologist can record frozen section, touch preparation
and gross only receipts on open local surgical cases. Several consultations can share a part.
The assigned direct Pathologist records preliminary wording, the exact clinician communication
and applicable local material. Staff who can read diagnosis drafts can read the preliminary
wording. Call-log details follow their own access checks. The assigned pathologist with
**Can sign out cases** records a comparison with the covering diagnosis or recorded rejection
before issue.

The report includes the signed consultation, material, preliminary wording, times and
correlation independent of the laboratory's printed Call log setting. Amendments correct
issued consultation content and keep prior issues as signed. See
[Record intraoperative consultations](workflows.md#record-intraoperative-consultations).

### Non-gynecologic cytology

New cases of this kind use [Cytology](workflows.md#record-and-review-non-gynecologic-cytology).
Earlier cases of the same kind keep the Grossing and Slides workflow. The source comes from the
accessioned part. A cytotechnologist or administrator records optional exact volume in mL and the
laboratory's adequacy wording. A recorded direct slide or cell block opens the case's histology
stage. Grossing is optional. A cell block has its own identity and contributes its checked
reportable slides to the screening roster.

A cytotechnologist or administrator records the screening for each active preparation and can
append a reasoned correction or void to their own current screening. Each screening keeps the
reviewed facts and slide roster, with its recorder and time. Authorized readers can see earlier
entries. Changes to preparation material or part facts can require fresh screening. Each
remaining part needs an adequacy assessment and active preparation for review. The assigned
Pathologist with **Can sign out cases** reviews the roster, drafts the diagnoses and signs
the report. The issued report shows the preparation identifiers, part source, adequacy and
original review attribution. An amendment can correct printed adequacy for a part. Private
screening notes and structured volume stay in staff history.

### Gynecologic cytology

New cases of this kind capture requisition history and each part's preparation at accession.
Earlier cases keep their original route and records. Authorized accessioning staff can review
and append a correction with a reason. A cytotechnologist or administrator records direct
slides of the preparation already chosen for the part. Existing bench staining and checking
apply. In [Screening](workflows.md#record-and-release-gynecologic-screening), cytotechnologists
and administrators record one interpretation per case and adequacy for each remaining part against
its checked slides. Later records retain the earlier selections, slide list, authorship, time and
reason. Changes to material, requisition history, patient or holds can require fresh screening.

The laboratory supplies the wording and decides which explicitly negative interpretations
qualify for direct release. The original screener signs an eligible case with current direct
Cytotechnologist membership and personal authorization. A different assigned direct Pathologist
with **Can sign out cases** and **Can supervise cytology** confirms and signs cases routed for
confirmation. The printable report preserves the screening evidence and original attribution.
A signed amendment can correct the findings using laboratory choices and both capabilities.
Private requisition answers and screening reasons stay in staff history.

[Rescreening](workflows.md#rescreen-negative-gynecologic-cases) holds selected cases before
either signature. An administrator supplies the percentage. Groups contain first negatives
from across the laboratory. The software draws cases and includes cases marked higher risk
by the screener. An eligible independent reviewer records the rescreen. A supervision
decision on a changed category requires confirmation and signature by an eligible assigned
pathologist other than the current primary screener. The final interpretation appears in the
report, and selection and decision history stay in staff records.

[Correlation and look-back](workflows.md#correlate-gynecologic-findings-and-review-prior-cases)
start when a gynecologic report is issued with an interpretation the laboratory marked
**High-grade or malignant**. The report keeps the classification in effect when the
interpretation was issued. Authorized supervisors record comparisons with signed local
surgical cases and review signed negative gynecologic cases received in the five-year window
for the same patient. Earlier signed surgical and consultation cases use the case type's
kind in effect at upgrade. Staff assess association and significance. The software records
one review per case pair, including its history, and an authorized pathologist can open
an amendment draft for a discrepancy affecting current care. The laboratory remains
responsible for material and records held elsewhere, issuing amendments and notifying the
physician.

### Screening workload

Cytotechnologists, administrators and staff with **Can rescreen gynecologic cytology**
record their own screening hours by laboratory date.
Administrators set the laboratory maximum and reassessment period. Staff with **Can supervise
cytology** set dated personal limits and review workload and upcoming reassessments. The first
policy activates a workload check for new screening across both cytology workflows and for
new gynecologic rescreens. The check
uses today's declared hours and slides recorded in the last 24 elapsed hours in this deployment.
[Record and review screening workload](workflows.md#record-and-review-screening-workload).

### Annual cytology statistics

Active staff with **Can supervise cytology** can [compare annual counts](workflows.md#review-annual-cytology-statistics)
on a page or in a CSV. Laboratory totals count cases and parts once even when multiple
screeners are credited. Work is grouped by recording year and cases by first report year.
Current signed corrections and reviews can change a past year's results. The figures show
gaps in historical coverage and use the laboratory's case type as a specimen type proxy.

### Further work

The assigned pathologist can request a level, deeper section, recut, unstained slide or an
applicable catalog stain on a surgical case ready for review or already at Further work.
Each order names an active block or slide and keeps the applicable catalog revision. Before
sign-out, the bench records a new case slide. Recording an unstained output or checking the
eligible stained output completes the order. Open orders block first sign-out.

After sign-out, a pathologist with **Can sign out cases** can order on an accessible case
and must choose an unreplaced report version. Bench staff record a separate output and evidence
on the order, preserving the signed casework. A qualified pathologist can report its completed
results in an addendum. See [the further-work workflow and queues](workflows.md#order-and-complete-further-work).

Eligible pathologists can also [order a marker panel](workflows.md#order-a-marker-panel) from
one source in either stage. The reviewed roster is saved as individual orders with the same
reason and, after sign-out, the same original report target. Each member has its own completion,
cancellation and addendum history.

### Diagnosis and sign-out

The assigned pathologist records a diagnosis for each part, or one diagnosis covering several
parts, with an optional microscopic description and a comment. The pathologist can also
[record marker results](workflows.md#record-marker-results) for eligible checked slides. A linked
addendum can report the result of its exact signed-case completion. Sign-out is refused while a remaining
part has no diagnosis, work ordered on the case is unfinished or the case is held by a deficiency. Only a
holder of Can sign out cases signs, only for a case assigned to them, with their own password
entered again; nobody signs for another person. The sign-off keeps exactly what was signed with a
checksum. The report is released to the client at sign-out.

Administrators can also [send each signed report to another system](workflows.md#send-signed-reports-to-another-system)
as a data file in a folder on the server, follow each message and resend it with a reason.

The assigned pathologist can [compare earlier local cases](workflows.md#review-and-link-previous-cases)
while drafting, including cases on a locally merged patient record. With **Can view patient
information**, they can review signed diagnoses and supplemental findings after any required
confirmation and record or withdraw a private link between eligible surgical pathology or cytology cases.
Sign-out fixes the link history for future review by the assigned pathologist with that grant.

### Reports and their versions

Each signed act issues a report version numbered after the case (`S26-000123-R1`): the original
report and any later addenda or amendments. A version is a frozen copy of what it reports and a PDF made
from that copy with its SHA-256 checksum, and it never changes. The PDF carries the laboratory's
name and address where the work was done, the case number and page numbers on every page, the
patient's name and an identifier, the client and ordering clinician, collected and received dates,
the clinical history, each part with its source, gross description, microscopic description,
diagnosis and comment, the condition and disposition of any failed or rejected part, who signed
and when, and a clear end of report. The same version can be
[downloaded as data](workflows.md#download-a-report-as-data) for another system: a JSON file that
holds what the PDF prints, with the laboratory's own code for each section.

### Addenda and amendments

A pathologist with sign-out permission can [add information](workflows.md#sign-an-addendum)
to an unreplaced version. The new signature covers the added findings. The version identifies
the report it supplements and carries the latest shared findings with their attribution.

A pathologist with that permission can also [amend an unreplaced report](workflows.md#amend-a-signed-report)
with a category and reason. The amendment replaces exactly one version and starts with the latest
corrected shared findings, or the original if there has been no correction. If the selected
version contains its own added findings, the amendment preserves them and their original
attribution. Other additions remain separate. Corrections to printed patient identification
need **Can view patient information** and any required confirmation. A draft belongs to its
opener and stays unsigned until they issue the replacement. The case stays signed out and
earlier reports and PDFs stay as issued.

The laboratory supplies its own amendment categories. Staff record contact with the ordering
client separately from issuing the report, delivering a copy or sending an automatic notice.
Clients can follow the replacement and supplementation links their current access allows.

For a send-out, a Pathologist with **Can sign out cases** and **Can view patient information**
can [sign a local summary](workflows.md#sign-a-local-send-out-summary) linked to the current
eligible original on a signed case. The signed document carries the test and every performing
laboratory's name and address with the local wording and signature. A later amendment can
correct the summary or explain a withdrawal. It preserves the earlier addition and signature.
The outside PDF and report number stay in protected staff history.

### Significant findings and the call log

The [case log](workflows.md#record-significant-findings-and-communications) records individual
findings and completed phone or in-person exchanges. A pathologist flags a finding on their
assigned open case or on a signed-out case they can access. On a clinical case, staff who can record
or review results and pathologists who can sign out cases [flag a
result](workflows.md#call-about-a-clinical-result), signed or not. Staff with an eligible role, and on
clinical cases the staff who can record or review results, can record
an exchange with an active clinician or contact serving the case's ordering site or organization.
A communication can answer one finding or remain unlinked. The laboratory decides what to flag,
how to verify recipients and what steps to take to reach them. The log provides no automatic
alert, deadline or sign-out hold.

The administrator chooses whether to print eligible conversations **After diagnoses** or
**Before signature**, with **Do not print** as the default. When enabled, review shows what
authorized recipients will see. Each signed issue freezes its own section. The staff history
keeps earlier entries and details such as the recording time and the reasons for corrections.
Staff record copy delivery and amendment contact separately.

### Retention

[Retention rules and retain-until dates](workflows.md#retention-rules-and-retain-until-dates) are
built. Retention periods are the laboratory's settings by item type (reports, requisitions,
histopathology slides, cytology slides, blocks, residual tissue, clinical specimens), never shipped
as defaults. Each item of a case shows its retain-until date, the latest date its active rules give,
and residual tissue a rule covers is kept at least until the case closes. A clinical specimen's date
does not wait for its results. A retention hold on a case keeps every item whatever its date. Signed-out blocks and slides are [filed in archive
boxes](workflows.md#file-blocks-and-slides-in-the-archive) and [lent and
returned](workflows.md#lend-blocks-and-slides). Blocks and slides past their retain-until date
are [listed as due for disposal](workflows.md#dispose-of-blocks-and-slides); a holder of Can
authorize disposal authorizes each disposal with its method, and it is recorded with who carried it
out and when. Nothing is deleted by the application.

## Quality indicators

Laboratory supervisors and administrators can [review monthly quality indicators](workflows.md#review-monthly-quality-indicators)
and open the records behind each count. These cover requisition deficiencies by reason,
slide rejections, amended versions per 1,000 first reports by category, significant-finding flags
and the time to their first recorded communication, whether second reviewers agreed with the
draft, and intraoperative correlation outcomes by receipt month. When the laboratory sets an intraoperative reporting target, a separate figure
shows the share reported within it, including pending consultations in the denominator. The
optional case delay limit applies to late first sign-outs and open cases. Once the laboratory sets
its working days and turnaround targets, another figure shows the share of cases first signed within
target, and each month opens by case type and by the pathologist who signed, with the time cases
spent in accessioning, grossing, histology and review. The supervisor
dashboard also shows that share and delayed cases by stage. The laboratory chooses its objectives
and interprets the figures.

## Identifiers and labels

Cases and parts receive their identifiers at accession. Blocks and slides receive theirs when staff
record them.

| Identifier | Form | Rule |
| --- | --- | --- |
| Case number | `S26-000123`: the case type's prefix (one to three capital letters, such as `S` for surgical pathology), a two-digit year, a hyphen and a six-digit sequence that starts again each year for each prefix | Given when the case is opened; never reused, a cancelled case keeps it |
| Part | `S26-000123-A`: letters in order, `Z` followed by `AA` | Never reused within the case |
| Block | `S26-000123-A1`: the part and a number in order | Never renumbered |
| Slide | `S26-000123-A1-2` from a block, `S26-000123-A-1` from a part | Never renumbered |
| Report version | `S26-000123-R1`, `S26-000123-R2` | One sequence per case across originals, addenda and amendments |
| Patient number | `PT-000123` | The laboratory's own; the patient's other identifiers sit beside it |

**Built.** Bench staff [print specimen labels](workflows.md#print-specimen-labels) for open
cases from Grossing or Microtomy, or from **Outside consultation** for eligible physical receipts.
Each label shows the full part, block or slide identifier in text.
The QR code or Code 128 barcode contains exactly that identifier. Slide labels show the frozen
stain code when recorded, **Unstained** for an unstained local slide, or **External** for a
received slide without a requested local stain. Supervisors set the stock and can opt in to printing
the patient's name for each label type. Named PDFs require **Can view patient information** and
record an access. Each reprint requires a reason.

**Built.** Staff [scan labels at the bench](workflows.md#scan-labels-at-the-bench) to open a
permitted record or verify an identifier against selected work. At assembly, the inventory
shows which review slides staff scanned and which are missing. Scans record who, when and
what matched. Embedding scans verify the cassette's identity.

**Built.** Histotechnologists, laboratory supervisors and administrators [record processing runs
and embedding](workflows.md#record-processing-runs-and-embedding). Each run starts with a reviewed
cassette roster and the laboratory's processor and program names. Staff count matching scans and
keep missing cassettes on the roster when the run ends. A separate confirmation records who
embedded a block and when. Cutting and sign-out can proceed without processing and embedding records.
Processor interfaces and reagent tracking are outside this workflow.

**Built.** Staff [track material custody](workflows.md#track-material-custody) for each part, block
and slide. A station match records the handler and can confirm an active internal location. General
lookups and unsuccessful checks are observations. Authorized staff can record a placement, move
or handover and correct the last handling entry on an open case. [Archive
filing](workflows.md#file-blocks-and-slides-in-the-archive) and [loans](workflows.md#lend-blocks-and-slides)
are built.

## Patient information

The product holds the protected health information of human patients. Everything in the
repository, the demonstration, tests and screenshots is synthetic: invented laboratories,
practices, clinicians, patients and diagnoses.

**Built.** The capability Can view patient information, granted to named people only; a rule that
can require a second factor of its holders; an optional confirmation before the first reveal in a
session; access records of sensitive reads that the database refuses to change or delete; answers
to signed-in sessions never stored by browsers; and the rule that keeps fields marked as patient
information out of kept typing, email notices, logs and audit payloads
([safeguards](safeguards.md)). With patients:

- A patient's names, date of birth, address and phone, each identifier's value, and the same
  details as they stood before each correction, are marked fields. Staff without the capability see the patient number, sex and age; with it, they reveal
  each identifying detail on its own, each reveal an access record.
- Identifiers are masked until revealed, and a patient is found by an identifier's whole value only,
  posted so it never goes into an address; each patient found that way is an access record. Only
  holders of the capability search by name and date of birth, and each patient shown is recorded.
- Staff with **Can view patient information** can review possible duplicates. The system records
  access for each patient shown. A supervisor with the same grant can merge records with a reason.
  Both numbers and histories remain traceable. Open cases move to the record kept. Closed cases
  keep their original patient and issued report versions.
- A change history says that a marked field changed, never what it held.
- Emergency access: a holder of Can use emergency access, without the patient capability, opens one
  case's patient information for the laboratory's time limit, with a reason from its list and in
  their own words and Confirm it is you. Each reveal is an access record marked as emergency access,
  a notice naming the case number only tells the roles the laboratory chose, and an administrator
  other than the person reviews each use once it has ended. With no time limit set, it cannot be
  started. A patient merge ends active uses on cases it moves or links for the first time.
- Staff with **Can review access records** can trace reads, emergency uses and changes by person
  or patient number. Signed findings preserve the entries reviewed and the reviewer's text. The
  administrator's decision on each emergency use stays in Emergency access.

**Planned** (every item that shows a patient):

- The case's pages show the patient number, sex and age, and the patient's identity by reveal only.
- Notices, logs and audit payloads never carry a patient's details; a notice names a case number
  only.
- Clinical history, gross descriptions and diagnoses are narrative and are audited as written;
  their help says not to repeat a patient's name or identifiers there.
- Reports and patient details never travel by email.

## Regulatory points that constrain design

These texts explain design decisions. They say nothing about what a particular laboratory must do,
and the product does not make a laboratory meet them. Each laboratory identifies the rules,
accreditation and contracts that apply to it. Read on the date given; the
[roadmap's sources](roadmap.md#sources) list addresses and editions.

| Point | Design consequence | Source (jurisdiction), read |
| --- | --- | --- |
| The requisition solicits the requester, the patient's name or unique identifier, sex and age or date of birth, the tests, the specimen source, the collection date and, where appropriate, time; for Pap smears the last menstrual period and previous abnormal reports, treatment or biopsy; oral requests need written authorization solicited within 30 days | Requisition fields on the case; gynecologic history on gynecologic cytology cases; oral requests flagged until authorized | 42 CFR §493.1241 (United States), 2026-12-08 |
| The date and time a specimen is received is documented | Received at, by and how on each case | 42 CFR §493.1242(b) (United States), 2026-12-08 |
| The record system holds positive identification of the specimen, receipt time, the condition and disposition of unacceptable specimens, and who performed each step and when | Unique identifiers for case, part, block and slide; a person and a time on every step; deficiencies with their disposition | 42 CFR §493.1283(a) (United States), 2026-12-08 |
| Immunohistochemical and fluorescent stains checked for positive and negative reactivity each time of use; a control slide of known reactivity with each special-stain slide or group, its reaction documented | Control slides recorded per run; failed controls stop the run's slides | 42 CFR §493.1273(a) and (f) (United States), 2026-12-08 |
| Tissue remnants preserved until a diagnosis is made; tissue pathology reports signed by a qualified individual; an electronic signature authorized by the individual who examined the case and made the diagnosis; a recognized system of disease nomenclature | Residual tissue kept at least until sign-out; Can sign out cases granted by the laboratory; each signer signs with their own password; diagnosis wording and code lists are the laboratory's | 42 CFR §493.1273(b), (d) and (e) (United States), 2026-12-08 |
| Rescreen of at least 10 percent of negative gynecologic cases, randomly selected, before reporting; comparison with histology; review of the previous 5 years of negative specimens for a current HSIL, adenocarcinoma or other malignant neoplasm; annual statistics; a workload limit per screener with an absolute maximum of 100 slides in 24 hours, and records of slides and hours per person | Rescreen selection that holds release; correlation and look-back lists; annual counts; workload records checked against each screener's limit | 42 CFR §493.1274(c) and (d) (United States), 2026-12-08 |
| The report shows patient identification, the name and address of the laboratory location, the report date, the test, the specimen source, the result, and the condition and disposition of unacceptable specimens; results released only to authorized persons; immediate alert for imminently life-threatening findings; referred results not revised; corrected reports issued promptly with the original kept | Report content; portal scoped to the order and designated Portal copies; call log; referral reports kept unchanged; amendments as new versions | 42 CFR §493.1291(c), (f), (g), (i) and (k) (United States), 2026-12-08 |
| Pathology reports kept at least 10 years, histopathology slides 10 years, cytology slides 5 years, blocks 2 years, remnants until diagnosis | Retention as the laboratory's settings by item type; no automatic deletion | 42 CFR §493.1105(a) (United States), 2026-12-08 |
| Tissue pathology reports, tissue blocks and histopathology slides kept 20 years; cytology slides 7 years with an abnormality and 3 without | Retention periods are per laboratory, because states set longer ones | 10 NYCRR §58-1.11 (New York State), Cornell LII copy, 2026-12-08 |
| Tissue blocks and slides kept for 30 years where they form part of the primary record (a recommendation, not law) | Retention periods are per laboratory, because recommendations abroad are longer | RCPath and IBMS G031, version 6, October 2025 (United Kingdom), 2026-12-08 |
| Unique user identification and an emergency access procedure (Required); automatic logoff; audit controls; integrity; person or entity authentication; transmission security | One account per person, emergency access with a reason, session limits, access records and change history, frozen report versions, a second factor for holders of the patient capability, HTTPS | 45 CFR §164.312 (United States), 2026-12-08 |
| A provider's policy that delays the release of laboratory results so the ordering clinician can review them first is likely an interference with access to electronic health information | Reports are released at sign-out; nothing holds them back by default | ONC information blocking FAQ, updated 2025-09-12 (United States), 2026-12-08 |
| Software for transferring, storing, converting formats or displaying laboratory data and results and a professional's findings is excluded from the device definition unless it is intended to interpret or analyze them | No interpretation, no suggested diagnosis, no automatic release of a diagnosis | 21 U.S.C. §360j(o)(1)(D) (United States), Cornell LII copy, 2026-12-08 |
| The publisher requires a written licence to store its cancer protocols as discrete data fields or distribute the originals or modified protocols publicly | The product ships no protocol content. Laboratories author their own structured templates. | [College of American Pathologists, Current Cancer Protocols terms of use](https://www.cap.org/protocols-and-guidelines/cancer-protocols/current-cancer-protocols/) (United States), 2026-12-15 |

## What differs between countries

| Topic | What the product does |
| --- | --- |
| Patient and clinician identifiers | Stored as a scheme and a value from the laboratory's list (medical record number, national health number, provincial health number, national identity number); none is required |
| Retention periods | Settings by item type; the laboratory enters the periods that apply to it, which range from 2 years to 30 or more |
| Audit trails | One append-only change history serves rules that name an audit trail explicitly |
| Where data is stored | Self-hosted: the laboratory chooses where its installation and backups live |
| Terms | Case types, priorities, procedures, fixatives, deficiency reasons and interpretation categories are the laboratory's lists, so "histopathology" and "surgical pathology" are both available |
| Structured reporting | Laboratories author and preview templates for their own case types and procedures. The application ships without licensed protocol or dataset content. Applying templates and recording findings are planned. |
| Dates, times and names | Stored as dates and instants; shown in the laboratory's format; names as family and given parts with other names as text. Planned: [multiple languages](roadmap.md#multiple-languages), with the laboratory's formats for dates, times and name order |
| Payers | Coverage details are optional, entered as written, and never required |

## Assumptions

Where research found no source, the product chooses the option that is cheapest to change later.

| Assumption | Default | What would change it |
| --- | --- | --- |
| Case numbers by case type, year and sequence suit most laboratories | `S26-000123` with a prefix per case type | A laboratory with an existing format to keep |
| The pathologist who signs is the one assigned | Sign-out only by the assigned pathologist, who can take the case first | Laboratories asking for group sign-out |
| One report per case | All parts report together; addenda and amendments follow | Laboratories that issue a report per part |
| No preliminary reports in the first version | Reports are issued at sign-out | Laboratories asking to issue findings before sign-out |
| Patient names off labels until turned on | Labels carry identifiers and the stain | A laboratory that prints names on slides |
| Bench scanning uses standard input on a connected device | Keyboard, a scanner that types into a field or a phone camera with permission on HTTPS | Laboratories that need offline scanning or RFID |
| Bench labels print from PDFs | No printer drivers or printer languages in the application | Laboratories with printers that accept no PDF |
| Small laboratories exchange reports as PDFs first | PDF in the portal; HL7 later with a partner | A partner ready to test HL7 |
| A cytotechnologist may release some negative gynecologic categories | The laboratory defines eligible negative categories and authorizes each cytotechnologist. Both start empty | Laboratories that route every case to a pathologist |

## First version

The first version is complete when every requirement below is built. Each is built by exactly one
roadmap item.

| # | Requirement | Roadmap item |
| --- | --- | --- |
| 1 | Ordering clinicians with identifiers as scheme and value, at one or more client organizations | Ordering clinicians and their identifiers (built) |
| 2 | Patients with identifiers as scheme and value, identifying details revealed only with the capability | Patients and their identifiers (built) |
| 3 | Case types with number prefixes, procedures and fixatives as the laboratory's lists | Built: [Reference data](workflows.md#reference-data) |
| 4 | A revisioned catalog of stains and procedures | Built: [Reference data](workflows.md#reference-data) |
| 5 | A case with patient, client, clinician, requisition details and parts, numbered at once | [Built — accession a case with its specimen parts](workflows.md#accession-a-case-with-its-specimen-parts) |
| 6 | Gross descriptions and blocks per part | [Built — gross description and blocks submitted](workflows.md#gross-description-and-blocks-submitted) |
| 7 | Slides cut from blocks and the stains ordered on them | [Built — cut slides and order stains on them](workflows.md#cut-slides-and-order-stains-on-them) |
| 8 | Stained and checked slides, and the case marked ready | [Built — record stained slides and mark the case ready](workflows.md#record-stained-slides-and-mark-the-case-ready) |
| 9 | Case assignment and the pathologist's worklist | [Built — assign a case to a pathologist](workflows.md#assign-a-case-to-a-pathologist) |
| 10 | Diagnosis by part with microscopic description and comment | [Built — draft the diagnosis by part](workflows.md#draft-the-diagnosis-by-part) |
| 11 | Sign-out by a designated pathologist, a frozen report version with a PDF and checksum | [Built — sign out a case and issue the report](workflows.md#sign-out-a-case-and-issue-the-report) |
| 12 | Signed reports in the client portal, scoped to the order and designated Portal copies | [Built — find cases and download signed reports](workflows.md#find-cases-and-download-signed-reports) |
| 13 | Report-ready notices naming a case number only | [Built — report-ready notices](workflows.md#report-ready-notices) |
| 14 | Emergency access with a reason and a review | [Built — emergency access to a case's patient information](workflows.md#emergency-access-to-a-cases-patient-information) |
| 15 | Deficiencies, holds, client contacts and oral requests awaiting authorization | [Built — requisition deficiencies and acceptance](workflows.md#record-requisition-deficiencies-and-oral-requests) |
| 16 | Corrections, moving a case to another patient and cancellation | [Built — correct, move or cancel a case](workflows.md#correct-move-or-cancel-a-case) |
| 17 | Duplicate patients found and merged | [Built — duplicate patients and merging](workflows.md#duplicate-patients-and-merging) |
| 18 | Access review with signed reviews | [Built — review access and sign findings](workflows.md#review-access-and-sign-findings) |
| 19 | Labels for containers, cassettes and slides | [Built — print specimen labels](workflows.md#print-specimen-labels) |
| 20 | Scanning at each station with mismatches refused | [Built — scan labels at the bench](workflows.md#scan-labels-at-the-bench) |
| 21 | Locations and custody of parts, blocks and slides | [Built — track material custody](workflows.md#track-material-custody) |
| 22 | Processing runs | [Built — record processing runs and embedding](workflows.md#record-processing-runs-and-embedding) |
| 23 | Stain runs with control slides | [Built — record stain runs and controls](workflows.md#record-stain-runs-and-controls) |
| 24 | Copy-to clinicians, report destinations and delivery records | [Built — copy-to clinicians and report delivery records](workflows.md#copy-to-clinicians-and-report-delivery-records) |
| 25 | Addenda | [Built — sign an addendum](workflows.md#sign-an-addendum) |
| 26 | Amendments with reason and notification record | [Built — amend a signed report](workflows.md#amend-a-signed-report) |
| 27 | A call log for significant findings | [Significant findings and the call log](roadmap.md#significant-findings-and-the-call-log) |
| 28 | The patient's previous cases at review | [Built — review and link previous cases](workflows.md#review-and-link-previous-cases) |
| 29 | Text snippets for gross descriptions and diagnoses | [Built — text snippets for gross and diagnosis](workflows.md#text-snippets-for-gross-and-diagnosis) |
| 30 | Levels, recuts, deeper sections and special stains ordered from the microscope | [Further work ordered from the microscope](roadmap.md#further-work-ordered-from-the-microscope) |
| 31 | Immunohistochemistry and in situ hybridization with results by marker | [Marker reference data](workflows.md#set-up-marker-reference-data), [panel ordering](workflows.md#order-a-marker-panel) and [marker results and corrections](workflows.md#record-marker-results) are [built](roadmap.md#immunohistochemistry-and-in-situ-hybridization) |
| 32 | Tests sent to another laboratory and their reports kept unchanged | [Referral laboratory setup](workflows.md#set-up-referral-laboratories), [send-out tracking and returns](workflows.md#track-send-outs-and-returns), [original report receipt](workflows.md#receive-original-send-out-reports) and [signed local summaries](workflows.md#sign-a-local-send-out-summary) are built. See [Send-out tests to another laboratory](roadmap.md#send-out-tests-to-another-laboratory). |
| 33 | Non-gynecologic cytology cases and preparations | [Part details, preparations, screening and sign-out](workflows.md#record-and-review-non-gynecologic-cytology) are [built](roadmap.md#non-gynecologic-cytology-cases-and-preparations). |
| 34 | Gynecologic cytology cases with their history | [Requisition history, part preparation and direct slides](workflows.md#record-gynecologic-history-and-slides) are [built](roadmap.md#gynecologic-cytology-cases-with-their-history). |
| 35 | Gynecologic screening, interpretation and release | [Primary screening, release and confirmation](workflows.md#record-and-release-gynecologic-screening) are [built](roadmap.md#gynecologic-screening-and-release). |
| 36 | Workload limits and records per screener | [Policy, personal limits, hours and counts](workflows.md#record-and-review-screening-workload) are [built](roadmap.md#screening-workload-limits-and-records). |
| 37 | Random rescreen of negative gynecologic cases before release | [Rescreening, decisions and confirmation](workflows.md#rescreen-negative-gynecologic-cases) are [built](roadmap.md#rescreening-of-negative-gynecologic-cases). |
| 38 | Cytology-histology correlation and the five-year look-back | [Review queues, recorded decisions and amendment handoff](workflows.md#correlate-gynecologic-findings-and-review-prior-cases) are [built](roadmap.md#correlation-with-histology-and-the-five-year-look-back). |
| 39 | Annual cytology statistics | [Annual comparison and CSV](workflows.md#review-annual-cytology-statistics) are [built](roadmap.md#annual-cytology-statistics). |
| 40 | Consultation cases on outside material | [Accession, local work, report and return](workflows.md#record-a-consultation-on-outside-material) are [built](roadmap.md#consultation-cases-on-outside-material). |
| 41 | Intraoperative consultations with the call record and correlation | [Receipt, preliminary result and signed correlation](workflows.md#record-intraoperative-consultations) are [built](roadmap.md#intraoperative-consultations). |
| 42 | Structured report templates the laboratory builds | [Authoring, preview and version history](workflows.md#set-up-report-templates) are [built](roadmap.md#structured-report-templates). |
| 43 | Structured findings on cases and in reports, with required items checked | [Structured findings on cases and reports](roadmap.md#structured-findings-on-cases-and-reports) |
| 44 | Template files exported and imported | [Download and import](workflows.md#move-a-template-to-another-installation) are [built](roadmap.md#template-files-export-and-import) |
| 45 | Code systems the laboratory loads, with versioned loads of their concepts | Built: [Code systems](workflows.md#code-systems) |
| 46 | Retention rules by item type and retain-until dates | Built: [Retention rules and retain-until dates](workflows.md#retention-rules-and-retain-until-dates) |
| 47 | Storage locations and filing of blocks and slides | Built: [File blocks and slides in the archive](workflows.md#file-blocks-and-slides-in-the-archive) |
| 48 | Loans and retrievals | Built: [Lend blocks and slides](workflows.md#lend-blocks-and-slides) |
| 49 | Authorized disposal | Built: [Dispose of blocks and slides](workflows.md#dispose-of-blocks-and-slides) |
| 50 | Turnaround targets and overdue cases | Built: due dates, Overdue and Due today ([Turnaround targets and due dates](workflows.md#turnaround-targets-and-due-dates)); the monthly share signed within target is built ([Quality indicators](workflows.md#review-monthly-quality-indicators)); the breakdown by case type and pathologist is built ([See a month by case type and pathologist](workflows.md#see-a-month-by-case-type-and-pathologist)), with the time in each stage |
| 51 | Bill-to and coverage details as entered | Built: [Record bill-to and coverage details](workflows.md#record-bill-to-and-coverage-details) |
| 52 | Charge lines captured from the work, and their export | Built: [Charge lines and their export](workflows.md#charge-lines-and-their-export) |
| 53 | A dashboard per role, first for the histology bench, on rules shared by every dashboard | Dashboards by role, starting with the histology bench (built) |
| 54 | The supervisor's view of work and delays by stage, cases sent back, requisition holds and slide rework | Laboratory supervisor's dashboard (built) |
| 55 | Accessioning's view of open cases missing a requisition file or clinician, contacts to complete, open deficiencies and overdue oral requests | Accessioning and client services dashboard (built) |
| 56 | The administrator's view of jobs, notices, second factors and certificates | Administrator's dashboard (built) |
| 57 | The pathologist's view of their cases ready for review and unassigned cases | Pathologist's dashboard (built) |
| 58 | New reports, cases in progress and held cases on the client portal home | [Built — check work on portal Home](workflows.md#check-work-on-portal-home) |
| 59 | Monthly quality indicators with their numerators and denominators | [Quality indicators for supervisors](workflows.md#review-monthly-quality-indicators) (built) |
| 60 | The cytotechnologist's view of cases to screen, workload and rescreens | [Screening and workload figures](roadmap.md#cytotechnologists-dashboard), [gynecologic confirmation](workflows.md#find-gynecologic-screening-work), and both [rescreening dashboard actions](workflows.md#find-and-record-rescreens-and-decisions) are built. |
| 61 | Part sites and diagnoses coded with the laboratory's code systems, and uncoded diagnoses listed | Built: [Code part sites and diagnoses](workflows.md#code-part-sites-and-diagnoses) |
| 62 | Signed cases that match the laboratory's lists of reportable tumors, queued for each registry until an outcome is recorded | Built: [Queue reportable tumors for a registry](workflows.md#queue-reportable-tumors-for-a-registry) |
| 63 | Client organizations, clinicians, case types, procedures, fixatives and stains imported from and exported to CSV files | Built: [Import and export setup records](workflows.md#import-and-export-setup-records) |
| 64 | Clinical sections with their specimen types, units, versioned tests and reference intervals | Built: [Clinical tests](workflows.md#clinical-tests) |
| 65 | Clinical cases with their specimens | Built: [Accession a clinical case](workflows.md#accession-a-clinical-case) |
| 66 | Clinical tests ordered on the specimens of clinical cases | Built: [Order clinical tests](workflows.md#order-clinical-tests) |
| 67 | Results of clinical tests, recorded from a list by section and corrected with a reason, with limits such as less than 5 and why a result cannot be given | Built: [Record clinical test results](workflows.md#record-clinical-test-results) |
| 68 | Review of each clinical test result by someone other than the person who recorded it | Built: [Review clinical test results](workflows.md#review-clinical-test-results) |
| 69 | Reviewed results of a clinical case in a signed report that closes the case | Built: [Sign out a clinical case](workflows.md#sign-out-a-clinical-case) |
| 70 | A wrong result of a signed clinical case, corrected and reviewed by a second person, in an amendment that prints what it replaces | Built: [Correct a signed clinical result](workflows.md#correct-a-signed-clinical-result) |
| 71 | Signed clinical cases whose report gives a result since corrected and reviewed, listed for pathologists until an amendment gives it | Built: [Find corrected results that wait for an amendment](workflows.md#find-corrected-results-that-wait-for-an-amendment) |
| 72 | Clinical cases whose results are all reviewed, listed for pathologists until one signs the report | Built: [Find clinical cases to sign](workflows.md#find-clinical-cases-to-sign) |
| 73 | A clinical result returned with a reason by the person who reviews it, listed until someone corrects it or confirms it unchanged | Built: [Return a clinical result](workflows.md#return-a-clinical-result) |
| 74 | Lent and disposed-of blocks and slides left out of send-outs, further work and consultation returns, and neither lent nor disposed of while an order needs them | Built: [Later work on lent or disposed-of material](roadmap.md#later-work-on-lent-or-disposed-of-material) |

Already in place for the first version: accounts with roles, capabilities and second factors,
client organizations, sites, contacts and portal access, the patient-information safeguards of the
frame, audit and access records, page help, release notes in What's new and the changelog,
scheduled jobs, attachments and the demonstration.

Also built, outside the first version's list: [assistant access](assistant-access.md) through the
Model Context Protocol, parts 1 and 2 and, from part 3, the clinical text and patient identity of
one case, finding a patient by number or identifier, a case's clinical age at collection, a part's
container label and the signed text of one report version. Staff connect an AI assistant that acts as them and can
ask whom it acts for and list the laboratory's case types, procedures, fixatives, priorities,
stains and client organizations. Where the laboratory records an agreement for a registered
assistant and switches case work on, a person may also let it find and open cases, each case
opened recorded as their read, and read the grossing queue, the microtomy queue and, for a
pathologist, their own worklist. Where the laboratory also switches clinical text on, a person may
let it read one case's clinical history, clinical diagnosis, part sites and gross descriptions.
Where it switches patient identity on, a person who holds Can view patient information may let it
reveal one identifying detail of one case's patient at a time, including a case's clinical age at
collection and a part's container label, each recorded as their reveal, and
find one patient by patient number or an identifier's exact value, never by name, each match
recorded as their read. With
both approved, it may read one signed report version's diagnoses and text at a time, each recorded
as their reveal of the version.
