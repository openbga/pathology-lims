# OpenBGA Pathology LIMS architecture

Each deployment serves one laboratory and its client organizations. A single Django application
renders the staff workspace and the client portal and stores their records in PostgreSQL. The
browser uses ordinary URLs and forms, with HTMX for partial updates. The application assumes
online access. Python dependencies are pinned in [uv.lock](../uv.lock) and browser assets are
served locally. [Browser dependency versions and licenses](../static/vendor/README.md)

PDFs are rendered on the server by WeasyPrint through one helper, `core.pdf`: a feature passes in
the HTML of its document, and the renderer loads only the vendored fonts (Overpass, and DejaVu Sans
for what it lacks, one family name of their own per file: the same files on every host) and the
resources the feature hands it under private URL schemes. It refuses every other URL (network,
`file:` and `data:`), so rendering makes no outbound request. What can be printed is a declared
list, decided before rendering: the feature passes every value it prints by field, each character
must be on the list and held by the font that draws it, and any other is refused with the field's
name, never the value. No glyph-substitution feature of the fonts is on, so a character is drawn by
its own glyph. Every character on the list, and a sample of the sequences a substitution rule of the
fonts names (every admitted character at every position of each rule), is proven in a printed PDF,
on Linux in the unit tests and in the built image (`reports.proof`): each painted by a page with its
font's own outline at each weight a report prints a value in, read from the font program the file
embeds, and its text read back with Poppler as itself (a special space as a blank or nothing between
its neighbours). A page the check cannot read fails it. The proof establishes the characters, not
the layout: whether a stylesheet leaves a glyph visible is tested on the report itself
(`reports/tests/test_render.py`, `test_review_round1_printing.py`, `test_review_round2_printing.py`). After rendering, a PDF that embeds any other face, or drew a character as a box, fails. The
renderer's own log messages can repeat the document's text, so a log record factory makes them
harmless as they are created: no handler, wherever it is attached, receives their text, and a render
logs codes and counts only. [PDF rendering](../core/pdf.py)

This repository holds the application frame and the implemented workflows from accession and
requisition follow-up through histology and sign-out. Feature apps register their pieces with the
frame. The [roadmap](roadmap.md) tracks the workflows to come. Patient records and identifiers
hold protected health information under the [safeguards](safeguards.md).

## Application boundaries

| Package | Responsibility |
| --- | --- |
| `config` | Runtime settings, URL configuration, logging and the digests the security settings compare |
| `accounts` | User identities, roles, explicit capabilities and their end dates, authentication and its limits, sessions, sign-in history, the second-factor rule's enforcement, compromised passwords, Confirm it is you (before a change to access or security settings), deactivation records, kept typing, single sign-on through the laboratory's OpenID Connect provider for linked staff accounts, the account administration console and the initial setup command |
| `core` | Laboratory profile (logo, certificates, privacy, security and laboratory director contacts), the security settings facts (patient information among them), session limits, the second-factor rule and the rule for confirming before the first reveal of patient information, the marking of fields that hold patient information, audit events, access records, sign-offs, record retention statement, navigation, preferences, page help, lists and grids, announcements, What's new and the changelog, PDF rendering, shared controls, request logging and limits, security headers, error pages and the demonstration commands |
| `clients` | Client organizations with parent organizations, sites, contacts, portal accounts and portal access, the staff timeline of an organization's changes, the portal home and cases, report notice preferences, ordering clinicians with their identifiers and organization links, and the laboratory's identifier schemes |
| `attachments` | Upload inspection, file metadata and bytes, withdrawal, authorized downloads and the download answer every file download uses, for the record kinds that feature work registers |
| `jobs` | The notification outbox and report-ready delivery, the scheduled jobs command and its registry, and the account the jobs act as |
| `catalog` | The laboratory's reference lists (case types with their case number prefixes, procedures, fixatives, priorities with one default, patient sex values with one meaning unknown), the stain and procedure catalog with its frozen revisions (`catalog.revisions`, formats `pl.stain-revision/1` and `pl.stain-revision/2`), revisioned marker result choices, panels and report templates, the clinical test catalog (sections, specimen types, units, and tests with result fields and frozen versions, `catalog.clinical_tests`, format `pl.clinical-test/1`, and the reference intervals of numeric fields, `catalog.reference_intervals`), the starter for `setup_lab`, and selectors for records that use the catalog |
| `cases` | Staff accession, numbered cases and parts, requisition attachments, case status and scope for later case work |
| `requisitions` | Laboratory deficiency reasons, case and part holds, attributed contacts and decisions, specimen disposition, oral requests and written authorization, and staff follow-up queues |
| `histology` | Grossing records of parts, blocks numbered within their part, gross photographs, slides cut from blocks or made from parts with their stain's catalog revision, slides stained, checked, rejected and cut again, cases sent back to histology, the grossing, microtomy and staining queues and the case stages At grossing, In histology and Ready for review |
| `cytology` | Accession-time routing for new cytology cases, gynecologic requisition history, preparation by part, primary screening and independent rescreening, correlation and look-back after issue, non-gynecologic part details and preparation rosters, and screening workload across both routes |
| `consultations` | Accession-time route for new consultations, versioned outside source and item receipt wording, initial recorded custody, and returns of original physical receipts to the referring organization |
| `intraoperative` | Numbered local surgical consultation receipts, preliminary results linked to the case call log and eligible material, attributed correlations and monthly quality cohorts |
| `further_work` | Orders tied to source material and frozen stain revisions, attributed output history before and after sign-out, the Further work case stage, and the scoped queues for waiting orders and completed orders awaiting an addendum |
| `stain_runs` | Reviewed stain runs against frozen stain revisions, expected slides and scan attempts, counted slides, control results, the lots used and the repeat queue shared with the histotechnologist dashboard |
| `labels` | Label layouts by type with saved revisions, and an issuance history by item. Renders stock-sized PDFs for open cases with QR or Code 128. |
| `stations` | Lookup by full identifier, identity checks against selected bench work, and a case assembly inventory with attributed scan history. |
| `processing` | Cassette processing runs with a fixed expected roster, scan attempts, first matches and attributed closure, and explicit embedding records by block. |
| `custody` | Laboratory locations and their revisions, and the current location, last handler and append-only event history for each part, block and slide. |
| `retention` | The laboratory's retention rules by item type, each item's retain-until date worked out from them on the case page (never stored), and retention holds on cases, placed and released with reasons. |
| `archive` | Archive boxes with a permanent code and a position (room, cabinet, drawer), and append-only filings of signed-out blocks and slides into them, each ending when the item is filed in another box or removed with a reason. Loans: a request to retrieve a case's blocks or slides, the loan's borrower, authorization and return date, and each item scanned out and back in with its condition (`archive.loans`). Disposals: blocks and slides past their retain-until date worked out from the retention rules (`archive.due`), a batch authorized with its method by a holder of Can authorize disposal, and the record of who carried it out and on which day (`archive.disposals`). `archive.guards` says whether a block or slide is on loan or disposed of to the steps that need it later: send-outs, orders for further work and consultation returns. A loan and a disposal leave alone what an order still needs (`further_work.status.needed`). Migration `0007` refuses the same conflicts in the database. |
| `billing` | One row per case of who it is billed to and the coverage details from its requisition, all optional, changed with a reason; member numbers, subscriber details and the authorization reference are marked as patient information. The laboratory's charge rules, a case's charge lines made from them once per rule and item (`billing.charges`), added, reviewed and voided with reasons, and exports of ready lines whose CSV file holds patient and coverage details. |
| `referrals` | Staff referral laboratory register with reviewed outside location revisions, case dispatches with immutable rosters, per-item custody and return evidence, and protected original report receipts |
| `signout` | A case's assignments to a pathologist (a chain, the latest current), the Worklist, Unassigned cases, a case's review page, diagnosis drafts by part and marker results by output with their revisions, previous case review and link history, and the report preview |
| `snippets` | Personal and shared plain text by narrative field, procedure scope for shared gross text, and attributed revisions for edits and retirement |
| `reports` | Sign-out, signed addenda and amendments, amendment drafts and client contact history, the laboratory's remote sites and report section codes, report versions with their frozen content, PDF and checksums, the sign page, a version's page, PDF download and data copy, who reads a version, and the case stage Signed out |
| `patients` | Patients and their identifiers, numbered from a counter (`core.numbering`), their reveal views, searches by number, exact identifier and name, duplicate review and patient merges, and the starter patient identifier schemes |
| `access_review` | Staff review of access records, emergency uses and changes, patient and person activity, review visits and signed findings |
| `portal_orders` | Surgical pathology orders submitted in the client portal: the right to order (`rights.py`, one rule for submitting, reading and printing), the immutable order with its own request number, its requisition as a PDF, and the staff list and page. `accession.py` links a case to the order it was accessioned from, inside `cases.services.accession_receipt`. `closing.py` closes an order that will not be accessioned and reopens it, as append-only records beside the order, under the same lock on the order as an accession. `linking.py` links an order to a case accessioned without it, after a comparison whose evidence is checked again under the locks, and removes such a link with its own append-only record. `waiting.py` says which orders wait for a case and which are late by the laboratory's limit, for the staff list, the order's page and the dashboard figure. An order names no patient record, and has at most one case that is not cancelled, and none while it is closed |
| `outages` | Paper receipts written during an outage: one list for each paper log, each receipt with its append-only changes, matching to a case, conflicts worked out on each read, and closing a list against the paper count. `accession.py` matches a receipt in the accession's own transaction |
| `external_systems` | The register of the laboratory's other systems, the links from slides to their images there, and the numbers those systems give a case, each under a case scheme (`clients.IdentifierScheme`). A patient's identifier can name its system too (`patients`). `addresses.py` holds the one rule for an address; `selectors.with_images` adds each slide's link to rows a page has already read, and decides on each read whether it opens. The application stores addresses and never fetches one |
| `outbound` | Export targets, the outbox of signed report versions for each target, their delivery as files (`outbox.py`), and resending |
| `reportable` | The laboratory's lists of reportable tumors with their rules, and the queue of signed report versions that match them (`queue.py`), with how each case ended |
| `dataimport` | Import and export of client organizations, clinicians, case types, procedures, fixatives and stains as CSV files. `kinds.py` names each file's columns and saves a row through the records' own services; `importing.py` runs the same work for the preview, which is rolled back, and for the import, which is kept only when its outcome is the one previewed. It has no tables |
| `clinical` | Tests ordered on the specimens of clinical cases, each at the version of the test it was placed at, their cancellation, their results with every correction, return and review, the lists of tests to perform and results to review, and the Clinical tests panel of the case's page |

Views and forms handle HTTP input, display and validation. Domain services use the Django ORM,
database constraints and explicit transactions. An action that affects multiple records checks
its authorization and the current state, makes the changes and records their audit events in the
same transaction. Row locks and expected revisions protect decisions against concurrent changes.
A form posted with an earlier revision of its record is shown again, to anyone who may still read
the record, with what was typed and the reason it cannot be saved: nothing is written. After its
last lock a change reads the acting account and its scope again before it writes. A page whose
parts must agree is read and drawn in one snapshot of the database (`core.concurrency.one_reading`,
the signed-in account included; one exception for now: Correct part drawn for a holder of Can view
patient information reads at READ COMMITTED, where its label reveal is decided); what drawing
writes is saved after the snapshot
(`core.concurrency.after_reading`). A form posted and not saved is drawn again from one reading
taken after the attempt: what it shows, the claims it carries and its messages about the records
come from that reading, the service's refusal adding only its errors about the entries; a form
whose step is no longer possible is drawn without its button (`histology/redraw.py`). The deployment's `TIME_ZONE` defines local input and display;
no request activates another zone. The laboratory profile records the zone selected at setup.

Feature apps extend the frame through registries rather than by editing it: attachment owners
(`attachments/owners.py`), scheduled jobs and notice topics (`jobs/registry.py`), navigation items
and sections (`core/templatetags/navigation.py`), capabilities (`accounts/roles.py`), starter
configuration that `setup_lab` loads (`accounts.setup.register_starter`), and page help
(`docs/pages`).

The reference lists in `catalog` keep a code per record that never changes once saved, and retire
records instead of deleting them; the database refuses both a code change and a deletion. Apps
that use them read `catalog.selectors` (`offered_case_types`, `offered_procedures`,
`offered_fixatives`, `offered_priorities`, `offered_sex_values`, `default_priority`,
`unknown_sex_value`), hold a chosen record FOR SHARE while they save it, and decide again that it
is active. They hold reference records before the case and its parts, blocks and slides (step 5 of
the case-work lock order), and several records of one list (the stains of an order) in ascending
id, the order in which the catalog's own changes lock that list's rows, so the two never deadlock
(`catalog/services.py` states the catalog's side). An app that numbers cases from a case type's prefix registers its check with
`catalog.usage.register_prefix_use`, so the prefix cannot change once a case uses it. A slide or an
order names a stain by its revision (`catalog.selectors.current_revision`, read after holding the
stain FOR SHARE), never by the stain alone: each change of what a stain is writes the next
`StainRevision`, a JSON copy with its SHA-256 that the database refuses to change or delete, so the
work keeps what it was made against. The database also checks that a revision holds what its stain
is when written, with the right checksum, and that a change of what a stain is commits with its
revision. `catalog.selectors.default_stain` is the stain for a new
block.

A [clinical test](workflows.md#clinical-tests) works the same way. The test and its result fields
are stable records, and each change to what they are writes the next `ClinicalTestVersion`, checked
by the database for its number, content and checksum and required at commit. A version copies the
names of its section and specimen types and the symbols of its units, so work that names a version
needs no other record to be read. A change locks the test, then holds the sections, specimen types
and units it names FOR SHARE in ascending id.

A `ReferenceInterval` belongs to a numeric result field and is no part of the version. It can only be
added or retired, under the test's lock, and the database refuses any other change. An exclusion
constraint keeps two active intervals of a field from covering the same sex and age, so no rule has
to choose between them.

[Report templates](workflows.md#set-up-report-templates) use frozen `pl.report-template/1`
definitions with an ordered question and option roster and stable identities for conditional
references. The authoring form carries signed evidence of the account, version and reviewed
selections. Publication rechecks authorization and reviewed case types and procedures, then
commits the attributed version and audit event together. Historical previews use the saved
scope labels and definition even after changes in the reference lists. Definitions live in the
catalog and have no case answers or report signatures.

## Authorization

Role and capability checks live in [accounts/roles.py](../accounts/roles.py). The eight roles are
Django groups created by `setup_lab`: `admin`, `supervisor`, `pathologist`,
`pathologists_assistant`, `histotechnologist`, `cytotechnologist`, `client_services` and
`billing`, with the labels in `ROLE_LABELS`. The admin role includes the operational roles
(`effective_roles`). A capability is an explicit grant, to a person or a group, for a step that
needs a named person rather than a role; no role implies one, the admin role included. The frame
defines one, `view_patient_information` ("Can view patient information", `PATIENT_CAPABILITY`);
`CAPABILITIES` holds it and feature work adds others. Superuser and staff status only open the
admin console. Portal accounts have a client organization and cannot hold staff roles or
capabilities. Client organizations are changed by the supervisor and client services roles
(`clients/permissions.py`); every staff role reads them.

A capability given directly (`accounts.models.CapabilityEnd`) and a portal access
(`PortalAccess.ends_at`) may end ([accounts/grant_ends.py](../accounts/grant_ends.py)). The form
takes a last day; the end stored is the start of the next day in `TIME_ZONE` as set when the day
is saved, so a later zone change does not move it. Each form sends back, hidden, the day it
showed: a day sent back unchanged keeps the stored end (`grant_ends.chosen_end`), and any other
day is a new choice (today or later, within 100 years). There is one clock: every check compares
the end with `transaction_timestamp()`, the database's time at the start of the checking
transaction, in the statement that reads the grant, so every process agrees. The choke points are
`accounts.roles.direct_grants` (every check of whether an account holds a capability directly)
and `clients.portal.current_access` (every portal scope reading); the second-factor rule's SQL
repeats the same condition. An ended grant stays stored, giving nothing; removing a direct grant
deletes its end and a grant given anew starts without one. Known limits: a change that checked
the grant before the end and commits after it is a holder's change, since nothing waits for an
end, and paths that bypass `save()` (`QuerySet.update`, raw SQL) take no gate.

Use the same scoped query in lists, pages, lookups, counts and actions. Portal reads start from
the signed-in account's organization in `clients.portal`. Portal views refuse staff accounts
(403) and return 404 for a case or report outside the current grant. A whole-organization grant
covers non-cancelled cases ordered by or explicitly shared as Portal copies with the account's
organization. A site grant covers only routes to the active sites it names. Case, version and
queue readers use the same scope. Only the ordering route exposes the submitter's reference.
Without a current grant the directory shows the organization and active contacts serving
the whole organization. Cases, reports and sites require a grant. Moving an account to
another organization resets its portal grant in the same transaction (`clients/signals.py`).
An account's kind is fixed by the database.

The case list, detail, home counts and PDF download share the selectors in
[`clients/portal_cases.py`](../clients/portal_cases.py). Each request authorizes a fresh account
in one database snapshot. Case search posts terms so they stay out of URLs and saved preferences.
PDF downloads check the version's scope and then verify the stored file's size and checksum.
Other attachments use the registered owner's `readable` selector
([`attachments/owners.py`](../attachments/owners.py)).

A form that changes roles, capabilities, security settings or another account's sign-in factors
mixes in `accounts.confirmation.ConfirmIdentity`: in the account administration the account, new
account, password, compromised-password, authenticator-removal and role forms, and the session
limits and second-factor rule forms. Unless the browser's session holds a re-authentication of
every factor the account has now, each within `ACCOUNT_REAUTHENTICATION_TIMEOUT` (the sign-in does
not count), the form adds the password and code fields and checks them before its own `clean()`,
so nothing is locked, decided or saved for a request that has not confirmed; the view's access
check comes first, so a refused request checks no password. Each factor proved is recorded as
allauth records a re-authentication, so allauth's own re-authentication pages and these forms read
the same records; a password re-authentication counts only while the account keeps the password
that was checked (a keyed digest of its hash in the session), a code only while it keeps the
authenticator the code came from and when it was given after its newest app was added. Failures go
through the adapter and allauth's signals into the sign-in history, as below. The confirmation
fields never count as a changed field. Ending sessions does not ask. The confirmation is read when
the save is checked and not held through the save. Tests run as confirmed unless marked
`confirmation` (the root and e2e `conftest.py`). `start_session` drops the re-authentication
records at every sign-in, even of the same account in the same browser.
[Confirm it is you](../accounts/confirmation.py)

## The acting account and the access gate

A change decides who may act from the acting account: active, a staff role or, for a portal
account, the access it holds. Reading the account again after the change's locks is not enough on
its own: PostgreSQL checks the rows a change names (its author, the audit event's actor, the
organization) at COMMIT, because Django declares foreign keys `DEFERRABLE INITIALLY DEFERRED`, and
that check can wait for another change. `accounts.acting.hold_actor` therefore holds the rows the
decision rests on `FOR KEY SHARE`, before the change's first other lock and until it commits: the
account, for staff its role memberships and groups and its capability grants, and for a portal
account its access and the sites it grants.

Each account also has an access gate, a transaction-level advisory lock. A change holds its
account's gate shared (`hold_actor`); whatever takes access away takes the gate of each account it
affects exclusively (`close_access`), in id order, before any row it locks: a save that
deactivates an account or moves a portal account to another organization
(`accounts.models.User.save`), the account page in the admin console, the role group page, a
portal access change, setting or moving the end of a capability given directly, and every removal
of a role, a capability or a portal site (the receivers in `accounts/acting.py`). It waits for that
person's changes under way. Advisory locks queue in order, so a change the person starts meanwhile
waits behind it, then reads the new state and is refused. Additions made on their own (a role
given in code, a capability added to a role) wait for nothing. A new password saved alone takes
the gate shared (`share_access`), after the session-ending lock below. `try_hold_access` takes the
gates without waiting, for scheduled work that must never wait. Because a person's own change
holds their account before any record, it and that person's deactivation wait for each other one
way, never in a cycle. [Acting account](../accounts/acting.py)

The account page in the admin console carries the account as it was drawn (a fingerprint of the
values it draws, `accounts.admin.PAGE_FIELDS`). After the gate it locks the account's row `FOR NO
KEY UPDATE`, refuses the save when what it reads then differs from what the page showed, writes
only the columns it edits, and saves roles and capability grants as the difference from that
reading, so the audit records only what this save added or removed.

Changes to client organizations, sites and contacts hold their actor and take the organization
directory lock (`clients.services.hold_directory`, a transaction-level advisory lock) when they
could change how organizations are found or checked: creating an organization, changing its name,
account code or parent (which locks the organization and then walks up the new parent's chain),
changing a site's code, and adding a contact or changing its name or email. They take turns, so a
parent that would now close a loop is refused and a code taken meanwhile is refused as a
duplicate. An organization's account owner is locked as `hold_owners` describes (the account `FOR
NO KEY UPDATE`, then its roles), after the directory lock and before any organization's row, so a
deactivation or role removal either committed before and refuses the owner, or waits for the save.
The demonstration seed holds the accounts it acts as (`accounts.acting.scope`).
[Client services](../clients/services.py)

## Ordering clinicians

A clinician (`clients.models.Clinician`) works at client organizations through organization links
(`ClinicianAffiliation`: an organization, or one of its sites) and carries identifiers
(`ClinicianIdentifier`: a scheme from the laboratory's `IdentifierScheme` list and the value as
written). Changes go through `clients.clinicians`, which holds the acting account, checks the role
on that reading, and takes its locks in one order, written in its module docstring: the acting
account; the clinician identifier lock (a transaction-level advisory lock, taken by every change
that changes a holder or the revision of their clinician record); identifier schemes `FOR SHARE`; organizations, then
sites, `FOR SHARE`; the clinician; then the identifier or link `FOR UPDATE`. A scheme's change
locks the scheme `FOR UPDATE`, so retiring it waits for an identifier being added under it.
These writes require READ COMMITTED, including its PostgreSQL equivalent READ UNCOMMITTED.
Nothing in `clients.services` waits for a clinician, so the two orders never cross.

An identifier is compared by `identifier_key` (Unicode NFKC, case folding, letters and digits
only), stored as `value_key` on every save. Another active clinician holding the same key under
the same scheme raises `DuplicateIdentifier` with a token signed with its own salt over what the
notice shows (the person, the clinician’s id and revision when saved, each scheme and key, and each holder’s id and revision). The page
offers "save anyway"; the service saves only when the token sent back matches what holds under
the identifier lock, and records the holders it was confirmed against.

A clinician's names and contact details are a person's: audit payloads hold a fixed placeholder
in place of each value given, with the names of the personal fields a change altered, and an
identifier's value is never copied into the audit (the row, whose value never changes, is the
record). The database (migration `clients.0004`) refuses deleting a clinician, an identifier, a
link or a scheme, changing an identifier's clinician, scheme or value, a link's clinician,
organization or site, or a scheme's kind or code, a link whose site belongs to another
organization, and moving a linked site to another organization. Unapplying the migrations refuses
while any of these rows or their audit events exist. `setup_lab` loads the starter schemes through
`accounts.setup.register_starter` (`clients/setup.py`).
[Clinician services](../clients/clinicians.py)

## Patients

A patient (`patients.models.Patient`) takes its number (`PT-000123`) from `PatientNumberCounter`
through `core.numbering.next_number`, the last step before it is saved, so a number is issued only
when the patient commits and is never reused; the database refuses lowering or deleting the counter.
It carries identifiers (`PatientIdentifier`: a scheme of the patient kind from
`clients.IdentifierScheme`, an optional issuer, an optional `external_systems.ExternalSystem` it
comes from and the value as written). An identifier is its scheme, its system or that it names none,
its issuer and its value, the last two compared by `clients.models.identifier_key` (`issuer_key`,
`value_key`), and the database and a merge keep one active copy of each. Recording, adding,
correcting and reactivating are stricter (`PatientIdentifierQuerySet.same_number`): one number is not
held once with a system and once without, only from two systems named. Search, the duplicate check and possible duplicates leave the system out, so a number
one record holds with its system and another without is still found. Changes go through `patients.services`, which holds the acting
account, checks the role (and the capability, for a change that shows the details) on that reading,
refuses an isolation stricter than READ COMMITTED, and takes its locks in the order its module
docstring gives: the acting account; the patient identifier lock (advisory, taken by every change
that can change who holds an identifier); external systems, then identifier schemes, `FOR SHARE`; the
sex value
(`catalog.SexValue`) `FOR SHARE`; the patient, and the other active patients holding the same value
`FOR SHARE`; the identifier; the number counter last. Another active patient holding the same key
under the same scheme raises `DuplicateIdentifier` with a token signed over what the notice shows
(the person, the receiving patient and its revision, each identifier named by a keyed digest from
`patients.masking`, never its value, and the holders with their revisions), good for an hour; the
notice names patient numbers only, and each patient it names is noted as found. A wrong value,
issuer or system is corrected by `correct_identifier`, which deactivates the identifier as written and adds
the corrected one in one transaction, so a patient recorded by that identifier alone stays
identified. A correction of a patient's details keeps what it replaced in a `PatientCorrection` of
the revision it made (with the sex value's name as it read then), marked like the patient's own and
revealed from the history one detail at a time (`patients.history`).

`patients.apps` marks the patient's names, date of birth, address and phone, an identifier's value
and matching key, and the same details of a `PatientCorrection`. The rule for what leaves the app:
an answer `patients` gives another app, a general helper, a template or any caller, by a return
value or an exception, holds only the facts its recipient may use: never a `Patient`, a
`PatientIdentifier`, a `PatientCorrection`, a queryset or manager of one, or a marked value, unless
the reader holds a laboratory role and the capability, any confirmation the laboratory asks for
covers the read, and the answer carries its access record. The public selectors and services
return projections (`PatientFacts`, `IdentifierFacts`); the reads that show identifying details
(the search by name, the masked identifiers, a correction's earlier details) are the app's own,
called by the page that decides the reveal and notes it. The Patients list filters, sorts and pages
its own records and hands `core.lists.list_response(page_of=...)` a page of `PatientFacts` and a
count, so the list helper never holds a query of patients. Pages give templates those,
`RecordedDetails`, `IdentifierRow` and the history's entries (who acted by name only). A
validation error keeps its message and code, never the value it refused, in its parameters or
written into its words: only the rule's own numbers (a limit, a length measured) are filled in
(`patients.forms.MessagesOnly`).

One age rule for the product (`patients.ages`): a clinical age gives the date of birth away (an age
in days on a known day is a birth date), so it is shown only as part of a reveal, on the reveal's
terms: inside the reveal's transaction, on the acting account as held there, after the laboratory
role and **Can view patient information** are checked and the first-reveal confirmation is decided
(`core.reveal_confirmation.may_reveal`), read in that transaction, in the answer that notes the read
(`core.access`, `revealed`, the patient as its target). On the patient's page that is the date of
birth's reveal, which shows the clinical age today beside the date. Everywhere else, for every
reader, holders included, the age is the age range the patient is in that calendar year,
`max(1, year - birth year)` as its upper bound ("54–55 years", the two youngest together as "Under 2
years"), the same across a birthday: `PatientFacts.age`, the list, Find, the picker, the forms,
duplicate notices and change results. During accession, `patients.services.hold_case_patient`
holds the sex value and patient for the write and returns a `CasePatient` with the patient's
identity, revision, sex and collection-year age range. The database fills the private clinical age
on insertion. A collection before the recorded birth date is accepted with the clinical age empty.
The display range uses just the calendar years. It is unknown if the birth year is missing or
later than the collection year.
`hold_identifier_holders` holds the patients a new patient's identifiers would duplicate, inside the
accession's own write, and returns nothing.
`patients/tests/test_patients_surface.py` walks every public function of the selectors, services
and history with its expected outcome, and the boundary gate the review wrote
(`patients/tests/test_patient_*`: carriers, interfaces, pages, error reports) classifies every new
public name and walks every mounted page, method and reader, each context layer and what the general
helpers receive; they fail on a model instance, a queryset or manager, or a marked value. The patient page and the identifier status and correction pages note a
`record` read; each reveal (a POST per detail, identifier or replaced detail) and each patient shown
by a search by name notes `revealed`; each patient found by an identifier, or named by a duplicate
notice, notes `found`. Searches are posted, never in an address. Every patient view is wrapped by
`core.patient_information.handles_patient_information`, so Django's error reports hide every posted
value and every local variable of the request's frames, and each function that holds details is
also marked `sensitive_variables`. In the browser, revealing one value hides the
one shown before, and leaving the page hides what a reveal, Correct details or a search by name
showed (`static/js/app.js`). The database refuses deleting a patient, an identifier or a correction,
changing a patient's number, demonstration mark or who recorded it, an identifier's patient outside
a recorded merge, its scheme, issuer, system, value or matching key, any correction, an identifier
under a scheme of another kind (`clients.0005` refuses the reverse for clinicians), and a date of
birth after tomorrow (UTC); unapplying the migrations refuses while any of their rows, audit events
or access records exist. `setup_lab` loads the starter patient schemes through
`accounts.setup.register_starter`; the demonstration seed marks its patients
(`Patient.is_demonstration`, set only by the services' private `_record_patient` and fixed by the
database), each page shows the mark with the number, and the seed decides whether to seed under the
patient identifier lock.
[Patient services](../patients/services.py)

### Patient merges

The duplicate list and merge comparison apply the explicit patient capability and the
laboratory's reveal confirmation. They record the patients they show. A staff role with the
supervisor's authority and the capability can submit the merge. The service checks that the
actor still has both and compares the signed, time-limited preview with current records under
lock. If the pair, identifiers, other active holders or affected cases have changed, the user
reviews the current comparison before saving.

The merge writes a permanent link and history for both patients. Identifier transfers, open
case corrections, emergency access ends and audit events commit together. Redundant active
identifiers are deactivated on the duplicate. Case reads that follow the links still apply their
own scope. Closed cases remain on their original patient, with the same collection facts,
corrections and signed versions. The history remains traceable through subsequent merges.
[Merge service](../patients/merging.py)

## Case work

Use `cases.services.accession_case` to record a requisition with its parts. Each number is issued
in the same transaction as the case and its audit events. The case type stays locked for the
numbering decision. The service returns an AccessionedCase with the issued identifier. A case’s sex and clinical age are snapshots taken under the patient lock.
Case facts, lists and history expose only the collection-year range, including to capability holders.
The case page reveals the stored clinical age through a confirmed POST and records the read against the patient.
A later app can call `cases.actions.register_case_action(route, label, visible_to=predicate)`
in its app configuration. The route takes the case id. The predicate receives the reader and
case facts. The destination enforces its own permissions.

`cases.selectors.readable_cases(user)` yields the primary keys of the cases in work: a cancelled
case is left out, so every queue, worklist, count and change built on it drops a cancelled case
without knowing about cancellation. `cases.selectors.case_records(user)` includes cancelled cases,
for the case's own record (the Cases list, its page, files and reveals). Use `case_facts(user,
case_id)` and `part_rows(user, case_id)` for display (`records=True` on the case's own page).
`cases.status.with_status` annotates a scoped queryset; a cancelled case's status is Cancelled
whatever stage it reached (it is registered with `first=True`, tested before every other stage), and
a stage registered with `closed=True` (sign-out) closes the case to corrections, moves and
cancellation. For mutations, hold the acting account and check the operation’s role in the
transaction. Where needed, lock patients before the case (a move, `cases.corrections`, locks both
patients FOR UPDATE by id). A correction is the only way to change a case's or a part's
correctable detail: the database refuses the change unless a correction naming that detail was
recorded in the same transaction (cases migration 0003), and a part's correction must name a part
of its own case. `cases.services.lock_case_parts` locks the case, refuses a cancelled
one, then locks its parts in designator order and refuses a part of another case. It returns a LockedCase (pk,
revision, status) and LockedPart values (pk, case_id, sequence, designator, revision). Use
`part_id=part.pk` when writing a related record. Later records lock blocks, slides,
work orders and report rows in that order. Number counters come last.

Requisition changes serialize on the case lock shared with bench work and sign-out. Accession
can record a deficiency or oral request in the same transaction as the new case and parts.
Subsequent actions bind the submitted decision to the case and parts the reader reviewed. A
relabelling decision also checks that confirmation still applies to those details and the current
ordering contact. On a marked consultation the case lock also serializes corrections to
received wording. `requisitions.0004_receipt_confirmation` binds new confirmations to the
case-wide count of receipt corrections and checks that the conversation time is current.
Both the confirmation and relabelling checks use that count, so a correction recorded
after confirmation invalidates it even at the same time. The operator records a new
confirmation on the same deficiency. Earlier conversations and decisions, including the
times of attempts and reached contacts, are retained. A previously unversioned confirmation
cannot authorize relabelling after a receipt correction. The PostgreSQL history and report
guards protect attribution, reject sign-out
with an open hold and prevent a rejected part from carrying an active diagnosis. A hold or
rejection affects eligibility for work through the shared case and part checks. A hold stays
separate from case stage. A report records the specimen condition and disposition at signing.
Administrative and oral follow-up after signing add history to their own records.

`histology.services` grosses a part, adds blocks, corrects a gross description and withdraws a
block in that order of locks: the actor, the case and its parts (`lock_case_parts`), the parts'
grossing records, then blocks by id. A part's next block number is one more than its highest, read
under the case lock every block addition takes; the database refuses a block whose number is not
its part's next, and blocks are never deleted, so a number is never given twice. A later app that
makes something from a block registers a check with `histology.usage.register_block_use`, which
keeps that block from being withdrawn; slides register one. `histology.microtomy` cuts slides under
the same order, then takes every stain the change names in one `jobs.locks.share_lock` call and
reads each stain's current revision under that lock. `histology.checking` records slides stained
and checked, rejects a slide, sends a ready case back to histology and marks it ready again, each
under the case lock then the slides by id; `histology.microtomy.cut_again` cuts a rejected slide
again in its place. Every change of a case's slides takes the case row first, so the Ready for
review stage (`histology.status`) is decided under that lock from what is committed. Read blocks
and slides through `histology.selectors` (`readable_blocks`, `case_blocks`, `case_slides`).

`labels.services` holds the acting account and the layout version before locking the case and
its parts. For a named label it also checks the current capability and confirmation rule, holds
the patient before the case and compares the patient revision under lock. Issuance rechecks the
selected items and their issue counts. The append-only issuance rows and audit events commit
only after a successful render. Named labels leave a patient access record with the answer.

Station lookup uses case read scope, including historical records. Verification holds the
acting account, any location rows needed for placement, then the case, parts and material.
It rechecks scope, expected identifiers and any proposed placement under lock. Each inventory
belongs to one case and one expected set of slides. Changes to the case or its material can
invalidate the count. Earlier passes cannot satisfy a new inventory.

Scans and inventory starts are append-only and commit with their metadata-only audit events.
Each new scan also commits its custody event and audit entry in that transaction. PostgreSQL
keeps location revisions and custody events append-only. The latest handling entry determines
the item's current location and handling details. Observations preserve the location seen at
the time and leave that handling entry in place. Handovers and corrections recheck the event
and locations shown on the form before appending a new entry. A correction links to the entry
it supersedes and preserves the time of handling.

[Referral laboratory setup](workflows.md#set-up-referral-laboratories) binds each registration
to one permanent custody location and saves the exact revision staff reviewed. An edit holds
the acting staff account, referral laboratory and location, then checks both revisions and
commits the change with an immutable history row and its audit event. A changed location
requires a new review before it is usable again. Retirement when the location is unavailable
keeps the last reviewed outside revision.

[Send-outs and returns](workflows.md#track-send-outs-and-returns) keep the reviewed laboratory
and location revision and pair each roster entry with its custody send. A matching return or
void correction resolves that send. A report request cancellation keeps the custody obligation.
The application rechecks authority and review evidence under lock. PostgreSQL checks the linked
dispatch, custody and audit evidence at commit and guards concurrent changes to affected internal
work. Signed reports and the dispatch record have separate histories.

[Original send-out reports](workflows.md#receive-original-send-out-reports) keep an immutable
receipt on the dispatch. Each receipt binds the reviewed dispatch revision, the patient at
receipt, any signed version current at receipt and an ordered list of performing laboratory
revisions. The protected attachment registry applies the receipt's access rules. PostgreSQL
requires one PDF per receipt and checks the linked audit events at commit. Downloads check the retained size and
checksum. Revealing the marked report number is a separate protected read from opening the
bytes. Both check the held account, the ordinary patient grant and any required confirmation.
The attachment owner has no portal or emergency access path.

A report request stays open on receipt. The existence of any receipt blocks cancellation
and voiding, including after withdrawal. Replacement appends a receipt. A review after a
patient move and a withdrawal each append a decision. The change rechecks the patient,
signature, dispatch and receipt state under lock. All original bytes and patient links are
retained through the decisions. Issued case PDFs use their own signed history.

Whether a send-out [waits for a report](workflows.md#follow-up-on-send-out-reports) is never stored.
`referrals.waiting` works it out from the latest dispatch revision, the latest receipt and its withdrawal, for
the list, the send-out's page and the dashboard figure alike. Stopping a wait appends one row bound to that
withdrawal. The service and a trigger lock the case as a receipt does, so a stop and a new original take turns,
and both refuse a stop when the latest receipt is not the withdrawn one.

Processing runs use the station recorder. A scan commits its attempt, any first match, custody
event and audit events together. PostgreSQL protects the roster, scans, counts, closure and
embedding records from mutation and checks that the first match corresponds to its expected
cassette. A scan locks the case and material before the run and rechecks the submitted selection.
Ending locks the run and rechecks the roster and counts under that lock. The run retains earlier
counts even if a case closes or a block is withdrawn. A later run can count the same cassette
against its own roster.

An embedding confirmation checks the case and block under lock and adds one record per block.
First matches and embedding are part of the case work checked when confirming sign-out
or a return to histology. They add history and leave cutting and sign-out eligibility to the
existing case and slide rules. Signed report content remains frozen.

Stain runs use the station recorder and immutable expected rosters. A scan commits the
attempt and any first match with its audit and custody history. A change locks the acting
account, any needed location, the cases in order, their material and then the run. Ending
rechecks the entire displayed roster and records the control and any new staining entries in
one transaction. The workflow uses PostgreSQL READ COMMITTED so it can recheck the committed
state after locking.

The latest counted run other than an abandoned run supplies the control facts. Checking
rechecks that evidence under the case and slide locks, and PostgreSQL enforces the gate on
new checks. The recorded control stays readable in scoped case views.

The lots of a run are append-only entries (`stain_runs.lot_services`). A correction or removal is a
new entry that replaces the earlier one, and PostgreSQL refuses a change without a reason. Each
write takes the run lock, so it is ordered against the end of the run. Lots stay outside the
roster evidence and the checking gate. Tracing matches the material name and lot number across
runs without regard to capitals (`stain_runs.lots.same_lot`). See
[the upgrade procedure](operations.md#set-up-stain-runs) for the order of the migrations.

`signout.services` assigns, reassigns and takes a case: it holds the acting account and the named
pathologist (`accounts.acting.hold_actors`), so a role removal or a deactivation waits for it, then
locks the case (`lock_case_parts` with no parts) and the case's assignments, and compares the
assignment the form showed with the current one under that lock. Assignments are never changed:
a reassignment is a new row that replaces the one before. The lists read through
`signout.selectors` (`worklist_cases`, `unassigned_cases`), built on `readable_cases` and the
status stages; a figure that counts them uses the same selectors and links to the list with the
same filter (`group`, and `pathologist` for another pathologist's worklist).
`signout.diagnosis` drafts, changes and removes a case's diagnoses: it holds the acting account,
locks the case and the parts named, reads the current assignment under the case lock (the writer
must be the case's pathologist), then locks the case's drafts by id and their part links. A draft
names the revision the page showed; every save writes a `DiagnosisRevision`, and part links are
released, never deleted, so a part has one link in force. The database keeps every rule of a draft
whatever writes the rows (`signout.models.Diagnosis` states them; migrations 0004 and 0005): rows
are kept as written, and at commit each change agrees with its revision and the links it left. A
change takes one time, read once from the database's clock under the case lock; times may tie, so
a draft's changes are ordered by revision number (links name the changes that made and released
them) and a case's draft history by `DiagnosisRevision.case_sequence`. The service checks the
deferred rules before a change returns, so a refusal is an ordinary message, not a server error.
Draft wording is read only by `DRAFT_READERS` (`signout.selectors.case_drafts`, `draft_history`);
other readers get `draft_coverage`, which reads no wording.

### Clinical cases

The kind of the case type makes a case clinical. Each of its parts has a `ClinicalSpecimen` row that
names the specimen type, required by the database at commit and refused on any other case. The
database also refuses grossing, blocks and slides on these parts, and keeps the kind of a case type
once a case uses it.

Services take a case through `cases.services.lock_case_parts` and pages read it through
`cases.selectors.case_facts`. Both leave clinical cases out unless the caller passes
`clinical=True`, so a feature written for tissue never sees one by accident. An action
registered with `register_case_action` is likewise hidden unless it is registered with
`clinical=True`.

`clinical.ClinicalOrder` orders one test of the catalog on one of these parts. It names the
`ClinicalTestVersion` current when it was placed, and pages read the test from that version. The
database allows one open order of a test on a specimen, only at a version that has result fields and
accepts the specimen's type, and lets an order change only by its cancellation. A specimen's type
cannot change to one that a test with an open order on it does not accept.

`clinical.ClinicalResult` is one recording of an order's result, with a `ClinicalResultValue` for each
result field of the ordered version: `numeric(18,6)` for a number, text for a choice or a text. A
result below or above a limit has no `number`: it holds the limit as `bound` with a `comparator` (`<`
or `>`), so whatever reads only `number` finds none and never takes the limit for the result.
`not_given` is why a field has no result, and such a row holds no value. A correction is the next `sequence`, with a reason, and the service refuses it unless it names the
sequence the person saw. The database refuses to change or delete either table's rows, a result
on a cancelled order, a gap in the sequence, and at commit a result without exactly the fields of its
version or with a value that a field does not take. `clinical.permissions` decides who records and reviews results and
who reads values. The audit event names the order and the codes of corrected fields, never a value.

`clinical.status` works out from these rows when a clinical case is Ready for review.
`reports.clinical_release` builds the report's `clinical` section from the latest reviewed results,
in place of diagnoses, and says what a sign-out still waits for. Migration `reports.0028` builds the
same section in the database, refuses an original report with any other, and refuses a change of the
case's orders, results, reviews or specimen types once its report is signed. Later versions copy the
section.

A signed case still takes the correction of a result and that correction's review. The report changes only
through an amendment. `reports.clinical_fields` offers each test whose latest result is reviewed and says
something other than the report being corrected. The draft saves the result's id under
`clinical:<letter>:<test code>`, never a value. The amended section gives the test's new lines in `fields`,
and adds to `corrections` the lines they replace, as `replaced`, with the version's number, as
`corrected_in`. Later versions copy the list, and a later correction of the test adds to it.
Migration `reports.0029` rebuilds the test from the same rows, and refuses a choice of any other result, one
saved before the review and any other wording. Every correction, review and amendment takes the case row
first, so one that waits decides from what was committed.

`reports.CallEntry.clinical_result` makes a flag in the [call log](#case-communication-history) a flag on one
result. `reports.call_selectors.can_flag_result` decides who flags one, retracts it and lists the unanswered
ones, and `logged` gives the staff who record or review results the logs of clinical cases only. The service
writes the flag's text from the ordered test and the specimen. Migration `reports.0030` applies the same
rules to every new entry: who adds it, that the result is the latest of an open order on a specimen that is
not rejected, the exact text, and one current flag for each result. A flag never holds a value, and its
audit event names the result by id. A correction leaves the flag where it is.

`clinical.ClinicalResultReview` belongs to one result, so a correction starts without one. The service
(`clinical.reviews`) refuses a review unless it names the sequence the person saw, and while a
requisition hold is open. The database allows one review of a result, only of the latest result of an
open order and only by an account other than the one that recorded it, and refuses to change or delete
one. The audit event is on the result.

`clinical.ClinicalResultReturn` says that a reviewer sent a result back, and why. A return waits until the
order has a later result, or until its one permitted change: who confirmed the result unchanged, when and
why. So a confirmation adds no result, and whatever names a result (a flag, a draft, a signed report) is
left alone. `ClinicalResult.steps` counts the returns and confirmations of a result. Every form carries it
beside the sequence, and `clinical.reviews` and `clinical.results` refuse a review, a return, a correction
or a confirmation that names another number. `clinical.selectors.waiting_orders` adds the orders with a
waiting return to those without a result, in signed cases too. Migration `clinical.0010` keeps one waiting
return of a result, only of the latest and before its review, and refuses a review while one waits. It
also refuses a return or a review by an account that recorded or confirmed the result, and a confirmation by
the one that returned it. Both audit events are on the result.

### Consultation cases on outside material

The accession trigger fixes the route for a newly inserted case of consultation kind. Existing
cases are left unmarked. The accession transaction saves the exact reviewed referring
affiliation, source transcription, physical roster and internal placements. Catalog kind
cannot change once a marked case uses the type. The separate signed-case kind guard still
applies to earlier surgical and consultation cases. Source and received-wording corrections
append attributed revisions. The case's received items retain their identities and local
numbers. Part, block and slide records remain authoritative for local work.

`consultations_material_complete` checks coverage for the remaining parts and each received
block, grossing where there is tissue, and requested local slide work. Intake supplies no
synthetic cut, stain, check, processing or embedding records. Readiness also checks the
ordinary hold, send-back and further-work conditions where applicable. A received block
without a reviewable linked slide is included in the Microtomy **New slides** filter
(`waiting=first_slides`) unless a requested recut already accounts for that block. The
dashboard uses the same selection for **Blocks to cut**.

Return batches bind an exact source revision, confirmed referring organization and current
outside location revision to the original received items and their custody sends. Availability
checks prevent affected work or custody movement once returned. Reasoned corrections keep
the sends and adjust the date or carrier in a new revision. A mistaken batch is voided as
a unit and appends corrective custody records that restore each item's internal location
and return obligation. The original batch remains in history. Locally made descendants and
outbound referral dispatches have their own custody and eligibility records. See
[the workflow](workflows.md#record-a-consultation-on-outside-material) and
[cutover instructions](operations.md#upgrade-for-outside-consultations).

### Intraoperative consultations

Each entry has a stable number within the case and belongs to one specimen part. Receipt, result and correlation revisions preserve
their author, time and reason. A result identifies the exact communication and local material.
The case's patient and ordering boundary stay with each revision. The service and PostgreSQL
guards recheck changes under the case and related locks and require the audit event in the same
transaction. The case type keeps its surgical kind after use. A review binds the current
assignment, receipt, result, communication, material and covering diagnosis or rejection.
Reversing a change does not restore an earlier review. See
[the workflow](workflows.md#record-intraoperative-consultations).

### Non-gynecologic cytology

Accession fixes the route on the case in the same transaction. Existing cases keep their original
route. The accession trigger and case-type kind guard coordinate with catalog writes so custom
non-gynecologic types work the same as the starter type. Histology retains block and slide
identities. A direct slide and a cell block each define one preparation.

Screening appends the reviewed part facts, source revision and contributing checked slide
revisions with its recorder and time. PostgreSQL protects the append-only part and screening
histories and ties each change to its audit event. The readiness predicate separates physical
completion, current screenings and an open send-back. Diagnosis and issue evidence also cover
changes to the assignment, case, material and screening. See [the workflow](workflows.md#record-and-review-non-gynecologic-cytology)
and [cutover instructions](operations.md#upgrade-for-non-gynecologic-cytology).

### Gynecologic cytology

Accession fixes the gynecologic route for new cases. This route has its own marker and history,
separate from non-gynecologic screening and reporting. The database protects the route on used
case types and requires attributed audit history with each revision. History corrections preserve
their recording patient for access review. The case's patient details follow the existing reveal
rules.

Histology uses the part's recorded preparation for new direct slides and replacements. The
database guards material creation and keeps ordinary diagnosis, send-back and report issue
closed on this route. The staging rule still uses active direct slides on remaining parts.
Screening captures the reviewed part and slide revisions, the requisition history entry,
laboratory choice revisions, the recording patient and the attributed screening history.
The case, screening and release views use the same coverage rules as the queues. The service
and database recheck release eligibility against current choices, grants, material, assignment
and the reviewed state. See [gynecologic intake](workflows.md#record-gynecologic-history-and-slides),
[screening and release](workflows.md#record-and-release-gynecologic-screening) and
[the upgrade](operations.md#upgrade-for-gynecologic-screening-and-release).

### Gynecologic rescreening

PostgreSQL serializes laboratory policy changes, first-negative enrollments, draws and
higher-risk marks in the selection transaction. Selection retains the original group and
outcomes, with private random ranks. The scheduled job uses the system account and the same
group state as the primary screening and manual draw services.

The signing checks, queues and case review use the same rescreening state. A review is bound
to the current covered primary and its checked slides. A changed category can require an
attributed supervisory decision before the case can enter confirmation. The first signed
version links to the exact result and decision it used, when present. Early releases keep
their stored content. See [the workflow](workflows.md#rescreen-negative-gynecologic-cases)
and [the upgrade](operations.md#upgrade-for-rescreening).

### Gynecologic correlation and look-back

The queues and dashboard derive eligible case pairs from issued report references, frozen
interpretation revisions and the reader's access to both cases. The original issue uses
the effective compatible revision saved on release. An issued interpretation amendment
supplies its own revision. The projection reads report references without loading signed
documents. Empty and retired work remain discoverable within scope.

The histology projection uses the case type's kind. Earlier signed reports have no
reliable surgical or consultation snapshot, so the migration takes the kind in effect
at upgrade as the starting point. A type can switch between Surgical pathology and
Consultation only until any case of that type has a signed original report, a consultation
accessioned with outside material or an intraoperative consultation receipt. The first
intraoperative consultation receipt fixes the surgical kind even before signature, and
voiding it leaves the kind fixed. In `cytology.0009_correlation`,
inserting an original version takes a shared transaction advisory lock keyed by case type.
The catalog service and database trigger take the corresponding exclusive lock on a
switch between those two kinds, then recheck for a signed original. Name changes and
retirement continue through the catalog. Existing cytology rules still protect routes
from first accession.

Each review or correction keeps the reviewed versions and both historical patient
references. Its event commits with the review and any amendment draft it opens. Protected
history holds the outcome and private narratives, while the general audit payload holds
attribution and evidence references. The write rechecks evidence and grants under lock.
See [the workflow](workflows.md#correlate-gynecologic-findings-and-review-prior-cases) and
[the upgrade](operations.md#upgrade-for-correlation-and-look-back).

### Annual cytology statistics

The page and CSV run the same grouped read within one database snapshot per request.
Both use current staff and cytology supervision access. The selector combines the workload
records, original report references, frozen issued interpretations and current histology
reviews without loading signed documents. Case, part and review keys stay in the database.
The system keeps no annual snapshot. Choice revisions retain the nullable unsatisfactory
designation without adding it to signed report content. See the
[workflow](workflows.md#review-annual-cytology-statistics) and
[upgrade](operations.md#upgrade-for-annual-cytology-statistics).

### Screening workload

Policy, individual limits and daily declarations use separate append-only histories. Each
change keeps its actor, database time and audit event. Daily notes and change reasons stay
in the protected revision. Review lists expose case numbers, times and counts without case
narratives or patient identifiers.

PostgreSQL combines captured slides from both primary screening routes and the checked
slides on new gynecologic rescreens. Screening, rescreening and workload edits serialize
by recorder after taking the account access gate. A policy change
also takes an exclusive policy lock, so the first save cannot race a new screening past
activation. The database checks the full post-insert slide total and rejects the examination
if it exceeds the allowance. The same calculation supplies the workload pages and dashboard.
See [the workload workflow](workflows.md#record-and-review-screening-workload) for the clocks
and [the upgrade](operations.md#upgrade-for-screening-workload) for the time zone constraint.

### Further work

Orders and their events are append-only. The service rechecks the reviewed source, catalog
revision and current authority under lock. Before sign-out, ordinary histology transactions
keep the order's output, check and replacement history in step with the linked slide. The
stage derives from outstanding unsigned orders and PostgreSQL guards first sign-out against
them. Each order and event advances the history used to check signing and review forms.

A panel placement commits the complete reviewed roster and each member's audit event in one
transaction. It retains the source, part and procedure revision, panel and stain revisions, member
positions, shared reason and original report target, when present. The service rechecks current
authority and reviewed evidence. A send-back and return to review invalidates an earlier placement
review even if the available material is identical. An exact authorized retry can reuse the saved
orders. An individual replacement links to its cancelled order and leaves the original roster intact.

Signed-case work records its own outputs and stain evidence without reopening ordinary
histology writes. The separate order history keeps its original report target. The pathologist
and bench figures use the same scoped selectors as their linked lists. Order reads leave
case access records. Order and event attribution preserves the patient link as recorded,
including for activity review after moves and merges.

### Marker result history

A [marker result](workflows.md#record-marker-results) belongs to a checked slide or an exact
signed-case completion and retains its stain and choice revisions. New results, corrections and
withdrawals append attributed revisions and audit events in one transaction. PostgreSQL retains
the entered decimal text alongside the generated numeric value. A save rechecks the acting
pathologist, case and patient context, output, current result and assignment or report target
under lock. A stale review cannot write or carry submitted values into a new context.

Marker editor and history reads apply staff case and draft scope and are recorded against the
case. Patient activity attributes earlier changes to the patient at recording. Narrative and
reasons are audited as entered. Forms ask staff to keep identifying details out of those fields.

### Case communication history

The [case call log](workflows.md#record-significant-findings-and-communications) keeps attributable
flags, communications and their revisions. Writes recheck the acting staff member, the case
under lock and any selected speaker or recipient. Each write appends the entry and its audit
event in the same transaction. The database preserves the original entry and the first recording
time. A correction uses the current directory name for its chosen person, including when the
person's identity stays the same. A form opened against a different case route, assignment,
report issue, directory name or history cannot silently save against the new state.

A patient move or ordering-site correction starts a separate scope for new entries, even on
return to an earlier patient or site. This keeps earlier outstanding flags available for review
while preventing earlier communications from printing on new issues. The dashboard and queue
use the same current history and count each eligible case once. The case's log and its participant
lookups record case access. Participant searches are POST-only.

## Monthly quality indicators

The [monthly figures](workflows.md#review-monthly-quality-indicators) use one consistent
database reading per request. Each table and its lists use the same case access rules, time
boundaries and exclusions. Links keep the cutoff for the month in progress. Each list checks
current access and records again. A changed delay limit invalidates older delay links.

A past backlog uses the case entry, receipt and first signing times. Today's stage cannot
reconstruct it. A late entry can change an earlier receipt count without putting a case into
the earlier backlog. Requisition issues and receipts are counted independently, so multiple
issues on a case leave its receipt count unchanged. The communication measure counts flags
using the state of each entry just before the same period cutoff. It measures time to first
recording for the communication that still counts, using the retained first recording time
through corrections. The application stores no monthly totals.

Turnaround within target counts working days in the query, by the rule that gives an open case its
due date (`cases/turnaround.py`). Its links carry a digest of the working days, holidays and active
targets, and a change to any of them invalidates earlier links. The breakdown of one month by case
type and by signing pathologist groups the same rows, so each table adds up to the month.

Second review agreement counts replies, not requests, so closing a request changes nothing. The answer is a
nullable column on the reply, whose rows are never changed: a reply saved without one stays **Not recorded**.

A case's stage is worked out from its records and never stored (`cases/status.py`), but the time it
changed is. `cases/stages.py` adds a `StageChange` when a change leaves a case at another open stage,
in that change's transaction and under its case lock. A service that can move a case's stage wears
`stages.follow`, or calls `stages.note` after its last write. Rows are never changed or deleted, and
each names the one before it. A case's history starts at accession or not at all, so the time in each
stage leaves out cases accessioned earlier instead of estimating them.

Intraoperative timing and correlation both select effective receipts by the month of actual
receipt in laboratory time. They share the calculation instant across all cohorts and use the
latest original or amended signed facts when available at that instant. Before first issue,
timing uses an effective result and communication. Counts and lists share the selection and
the exact elapsed-time comparison. A changed target invalidates earlier timing links.

Grossing and diagnosis editors read eligible snippet choices with the same snapshot as the case.
Insertion copies the chosen wording locally in the browser. Saved narratives store the resulting
text independently of the snippet. The grossing service checks the procedure shown by the editor
against the part under lock, so a save based on an earlier procedure is refused and the redrawn
form can show the current procedure and its choices.

## Patient information

The frame holds what a record of patients needs around it, so that each record that holds patient
information starts inside the safeguards ([safeguards reference](safeguards.md) lists each and what
arrives later).

A model field that holds a patient's identifying details is marked once,
`core.patient_information.mark("<app.model>", "<field>", ...)`, where its app is ready. From then
on `core.audit.record_event` and `snapshot` write a fixed placeholder in place of the value, so a
change history says that the field changed and never what it held; `accounts.kept` never keeps the
field of a model form as typing; and `jobs.outbox.record` refuses a notice whose data names a marked
field (a notice names a record's number only). The request log and the sign-in log hold no path,
query string, body or form value to begin with. The `patients` app marks its fields; tests mark
another for the length of a test.

Staff read a marked field only with `view_patient_information`, checked by `require_capability`
in the service and never by a role. A reveal decides in its own transaction, after it holds the
acting account (`hold_actor`) and before it reads what it reveals, by calling
`core.reveal_confirmation.may_reveal(request)`. With the laboratory's rule off
(`RevealConfirmationRule`, one row, off until an administrator saves it with a reason on Security
settings) it returns true. With the rule on, it returns true once this sign-in has confirmed it is
them, or when a confirmation for another change is current (`accounts.confirmation`, within
`ACCOUNT_REAUTHENTICATION_TIMEOUT`); otherwise the view answers
`core.reveal_confirmation_views.ask(request)`, which sends the person to Confirm it is you
(`account-confirm-reveal`, staff only) with the page they were on as the page to return to, and
nothing is read, revealed or recorded. The page asks for the password and, where the account has
an authenticator app, a code, and marks the sign-in (the id of its `AccountSession` row, so a new
sign-in, even of the same account in the same browser, asks again). A save of the rule takes the
rule's advisory lock exclusively and every reveal takes it shared, so a save waits for the reveals
under way and a reveal that starts during a save reads the rule as saved. Client portal accounts
are never asked: what they see is shown without a reveal. The reveal then notes its read as an
access record (below) and answers `no-store`.

Emergency access (`emergency/`) is the one other way to a case's patient information. A staff
account holding **Can use emergency access** (`use_emergency_access`) and not the patient capability
starts a use on one case (`emergency.services.start`: held account, the person's start lock, the
settings lock shared, the case FOR SHARE), with a reason from the laboratory's list, its own words
and Confirm it is you, for the laboratory's time limit (`EmergencySettings`; none set means none can
start). Every reveal on a case's page decides through `emergency.access.locked_grant`, inside its
transaction after the acting account is held: the capability, or the person's use in force on that
case, held FOR SHARE and read again under that lock, while the account may still use emergency
access (active, a laboratory role, the capability). Ending a use takes it FOR UPDATE, so reveals
under way finish first. Pages decide what they offer from their one reading
(`emergency.access.page_grant`). The record of a read a use gives is the record of the decision
(`core.access.record_now`, through `note_read`): written in the deciding transaction while the use
is held, marked with the use (`AccessRecord.emergency_use_id`, staff capacity only), dated by the
decision's own clock (`decided_at`, the one reading of the clock after the use's lock, not the
insert's), and the view produces its answer inside that same transaction on all four routes (the
name, the age at collection, a container label, a requisition file), so a failure producing it
rolls the record back. What remains, by design: a failure after the view returned its answer (the
session or the transport replacing it) leaves the read recorded, so the history may show a read
the browser did not receive, never the reverse. Uses, early ends and reviews are append-only rows
the database guards; an administrator other than the person reviews each once it has ended.
Moving a case to another patient, cancelling it or linking it as a closed case by a patient
merge ends every use in force on it. The merge records a distinct reason for ending access to a
closed case. The end is part of the change's transaction, with each use locked after the patients
and case (`cases.corrections.when_case_left` and `emergency.services.end_for_case`). The
review form carries what its page showed that reviewer, as the service issued it
(`emergency.services.review_evidence`: signed with `django.core.signing` under its own salt, valid
for 8 hours, holding the use's id, the reviewer's id, a digest of the listed reads' access-record ids
and whether and how the use had ended); `emergency.services.record_review` verifies it (signature,
age, this use, this reviewer), then compares it with the use under the use's lock at the review's
clock, and records nothing, an authority end included, when it does not verify or changed. This
review belongs to the administrator and is separate from signed findings in Access review. The
[safeguards reference](safeguards.md) describes both.

## Access records

A sensitive read leaves a `core.models.AccessRecord` ([core/access.py](../core/access.py)): the
account that made the request, as signed in when its view was called (`AccessBindMiddleware` keeps
it in `process_view`, so a page that signs the browser out while it is drawn is still recorded for
it; by id, no database constraint, as for the sign-in history), the capacity (laboratory or client;
an account's kind never changes), for a client the organization the account belonged to then
(`client_at_read_id`, empty on earlier records), the kind of read (`record`, `history`, `access`, `file`,
`revealed` or `found`), the
record read (`object_type` as a model label and `object_id`, generic so that any app's records fit),
and the request ID that `core.request_logging` generates, never what was shown. Case detail
pages, requisition follow-up actions and patient-linked attachment downloads carry the internal
patient key from the reading that produced the answer. A later move of the case does not change
that attribution. Earlier records retain the attribution they had when written. Feature views call
`access.note` once access is decided and what they show is read.
Emergency uses preserve the case's patient key at the start decision.
`attachments.views.download` records each file download after the bytes are read.
The case list notes each patient name
shown in the client capacity. A portal case page also notes the case and each signed version
it shows. A PDF download notes that version. The New reports figure uses these version reads
after signing for the signed-in account. A refusal raised before the note records nothing.
`AccessBindMiddleware`, the innermost middleware, moves what the view noted onto the answer
it returned and drops it when the view raised (`process_exception`); `AccessRecordMiddleware`,
inside the request log middleware and outside the session middleware, writes in one statement what
the answer it is about to send carries, so a page drawn in `one_reading` writes after its reading
has ended, and an answer another layer put in the view's place carries nothing. A HEAD request and
an answer of 500 or more record nothing; when the write fails, the middleware raises and the answer
becomes a server error, so nothing read is sent without its record. One exception, a read that a
use of emergency access gave: its record is the record of the decision, written in the deciding
transaction with the answer produced inside it (described above), so a failure after the
view returned leaves it recorded. `access.keep` hands the same
middleware a row of another append-only table, written on the same terms. The table is kept apart
from `AuditEvent`, so a record's history lists its changes only; a trigger
(`prevent_record_mutation`, core migration 0002) refuses `UPDATE` and `DELETE`, and the model has
no permissions and no admin. Change events carry the same request ID (`AuditEvent.request_ref`).
Not covered: code that signs another account in during a request (nothing here does) does not
change the account recorded, and a deployment's own template-response hook that replaces a
deferred page leaves the records with the answer Django ends with.

## Access review

Access review requires a staff role and the explicit `review_access_records` capability.
It projects access records, emergency uses and change events by person, patient or record
without showing the underlying clinical content. New patient links preserve the state at the
read or emergency start. Case changes use the database time of the audit insert, after the case
lock, so application clock skew cannot move a new event across a change of patient. Earlier
writers supplied their own timestamps. Those times stay as recorded. Patient links inferred
from case or identifier history are marked as such, and ties with a move stay unknown.
A move appears for both patients, and links between merged patient
reports let the reviewer open each number's own history. Unknown patient links stay searchable
by person or record. Revealing a patient's name also requires `view_patient_information` and
the laboratory's reveal confirmation. The reveal and review visits are recorded. Signed findings use the same staff grant.
Send-out revisions, return attempts and linked transfers supply their own action-time patient
context. Activity matches each audit entry to its transition before associating it with a patient.
Original report number reveals and PDF downloads keep the receipt's patient and the staff reader.
Receipts, reviews and withdrawals keep the patient and actor at the time of each change, including
for the linked attachment audit events.

Every audited record type is either joined to its case or patient in `access_review/activity.py` or
listed with a reason in `access_review/records.py`. The repository's `conftest.py` checks each audit
event the tests write, so a new workflow that does neither fails its own tests. A case keeps its
patient at the time of the change, worked out from its recorded moves. A disposal and a charge export
cover several cases: a patient's report resolves that patient's cases, and the list for the whole
laboratory counts them. Paper receipts and portal orders name their case in the audit entry, which
counts only where the receipt's own change row or the order's own accession or link agrees.

Page navigation uses upper bounds on the activity sources to exclude the reviewer's new
visits. An earlier entry can still appear if its transaction commits later. When the reviewer
signs, the service rechecks the current grant and confirms the password and any authenticator
requirement. It then verifies the reviewer, filters, expiry and exact entries originally shown.
Selected emergency use facts, including expiry, read count and review state, are checked again
under lock. A changed entry or expired selection prevents signing. A successful signature
keeps the page and the reviewer's findings with the meaning `reviewed`. Opening the finding
checks its binding to the sign-off and the sign-off's integrity before showing the signed content.

## Assistant access

The `assistants` app (ported from OpenBGA Lab Ops) is the OAuth authorization server and the
Model Context Protocol server for one address, `PUBLIC_URL` + `/mcp`
([guide](assistant-access.md)). `assistants.middleware.ProtocolBoundaryMiddleware`, before the
session middleware, answers 404 on the protocol, OAuth and discovery addresses while access is off
or `PUBLIC_URL` is not an HTTPS origin, and strips cookies from the machine addresses. Approvals,
token exchanges, renewals, calls and administrator changes take one advisory lock
(`assistants.base.hold_policy`) after the acting account's gate, so a policy change and a call
never interleave. A call holds the account, the policy and the connection until its answer and its
`Activity` row are ready. Credentials are stored as SHA-256 digests; database triggers keep
`Activity` append-only, a connection's approved terms fixed and a credential used once
(`assistants.0002_protect_history`). Each tool is an `assistants.schema.Tool` that declares its
input and every field it returns with a class (`assistants.models.Disclosure`); projecting an
undeclared field raises. `assistants.registry` lists `whoami`, the set-up look-ups of
`assistants.setup_lookups` and the case-work look-ups of `assistants.case_lookups`, which it offers
and answers only for a connection approved for case work through a registration that allows it
now (`Client.allows_case_work`). A clinical-text look-up (`Tool.clinical_text`, one case, never a
list) needs a connection also approved for clinical text and `Client.allows_clinical_text`; a
patient-identity look-up (`Tool.patient_identity`, `assistants.patient_lookups`, one patient, never a
list, with `allowed` set to `core.patient_information.may_view`) needs one approved for patient
identity and `Client.allows_patient_identity`, and writes a reveal for each value it sends. A
signed-text look-up sets both flags (`assistants.report_lookups`, one report version, never a list,
`allowed` set to `may_view`, clinical text and case work classes only): `Offer.approved` adds it only
to a connection approved for both, and it reads the version as its page does
(`reports.selectors.readable_version`, `version_content`), writing the read and the reveal of the
version.
Opening or reading a case writes its access record in the call's transaction, marked with the
connection (`core.access.record_assistant_read`). Access review lists `Activity`
under Assistants, with the rows a list returned and the classes sent.

## Security settings

`core.security_settings` reads what protects sign-in and sessions from the running configuration
and the database on each request and stores nothing. It groups its facts as Sign-in, Sessions,
Records and history, Patient information (the capability's holders, the fields marked, the
confirmation before a reveal, what is kept out of email, logs and audit details, and that browsers
keep no copy), and Connection. Each fact describes this release's configuration and follows
the deployment settings read from the environment. The code-level settings a fact depends on are
listed with their release values (`RELEASE`), and the settings module and the digests of
`config/settings.py` and `config/logging.py` are pinned. The settings record both digests while the
configuration loads, through each module's own loader (`config.digest`), so the comparison is of
the configuration's source files as read while it loads. It does not identify the bytecode Python
ran: Python's cache can run older bytecode in rare cases (bytecode compiled in unchecked-hash mode,
or a source replaced within the same second at the same size). The image writes no bytecode for its
own source. When a deployment loads another settings module, the page names that module instead of
the files. When a deployment changes one, the fact says so and names it instead of describing it.
Whoever changes either file checks the facts and updates the pinned digest (a test fails until
then). The page and the laboratory profile read in one snapshot and are drawn after it. A laboratory
setting on that page (the session limits, the second-factor rule and the confirmation before
revealing patient information) is a row with a revision, written the first time it is saved: its change holds
the acting account (`accounts.acting`), takes its lock, checks the revision the form showed and the
role as the account is held, requires a reason and records one audit event, as the session limits
do in `core.session_limits`. The same change updates [the safeguards reference](safeguards.md).
[Security settings](../core/security_settings.py)

## Required second factor

`core.second_factor` holds the laboratory's rule (`SecondFactorRule`, one row, saved like the
session limits) and turns it into one condition on the accounts table, used both to decide for one
account and to count them, so the page and the sign-in agree. The rule covers every staff account,
staff with chosen roles (matched as `effective_roles` counts them), staff who can view patient
information (the capability held directly while the grant has not ended, or through any group),
accounts that can open the admin console, and portal accounts. At sign-in, `accounts.sessions.start_session` records on the
new `AccountSession` row whether the rule covered the account then (`second_factor_required`).
`accounts.enrolment.EnrolmentMiddleware`, after `SessionLimitMiddleware`, reads in one statement on
each request that flag, whether the account has an authenticator of a type the deployment offers
(`MFA_SUPPORTED_TYPES`) other than recovery codes, and whether the rule as it stands still covers
the active account; while the flag is set, there is none and the rule covers it, only the setup
routes (`ALLOWED_VIEWS`) are reached. Other requests are sent to the setup page: redirected (the
first GET opened in the window is remembered for Continue), told to load it in the whole window
(HTMX and the form dialog) or refused with JSON for scripts. Deciding at sign-in keeps open
sessions and their unsaved forms going when the rule changes; deciding each request from the factor
keeps a session that removes its only authenticator held. The rule, the account and its groups
are read in one statement. Continue's page is kept in the browser's session, which Django writes as
a whole, so two tabs choosing Continue at the same moment can both go there. Limitations of
allauth's own sign-in steps are documented with strict xfails in the tests: a stored credential of
a type the deployment does not offer, when it is the account's only authenticator, leaves password
sign-in asking for a code the account cannot give, and an account without a password whose
recovery codes are all used is asked for a code to confirm before adding an app; a superuser
removes the stored credential in the admin console (Authenticators). allauth's refusal to add an
authenticator while an address record is unverified is off (`MFA_ALLOW_UNVERIFIED_EMAIL`): sign-up
is closed, and on a deployment without outgoing email a required account holding an unverified
address could otherwise never enrol. [Required second factor](../accounts/enrolment.py)

## Sessions

Each sign-in is an `AccountSession` row, created by Django's `user_logged_in` signal once every
sign-in step has passed and carried in the browser's session by its id
([accounts/sessions.py](../accounts/sessions.py)). `SessionLimitMiddleware` runs after the session,
authentication, message and locked-credentials middleware. Before anything acts for the account it
reads the row and the limits for the account's audience (staff or client portal) in one statement,
by the database's clock. A missing, foreign or ended row signs the browser out. A row past a limit
is locked and read again: if it had still passed a limit as of the request, by its values and the
limits as they stand, it ends with the limit passed first and the moment it passed, the browser is
signed out and a notice is kept for the sign-in page; if it had been extended or a limit
lengthened meanwhile, the request goes on. A request that goes on counts as activity once it
reaches its view, after its CSRF check and the locked-credentials check: one statement moves the
last activity to the database's clock at that moment (never back) and matches only an open row
inside both limits. A row another transaction holds at that moment is skipped, not waited for,
except by Stay signed in. The status address the page asks before warning is not activity. A page
opened with GET then goes on as a signed-out visitor and its sign-in returns to it; a form, a
dialog or a script request is answered at once. `NoStoreMiddleware`, the outermost layer, marks
every answer to a signed-in session, and to a request with a session cookie answered before that
was known, `no-store`, except static files and a response that opts out (`vr_cacheable`, the
laboratory's logo). The limits are rows of `core.SessionLimit`, one per audience, absent until
first saved.

A change that holds its acting account (`hold_actor`) also holds the request's session row `FOR
SHARE` and is refused (`SessionEnded`, answered like a session found ended) once the row has ended
or passed a limit, so ending a session waits for such a change under way. Deactivating an account
ends all its rows in the same transaction (`accounts.models.User.save`); any change of the stored
password ends all of them except, when the account changes its own password other than by an
emailed reset and the request keeps Django's session valid, the row of the request making the
change. Rows a browser abandoned stay open until they pass a limit; they are closed as expired,
and logged, when the account next signs in or its sessions are ended. The rows are kept after they
end. A row records the browser's `User-Agent` (printable, cut to 300 characters) and the client
address at sign-in, by the trusted proxy settings the sign-in limits use. Where you are signed in
(`accounts.session_list`) lists the account's rows that are open and inside both limits, and the
person ends one other row or every other row; a superuser ends every row of an account from the
account administration, with a reason. Each of these endings takes, before anything else, a
session-ending advisory lock for each account whose rows it ends and for the acting account, in key
order, then holds the acting account. Every ending of rows locks all its rows in one statement, in
id order, waiting for a change under way that holds one, then decides each in a new statement of
the same transaction: a row that has passed a limit by the database's clock then ends as expired,
at the moment its limit passed; any other ends as asked. One `account.sessions_ended` audit event
names the rows ended as asked, never their browser or address.

Passwords are checked by the validators in `AUTH_PASSWORD_VALIDATORS` (`accounts.passwords`):
15 characters, or 8 where the laboratory requires a second sign-in factor of the account, no
common or expected password, no composition rule, and no password marked as compromised for the
account. Every form that sets one runs them, and so do `setup_lab`, `changepassword` (replaced by
`accounts.password_command`, which saves the password alone) and the demonstration seed. The
checks read what they compare when the password is checked, just before the save: the length reads
the second-factor rule and the account in one statement (`core.second_factor.requires`). A reset
link's token also covers whether the account is a shared demonstration account
(`accounts.tokens`). allauth's sign-in limits and its other counters live in the database cache
`core.cache.SharedCache` (`CACHES`, the table `pathology_lims_cache` created by a `core`
migration, outside the models so that `reset_demo` neither reads nor erases it); allauth
serialises each count with a lock entry added to the same table, and the table's primary key makes
that addition atomic across processes. Keys are HMACs, every write removes expired entries and
never a live one, and an entry lasts at least as long as asked. Two allauth behaviours remain,
documented with strict xfails: a completed second factor, and a password reset, clear the failures
counted for their address; and giving back an attempt removes every attempt recorded at the same
clock reading.

Marking a password as compromised (`accounts.compromised`) takes the session-ending locks of the
superuser and the account, holds the superuser, then locks the account's row `FOR NO KEY UPDATE`,
so a password saved with the whole account (setup, a command) has committed or waits. It decides
from that reading, including a keyed fingerprint of the stored password that the page was drawn
with (`drawn_password`, an HMAC under the deployment's secret key), records a `CompromisedPassword`
row with a copy of the stored hash, ends the account's rows and records one
`account.password_marked_compromised` event without the hash. A sign-in takes the same
session-ending lock in `start_session`, so it either started before the mark and is ended by it, or
reads the mark: a sign-in whose steps include no second factor or emailed code inserts its row
already ended. An open row of a marked account has therefore proved more than the password, and
`PasswordChangeMiddleware` (after `EnrolmentMiddleware`) holds it to Choose a new password.
`User.save` lifts the open mark in the same transaction when a password is chosen.
`MarkedPasswordValidator` compares a new password with each mark's hash. All of this runs in the
application: a process of an earlier release, still serving during a deployment or after a
rollback, neither enforces nor lifts a mark ([operations](operations.md)).

Each account's sign-in history is a `SignInEvent` row per entry
([accounts/signin_history.py](../accounts/signin_history.py)): the kind (signed in, sign-in refused,
sign-in failed, too many failed attempts, re-authentication failed, signed out), the factor a
sign-in proved or the step an attempt failed at (`SignInFactor`), the session ending, the session's
id (not a foreign key: the session row is state, this is history), and the browser and address as
`accounts.sessions.reported_by` gives them. Triggers (`accounts` migration 0003) write a row for
each `AccountSession` inserted (signed in, or sign-in refused for a row inserted already ended,
which is how a marked password alone is refused) and for each row whose `ended_at` is first set
(signed out), in the statement that starts or ends the session, so every path that starts or ends a
session leaves its entry in the same transaction. A third trigger refuses `UPDATE` and `DELETE`;
`reset_demo` empties the table with `TRUNCATE`, which row triggers do not see, and the account
reference has no database constraint (`db_constraint=False`, `DO_NOTHING`): an entry outlives its
account. The application writes the other kinds through `accounts.signin_history.record`:
`accounts.adapter` a password not accepted at sign-in or on re-authentication, one refused by the
failed sign-in limit and the right password or emailed code of a deactivated account;
`accounts.signin_log` an emailed code that was entered, or a second factor, not accepted, from
allauth's signals; `accounts.forms.RecordedLockout` a second factor refused by the limit before it
was checked; and the two Change password forms a current password not accepted. A refusal by the
limit is written only when none for the same account, step and address was written in the last
minute, under an advisory lock for the account. A wrong password at sign-in is recorded only for
the one account its username or email address names in any letter case
(`accounts.signin_log.accounts_named`), and not at all when it names none or several. No history
entry holds a submitted identifier, password or code. The table has no model permissions and no
admin; the page (`accounts.session_views.sign_in_history_page`) reads the account's own rows of the
last 90 days, at most 100, newest first, and hides the browser and address of every row but the
current session's for a shared demonstration account.

What a person was typing is kept across a sign-out by a limit
([accounts/kept.py](../accounts/kept.py)). A full-page form drawn with `{% form_page keep=... %}`
carries a hidden token signed for its account, its session row, the form's key and the names of the
fields that may be kept: visible fields a person types in or chooses from, never a file, a hidden
value such as a revision, a password, a field marked as holding patient information or a field the
form lists in `never_kept_fields` or `patient_information_fields`; a form with
more than 200 such fields gets no token. In this release the new client organization form keeps
(key `client-new`, passed as `keep` to `core/record_form.html`); feature forms opt in the same way.
Once the page learns that its session has ended it sends what is typed with the token to
`account/session/keep/`, which needs no session and no CSRF token (the signed token is the proof)
and is not activity. A form posted after its session ended is kept from its post. A copy is
inserted, in one statement by the clock when it runs, only when the token's row ended by a limit
less than 24 hours earlier, the account is active, no Sign out came after, and a typed field holds
text. Each copy is bound to the browser by the digest of a value in a cookie of its own
(`pathology_lims_kept`), so a shared account never hands one person's typing to another. The same
form drawn for the same account in that browser on a page opened with GET is drawn with the newest
eligible copy as its initial values, before its fields render, so nothing depends on scripts; a
choice no longer offered or a field no longer on the form is left as drawn, and the page says so.
The copies are locked `FOR UPDATE SKIP LOCKED` and emptied in a savepoint of the page's reading, so
a page that fails rolls the take back and a page that finds the copy held by another gives nothing
back. A form that posts the revision it was drawn from names that field in `kept_revision`; the
copy keeps it and the save is checked against the record as it stood when the person typed. Sign
out discards the copies, and the scheduled job `remove_kept_typing` removes them 24 hours after
their session ended. Copies have no audit event and are never logged. Not covered: in a browser
that has no cookie yet, answers of two different sign-ins arriving in either order leave one
sign-in's value; and if the cookie is deleted while two pages of an ended session send their
typing, only one copy comes back.

## Report signing

`reports.services.sign_out` signs a case out and issues its original report version. The password
and the authenticator code are checked first, in a transaction of their own that commits whatever
the answer (`accounts.confirmation.verify`), so a failed attempt stays in the sign-in history and
counts toward the limit. The signing transaction then locks in this order: the signer
(`accounts.acting.hold_actors`); the patients' identifier lock in shared mode, then the rows
outside the case that the report names (the patient and its identifiers, read after that lock, the
client organization and site, the ordering clinician, the laboratory), `FOR SHARE`; the case and
its parts (`lock_case_parts`), then the gross photographs `FOR SHARE`; the
case's assignments, drafts and part links; and last the case's report row. The sign page carries a
claim the server signs (`reports.seen`): the reader, the case's revision, its assignment, the case
sequence of its draft history's latest revision, its histology handoffs and work, and keyed
digests of the revisions of the rows outside the case that the report names (the laboratory's by
its row version), of the signer's printed name and of the content. The sign-out reads each again
under its locks and builds the content again from the rows it holds; any difference, a change
undone included, means nothing is signed. A missing laboratory profile or a blank address refuses
the sign-out, since the report names where the work was done. It then
reads one time (the database's clock, or a tie with the case's latest draft change where the clock
reads earlier) and writes the version with its content, PDF (`core.pdf`) and checksums, the
sign-off meaning Signed out (`core.signoffs`) and the audit event, all stating that time, in one
transaction; a rule of the database that refuses them is an ordinary refusal. Neither the
sign-off's facts nor the audit event holds the patient or the content; the audit event holds no
checksum either. Versions are immutable: the database refuses to change or delete a version, its
content or its PDF, a version dated before its case's latest draft change, and any draft change of
a signed-out case. Whatever path writes a release, the database also checks that the version's
sign-off is intact as `core.signoffs.intact()` defines it (decided in SQL, at least as strictly)
and that the content names its own version, its case's and patient's numbers and the sign-off's
signer, time and meaning. The case stage Signed out (`reports.stage`) is registered with
`cases.status` and closes the case to the services of open cases: `cases.services.lock_case_parts`,
which every histology, assignment and draft change passes, refuses a case that has reached a closed
stage (`cases.status.closed()`), and the histology pages (`cases.closing`) refuse it too. The content and the PDF hold the
patient's identity, so `reports.selectors` is the only reader: staff with Can view patient
information read them, after the first-reveal confirmation and each against its checksum, with an
access record; any other reader gets the version's facts, with no content and no checksum value.
The case pages show the versions through `cases.actions.register_case_panel`.

### Signed addenda

An addendum points to an exact unreplaced version on the same case. The original or newest
amendment provides the verified shared findings and their attribution. The signature on the
addendum covers its own text and results. The database checks the version relationship, the
preserved findings and the corresponding sign-off.
Earlier signed content and PDFs are immutable.

The signer needs the Pathologist role, the explicit sign-out capability and access to the case.
As in original sign-out, the password and configured factor are checked before the release
transaction. Under the case and report locks, the service rechecks scope and compares the
review with the proposed wording, signer, target, latest version and destinations. A stale or
invalid review issues nothing. The number, content, PDF, sign-off, destinations, audit event
and notice records commit together.

When a signed-case order supplies results, the new addendum links its exact current,
unreported completion. The review binds the order, output, report target and signer-entered
results. If the target was replaced, the signer reviews the unreplaced successor. Signing and
completion withdrawal serialize on the case lock. Issuing the version makes the order final
and keeps the original target and earlier issues in history.

### Signed amendments

An amendment replaces one exact unreplaced version. The highest-sequence amendment, or the
original before any amendment exists, supplies the frozen shared content. A targeted addendum's
text, results, supplementation link and signer survive replacement. The replacement keeps its
own signer, reason, category wording and list of changed printed fields. The case, patient link,
earlier files and earlier signatures stay as issued.

Only a staff member with direct Pathologist membership and the current sign-out capability can
open or change their own draft. Its opening and saved revisions keep attribution and the
selected category revision. Protected identification corrections and signed report reads require
the patient-information capability and applicable confirmation. The access review links draft
reads and release activity to the patient on the signed case, including after a merge.

At release the service verifies the frozen source and target, then rechecks the draft, category,
recipients, signature factors and review under lock. A replacement for the same target ends
competing drafts. A new shared source requires the opener to review it and save again. The signed
version, PDF, destinations, signature, audit event and notice records commit together. Client
contacts are separate append-only events on an issued amendment. Effective contacts drive the
work queue independently of manual delivery and the automated outbox.

### Printed marker results

The original report freezes current eligible marker results by part and output. A linked
addendum freezes the result for just its reviewed completion alongside the addition. The signing
evidence includes changes to result history, including withdrawals and exclusions. PostgreSQL
checks the result projection and its timing at issue. Both sections are optional in
`pl.report/1`. Signed reads use the verified frozen report, PDF and report access rules.

An amendment can correct a shared marker or a marker in its targeted addition. Shared
corrections appear in the new shared findings. Corrections to an addition print with the
amendment signature while the issued addition retains its original values and signature.
Corrected rows carry the correcting issue number, signer and time across subsequent
replacements. Each earlier version stays immutable.

### Signed cytology review

For the accession-time non-gynecologic cytology route, the original issue freezes the preparation identifiers,
block slide identifiers, adequacy by part and the original signing attribution in an optional
`cytology` section of `pl.report/1`. The issue transaction and PostgreSQL verify the current
preparation review. Report reads and later issues use the verified shared signed section.
An amendment can replace printed adequacy by part, recording its issue number, signer and time.
Earlier versions and the original review attribution stay as issued.

For the gynecologic route, a dedicated release record ties the original report to exactly
one current primary screening. The signed `gynecology` section of `pl.report/1` freezes
the selected interpretation and adequacy revisions, the part and slide roster, the screener
and review time, the release route and original signer. The interpretation also supplies
the diagnosis used by previous-case views. Later versions carry forward the verified shared
findings. A correction to those findings records its chosen revisions and new signature
attribution while retaining the original screening and release.

### Signed send-out summaries

A [local send-out summary](workflows.md#sign-a-local-send-out-summary) is an addendum tied to
one numbered original receipt on the case. For a case already signed out, the receipt records
the report version current at receipt. A receipt recorded before sign-out uses the first report.
The signing path follows that target's replacements and rechecks the staff grants, verified
receipt, patient, test and performing locations under lock. PostgreSQL checks the relationship
and release evidence and permits one initial summary per send-out.

Only the reviewed test, ordered performing names and addresses, and local wording are frozen
with the addendum signature. The outside report number and file stay in protected receipt
history. A correction explicitly selects the current eligible original or withdrawal on the
same summary's unreplaced issue. The database checks the source, authorization, chronology and
printed correction at save or issue. An unrelated amendment leaves the summary on its own
version. Later replacements of this summary keep its original addition and signature and the
last correcting issue, signer and time. Signed document reads use their own checksums and
access checks after a receipt is replaced or withdrawn.

### Signed consultation sections

Original issue rechecks the current receipt and source revisions, affiliation, local work,
diagnosis coverage and existing signature evidence under lock. A new optional
`consultation` section of `pl.report/1` freezes the outside case reference, source revision
and each original receipt's local identifier, kind, disposition and revision grouped by part.
The report also freezes the reviewed referring organization, site and pathologist. The
outside diagnosis, received markings, descriptions, correction reasons and custody facts
stay in attributed staff history. Addenda and amendments carry the original section and
referring party forward. For a report with this frozen section, amendment validation allows
an empty printed part site. The change applies to the report content. The case record and
existing issued versions retain their data and issued PDFs retain their checksums.

Order and explicit copy routes apply their ordinary organization and site checks to the same
signed PDF. Custody returns and manual report deliveries are separately recorded facts. See
[the consultation report workflow](workflows.md#complete-local-work-and-issue-the-consultation-report).

### Signed intraoperative sections

The optional `intraoperative` section of `pl.report/1` freezes each covered consultation in
`pl.intraoperative/1`. Preview and first issue bind the same revision evidence. The signing
transaction and the PostgreSQL release trigger require current reviews by the signer and
verify the projected facts. The section prints independently of the Call log setting. The
report's amendment rules protect the original receipt, material and review attribution and
require renewed correlation when the preliminary facts, linked communication or covering
diagnosis changes. Each consultation correction stores the correcting version, signer and
local signing instant with its offset. Later issues copy the latest shared facts. Earlier
content, PDFs and checksums are preserved. See
[the release workflow](workflows.md#sign-and-correct-the-issued-consultation).

### Printed call logs

Original reports, addenda and amendments each build their own optional call log from current
eligible communications and the laboratory placement. The signer reviews the exact names
and text that recipients will see. The review binds both the call history and the setting,
even when printing is off, so a change followed by a reversal still requires a new review.
Signing freezes the print fields with the issue. The stored content and PDF remain
independent of later directory, case history and setting changes.

An amendment can replace the printed conversations or remove the section when its current
proposal differs from the version it replaces. The newest amendment becomes the source of
shared findings even if it corrected only the call log. Each version still uses its own
call log at issue.

### Remote reviews

A version keeps the remote site its signer chose (`ReportVersion.remote_site`), and its document
lists `remote_reviews`: the version, sequence and site code of its own remote review and of those
named on the versions it builds on. Like the call log, the section belongs to the issue and is never
a shared finding. An addendum repeats the entries of its source, and an amendment those of its source
and of the version it replaces, so a list can name the review of an addendum whose own text the issue
does not repeat. A trigger rebuilds the list from the kept versions and refuses a document that
differs. `reports.remote_sites` checks the site before the password is used, and holds its row while
the version is written so it cannot be retired in between. The document has the code only. The
location is read on the setup pages, by those who keep the list.

### The data copy of a version

`reports.data_copy` builds a version's JSON copy ([format](report-data.md)) when it is downloaded,
from the frozen content once that matches its checksum. Nothing is stored, so a version signed
before the format existed has a copy too. The builder names every value it reads, so a record number
or a later addition to the content stays out until it is added there, and
`reports.render.presentation` decides which sections appear, as it does for the PDF. The staff and
portal downloads share the PDF's scope, confirmation and access record.

The laboratory's section codes are sets (`SectionCodes`) that are only ever added
(`reports.section_codes`). A set starts after the newest report version there is, and a version uses
the newest set that starts before it. Every signature shares the laboratory row from before it takes
its version's number in the database until it commits, and saving a set holds that row alone, so
neither can fall inside the other. The database checks the start and refuses to change or delete a
set.

### Previous cases in the diagnosis editor

The editor starts from the open case assigned to the pathologist. It intersects the local
merge history with readable earlier cases, ordered by receipt and accession. The case link
rechecks the reviewed patient and case state before opening the ordinary case review. That
destination applies its own case and draft permissions. The editor projects only part groups,
diagnosis wording and surviving additions from checksummed signed versions, behind the
patient-information capability and reveal confirmation. A send-out projects its current local
wording and signed version, with any signed withdrawal indicator. Its receipt, performing
locations and original identifiers stay outside that projection. A changed patient context
refuses a draft save and requires a fresh review.

A link or withdrawal records the pair's patient assignment, actor, time and private reason in
append-only history. It commits with an audit event carrying the two case keys. A manual
move of either case ends the association for that assignment. A local patient merge preserves
the link when the pair remains eligible. Closing the case ends writes. The assigned pathologist
with the grant and any required confirmation can still read eligible entries on the case review.
Case and version reads carry the patient key on the earlier case at the read. A link-history
read carries the current case's patient key as recorded when the entry was made.

## Sign-offs

A sign-off (`core.models.SignOff`, written only by `core.signoffs.sign`) is one person's signature
on one record, named by `record_type` (an app label and model name) and `record_id` without a
foreign key, so one table serves every feature that asks for a signature. The feature decides who
may sign, checks the password entered again, holds the acting account and locks its record, then
calls `sign()` in the transaction of the change the signature makes and its audit event; `sign()`
refuses to run outside one. `content` is exactly what was signed: the facts the feature passes, the
record named, the meaning (`approved`, `reviewed`, `acknowledged`, `signed_out`, `addendum_signed` or `amendment_signed`), and the signer's id, name,
username and roles as they stood (`roles_label`), with the time by the application's clock, as JSON
with sorted keys and no spaces. `checksum` is its SHA-256. The signer is kept by id without a
foreign key constraint, as for access records. Pages show who signed, with which roles and when,
from the sign-off's own columns, and `intact()` compares those columns with the content and the
content with the checksum. The trigger `sign_off_immutable` refuses `UPDATE` and `DELETE`, and
`reset_demo`'s `TRUNCATE` is not seen by row triggers. `reports.services.sign_out` uses `signed_out` and `reports.services.sign_addendum` uses `addendum_signed`. Amendments use `amendment_signed`. The
laboratory director is a third `LabContact` kind; `core.lab_profile.contacts()`, which Security
settings and the profile's contacts panel list, leaves it out, and `director()` reads it, so that
signed records can show the name beside a signature. Naming a director gives no one any right.

The report's signer and displayed signing time come from the signed record, including for
historical reports. Portal queues use the indexed signing timestamp to measure the window
from midnight 29 dates ago in the laboratory's time zone through calculation time. Opening a report
through the portal leaves the frozen content, signature and PDF as issued.

Copy selections use active clinician affiliations before sign-out. Sign-out verifies the reviewed
selections and saves immutable destinations in the same transaction as the signed version and
its PDF. Addenda and amendments inherit unwithdrawn destinations from the original version, even if a
directory affiliation changes. A reasoned withdrawal closes a Portal route across all
versions and pending notices without altering signed records. Manual print and fax deliveries,
corrections and voids form attributed history for each signed destination. The work list and dashboard count use the same pending-version
selector.

`reports.opening` decides whether the ordering organization opened a version in the portal. Signing writes one
`ReportFollowUp` row in its transaction: whether an account of the organization could open the version then, and
the time it waits from. An amendment of a version still listed keeps that version's time. Openings come from
the client access records, which name the organization the account belonged to. The staff list, the dashboard
figure and Report delivery share these queries. See [report delivery workflow](workflows.md#copy-to-clinicians-and-report-delivery-records).

## Scheduled jobs and the outbox

`manage.py run_scheduled_jobs` runs every job in [the registry](../jobs/registry.py) once, in
order, holding a PostgreSQL advisory lock so two runs never overlap. The current order is
`send_notices` (`jobs.outbox.deliver_due`), `remove_kept_typing` (`accounts.kept.remove_expired`),
`draw_rescreens` (`cytology.rescreen.draw_due`) and `send_outbound`
(`outbound.outbox.deliver_due`). The draw job closes a pending group when it
has waited one elapsed hour. Jobs that record notices come before the one that sends them, and
feature work adds its jobs and notice topics in the registry. Each job works in short transactions
and locks each record it changes the way the services do. It skips a record another transaction
holds until the next run, so people working are never kept waiting. A job that fails is logged
with its error's class and frames. The remaining jobs still run. The command exits with an error
when any job failed. Each job's last run is kept in `JobState` for the Scheduled jobs page, which
administrators read and which has no settings.

A job that changes a record acts as a dedicated "Scheduled jobs" account
([jobs/actor.py](../jobs/actor.py)), created on first use, inactive, with no usable password, role or
deliverable address (the reserved `.invalid` domain). Its id is stored in `JobSettings`, not looked
up by name. Its name and address are a base name with a random suffix drawn when it is created, so a
person's account saved at that moment meets neither unless it is given that very suffix, which
nobody can know before it is drawn. A job decides from records read under its own locks, and takes
the access gates of the people it names without waiting (`accounts.acting.try_hold_access`), leaving
the record for the next run when one is held.

The notification hooks record one notice per recipient in the outbox inside the change's
transaction, holding ids, event codes and a record's number only. After commit each notice gets its
first attempt. At every attempt the topic's handler (`NOTICE_TOPICS`) takes shared locks on the rows
its decision rests on, decides from that reading whether the notice still applies, and builds the
email from fixed event text, the laboratory name and a sign-in URL. The notices one transaction
records get their first attempt together after it commits, sharing one wait for the mail server and
stopping at its first refusal; a savepoint that rolls back takes its notices with it. The locks hold
until the notice is sent, so a change to those rows waits; rows are taken without waiting where
possible ([jobs/locks.py](../jobs/locks.py)), so an attempt never waits while holding a lock a
writer needs. A failed attempt is counted and retried later; delivery is at least once. [The
outbox](../jobs/outbox.py)

Signed reports for other systems have an outbox of their own, with the same states and retry times.
`reports.services` calls `outbound.outbox.record_messages` in the signing transaction: one message for
each active export target, with the checksum of the version's JSON copy. Signing writes no file. The
job builds the copy again (`reports.selectors.export_data`), refuses one that no longer matches the
checksum, and writes it to a temporary name in the target's folder under `OUTBOUND_ROOT` before
renaming it. When a target's folder is missing or three files in a row cannot be written, the run counts
the failure for its other due messages without trying the folder, except on a message's last attempt, so
each fails for good at its own time. The audit event is written first and rolls back with a failed write, so delivery is at
least once. A settled message never changes: a resend is a new row that names the one it repeats, and
the database keeps both. A later format adds a kind and its builder. [The outbound
outbox](../outbound/outbox.py)

Signing also calls `reportable.queue.record_version`, which matches the version's frozen diagnoses and the
diagnosis codes in force with the active rules, and adds one queue entry for each list it concerns. A
signature that rolls back queues nothing. A rule is never edited, so an entry's rules stay the ones it
matched. PostgreSQL refuses to delete a list, rule or entry, to change the report an entry was queued for, to
match it with another list's rule, and to reopen one that a later report replaced. [The queue](../reportable/queue.py)

The `accounts.security` topic covers the compromised mark, the admin console's authenticator
removal and the person's own two-factor pages. It records one notice per change with event codes,
the actor kind, factor types and the time. allauth's Activate, Generate and Deactivate
views are served by `accounts.mfa_views` at allauth's paths and names (`accounts/mfa_urls.py`,
included before allauth's URLs), running allauth's flow in one transaction that locks the account's
row first and records the audit event and the notice with it. At each attempt the handler holds the
account's row shared and sends only while it exists, is active and has an email address, worded
from a fixed allow-list with the security contact read then. [Security
notices](../accounts/security_notices.py) and [two-factor views](../accounts/mfa_views.py)

The `reports.ready` topic records the eligible recipient and version when a report version is signed. At delivery it resolves the recipient's current mailbox and eligibility
again and selects the notice wording from the signed version's kind. The outbox stores the
recipient, original organization and version IDs, case number and fixed event code. Earlier
notices without an organization use the order's scope. After a send succeeds it keeps a
keyed marker for the mailbox and version to recognize earlier delivery if addresses converge.
It keeps no recipient address, message body or report data. The account preference records each
change with its audit event and refuses a stale toggle. The report and sign-off remain as issued
even if the notice is not sent. See [`jobs/report_notices.py`](../jobs/report_notices.py) and
[email operations](operations.md#email).

## Stored records and files

Audit events record who acted, when and why, and never the value of a field that holds patient
information. Database triggers protect history: audit events,
access records, sign-offs, sign-in history, deactivation records, laboratory logos, and the bytes
and metadata of attachments (a file's one withdrawal excepted). A withdrawal or correction
preserves prior material. Database administrators with control of the tables and triggers remain
within the deployment's trust boundary. [Backup and restore](operations.md)

Logos and attachments live in PostgreSQL with their hashes and metadata, so a database backup
includes the files. Lists read metadata separately from file contents (`AttachmentBlob` holds the
bytes in a table of its own). Attachment intake checks size, count, file extension and type-specific
properties of the bytes (`attachments.inspection`: images are opened by Pillow in their format only,
a PDF must start with its header, Word and Excel files must be packages without macros, text must
not be markup); the browser's type and the file name are never trusted. The limits are settings
with defaults (`attachments/limits.py`). That inspection is a format check, not a malware scan.

A feature registers each kind of record that carries files in `attachments/owners.py` with a
`readable` selector (the same one the record's pages use, so a file is out of reach exactly when
its record is), an `attachable` check and the record's page. `attachments.services.attach` stores
the files in the transaction of the change they come with and records an audit event holding the
file's id, owner, size, type and checksum, never its name or content. A supervisor withdraws a file
with a reason (`attachments.views.withdraw`, which a feature mounts under its own routes); a
withdrawn file never reaches a portal account, and among staff only a supervisor downloads it. Every
download is answered by `attachments.downloads.file_response`: the stored bytes as an attachment
under a generated name, with the type decided at upload, `nosniff`, a sandboxing content security
policy, `Cache-Control: private, no-store` and `Cross-Origin-Resource-Policy: same-origin`, so a
browser never renders a file in the application's origin, and each download writes an access record
before the file is sent. [Attachment inspection](../attachments/inspection.py), [file
access](../attachments/services.py) and [the download answer](../attachments/downloads.py)

## User experience

Django forms and template components provide the same labels, error feedback and keyboard behavior
across pages. List filtering, sorting and pagination run on the authorized queryset
(`core/lists.py`, `core/grids.py`). DataTables manages column presentation. Table layout and other
presentation preferences belong to individual accounts: stored in the database
([core/preferences.py](../core/preferences.py)), read once for each request and never copied into
the session, because two tabs of one sign-in can answer at the same moment and each saves its whole
session as it ends. A change made in the page (a column shown or hidden, the sidebar collapsed) is
posted at once (`static/js/preferences.js`, with `keepalive`); two changes of one setting made
within a moment of each other each write the setting as they are handled, and the one written last
is kept. Every save compares with what is stored, not with what the request read: a list's page
size and sort, and the What's new mark, are combined with the stored value holding its row, and a
list saves only the page size and sort it applied with valid filters, once the response is ready
(not a sort it does not offer, not with refused filters, nothing for a lookup or an error). A
person keeps at most 300 preferences; an addition counts and inserts holding that person's additions
lock, so two at the same moment cannot both take the last place, and the count needs READ COMMITTED,
Django's default. The first page's What's new mark is recorded as that page is drawn, for the account
it is drawn for, and keeps at most 400 entry ids. A save the preferences refuse leaves the page as
drawn without recording the visit. [UI standards](ui-standards.md)

Page help is versioned content selected by the authorized page's route and variant
(`core/page_docs.py`, [docs/pages](pages)); a test fails when a mounted page has none. Downloads and
POST actions are explained on the pages that invoke them. Staff What's new and the generated
changelog read the same entries from `changelog.d/`. [Release notes](../CHANGELOG.md)

## Deployment and recovery

The Docker image runs Gunicorn and serves static assets through WhiteNoise. It adds Debian's Pango,
HarfBuzz and DejaVu font packages, the system libraries WeasyPrint renders PDFs with. PostgreSQL
holds the persistent data. Migrate once before serving a new release, and keep migrations compatible with any
older instances still serving traffic. Publish subsequent schema changes as new migrations. A code
rollback does not reverse a migration.

`/health/` checks the process and `/ready/` checks database readiness. The normal deployment and
the resettable demonstration have separate Blueprints (`render.yaml`, `render.demo.yaml`). Only the
demonstration enables the reset command. A reset checks the database's identity and schema, locks
application tables and reseeds in one transaction. Operators choose their host, mail delivery,
backups, retention, recovery objectives and access policy. [Deployment](../README.md) and
[operations](operations.md)

## Verification

Run server tests with PostgreSQL, collect static files before testing templates, and exercise staff
and portal journeys at desktop and phone widths. Use a separate database for restore checks. The
contributor guide lists the test commands. [Contributing](../CONTRIBUTING.md)

GitHub runs security checks during development, plus a short deploy check on each push to
`develop` that gates the public demonstration, and verifies the full application on
release PRs into `main`. The [security policy](../SECURITY.md#what-is-checked) lists
the scans and the events that trigger each one.
