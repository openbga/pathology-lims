# OpenBGA Pathology LIMS workflows

This guide describes what the application does today: signing in, the dashboard, setting up a
laboratory, client organizations and their ordering clinicians, the client portal, announcements,
account administration and the public demonstration. Staff accession cases with their specimen
parts, follow up on requisition problems, work cases through histology, track custody and send-outs,
and record outside consultations from receipt through report and material return. They record
gynecologic history and slides, and screen and release gynecologic cases. They also
record non-gynecologic cytology preparations and screening. Pathologists draft diagnoses and sign out eligible cases. Staff also flag significant
findings and record completed communications. On eligible surgical cases, staff can record
[intraoperative consultations](#record-intraoperative-consultations) from receipt through
signed correlation.
The [planned work](#planned-work) section covers subsequent steps. The Help drawer on each
staff and portal page lists its fields, actions, permissions and messages. A demonstration
installation uses synthetic accounts and records.

Every journey works on a phone held in one hand: lists read as stacked rows, the main action of
each page sits in the thumb bar at the bottom, targets are at least 44 px, and nothing scrolls
sideways. Both light and dark themes are supported.

## Roles

A person's role decides what the menu shows and what the server allows. An account holds one or
more roles. Client portal accounts belong to one organization and hold no role.

| Role | Group name | What it does today |
| --- | --- | --- |
| Administrator | `admin` | Sets up the laboratory (profile, security settings, announcements, scheduled jobs) and can do routine work across roles. Pathologist sign-out requires direct membership and the sign-out capability |
| Laboratory supervisor | `supervisor` | Creates and changes client organizations, sites, contacts, portal access, ordering clinicians, patients and the identifier schemes, accessions cases, grosses parts with their blocks, cuts, stains and checks slides, sends a case ready for review back to histology, sets label layouts, and assigns cases to pathologists. Maintains deficiency reasons, amendment categories, remote sites, report section codes, gynecologic choices and personal release authority, handles requisition follow-up and reviews monthly quality indicators |
| Accessioning and client services | `client_services` | Creates and changes client organizations, sites, contacts, portal access, ordering clinicians and patients, accessions cases with their parts, and records deficiencies, decisions, client contacts and oral requests. Selects copy recipients, records print and fax delivery and records who was told about a report error |
| Pathologist | `pathologist` | Grosses parts with their blocks, takes cases, works from a worklist, drafts diagnoses and sends a case ready for review back to histology. With Can sign out cases, signs out assigned cases and signs addenda and amendments on accessible signed cases. Reads client organizations, clinicians, patients, cases and the laboratory profile |
| Pathologists' assistant | `pathologists_assistant` | Grosses parts with their blocks, assigns cases to pathologists and sends a case ready for review back to histology; reads client organizations, clinicians, patients, cases and the laboratory profile |
| Histotechnologist | `histotechnologist` | Cuts slides from blocks and makes preparations from parts, records staining, stain runs and controls, checks or rejects slides and cuts replacements, links slides to their images; reads client organizations, clinicians, patients, cases and the laboratory profile |
| Cytotechnologist | `cytotechnologist` | Finds cases in Screening. Records part details, direct slides, cell blocks and screening for non-gynecologic cytology. Records direct slides and screening for gynecologic cytology and signs eligible cases with personal release authority. Reads client organizations, clinicians, patients, cases and the laboratory profile |
| Billing | `billing` | Records a case's [bill-to party and coverage details](#record-bill-to-and-coverage-details); member numbers, subscriber details and the authorization reference only with Can view patient information. Makes, reviews and voids a case's [charge lines](#charge-lines-and-their-export) and, with Can view patient information, exports them. Reads client organizations, clinicians, patients, cases and the laboratory profile |

Pathologists, pathologists' assistants and supervisors gross; histotechnologists and supervisors
cut, stain and check slides. Supervisors and pathologists' assistants assign cases to
pathologists. Pathologists take cases, draft diagnoses and, holding **Can sign out cases**, sign
them out. On the non-gynecologic cytology workflow, the assigned Pathologist also needs that grant
to add, change or remove a draft.

Capabilities are explicit permissions for steps that need a named person rather than a role. They
can be given to a person (with a last day) or to a role group in the admin console, and no role
implies one. **Can view patient information** is the one the frame's
[patient-information safeguards](safeguards.md) rest on: a second-factor rule for its holders, an
optional confirmation before the first reveal in a session, and access records. Its holders reveal
a patient's identifying details one at a time; without it a page shows the patient number, sex and
age. **Can use emergency access** lets a person without it open one case's patient information for
a limited time ([Emergency access](#emergency-access-to-a-cases-patient-information)).
**Can review access records** lets staff open [Access review](#review-access-and-sign-findings).
**Can sign out cases** lets a pathologist issue the first report for their assigned case, or sign
an addendum or amendment on a signed case they can access. **Can supervise cytology** also
applies when a direct Pathologist confirms another person's gynecologic screening or amends its
printed findings, and allows staff to [record correlations and look-back reviews](#correlate-gynecologic-findings-and-review-prior-cases)
and [review annual cytology statistics](#review-annual-cytology-statistics).
See [screening and release](#record-and-release-gynecologic-screening). Staff and Superuser status
open only the admin console, which is deployment-owner work, and give no role.

## Signing in and accounts

Sign in at `/accounts/login/` with the account the laboratory issued; there is no public
sign-up. Users can add an authenticator app and save recovery codes from the account menu. Where
the laboratory requires a second factor of their account, they set it up at sign-in before
anything else. Password resets and emailed sign-in codes depend on the deployment's email
settings; the demonstration sends no email.

Where the deployment configures the laboratory's OpenID Connect provider (single sign-on), a staff
member opens Single sign-on in the account menu, confirms it is them and signs in at the provider
once to link their account. From then on **Sign in with** the provider's name on the sign-in page
signs them in; their authenticator app is still asked for unless the laboratory's provider asks for
a second factor itself. The provider never creates an account or gives a role, and client portal
accounts sign in with their password. The demonstration has no provider.

Saving a change to an account or a role, the session limits or the second-factor rule asks the
person for their password again, and a code where their account has an authenticator app, unless
they confirmed in that browser in the last 5 minutes (Confirm it is you).

Sessions end after a period without activity and after a longest session, both set by the
administrator on Security settings, separately for staff and client portal accounts. Pages warn
before signing out and offer Stay signed in. Each person sees where their account is signed in
from the account menu and signs out the sessions they do not recognize. Sign-in history, also in
the account menu, lists their own recent sign-ins, sign-outs and failed attempts. A new client
organization form keeps what was typed when a limit signs the person out and gives it back once
after the next sign-in. [Sign-in limits behind a proxy](operations.md#sign-in-limits-behind-a-proxy)

## The dashboard

Staff land on the dashboard after signing in. It opens the first role page with figures that
the person can use, or their first role page when none has figures. For example, the
Cytotechnologist page opens by default for someone who also holds Accessioning and client
services. Use the role menu to switch. The dashboard remembers your choice and returns to its
default if you lose access to the chosen role page.

Each page shows announcements followed by the sections with figures for that role. Counts in
**Work** and **At risk** open matching lists. Where applicable, the figure shows how many are
ahead of the laboratory's default priority and how long the oldest has waited. The wait uses
hours under a day and then calendar days in the laboratory's time zone. The date line shows when
the dashboard was calculated. Dashboards show counts and times without patient details.

| Role | Work | At risk |
| --- | --- | --- |
| Pathologist | My cases ready for review; My cases in histology; [Second reviews asked of me and My second reviews to close](#find-the-second-reviews-that-wait-for-you); My cases waiting for further work; Unassigned cases ready for review; Cases to gross; [Clinical cases ready to sign](#find-clinical-cases-to-sign) and My amendments not signed, with Can sign out cases | [Corrected results waiting for an amendment](#find-corrected-results-that-wait-for-an-amendment), with Can sign out cases; My significant findings without a call; [Clinical findings without a call](#call-about-a-clinical-result), with Can sign out cases. Specimens in fixative too long, as for the Pathologists' assistant |
| Pathologists' assistant | Unassigned cases ready for review; Cases to gross | Specimens in fixative too long, once an administrator sets the longest time in fixative before grossing on the laboratory profile; parts without a recorded time placed in fixative are not counted |
| Histotechnologist | Blocks to cut; Cases with slides to stain; Cases with slides to check; Further work to cut and stain | Cases with slides to cut again; Cases sent back to histology; Slides to stain again after a control |
| Laboratory supervisor | Work in progress by stage, including delayed cases when a limit is set. Unassigned cases ready for review; [Reportable cases to report](#queue-reportable-tumors-for-a-registry) | Cases sent back to histology, requisition holds and Significant findings without a call |
| Cytotechnologist | [Non-gynecologic cases to screen](#find-cases-that-need-screening) and [Gynecologic cases to screen](#find-gynecologic-screening-work) | [My slides in the current 24 hours](#review-daily-hours-and-rolling-totals), when the allowance is available, and [My days without hours entered](#record-or-correct-screening-hours) |
| Accessioning and client services | Cases without a requisition file; Cases without an ordering clinician; Clinicians without an urgent-findings contact; Active organizations without an active contact; Open deficiencies; Report versions not delivered | Amended reports without a client notice; Oral requests past the laboratory's limit, [Portal orders past the laboratory's limit](#follow-up-on-late-portal-orders), [Reports not opened past the laboratory's limit](#follow-up-on-unopened-reports) and [Send-out reports past the laboratory's limit](#follow-up-on-send-out-reports), each once an administrator sets it |
| Billing | [Cases without a bill-to party](#record-bill-to-and-coverage-details); [Charge lines to review; Ready lines not exported](#charge-lines-and-their-export) | [Signed-out cases without a charge line](#charge-lines-and-their-export) |
| Administrator | Emergency access uses awaiting review | Scheduled jobs needing attention; Email notices needing attention; Accounts without a required second factor; Laboratory certificates to renew |

On **Pathologist**, eligible readers see **Gynecologic cases to confirm** under **Cytology
supervision**. [Find gynecologic screening work](#find-gynecologic-screening-work) describes
what the screening and confirmation figures count.

Staff with **Can supervise cytology** can open **Workload limits due for reassessment** under
**Cytology supervision** once the laboratory has saved a policy. [Assess and review personal limits](#assess-and-review-personal-limits).
Under the same heading, **Correlations and look-back reviews open** opens the pending review
pairs. [Find correlations and look-back reviews](#find-correlations-and-look-back-reviews).

Under **Work in progress by stage**, select a stage to open all cases at that stage. Once
the laboratory sets a case delay limit, select a count in **Delayed cases** to see the cases
received before the date shown on the list. Held and unassigned cases count. The dashboard
shows the oldest delayed receipt and how many delayed cases are ahead of the default priority.
The **Further work** row counts open cases once, even if a case has several orders. For both
the stage and its delayed subset, the clock starts at case receipt. Orders placed after sign-out
stay off this figure. If a link expires when the date or limit changes, reopen the dashboard.

The pathologist's **My cases waiting for further work** and the histotechnologist's **Further
work to cut and stain** link to [the corresponding further-work lists](#find-further-work).

**Slides to stain again after a control** opens **Stain runs > Control not acceptable**. The
figure counts each eligible slide once, using its latest counted run apart from abandoned runs.
The total opens the matching slides, and the priority count opens the same list limited to cases
ahead of the laboratory's default. The oldest wait starts at the end of the run with the current
missing or unacceptable result. Slides blocked by an open run or by the absence of a required
result still count toward **Cases with slides to check** if already stained.

Once the laboratory has set its [working days and a turnaround target](#turnaround-targets-and-due-dates),
the Pathologist's My cases ready for review and My cases in histology each show how many are
overdue and how many are due today, opening the worklist with that **Due** filter, and the
supervisor's Work in progress by stage has an **Overdue / Due today** column whose two counts
open the case list with that status and due state.

The supervisor's page also has **Performance**: the share of slides rejected in the last 28
laboratory days among the slides checked or rejected in those days, beside the 28 days before,
leaving out unstained slides. Each period opens **Rejected slides**, a list under **Staining and
checking** for supervisors and histotechnologists with each rejected slide's case, stain, who
rejected it, when and why. Once the working days are set and a target is active, it also shows
**Turnaround within target**: the share of cases first signed by their due date in the last complete
month, beside the month before. Each month opens those cases. The laboratory decides what the shares
mean; the page makes no compliance claim. Accessioning and client services also lists the most recently added client
organizations. An administrator can open every role's page. Other roles see a message that their
page counts no work yet. If a section cannot be calculated, it says so and the others are still
shown. Client portal accounts are sent to the portal home instead.

**Open deficiencies** counts issues, including administrative follow-up on signed cases. Open
the holding count to see just the issues that hold a case or part. **Requisition holds** counts
each case once, even when more than one hold is open. **Oral requests past the laboratory's
limit** counts requests still awaiting authorization after the configured number of calendar
days from receipt. Open **Oral requests** under **Deficiencies** at any time to see all pending
requests.

**My significant findings without a call** opens your assigned cases if you are a pathologist.
**Clinical findings without a call** opens every clinical case with such a flag for pathologists who
hold **Can sign out cases**.
**Significant findings without a call** opens the laboratory list for supervisors and
administrators. Each case counts once when at least one active finding has no current
linked communication. Its age starts at the earliest flag still waiting. Signed-out
cases can still appear. Cancelled cases leave the list. Select a case number in
**Outstanding findings** to open its **Call log**.

## Review monthly quality indicators

Laboratory supervisors and administrators can open **Quality indicators** beside **Dashboard**
in the menu. Check **Calculated** and the laboratory time zone. Each table starts with the month
up to that instant. The previous 12 complete calendar months follow, newest first.

Select a count to see the records behind it, or a case number in that list to open the case.
Use the link above the list to return to the tables for a new calculation.

| Table | What to compare |
| --- | --- |
| First reports signed | Compare first sign-outs past the limit with all first sign-outs in the month. The signing date determines the month, even if the case arrived earlier. Later versions add no cases. |
| Open cases | Check how many cases were past the limit among all cases open at month end or at calculation time. A case must have been entered and received before that cutoff and still unsigned just before it. A case on an earlier list may since have signed out. |
| Turnaround within target | Compare cases first signed on or before their due date with all cases first signed that month that have a [turnaround target](#turnaround-targets-and-due-dates). **No target** counts the rest apart. Each list shows the case's due date, the working days it took and its target. Select a month to [see it by case type and pathologist](#see-a-month-by-case-type-and-pathologist). |
| Requisition deficiencies | For each reason, compare issues raised in the month with cases received that month. One case can have several issues or arrive in an earlier month, so a rate can exceed 100 per 100 cases. The list preserves the reason as recorded, even after a rename. |
| Slides rejected | Compare slides rejected in the month with all slides checked or rejected that month. A slide checked and rejected in one month counts once in the total. If the rejection comes in a later month, it counts in that month's total too. Unstained slides are excluded. A recut needs its own check or rejection. |
| Amended reports | For each category, count amended versions signed that month per 1,000 cases whose first report was signed that month. Each amendment counts, including repeat corrections and corrections to cases first signed earlier. Select the counts to open exact amended versions or first reports. Earlier lists show category wording as it was signed, even after a rename or retirement. |
| Significant findings communicated | Count each unretracted flag raised that month. **Call recorded** counts flags with a current linked phone or in-person communication at the cutoff. **No call recorded** counts the rest. The median measures hours from flagging to the first recording still in effect, using the recording time. |
| Second review agreement | Compare the [second review](#ask-for-a-second-review) replies given in the month: **Agreement**, **Minor**, **Major**, **Opinion only** and **Not recorded** add up to **Replies**. **Share in agreement** divides **Agreement** by **Agreement**, **Minor** and **Major** together. Each list shows the case, request number, parts, case type, time and answer, and opens the case's **Pathologist** page. |
| Intraoperative reporting time | Compare **All**, **Reported**, **Pending** and **Within target** by laboratory month of receipt. **Share within** divides the count within the current target by all consultations received that month, including those awaiting a report. |
| Intraoperative correlation outcomes | Compare **Agreement**, **Deferred**, **Minor**, **Major** and **Pending** in the receipt month. Minor and major are discrepancies. Pending means there is no signed correlation yet, even if a draft comparison has been recorded. |

A zero opens an empty list. If there is nothing to divide by, the rate is **Unavailable**.
Rates round to one decimal place. The figures use recorded events. Deficiencies start when
the laboratory begins recording them. Canceling a case removes it from every month.
Demonstration cases count here only in the demonstration laboratory.

**First reports signed** and **Open cases** appear only when an administrator sets
**Days before a case counts as delayed** in **Laboratory profile**. Count calendar days from
the receipt date to first signing or the date shown for open cases. Receipt is day zero.
A case exactly at the limit is still within it. **Amended reports** is available with or without
a delay limit. The laboratory sets its own objectives and interprets these figures.

**Turnaround within target** appears once the working days are set and a target is active.
Every month uses the working days, holidays and targets in force now, so changing one can change
earlier months. Keep past holidays listed, and enter those of the previous 12 months when you
first set the working days. A list opened from an earlier calculation then asks you to calculate again.
The supervisor's dashboard shows the last complete month beside the one before, under
**Performance**.

### See a month by case type and pathologist

In **Turnaround within target**, select a month to open **Turnaround by case type and pathologist**.
**Previous month** and **Next month** move through the same 13 months. Each table gives one row to
each case type, or to each pathologist who signed a first report that month, with the same counts
as the monthly table. **All** repeats the month's totals, and each table's rows add up to them.
Select a count to see its cases. A list from an **All** count is the month's own and returns to
**Quality indicators**.

A case counts under the pathologist who signed its first report, whoever it was assigned to before.
**Median working days** covers the cases with a target. It counts the laboratory's working days
from the day after receipt or collection, as the target says, through the day of signing. A case
received on a Friday and signed on the Tuesday after took 2. A case due on a Friday and signed that
Saturday is past target, although the Saturday adds no working day. The days include the time
before a case reached its pathologist, and case mix and small counts affect them. The laboratory
interprets the figures.

**Time in each stage** gives the same rows the median time their cases spent in four stages before
the first signing:

| Stage | From | Until |
| --- | --- | --- |
| Accessioning | Receipt | The case is recorded |
| Grossing | The case is recorded | Every part is grossed. On a cytology case this is the wait for the first preparation, and on a clinical case the wait for every result to be reviewed. Outside material that needs no grossing has no time here. |
| Histology | The case is In histology, or at Further work before signing | It is ready for review. Cytology screening counts here. |
| Review | The case is ready for review | It leaves review, or its first report is signed |

A case sent back from review counts its second time in histology there, and its second time in
review there. Times are elapsed, so they include nights, closed days and holds. A stage's median
covers the cases that entered it, so the four medians need not add up to the whole. **Timed** and
**Not timed** open their cases, with each case's own times, and those lists return to this page.
Stage times are recorded from accession onward: a case accessioned before the laboratory had this
version is counted under **Not timed**.

### How the other figures are counted

For **Significant findings communicated**, each row and its linked lists share a cutoff.
Use the start of the next month in laboratory time or **Calculated** for this month. Only entries
recorded before it count. A correction keeps the first recording time. A retraction removes
the flag and a void removes the communication if recorded before the cutoff. A late entry
does not change the earlier period, even if the conversation happened that month.
Read-back is recorded but does not determine whether a flag counts as communicated.
With no qualifying calls, the median is **Unavailable**. The records list shows one row
per flag and opens the related case from its case number. Earlier flags from a moved
case can still count. Signed-out and held cases count, and cancelled cases are excluded.

For **Second review agreement**, each reply counts in the month it was given, by the laboratory's calendar,
whether its request is still open, was resolved or was withdrawn. A case with several replies counts several
times, and a request without a reply does not count. **Opinion only** replies compared no diagnosis, and
**Not recorded** replies were given without an answer, so both are left out of the share. The lists do not name
the reviewer or the pathologist who asked.

Both intraoperative tables use the **Calculated** instant for every month. Each active
consultation counts once, so two receipts for the same part count twice. Cancelled cases and
voided receipts are excluded. A consultation before first issue counts as reported when it has
a current result and linked communication in effect at calculation time. Once issued, the
signed reporting time and outcome apply until a signed amendment changes them. A later
signature or correction can therefore change the figures for an earlier receipt month. The
lists show one consultation per row and omit patient details and preliminary wording.

The timing table appears when an administrator sets **Minutes for an intraoperative report**
under **Laboratory profile > Time limits > Edit intraoperative report limit**. Enter 1 to 32767
whole minutes, or leave the field blank to hide timing. Give a reason and save. It starts blank.
The comparison uses exact elapsed time from receipt to reporting, including a report at the
target, before the displayed percentage is rounded. If the target changes, open a fresh
count. **Intraoperative correlation outcomes** is available with or without a timing target.

Every visit checks access and records again. Correcting a receipt or changing the limit can
change earlier figures. The current limit applies to every month. If an old link no longer
matches, select a fresh count. Reviewing the figures leaves signed reports unchanged.

## Setting up a laboratory

1. On a fresh database run `migrate`, `collectstatic` and `setup_lab` with the laboratory's name
   and the first administrator ([README](../README.md#set-up-your-laboratory)). The command
   creates the laboratory, the eight role groups and the administrator, who also has Staff and
   Superuser status, and adds the starter identifier schemes for clinicians.
2. Sign in as that administrator. In **Laboratory profile** enter the address, phone, email and
   website, upload a logo, record the certificates the laboratory holds and the laboratory
   director, and name the security and privacy contacts (also reachable from **Security
   settings**). Each change to a contact asks for a reason. Set the **Longest time in fixative
   before grossing** if the laboratory has one: until it is set, the dashboards do not count
   specimens in fixative too long. Use **Edit oral authorization limit** if the laboratory
   wants to flag requests still awaiting written authorization. Leave it clear to omit the
   overdue count. For case delays, select **Edit** beside **Days before a case counts as
   delayed** under **Time limits**. Enter 1 to 32767 whole calendar days or leave it blank to
   hide the delay figures. Give a reason and select **Save changes**. If someone changed the
   profile, reload and compare the current value before saving again. The case delay and oral
   authorization limits are independent. If practices order in the portal, set **Days before a portal
   order counts as late** there too, to find [orders that wait too long](#follow-up-on-late-portal-orders).
   If they read reports there, set **Days before an unopened report counts as late**, to find [reports to
   call about](#follow-up-on-unopened-reports). If the laboratory sends material out for tests, set
   **Days before a send-out report counts as late**, to find [reports that have not
   come](#follow-up-on-send-out-reports).
3. In **Security settings** read what protects sign-in, sessions and patient information in this
   deployment, set the session limits for staff and client portal accounts, choose which accounts
   must have a second sign-in factor (staff who can view patient information can be chosen as a
   group), and decide whether staff confirm it is them before the first reveal of patient
   information in a session.
4. Enter the laboratory's own statement of how long electronic records are kept in **Record
   retention** (edited in the admin console). The statement schedules nothing; the periods that
   give items their retain-until dates are the
   [retention rules](#retention-rules-and-retain-until-dates).
5. In **Accounts & roles** (the admin console) create the staff accounts and give each its roles.
   Give **Can view patient information** only to the people who need it, to a person (with an
   optional last day) or to a role group. Give **Can review access records** separately to staff
   who will review activity across the laboratory.
6. Run `run_scheduled_jobs` every few minutes from the host's scheduler so notices are retried
   and kept typing is removed on time ([Scheduled jobs](operations.md#scheduled-jobs)). The
   **Scheduled jobs** page shows each job's last run.
7. In **Reference data** review the starter lists `setup_lab` loaded (case types, procedures,
   fixatives, priorities and patient sex values) and make them the laboratory's own
   ([Reference data](#reference-data)). A supervisor or administrator can review the starter
   **Deficiency reasons** under **Setup** and change them to match the laboratory's terminology.
8. A supervisor or administrator adds the laboratory's own places under **Setup > Locations**
   ([Track material custody](#track-material-custody)). Use **Setup > Referral laboratories**
   to [register outside laboratory sites](#set-up-referral-laboratories).
9. Add client organizations, clinicians and stains one at a time, or
   [import them from files](#import-and-export-setup-records).

## Reference data

**Reference data** (under Setup, read by every staff role) holds the laboratory's setup lists,
one tab each.

| List | What each record holds |
| --- | --- |
| Case types | Name, kind (surgical pathology, gynecologic cytology, non-gynecologic cytology, consultation or clinical pathology) and the prefix of its case numbers, one to three capital letters such as `S` for `S26-000123` |
| Procedures | How a specimen was obtained, such as a punch biopsy, an excision or a fine-needle aspiration |
| Fixatives | What a specimen arrives in, such as 10% neutral buffered formalin |
| Priorities | How urgently a case is worked, most urgent first (the work queues take a lower order first); one is the default for a new case |
| Sex values | The values a patient's sex is recorded with, in the laboratory's order; one means unknown |
| Stains | The stains and procedures the laboratory performs: kind (routine, special stain, immunohistochemistry, in situ hybridization or other procedure), whether each run needs a control slide and a note for staff; one is the default for new blocks. IHC and ISH stains can also have internal marker details |
| Marker result choices | The laboratory's result wording, in its own order |
| Marker panels | Named, ordered lists of current IHC or ISH stain revisions |

A Laboratory supervisor or an Administrator adds a record with **New ...** on its tab and changes
it with **Edit** on its page, giving a reason that the record's history keeps with the change.

- Each record has a short code (capitals, digits, hyphens and underscores) that never changes once
  saved; the edit form has no field for it.
- A record is retired by clearing **Active**, never deleted. It stays on the records that already
  use it and is no longer offered for new ones; it can be made active again.
- Names are unique, ignoring capitals, among the active records of a list.
- A case type's prefix is unique among all case types, retired ones included, and never changes
  once a case uses it. After a case uses a type, its kind cannot change into or out of
  **Gynecologic cytology**, **Non-gynecologic cytology** or **Clinical pathology**. A type can switch between
  **Surgical pathology** and **Consultation** only until any case of that type has a signed
  report, a consultation with outside material or an intraoperative consultation receipt.
  The first intraoperative consultation receipt fixes the surgical kind even before sign-out.
  Voiding the receipt leaves the kind fixed. You can still rename or retire the type.
  Set up a new case type with a distinct prefix for future accessions when the route needs to
  change.
- Marking a priority as **Default for new cases**, a sex value as **Means unknown** or a stain as
  **Default for new blocks** moves the mark from the record that had it, which records the change in its own history. The marked record
  cannot lose the mark any other way and cannot be retired, so a patient whose sex was not stated
  always has a value to name.
- A form opened before someone else saved the same record is refused with what was typed kept;
  reload the record and save again.
- Changes to a stain's name, kind, control requirement, staff note or marker details create a
  permanent numbered revision with a SHA-256 checksum. The stain's page shows who saved each
  revision, when and why. Slides and orders keep the revision they used. The stain's change
  history also records retirement and moves of the default mark.

`setup_lab` loads starter case types, procedures, fixatives, priorities and sex values. Examples
include Surgical pathology with prefix `S`, STAT, Rush and Routine in that order with Routine
as the default priority, and Female, Male, Other and Unknown with the codes F, M, O and U. It
adds only codes that are missing and never changes a record that exists, so running it again
keeps the laboratory's edits. The laboratory enters its own stains, marker result choices and
panels. Case types, procedures, fixatives and stains can also be
[imported from a file](#import-and-export-setup-records).

### Set up marker reference data

Staff can read these tabs under **Setup > Reference data**. Laboratory supervisors and
administrators can add, edit and retire entries.

1. In **Stains**, add or edit an **Immunohistochemistry** (IHC) or **In situ hybridization**
   (ISH) stain. **Clone**, **Supplier** and **Protocol note** are optional internal text fields.
   Leave out patient details. Clear these fields before saving a change to any other kind.
2. In **Marker result choices**, select **New marker result choice**. Enter a fixed code and the
   laboratory's wording in **Name**. Use **Order** to set the display sequence, with lower numbers
   first.
3. In **Marker panels**, select **New marker panel** and enter a fixed code and an internal name.
   Give each chosen active IHC or ISH stain a distinct positive number. Lower numbers come first.
   Choose at least one marker and leave unused fields blank. Saving keeps the exact revisions
   in that order. A panel can contain both kinds.

An active panel is unavailable and shows **Needs review** when a member changes revision,
is retired or is restored, even if the restored stain still has the same revision number. Open
the panel to compare the **Saved markers** with the **Available revision** for each. Edit the
panel and enter the intended order with the current selections. Select **Confirm revised marker order**
and save with a reason. To retire the panel, clear **Active** and give a reason. The saved order
stays in its history.

If a selected marker changes revision or status while the form is open, saving an active panel
is refused and the form keeps your input. Reopen it and review the current revisions and
statuses before saving.

**Revision history** keeps earlier choice wording and panel rosters, including who edited or
retired an entry, when and why. Slides and orders keep their saved stain revisions, and signed
reports stay as issued. Pathologists can [order an available panel](#order-a-marker-panel).
[Record, review and correct marker results](#record-marker-results) on eligible checked outputs.

A fresh [synthetic demonstration](#the-public-demonstration) has result choices `DEMO-A` and
`DEMO-B` and panel `DEMO-PAIR`, with an IHC stain followed by an ISH stain. A regular laboratory
starts with empty marker lists. [Upgrade for marker reference data](operations.md#upgrade-for-marker-reference-data)

## Clinical tests

**Clinical tests** (under Setup, read by every staff role) holds what the laboratory's clinical
sections perform. A Laboratory supervisor or an Administrator keeps it. The software ships no
section, unit, test or reference interval. Its specimen types are also the ones offered when staff
[accession a clinical case](#accession-a-clinical-case) and [order these
tests](#order-clinical-tests) on its specimens and [record their
results](#record-clinical-test-results).

| Tab | What each record holds |
| --- | --- |
| Tests | Name, the section that performs the test, the specimen types it accepts, its result fields and their reference intervals |
| Sections | A part of the laboratory under its own name, such as Chemistry or Hematology |
| Specimen types | What a test is performed on, such as serum or urine, and the container it arrives in |
| Units | The unit's name and its symbol as shown with a result, such as `mmol/L` |

Set up a test in this order:

1. Add its section on **Sections**, its specimen types on **Specimen types** and any units on
   **Units**.
2. On **Tests**, select **New clinical test**. Enter the name and code, choose the section and at
   least one specimen type, and select **Create clinical test**.
3. On the test's page, select **Add result field** for each line of the result and choose its
   **Result type**:
   - **Number**, with its decimal places (0 to 6) and, when it has one, its unit;
   - **Choice from a list**, with the choices in the order staff see them;
   - **Text**.
4. Select **Add interval** beside a number to enter the laboratory's limits for it.

A reference interval has a lower limit, an upper limit or both, in the field's unit, and the source
the laboratory takes them from. It covers every patient, or one sex, an age range or both. Ages are
whole numbers in the units a case keeps the patient's age in: days in the first month, months under
two years, then years. The range starts at **Age from** and ends before **Age under**. Two active
intervals of a field cannot cover the same sex and age. An interval never changes: **Retire** it with
a reason and add another. A number keeps its unit while it has an active interval. Intervals are no
part of a test's version, and **History** records each one added or retired.

Codes, a unit's symbol and a field's result type never change once saved. To correct one, retire
the record and add another. Every edit needs a reason. A form opened before someone else saved the
same record is refused with what was typed kept.

Each saved change to a test's name, section, specimen types or result fields adds a permanent
numbered version with a SHA-256 checksum. **Versions** on the test's page opens what the test was
then. Retiring or restoring the test adds none, and **History** records it. Renaming a section or a
specimen type changes no version. The new name enters the next version the test saves, and you can
save the test with a reason and no other change to take it in.

Retired sections, specimen types and units stay on the tests that use them and are no longer
offered. Restore a retired test before changing its result fields or reference
intervals. The demonstration has invented settings for six sections, with invented intervals, a
clinical case type and two clinical cases with tests ordered on their specimens. In the first, two
results are reviewed, one of them above a limit with a value that cannot be given. In a sealed
demonstration that result is flagged for a call that nobody has recorded. One result is corrected and
waits for its review, one was returned and waits for an answer, and one test waits for its result.
Every result of the second is reviewed, so it is ready to sign.

## Import and export setup records

**Import and export** (under Setup) adds and corrects many records from a CSV file and downloads
them in the same format. Laboratory supervisors and Administrators can use every kind. Accessioning
and client services staff can use client organizations and clinicians. Patients and cases are not
imported here.

1. Select **Import** beside the kind of records. The page lists the file's columns. Start from the
   current records or the example file it links to.
2. Fill in one row for each record and save the file as CSV in UTF-8, separated by commas,
   semicolons or tabs. A file holds at most 200 rows and 1024 KB, and a clinicians file at most
   800 identifiers and account codes.
3. Choose the file and select **Review file**. Nothing is saved. The review shows rows with errors
   first, then rows to check (another record has the same name, or a clinician's whole name would
   change), then every value the file adds or
   changes.
4. Give a **Reason for change** if the file changes existing records, and select **Import file**.

| In the file | What it does |
| --- | --- |
| The key column | Finds the record: the account code of an organization, the code of a reference list entry, or a clinician's identifiers. A key that is not found adds a record |
| A column left out | Leaves that detail as it is |
| A blank cell | Clears the detail. A blank **yes** or **no** cell leaves it as it is |
| `active` | **no** deactivates or retires the record, **yes** makes it active again. Records are never deleted |
| A clinician's `identifiers` | Each is the scheme's code, a colon and the identifier, separated by semicolons. New ones are added; none is removed |
| A clinician's `account_codes` | Links the clinician to each organization as a whole. New links are added; none is ended |
| `parent_account_code` | The parent organization's account code: an existing organization or one in an earlier row. A blank cell leaves a parent that has no account code |

The import saves every row or none. If a record changed after the review, nothing is saved and the
review is shown again. A review lasts one hour and works only for the person who made it. Each
record's history keeps who imported it, the reason and the file's SHA-256, so the laboratory can
match a change to the file it kept. The rules of each record's own page apply: a case type's prefix
stays once a case uses it, and an identifier another active clinician holds is refused here, since
confirming it is a different clinician is done on the clinician's page.

An export holds active and inactive records. It leaves out organizations without an account code
and clinicians without an active identifier, and **Import and export** shows how many. Sites,
contacts, account owners and the default stain are not in the files. A cell that a spreadsheet would
run as a formula starts with `Text `, which an import removes. Split an export of more than 200
records before importing it, and keep parent organizations in the first file. For a clinician
linked to a site, the file names the organization only. When two clinicians hold the same
identifier, a row is matched by the name as recorded. If their names are the same too, the file is
refused: take out the rows of both and change them on their own pages.

## Turnaround targets and due dates

**Turnaround targets** (under Setup, read by every staff role) gives open cases their due dates.
No working week, holiday or target ships with the product: until the laboratory sets them, no case
has a due date.

1. A Laboratory supervisor or an Administrator selects **Set working days**, ticks the days of the
   week the laboratory works and lists its holidays, one per line as `2027-01-01 New Year's Day`.
2. **New target** sets, for one case type and priority, how many working days the laboratory
   allows (1 to 90), counted from **Receipt** (the laboratory date the case was received) or
   **Collection** (the collection date on the requisition). One active target covers each case
   type and priority; a target's case type and priority never change, and it is retired rather
   than deleted.
3. A case is due on the target's last working day after its start day; the start day does not
   count. With 2 working days from receipt and a Monday-to-Friday week, a case received on a
   Friday is due on the Tuesday after. A holiday is never a working day.

The case page shows an open case's due date and its target. The case list, the worklist and the
unassigned list show a **Due** column and a **Due** filter: **Overdue** once the due date has
passed, **Due today** on it. Signed-out and cancelled cases are never overdue. Due dates are worked
out on each visit from the targets and holidays as they stand, so a change moves the due date of
every open case it covers. Every change to the working days and the targets is kept in the page's
history with who made it, when and why.

Supervisors can compare first signings with the targets month by month under
[Turnaround within target](#review-monthly-quality-indicators). With the example above, a case first
signed on the Tuesday is within target and one signed on the Wednesday is past it. Select a month
there to [see it by case type and pathologist](#see-a-month-by-case-type-and-pathologist), with the
time its cases spent in each stage. The demonstration has a Monday-to-Friday week, two
holidays and targets for its case types, marked as demonstration values.

## Retention rules and retain-until dates

**Retention rules** (under Setup, read by every staff role) says how long the laboratory keeps each
kind of item. No period ships with the product: until the laboratory enters its rules, no item has
a retain-until date.

1. A Laboratory supervisor or an Administrator selects **New rule**, chooses the item type
   (Reports, Requisitions, Histopathology slides, Cytology slides, Blocks, Residual tissue or
   Clinical specimens),
   enters the period in days, months or years, and chooses what it is counted from:
   **Collection** (the collection date on the requisition), **Receipt in the laboratory**, or
   **Report signed** (for a report version, the day it was signed; for the requisition and
   material, the day the case's first report was signed). The rule names the source the
   laboratory relies on. Where a regulation counts from the date of examination without defining
   it, the laboratory chooses receipt or the signed report as its policy says.
2. Several active rules can cover one item type, for example a federal and a longer state
   period: each item is kept until the latest date they give. A rule's item type never changes;
   a rule is retired with a reason rather than deleted.

The case page's **Retention** panel lists each signed report version, the requisition, and each
part (residual tissue), block and slide with its **Retain until** date and the rule that gives it.
Slides of a cytology case are cytology slides; every other slide is a histopathology slide. On a
[clinical case](#accession-a-clinical-case) the panel lists the report versions, the requisition and
each specimen. A clinical specimen's date follows its rules only: it does not wait for the results of its tests, as
the panel says, so check them before discarding a specimen past its date. A rule
counting from a report not yet signed shows **After the first signed report**; on a case cancelled
before any report was signed, such a rule counts from the day of cancellation. Residual tissue that
a rule covers is kept at least until the case closes, at its first signed report or its
cancellation, and shows **After sign-out** until then. An item no active rule covers shows
**No rule**. Dates are worked out on each visit from the rules as they stand, so
a change moves the date of every item it covers.

A Laboratory supervisor or an Administrator selects **Place retention hold** in that panel and gives
a reason, for example a records request or a legal notice. Every item of the case is then kept
whatever its date until someone selects **Release retention hold** and gives a reason. A hold
changes no date and stops no work, and a signed-out or cancelled case can be held. Released holds
stay listed on the case's Retention panel with who placed and released each, when and why, and every
change to the rules is kept in the page's history with who made it, when and why. The application
never deletes an item or a record when its date passes; blocks and slides past it are [disposed of
with an authorization](#dispose-of-blocks-and-slides). The demonstration's rules and its hold are
marked as demonstration values.

## Code systems

**Code systems** (under Setup, read by every staff role) holds the code systems the laboratory
loads under its own licence, such as its own site codes. The product ships none, and no concept of
a published terminology.

1. A Laboratory supervisor or an Administrator selects **New code system** and records its name,
   its canonical address (as the publisher writes it, such as `https://example.org/codes` or
   `urn:oid:1.2.3`) and a licence note saying under which licence the laboratory uses it.
2. On the code system's page, **Load concepts** takes the version the file holds and a CSV file in
   UTF-8 whose first row names the columns `code` and `display`; other columns are ignored.
3. The file is read whole. A faulty file is refused with its faulty lines listed, and nothing is
   loaded. An accepted file is the complete list of its version: a new code is added, a code with
   a different display text is changed, a retired code is restored, and an active code the file
   leaves out is retired and kept.
4. The **Loads** panel lists each load with its version, who made it and when, the file's name and
   SHA-256, and what it added, changed, restored and retired. **Concepts** lists the codes, active
   and retired, with the load that last changed each.

Loads and the change they made to each concept never change and are never deleted; a code system
is retired by clearing **Active**, and keeps its concepts and loads. Staff then
[code part sites and diagnoses](#code-part-sites-and-diagnoses) with these concepts. The
demonstration has one invented code system, Demonstration site codes, loaded twice.

## Code part sites and diagnoses

A case's **Coding** page (from the case's page) shows each part's site and, for pathologists,
pathologists' assistants and supervisors, each diagnosis draft, with the codes chosen for them.
The text staff wrote stays the record; a code sits beside it.

1. Accessioning and client services staff, supervisors, administrators and pathologists select
   **Code the site** under a part and choose an active concept of an active code system by its
   code, display text or code system's name.
2. The case's pathologist selects **Code the diagnosis** under a draft. The code names the draft
   revision it was chosen for; a draft saved again after the form opened refuses it.
3. **Remove** takes a reason. The code stays in **Code history** with who added and removed it,
   when and why.

Each code keeps the code system's name and canonical address, the version loaded, the code and the
display text as they were when it was chosen, so a later load does not change it. Other staff see
the site codes only. Codes change while the case is open; once it is signed out they stay as they were, describing the diagnosis as first signed: an amended report does not change them. A rejected part's site takes no new code. **Uncoded diagnoses** (under Records, for those who read drafts) lists the drafts of open
cases with no code yet. In the demonstration, the site of DEMO-REQ-003 is coded and its diagnosis
is on that list.

## Client organizations and portal access

Laboratory supervisors, Accessioning and client services staff and Administrators create and change these records;
every staff role reads them.

1. In **Client organizations** select **New organization**. Only the name is required. Add the
   type (physician or specialty practice, clinic, surgery center, hospital or health system,
   referring laboratory and so on), a specialty such as dermatology, an account code, a parent
   organization such as a health system or practice group, an account owner among the staff, and
   the mailing address, which is free text with a state, province or region and a country. Search
   matches the name, account code, specialty, email, phone, city and region. **More filters**
   narrows by organization type and region, and finds organizations with no active contact.
2. On the organization's page add **sites** (a practice office or clinic, a hospital
   department, a surgery center, a laboratory or a specimen collection site) and **contacts**. A contact needs an email address or a phone number, has
   responsibilities that route work, and may serve listed sites or, with none listed, the whole
   organization. A contact is a record, not a sign-in account.
3. A superuser creates the organization's portal accounts with **Add portal account**. Select
   **Set access** on an account to link a contact and to choose whether it sees the whole
   organization or listed sites. For access needed only for a while, set **Last day of this
   access (optional)**. After that day ends in the laboratory's time zone, the account loses
   access to cases, reports and sites. Changing access that was saved before asks for a reason.
4. Select **Timeline** on the organization's page to read every recorded change to the
   organization, its sites, contacts and portal access, with who made it and why.

Changes need a reason where a record exists already, and are refused when someone else changed
the record after the form was opened. An organization, site or contact is deactivated, not
deleted, and stays readable with its history. Many organizations can be added or changed at once
[from a file](#import-and-export-setup-records).

## Ordering clinicians

Laboratory supervisors, Accessioning and client services staff and Administrators record and
change clinicians; every staff role reads them. A clinician is a record the laboratory keeps, not a
sign-in account.

1. On an organization's page select **Add clinician** in the **Clinicians** panel, or select
   **New clinician** in **Clinicians**. Only the family name and the organization are required.
   From an organization's page the organization is fixed and one of its sites can be chosen. Add
   credentials, phone, fax and email, how to reach the clinician first about an urgent finding,
   and a first identifier.
2. An identifier is a scheme from the laboratory's list and the value exactly as written. When
   another active clinician holds the same value under the same scheme, the page shows **Check
   identifier** with that clinician: two clients can give their clinicians the same number. Tick
   **This is a different clinician: save anyway** and save again, or correct the value. The
   history records who confirmed it.
3. On the clinician's page, **Add organization** links another organization in two steps: choose
   the organization, then one of its sites or the organization as a whole. A link that no longer
   holds is ended with a reason and can be restored. **Add identifier** adds another identifier;
   an identifier's value never changes, so a wrong one is deactivated with a reason and the right
   one added.
4. In **Clinicians**, search by the words of a name or by an identifier's exact value (spaces,
   hyphens and capitals do not matter). Filter by organization and, under **More filters**, by
   identifier scheme.

The history of a clinician records that a name or contact detail was given or changed, never its
value. A clinician is deactivated, not deleted, and stays readable with their history. Clinicians
can also be [imported from a file](#import-and-export-setup-records).

**Identifier schemes** (under Setup) lists the kinds of identifier the laboratory records for
clinicians, [patients](#patients) and [cases](#record-identifiers-from-other-systems). `setup_lab` adds a starter list: National provider number, Professional registration
number and Client's own number. A Laboratory supervisor adds schemes, renames them, writes what
each means, and retires those the laboratory no longer uses; a scheme's code never changes, and a
retired scheme stays on the identifiers recorded under it.

## Patients

Accessioning and client services staff, Laboratory supervisors and Administrators record patients;
every staff role reads a patient's number, sex, age, status and history. A patient's names, date of
birth, address, phone and identifiers are patient information: only staff who also hold **Can view
patient information** see them, one at a time, and each look is recorded with their name.

1. In **Patients** (under Records) select **New patient**. Give the sex from the laboratory's list
   (it includes Unknown), and the family name, or an identifier for a patient the requisition names
   by an identifier alone. Add given names, other names (a former name or another spelling), the
   date of birth or, when only the age is known, the age in years (an estimated date is recorded),
   the address and phone, and a first identifier: a scheme from the laboratory's list, who issued
   it and its value exactly as written. The patient is numbered `PT-000123` when saved.
2. When another active patient holds the same identifier under the same scheme, the page shows
   **Check identifier** with that patient's number only. Two hospitals can give the same record
   number to different people: check the patient, then tick **This is a different patient: save
   anyway** and save again, or use the existing record. The history records who confirmed it.
3. To find a patient, use **Find a patient**: a patient number or an identifier's whole value
   (spaces, hyphens and capitals do not matter; part of one finds nothing) for every staff role,
   and, for holders of the permission, the beginning of the family name with given names and the
   date of birth. Searches are posted, so what is typed never goes into an address, and each
   patient found by an identifier or shown by name is recorded.
4. On the patient's page a holder of the permission selects **Reveal** beside the name, other
   names, date of birth, address, phone or an identifier (shown masked, `····0101`). The value
   appears in place with "Reveal recorded."; revealing another hides it, and so does leaving the
   page. Where the
   laboratory asks for it, the first reveal in a session goes through **Confirm it is you**.
5. **Correct details** (keepers holding the permission) shows the stored details, so opening it is a
   reveal, and leaving the page clears it; a correction needs a reason, and the history lists which
   fields changed, never their values. What a correction replaced is kept: on the patient's
   history, a holder of the permission reveals each replaced detail on its own. **Add identifier**
   adds another. If an administrator has added [external systems](#link-slides-to-their-images), choose
   the one the identifier comes from under **External system**, here or when recording the patient. To
   name the system of an identifier already recorded, use **Correct**: adding it again with its
   system is refused.
   An identifier written wrongly, its value, its issuer or its external system, is corrected with
   **Correct** under its status in the Identifiers panel: type it again as it should be written and
   give a reason; the identifier as written is deactivated and the corrected one added in one step,
   so a patient recorded by that identifier alone stays identified. An identifier no longer used is
   deactivated from its status. **Deactivate patient** keeps the record, its number, identifiers
   and history readable; it can be reactivated.

Reasons are kept in the history as written: do not repeat a patient's name, date of birth or
identifiers there. `setup_lab` adds two starter patient identifier schemes, Medical record number
and National or regional health number, which the laboratory can rename, describe or retire.

## Duplicate patients and merging

With **Can view patient information**, open **Patients** under Records and select **Possible
duplicates**. The list groups
records that share an active identifier under the same scheme and issuer, or that have the same
name and recorded date of birth. If the laboratory requires confirmation before the first reveal
in a session, confirm your identity to open the list. Each patient shown and each identifying
detail you reveal leaves an access record. Use the matches as a starting point to check the records.

1. A Laboratory supervisor with the same grant can open the comparison from a match, or select
   **Merge two records** and enter the two patient numbers. Review which active record to keep and
   which duplicate to merge. Two demonstration records may be merged with each other.
2. Check the cases and identifiers shown in the comparison. Open cases move to the patient kept
   with a correction on each case. Identifiers move with their existing status. If the record
   kept already holds the same active identifier under the same scheme, issuer and external system, the copy
   on the duplicate becomes inactive and stays there. When only one of the two names an external
   system, both stay active: afterwards, deactivate the one that names none if they are the same. If the
   comparison lists other active patients with an identifier that would move, check that they are
   different people before confirming. For this check, identifiers match by scheme and whole value
   even when the issuer or external system differs.
3. Enter a reason without patient details, confirm that the two records belong to the same person,
   then select **Merge records**. If the comparison expires after one hour or the records change
   while you review them, the merge is refused. The page keeps your reason. Review the updated
   comparison and confirm again.

The merge opens the patient kept. Both histories and **Merged records** show who made the merge
and why. The duplicate stays inactive with a permanent link to the current patient, even after
another merge. Staff can follow these links by patient number. On the current patient, **Cases
after merging** includes the closed cases staff may open, with the original patient shown in
**Patient on case**. Signed and cancelled cases keep the patient recorded on them. All issued
report versions and PDFs stay as signed. The merge ends emergency access in force on the cases
it moves or links for the first time. Those uses still await review.

Merges are permanent. A supervisor can still correct the patient on an open case through
[Move to another patient](#correct-move-or-cancel-a-case). A shared patient index across systems
is outside this workflow.

## Accession a case with its specimen parts

In **Cases**, accessioning and client services or a supervisor chooses **Accession a case** and the
organization that sent the specimens. Find an active patient by laboratory number or a complete
identifier, or record a new patient on the requisition. Enter the receipt, collection details and
parts in order. Saving gives the case its number and each part a permanent letter. For new
gynecologic cases, [record requisition history and preparation by part](#record-gynecologic-history-and-slides).

Every laboratory role can search **Cases** by case number, by the whole submitter's reference or by a
whole [identifier from another system](#record-identifiers-from-other-systems), and read the receipt
and specimen parts. Filter the
list by status, including **Open (before sign-out)**, and to cases with no requisition file or no
ordering clinician; the clinician list filters to clinicians without an urgent-findings contact. The case shows
the patient number, sex and collection-year age range. With **Can view patient information**,
select **Reveal** beside **Age at collection** to see the stored clinical age. Confirm your identity
if prompted, then select **Reveal** again. The read is recorded against the patient.
If collection predates the recorded birth date, accession still saves the receipt. When the
reveal says the clinical age is unavailable, check the requisition and the patient record. A container label or requisition scan
may carry identifying details. Opening either requires **Can view patient information** and leaves
an access record. Select **Add files** on the case to attach a requisition scanned after receipt.

### Accession a clinical case

A clinical case holds specimens such as serum or urine for the laboratory's clinical sections. A
Laboratory supervisor or an Administrator first adds the [specimen types](#clinical-tests) and a
[case type](#reference-data) of kind **Clinical pathology** with its own prefix.

1. Open **Cases > New case**, choose the clinical case type and select **Show fields for case type**.
   The form asks for specimens instead of tissue parts.
2. For each specimen, choose its **Specimen type** and enter the container label as received, how
   many containers came and, when the requisition gives one, the site it was taken from.
3. Select **Accession case**. The case gets its number and each specimen a permanent letter.

The case page lists the specimens with their types, and its **Retention** panel how long [the
laboratory's rules](#retention-rules-and-retain-until-dates) keep each one. From there, print
container labels, record custody and correct a specimen with a reason. Requisition problems, holds, moving the case to
another patient and cancelling work as for any other case. A specimen type retired later stays on
the specimens that have it.

A clinical case takes no gross description, block, slide, pathologist, diagnosis or send-out, and
is left out of the lists for that work. [Its results](#record-clinical-test-results) are recorded test
by test and [reviewed](#review-clinical-test-results) by a second person. It stays **Accessioned**
until every result is reviewed, then shows **Ready for review** until a pathologist [signs its
report](#sign-out-a-clinical-case) and closes it. Until then it counts as an open case in the case
list, on dashboards and against any turnaround target set for its case type.
Portal orders are accessioned under the other kinds of case type.

### Order clinical tests

Accessioning and client services staff, a supervisor or an administrator orders the tests a
requisition asks for on the specimens of a [clinical case](#accession-a-clinical-case).

1. On the case page, find the specimen under **Clinical tests** and select **Order tests**.
2. Choose one or more **Tests**. The list offers the active [clinical tests](#clinical-tests) that
   have result fields, are performed on the specimen's type and are not already ordered on it.
3. Select **Order tests**.

Each order keeps the version of the test it was placed at, so a later change to the test does not
change it. Every staff role that opens the case sees its orders, with who placed each and when. A
requisition hold does not stop an order. A rejected specimen and a cancelled case take none, and the
orders of a cancelled case stay as they were.

An order is never edited. To correct one, select **Cancel** beside it, give a reason and order the
right test. The cancelled order stays on the case with its reason. A specimen's type cannot be
corrected to one that a test ordered on it is not performed on until that order is cancelled.

### Record clinical test results

Staff who hold **Can record clinical results** do this. No role includes it. A superuser grants it to
a person or a group in the admin console.

1. Open **Clinical tests to perform** and choose a **Section**. The list holds the ordered tests that
   have no result yet and the [returned results](#return-a-clinical-result) that wait for an answer, by
   the case's priority and then the oldest receipt.
2. Match the specimen to its container and select **Record result**.
3. Enter every number and choose every listed result. Text is optional. The form asks for the result
   fields the test had when it was ordered, and refuses a number with more decimal places than its
   field takes. For a result below or above a limit, type `<` or `>` before the number, such as `<5`.
4. If a result cannot be given, for example because the specimen was clotted, leave it empty, choose
   it in **Results that cannot be given** and type why. One reason covers every result chosen.
5. Select **Record result**.

The case and the review show a limit in words, such as **Less than 5**, and a result without a value
as **Cannot be given** with its reason. Both are reviewed and corrected like any other result.

A test marked **On hold** takes no result until the [requisition
hold](#record-requisition-deficiencies-and-oral-requests) on its specimen or case is resolved. A rejected specimen, a
cancelled order and a cancelled case take none.

A recorded result is never edited or deleted. To correct one, open the case, select **Correct
result** under **Clinical tests**, change the values and give a reason. The case shows the corrected
result with its reason and keeps what was recorded before under **Earlier result**. A hold does not
stop a correction, and neither does a signed report: see [Correct a signed clinical
result](#correct-a-signed-clinical-result). If someone else records, returns or confirms the result while
your form is open, yours is refused and the page links to the latest one.
Cancelling an order keeps its result on the case.

Laboratory supervisors, pathologists, administrators and the staff who record or review results can
read the values. Other staff who open the case see that a result was recorded, returned, answered and
reviewed, by whom and when. They do not see whether it says that no result could be given, so ask someone who reads the
values before telling a client that a result is ready. Leave the patient's name and identifiers out of text results and reasons.

The product does not compare a result with the test's reference intervals, on the case or in the
report. [That is planned](roadmap.md#results-with-their-reference-intervals). The client reads a result
only in the [signed report](#sign-out-a-clinical-case). If a result cannot wait for it, [call the
client](#call-about-a-clinical-result).

### Review clinical test results

Staff who hold **Can review clinical results** do this. No role includes it. A superuser grants it to
a person or a group in the admin console. One person can hold this permission and **Can record
clinical results**, and still cannot review a result they recorded or confirmed.

1. Open **Clinical results to review** and choose a **Section**. The list holds the latest result of
   each ordered test while nobody has reviewed it, by the case's priority and then the oldest receipt.
2. Select **Review result**. The page shows the result with who recorded it, the reason of a
   correction and any earlier results. Compare it with the laboratory's records and reference intervals.
3. Select **Mark reviewed**.

Do not mark a result that is wrong or that you doubt: [return it](#return-a-clinical-result). A
correction waits in the list for a review of its own, also when the result before it was reviewed. The
earlier review stays with the earlier result. If a result is corrected, returned, confirmed or reviewed
while you review it, yours is refused and the page links to the latest state.

A result marked **On hold** takes no review until the [requisition
hold](#record-requisition-deficiencies-and-oral-requests) on its specimen or case is resolved. It can
still be returned. A
rejected specimen, a cancelled order and a cancelled case take none. A review is never edited or
removed. It says who reviewed the result and when, and does not release the result. The case's
[signed report](#sign-out-a-clinical-case) does.

### Return a clinical result

Return a result that should be checked again before anyone relies on it. Staff who hold **Can review
clinical results** do this while nobody has reviewed the result, but not for one they recorded or
confirmed.

1. In **Clinical results to review**, select **Review result**, then **Return result**. For a result **On
   hold**, the list offers **Return result** at once.
2. Say what to check in **Reason for returning** and select **Return result**.

The result leaves **Clinical results to review**, and nobody can mark it reviewed. It shows in
**Clinical tests to perform** as **Returned** until someone answers. No email is sent. Set **Result** to
**Returned** there to see only these. The case page says **Result returned**, and an unsigned case stays
**Accessioned**.

Staff who hold **Can record clinical results** answer:

1. In **Clinical tests to perform**, select **Answer return**. The form shows the reason.
2. If the result was wrong, change the values, give the reason and select **Save correction**.
3. If the result stands, select **Confirm result**, say how it was checked and select **Confirm result**
   again. The person who returned it can correct it but not confirm it.

Either way the latest result goes back to **Clinical results to review**. Nobody reviews a result they
recorded or confirmed, so someone else has to. The person who returned it can review the answer, unless
they corrected it. A confirmed result can be returned again.

A return cannot be taken back: answer it like any other. The return, its reason and its answer stay on
the case. Staff who read results see the reasons, and other staff see who returned and who answered, and
when. Reasons are recorded as written, so leave the patient's name and identifiers out. A result that was
already reviewed is not returned: someone who records results [corrects it](#record-clinical-test-results).

A requisition hold stops neither a return nor its answer. A cancelled order, a rejected specimen and a
cancelled case take neither, and their results leave both lists. After the report is signed, a
[correction](#correct-a-signed-clinical-result) that waits for its review can be returned and answered in
the same way. The report does not change. A flag that a result needs a call stays as it is.

### Call about a clinical result

Flag a result that needs a call to the client, then record the call. The result needs no review first and
the report can be unsigned. Staff who hold **Can record clinical results** or **Can review clinical
results**, and pathologists who hold **Can sign out cases**, can do this on an open or signed clinical
case. The laboratory's policy decides which results need a call. The product compares no result with a
limit and sends no alert.

1. On the case, select **Flag result** beside the test. Or select **Flag clinical result** in the case's
   **Call log** and choose the **Result**. Only the latest result of a test can be flagged, once at a
   time.
2. Select **Flag clinical result**. The flag names the test and the specimen, never the value. It does
   not stop the review or the sign-out.
3. Call the client. A call made before the flag cannot answer it.
4. In the **Call log**, select **Record communication** and choose the finding under **About**. [Record
   significant findings and communications](#record-significant-findings-and-communications) explains
   the other fields. Everyone who can open the call log reads **What was communicated**, including staff
   who do not read results on the case, and the laboratory can choose to [print it on
   reports](#choose-whether-the-call-log-prints).

**Outstanding findings** > **Clinical** lists every clinical case with an unanswered flag, the oldest
flag first. Open it from **Clinical tests to perform** or **Clinical results to review**, or from
**Clinical findings without a call** on the Pathologist dashboard. The list is shared, so agree who
calls. Laboratory supervisors see the same cases under **All**.

A flag stays until a call is recorded or the flag is retracted with a reason, also when the result is
corrected, its order is cancelled or its specimen is rejected. After a correction the log says **A later
result exists**, and the new result can be flagged too. The same staff retract a flag on a result.
A cancelled order, a rejected specimen and a cancelled case take no new flag, and a cancelled case leaves
the list. A requisition hold does not stop a flag. After a change of patient or ordering site, retract the
flag and flag the result again.

### Sign out a clinical case

A pathologist who holds **Can sign out cases** signs the report of a clinical case. No assignment is
needed: any such pathologist can sign it.

The case is **Ready for review** once each specimen has had a test ordered on it and the latest result
of every test is reviewed. Rejected specimens and cancelled orders are left out, but at least one test
must remain. A new order or a corrected result takes the case back to **Accessioned** until it is
reviewed.

1. Open the case from **Worklist** > **Clinical cases**.
2. Select **Sign out**. **Cannot sign yet** names each specimen without a test, each test that waits for
   a reviewed result, an open requisition hold and a missing permission.
3. Read **Clinical results** and check the **Copy recipients**.
4. Enter **Your password**, and the authenticator code if the page asks for it, and select **Sign out**.

The report gives the latest reviewed result of each test by specimen, with its unit, limits in words and
the reason a result could not be given. A rejected specimen is listed without results, with its condition
and disposition. The report has no diagnosis or reference intervals and names only the signer, not who
recorded or reviewed a result.

If a test, a result or a record the report names changes while the page is open, nothing is signed and
the page asks you to read the report again. Signing closes the case: it takes no order or cancellation
afterwards, and only the correction of a result with its review. The client reads the report in the portal like any other. To add something,
[sign an addendum](#sign-an-addendum). An [amendment](#amend-a-signed-report) can correct the patient's
name and identifier, the collection date and time, a specimen's site, the clinical history and a [signed
result](#correct-a-signed-clinical-result).

#### Find clinical cases to sign

Pathologists who hold **Can sign out cases** open **Worklist** > **Clinical cases**, or **Clinical cases
ready to sign** under **Work** on their dashboard. Both count the clinical cases that are **Ready for
review**. They share the list, and no email is sent, so agree who signs a case.

The highest priority comes first, then the oldest receipt. **Due** shows a date when the case type and
priority have a [turnaround target](#turnaround-targets-and-due-dates). **On hold** marks a case whose
requisition hold has to be resolved before anyone signs.

A new order or a corrected result takes a case off the list until the result is reviewed or the order is
cancelled. So does cancelling an order or rejecting a specimen if no test remains. A case that still waits
for a result or a review is in **Clinical tests to perform** or **Clinical results to review**. If all that
is missing is a test on a specimen, or no test is left, find the case in **Cases**, as **Accessioned**.

### Correct a signed clinical result

A result found wrong after the report was signed takes three steps, by at least two people. The signed
report and its PDF stay as issued.

1. Someone who holds **Can record clinical results** opens the case, selects **Correct result** under
   **Clinical tests**, changes the values and gives a reason. The test then says **Not in the signed
   report**.
2. Someone else who holds **Can review clinical results** opens **Clinical results to review**, where the
   result says **Report signed**, and selects **Mark reviewed**, or [returns
   it](#return-a-clinical-result) to be checked again.
3. A pathologist who holds **Can sign out cases** opens the report under **Report versions** and selects
   [**Amend report**](#open-save-and-sign-the-amendment). **Corrected clinical results** compares the
   report with each correction and gives its reason, who recorded and who reviewed it. Under **Clinical
   results**, select the corrected result, save, review and sign.

The pathologist chooses a reviewed result and never types one. A correction still waiting for its review
is listed and cannot be chosen. If the result is corrected again before the amendment is signed, the
draft stops until the new correction is reviewed and chosen.

The amended report gives the corrected result, **Corrected in** with the number of that version, and the
values that changed as they were, each marked **replaced**. A test corrected more than once keeps every
correction, latest first. If an amendment leaves out a corrected result, its review says so, and a result
corrected or reviewed after that has to be looked at before signing. The amendment's reason is printed and the reason of the correction is
not. **Not in the signed report** leaves the case page once the amendment is signed. Then
[record who was told](#record-who-was-told-about-an-amendment).

#### Find corrected results that wait for an amendment

Pathologists who hold **Can sign out cases** open **Worklist** > **Corrected results**, or **Corrected
results waiting for an amendment** under **At risk** on their dashboard. Both count each signed clinical
case once while its report gives a result that has since been corrected and reviewed. They share the
list, and no email is sent, so agree who amends a report.

1. Select the number under **Report to amend**: the case's latest original or amended report.
2. Follow step 3 above.

**Tests waiting** counts the tests whose latest result is reviewed and differs from that report.
**Waiting since** is the earliest of those reviews. A correction nobody has reviewed yet does not
count: it is in **Clinical results to review** or, once returned, in **Clinical tests to perform**.

The case stays while an amendment is a draft, and after an amendment that leaves one of the results
out. It leaves when no test waits, for example once each result is in a signed amendment or was corrected
back to the value in the report and reviewed. A test corrected again waits only after that correction
is reviewed. An addendum changes nothing here.

### Accession a case from a portal order

Accessioning and client services, a supervisor or an administrator needs **Can view patient
information** for this.

1. Find the request number under **Portal orders** and open it. **Case** set to **Not accessioned**
   lists the orders still waiting, with the days since collection. Select **Accession case**.
2. The form starts from what the practice wrote. Select **Find patient** and compare each patient
   found with **Patient on the order**, using **Reveal** for the name and date of birth on file, or
   record a new patient. A single match is selected for you, so compare it before you go on.
3. Compare the containers with **Specimens**. Correct the parts to what arrived and choose each
   procedure and fixative. Enter when and how the specimens were received.
4. Record a difference under **Requisition follow-up**. Raise any further ones from the case.
5. Select **I compared the patient and the containers with the order**, then **Accession case**.

The case gets its number when you save. An order has one case: if someone else saves first, the
message names their case and nothing is saved. After a case is cancelled, its order can be
accessioned again. A closed order is [reopened](#close-or-reopen-a-portal-order) first. The order keeps
what the practice wrote. Its requisition counts as on file, and staff who may open the case and see
patient information can download it there.

### Link a portal order to a case accessioned without it

If the specimens were accessioned without the order, for example from a
[paper receipt](#enter-paper-receipts-after-an-outage), do not accession the order again. Link it to the
case. The same people can do this as accession from an order, with **Can view patient information**.

1. Open the order under **Portal orders** and select **Link to a case**.
2. Enter the case number and select **Show case**. It must be a surgical pathology case of the same
   organization that is not cancelled and has no order. It can be open or signed out.
3. Compare the patient, clinician, site, collection date and parts of the case with the order. Select
   **Reveal** for the name and date of birth on file. If the order belongs to another case, stop here.
4. Select **I compared the patient and the specimens with the order**, give a reason and select
   **Link case**.

Nothing on the case changes. Correct a difference on an open case, or raise it as a deficiency. For a
signed-out case, name what differs in the reason, such as the date of birth, never the values.

The order then reads as accessioned, for the practice too, and its requisition counts as on file for the
case. The order's **History** says who linked the case, when and why. The practice never sees that.

To correct a wrong link, open the order, select **Remove link** and give a reason. This also works after
sign-out, but not once the case is cancelled. The order then waits for its case again, and both can be
linked again. A case accessioned from its order keeps it. If the case or the order changes before you
save, nothing is saved and the message says what changed.

### Close or reopen a portal order

Close an order that will not be accessioned, so that nobody waits for it or accessions it by mistake.
Accessioning and client services, a supervisor or an administrator can do this, with or without **Can
view patient information**.

1. Open the order under **Portal orders** and select **Close order**. An order with a case cannot be
   closed unless that case is cancelled.
2. Choose **Withdrawn by the practice** or **Replaced by another order**. For a replacement, enter its
   request number and select **Show order**. Check its examination, clinician and time of submission.
   It must be another order of the same organization that is not closed.
3. Give a reason, without the patient's name or identifiers, and select **Close order**.

A closed order cannot be accessioned. **Case** set to **Closed** lists closed orders, and **Not
accessioned** leaves them out. The practice sees Withdrawn or Replaced with the date on its order, and
can no longer download the requisition. It never sees the reason or who closed the order. Staff can
still download the requisition.

If the specimens arrive after all, open the order, select **Reopen order** and give a reason. The order
can then be accessioned or linked. Each closing and reopening stays in the order's **History** and cannot be
changed. If someone else closes, reopens, accessions or links the order first, nothing is saved and the message
says what changed.

### Follow up on late portal orders

A practice submits an order after it collects the specimens. An order that still has no case days later
can mean that the specimens were lost, left at the practice or accessioned without it.

An administrator sets **Days before a portal order counts as late** in **Laboratory profile**, with a
reason. It starts unset. An order is late when it has no case, is not closed, and more than that many
calendar days have passed since its collection date, in the laboratory's time zone. With a limit of 7
days, an order collected on the 1st is first late on the 9th.

1. On the **Accessioning and client services** dashboard, select **Portal orders past the laboratory's
   limit** under **At risk**. **Portal orders** opens with **Time since collection** set to **Past the
   limit**. Supervisors use the same filter in the list.
2. Open an order. Look for its specimens, and for a case accessioned without it. Then ask the practice
   whether it sent them.
3. [Accession the order](#accession-a-case-from-a-portal-order), [link it to its
   case](#link-a-portal-order-to-a-case-accessioned-without-it), or [close
   it](#close-or-reopen-a-portal-order) if the practice withdrew or replaced it.

While the limit stays the same, an order leaves the figure only in one of these three ways. It counts
again, from the same collection date, if its case is cancelled, its link is removed or it is reopened.
Nothing closes an order by itself, and the practice sees none of this. Without a limit the list still shows
the days since collection, but marks no order as late.

### Enter paper receipts after an outage

While the application is unavailable, the laboratory keeps its own paper receipt log and writes a
temporary number on each container. When service returns, accessioning and client services, a
supervisor or an administrator enters the log under **Outage receipts**.

1. Select **New outage list** and give the times the paper log started and ended.
2. Select **Enter receipt** for each line. Copy the temporary number, who received the specimens and
   when. Never write a patient's name or identifier in the number. If the case is already
   accessioned, enter its case number too. A number already on the list is not saved again: the page
   shows the earlier entry and its match.
3. Open each unmatched receipt. Select **Match to a case** for an existing case, or **Accession
   case** for a new one. The new case takes its receiver and receipt time from the paper receipt.
4. Correct a wrong entry with **Correct details** and a wrong match with **Correct match**. Each needs
   a reason, and the earlier value stays in the receipt's history.

**To resolve** lists the receipts without a match and those with a conflicting one. A match conflicts
while another paper receipt names the same case, or while the case is cancelled. A supervisor
corrects the match or selects **Confirm match** with a reason. **Record without a case** is for
specimens that need none, or for a line entered by mistake.

To finish, a supervisor counts the receipts on the paper, selects **Close list** and enters the count.
The list closes only when nothing is left to resolve and both counts agree. Lines entered by mistake
are left out of the count. A closed list takes no change until a supervisor selects **Reopen list**
and gives a reason.

In the synthetic demo, `DEMO-T-001` and `DEMO-T-002` name the same case and `DEMO-T-003` is unmatched.

## Record a consultation on outside material

A newly accessioned case with the **Consultation** kind starts the outside-material workflow.
Cases accessioned before the [upgrade](operations.md#upgrade-for-outside-consultations) keep
their earlier workflow, including any open work and signed reports.

### Accession and identify the received items

1. Open **Cases > New case**. Select an active client organization of the **Referring
   laboratory** type, the actual **Site** if the order names one, and an active consultation
   case type. Select **Show fields for case type**. After choosing the organization and
   site, select **Show referring pathologists**. Choose an active clinician with a current
   affiliation for that site or the whole organization.
   An order without a site requires an organization-wide affiliation.
2. Enter the exact **Outside case number** without surrounding spaces, the **Outside
   diagnosis as supplied** and a current internal **Initial location**. Record the ordinary receipt facts and any applicable
   case and part details. Optional part details such as procedure and fixative may be left
   blank. Keep patient names and identifiers out of the outside transcription. It stays
   separate from the local diagnosis.
3. Use **Add group** and **Add received item** to record the actual containers, blocks and
   slides. Give each tissue container its own part. A group of blocks or slides can have no
   container. Link a slide to its actual received block when present, or record it as an
   independent slide within the part. Enter each item's marking as supplied or select
   **No marking was present**. Choose **Requested local stain** only for requested local work.
4. Select **Review outside receipt** and compare the referring party, case number, location
   and received items. Check **I reviewed the referring party, initial location and received
   items**, add any requisition files, then select **Accession case**. The case and receipt
   save together. The case keeps the receipt time and receiver and the linked item records
   show the local inventory and custody. A received block takes the next number within its part
   (such as `B1`), a linked slide takes the block's next slide number (`B1-1`), and an
   independent slide takes the part's next direct-slide number (`B-1`).

Open **Outside consultation** for the available **Print container labels**, **Print cassette
labels** and **Print slide labels** links. Only actual eligible items have labels, and the
barcode holds only the full local identifier. Use the local identifier for station lookup
or open **Custody history** to review the initial placement and record authorized internal
handling. A group without a container has a part letter for the case record and diagnosis.

Open **Outside source** for the original wording and any corrected versions, with the
reviewed directory revisions, person and time. Open a received item by its local identifier
for its history. **Can view patient information** and any required first-reveal confirmation
apply to each reveal of its outside designation, marking or description. Access is recorded.
While the case is open, authorized staff can use **Correct outside source** or **Correct
received wording** with a reason. Correcting received wording also requires the
patient-information capability. The prior entry stays readable. The original referring
organization, receipt time and receiver, item identity, kind, local numbering and slide
parentage remain fixed. For relabelling after a wording correction, obtain
[fresh client confirmation on the same deficiency](#record-requisition-deficiencies-and-oral-requests).

### Complete local work and issue the consultation report

Record only work done here. A received slide without a local request is already available for
review. Each remaining group without tissue and each active received block still needs an
eligible slide. Record ordinary grossing for received tissue and finish the necessary slides
and checks from locally made blocks. Complete any requested stain, checks or recuts. A recut
makes a new local slide using an available block. A standalone received slide has no block
for a recut or further-work output. Use the usual [deficiency and hold actions](#record-requisition-deficiencies-and-oral-requests),
[slide rejection, recut and send-back actions](#record-stained-slides-and-mark-the-case-ready)
and [orders for further work](#order-and-complete-further-work) on eligible material. A
rejection preserves receipt history and any return still owed.

The assigned pathologist reviews **Outside diagnosis for staff review** and **Received items**,
records a local diagnosis covering every remaining part, separately or together, and uses
[Sign out](#sign-out-a-case-and-issue-the-report) once ready and clear of holds or open orders.
If the reviewed source, material or referring affiliation changes, review again before signing.
The **Consultation on outside material** section freezes the outside case number and the local
inventory and dispositions. The report names the reviewed referring organization, site if
recorded and pathologist. The transcribed outside diagnosis and protected received wording
stay in staff history. Later addenda and amendments retain the original referring party and
consultation section.

The ordering portal follows the reviewed organization and site, and an explicit
[Portal copy](#copy-to-clinicians-and-report-delivery-records) follows its own organization and
site. An active grant for listed sites covers an active listed site. A route without a site
requires the whole-organization grant. An unset or expired grant gives no case or report
access. The same signed PDF, including the outside case number, becomes available at sign-out
within existing portal grants. Signing also creates work for applicable manual copies.
Staff send print or fax copies outside the application and record each delivery separately.

### Return outside material to the referrer

1. From the case, open **Outside consultation > Outside material returns**. **Still owed**
   covers original physical receipts, including rejected material or material on a cancelled
   case. Locally made slides and blocks have their own custody. Staff with accessioning and
   the applicable custody handover authority can select eligible items on signed or cancelled
   cases, or items already excluded from work on an open case. An item needs a known internal
   location and no unresolved work that depends on it. An item [on loan](#lend-blocks-and-slides)
   shows **On loan** and stays owed; record its loan return first.
2. Select **Record outside material return** and choose only the items in the shipment.
   Choose the current active external **Outside location**, then select **Review outside
   material return**. Compare the local identifiers, current locations and referring
   laboratory. Confirm that the chosen destination serves that laboratory. Enter the
   actual carrier and return date, from receipt and each item's last handling through today
   in laboratory time, then select **Record return**.
3. Check **Return history** for the shipment and its custody records. Return all eligible
   items together or record successive partial shipments. Any remaining obligations stay
   visible on the case after closure. Returned material remains in history and is unavailable
   for new work. A recorded return documents the staff handover, with no carrier tracking,
   delivery confirmation or receipt by the outside laboratory.

Use **Correct return details** to correct the date or carrier with a reason. This preserves
the original custody send. A supervisor or administrator can use **Void mistaken return**
with a reason when the recorded shipment did not occur. Voiding restores all items in that
entry to their original internal locations and makes them owed again. Those locations must be
active. The original return and the void stay visible, with custody corrections. An
[outbound send-out](#track-send-outs-and-returns) has its own request and custody history for
locally tracked material sent away and received back.

See [Try outside consultation in the demonstration](#try-outside-consultation-in-the-demonstration).

## Record requisition deficiencies and oral requests

Accessioning and client services staff, laboratory supervisors and administrators record issues
and follow up on cases they can open. In **Requisition follow-up** during accession or with
**Record deficiency** on an open case, choose the laboratory's reason, the whole case or one
part, and the type of issue. Enter an **Internal note**. Use administrative follow-up to track
a problem while work continues, or put affected material on hold pending a decision. Select
**Hold for failed specimen criteria** when the specimen failed the laboratory's criteria.
The case keeps the reason wording chosen at the time. Notes stay in staff intake history.
Leave patient names and identifiers out of notes, reasons and report wording.

A whole-case hold prevents grossing and adding blocks for all remaining parts. A part hold
prevents those steps for that part. Other parts can still be grossed and eligible slide work
can continue. Either kind of hold prevents case sign-out. Other staff see the current holds or
rejected parts on the case without the private intake history.

1. Under **Requisition deficiencies**, use **Record client contact** to record an attempt or
   conversation on the issue. Record the staff participant, when and how they contacted the
   client, and the result. If they reached the client, choose an active contact for the ordering
   organization who serves the case's site or the whole organization.
2. Choose **Record decision**. Review the affected parts and record **Accepted**, **Relabelled**
   or **Rejected** with a **Decision note**. For relabelling, first record **Client confirmed
   relabelling** on that same issue and select it as **Client confirmation**. The history keeps
   the label as received. Record the confirmation again if case or part details or the directory
   contact changed and the earlier confirmation is no longer eligible. On an outside
   consultation, a correction to any received item also requires fresh confirmation on
   that same deficiency. A confirmation already recorded on the case cannot cover the
   corrected receipt, even when their recorded times match. Attempts and reached contacts
   keep their original times.
3. For failed or rejected specimens, enter **Condition for the report** and **Disposition for
   the report**. This wording appears on the report for each affected part. For administrative
   follow-up, use **Accepted** with a note to close the issue. A decision closes only its own
   issue. If the page says the record has changed, review the refreshed details and submit again.

Rejection keeps the part letter and its existing grossing, blocks and slides in history. It
ends specimen work and removes the part from diagnosis coverage. Review any existing material
when prompted, resolve the other issues on the affected record and ask the assigned pathologist
to revise or remove a diagnosis that covers the part before proceeding. On a clinical case, check
which tests have a [result](#record-clinical-test-results) first: a rejected specimen's results stay on
the case and can no longer be corrected or reviewed. Rejection of all
remaining parts requires staff to confirm cancellation of the case.

### Follow up on an oral request

Record **Oral request time** during accession. If staff missed it, use **Record oral request**
on the open case with the original date and time and a reason. Use **Record solicitation** to
log a contact or attempt to obtain written or electronic authorization. When it arrives, choose **Attach
written authorization** in **Oral request**. An active authorization file clears **Pending**.
A solicitation or requisition scan leaves the oral request **Pending**.

An administrator can set **Oral authorization limit** in **Laboratory profile**, in whole
calendar days from receipt in the laboratory's time zone. The limit starts unset. **Oral
requests** shows pending requests whether or not a limit is set. An oral request alone leaves
casework open.

Staff can finish existing administrative deficiencies and continue solicitation or attach
authorization to an existing oral request after sign-out. These actions leave the signed
report as issued. A supervisor or administrator with **Can view patient information** can
withdraw a file with a reason. Withdrawing the last active file restores **Pending**. Downloads
require **Can view patient information** and the laboratory's reveal confirmation when enabled.
Cancelled cases keep their history and no longer accept follow-up.

## Gross description and blocks submitted

**Grossing** lists the cases with parts not yet grossed, the highest priority first and then the
oldest receipt. Filter it by case type, priority, priorities ahead of the default, and, once the
laboratory has set its longest time in fixative before grossing, cases with a part in fixative
longer than that. Open a case to see its grossing page: the case number, the patient number, sex and
age, the clinical history and each part. A holder of **Can view patient information** can reveal
the patient's name there.

A pathologist, a pathologists' assistant or a supervisor selects **Gross part A** and writes the
gross description, whether the part was submitted entirely, in representative sections or not at
all (a gross examination only), whether tissue is kept, and any inking and decalcification notes.
Each block row says what the block holds; the blocks are numbered in order within the part (`A1`,
`A2`). Who grossed the part and who created each block, and when, are recorded.

**Add blocks** adds blocks to a grossed part later; they continue the part's numbering. If someone
else adds blocks to the same part before you save, nothing is saved and the form shows the new
numbers, so the cassettes can be checked first. **Withdraw** removes a block made by mistake, with
a reason, while no slide has been cut from it; it keeps its number, which is never given again.
**Correct gross description** changes the description with a reason; who grossed the part and when
stay as recorded. Gross photographs are added to a grossed part as files, and only holders of
**Can view patient information** open them. Staff can use
[text snippets](#text-snippets-for-gross-and-diagnosis) in **Gross description** when grossing a
part or correcting its description.

Write no patient name or identifier in the description, a block's note or a reason: they are kept
as written in the history.

## Cut slides and order stains on them

**Microtomy** lists blocks with work to cut, the highest priority first and then the
oldest receipt. It shows the case and block identifiers and how long ago the case arrived,
without patient details. Filter by priority, including priorities ahead of the laboratory
default, or choose **New slides** or **Cutting again**. **New slides** includes blocks
without slides and received blocks that still need a linked slide for review. A
requested recut puts that block under **Cutting again** until resolved. **Blocks to cut** on
the dashboard includes the **New slides** work, and existing `waiting=first_slides` links
open that filter. Open the case's **Slides** page to see the parts, blocks and slide records.

A histotechnologist or a supervisor selects **Cut slides** on a block, or **Cut first slides** for
every block of the case without slides, and gives how many slides, their kind (initial, level,
deeper, recut or unstained) and the stain from the catalog, the default stain filled in. Slides are
numbered in order from their block (`A1-1`, `A1-2`) and never renumbered. **Make preparations**
records touch preparations or smears made from a part directly, numbered among the part's own
(`A-1`). Each slide keeps who cut it and when, and the catalog revision of its stain, so a later
change to the stain does not change what the slide was made with. If someone records slides on the
same block or part before you save, nothing is saved and the form shows the new numbers.

A block with a slide can no longer be withdrawn, and a withdrawn block has no slide cut from it.

## Link slides to their images

A slide can carry a link to its image in the laboratory's slide image system. The image opens there,
in a new tab, under that system's own sign-in.

1. An administrator opens **Setup > External systems**, selects **New external system** and enters
   the image system's name and web address. The address starts with `https://`.
2. On the case, a histotechnologist, a supervisor or an administrator selects **Slide images**, then
   **Link image** on the slide's row. Paste the address copied from the image system. It must be on
   the image system's own host. Never use an address that contains a patient's name, a password or a
   sign-in token.
3. Open the new link to check that it shows this slide.

The pathologist finds the link beside the slide on the case's review page and in a diagnosis draft.
Every staff role that can open the case can use **Slide images**.

A slide has one link at a time. To correct it, select **Remove link**, give a reason and link the
right image. Both stay in **Image history**, which stops showing the address of a removed link. Links can change after sign-out: they are no part of the
report. A cancelled case takes no change.

When an administrator retires an external system or moves it to another host, its earlier links stay
on record and stop opening. The page says why.

In the synthetic demo, one slide of the case with reference `DEMO-REQ-003` links to an example page
that shows no image.

## Record identifiers from other systems

A case can carry the numbers other systems give it, such as a hospital's order number or an encounter
number.

1. An administrator adds the other system under **Setup > External systems**. A Laboratory supervisor
   adds a scheme used for **Cases**, such as Order number, under **Setup > Identifier schemes**.
2. On the case, accessioning and client services, a supervisor or an administrator selects **Other
   system identifiers**, then **Add identifier**. Choose the system and scheme, and type the
   identifier exactly as the other system writes it.

Every staff role that can open the case can read its identifiers, and an order or encounter number can
lead to the patient in the other system. Never record a number that names the patient here, such as a
medical record or patient account number: add it to the [patient](#patients) with the same external system, where it
stays masked until revealed.

To find a case by one of these numbers, type the whole identifier in **Search** on **Cases** and select
**Apply**. Capitals and spaces around it do not matter; spaces and punctuation inside it must match. The
list shows every case that carries it, from any system and scheme, retired ones too, and does not say
which number matched. A cancelled case is listed with its status, but its **Other system identifiers**
page does not open. A removed identifier no longer finds the case, unless the case carries it in another
entry. The text searched for is in the page's address, so the browser's history and the hosting
provider's log can hold it: never type a patient's identifier there. Look a patient up under
[Patients](#patients).

To correct an identifier, select **Remove**, give a reason and add the right one. The removal stays in
**Identifier history**, which stops showing the removed identifier. Identifiers can change after
sign-out: they are no part of the report. A cancelled case takes no change. Nothing is fetched from
the other system.

In the synthetic demo, the case with reference `DEMO-REQ-003` carries an invented order number.

## Print specimen labels

Supervisors and administrators open **Label layouts** in Setup. For each type, set the width and
height in millimeters, choose QR code or Code 128, and give a reason to save. A new layout omits
the patient's name unless you turn it on. Each change adds a revision. If someone saves a newer
revision first, use **Load current settings** and review the latest values before saving again.

Staff who can gross or cut can select **Print labels** from Grossing or Microtomy, or from the page of
a [clinical case](#accession-a-clinical-case), which has container labels only. Open one case,
choose **Container labels**, **Cassette labels** or **Slide labels**, select the items and open the
PDF. It has one page per container, cassette or slide. Containers for the same part repeat its
identifier. Each page shows the full identifier in text and encodes just that identifier in the
barcode. Slide labels show the frozen stain code when recorded, **Unstained** for an unstained
local slide, or **External** for a received slide without a requested local stain. Demonstration
cases or patients add a **DEMO** mark.

You can print and reprint labels during a requisition hold. Once staff reject a part, you can
no longer print labels for its containers, cassettes or slides. Withdrawn blocks and rejected
slides are also ineligible. Rejecting the last remaining part cancels the case and requires
your confirmation. Sign-out freezes the report. You cannot issue new labels or reprints for
a signed or cancelled case.

If the layout includes the patient's name, use **Open PDF with patient name**. You need
**Can view patient information**. When asked to **Confirm it is you**, return to the label page
after confirming and select the items again. Opening a named PDF records an access against the
patient.

In the print dialog, choose actual size (100%). Test the fit with the laboratory's stock and
printer. Code 128 can need wider stock than QR. If the barcode or text cannot fit, the system
refuses the PDF. Each PDF is limited to 200 pages. The roadmap is
[exploring direct printing to cassette and slide printers](roadmap.md#exploring).

When you return to the case, select **Refresh print counts**. **PDFs issued** counts how many
times the system included the item in a PDF. Copies and cancellations in the print dialog leave
this count as it is. Give a **Reprint reason** when an item was already issued, even if the layout
has changed. Leave patient information out of the reason. If a layout, item or count changed
before you opened the PDF, check the refreshed page and select the items again.

The system keeps every issue record, including those for material later rejected or withdrawn.
On an open case, **Print history** shows only the latest 20 issues for the selected label type.
Each entry shows who issued the label, when and with which layout revision.

## Scan labels at the bench

Any staff role can select **Scan** to open a case, part, block or slide the account can read.
Enter the full identifier in **Identifier** and select **Open record** or press Enter. A part
opens at its heading, a block on **Grossing**, and a slide on **Slides**. General lookup works
for historical material too. A block or slide from a cancelled case opens the case page.
Identifying details still require the usual permissions and reveal steps.

Use the full laboratory identifier exactly as printed, including capitals, hyphens and leading
zeros. For example, `S26-000123-A1` is a block, `S26-000123-A1-1` is a slide from that block,
and `S26-000123-A-1` is a slide made directly from part A. Scan the label printed by the
laboratory. Keep the sender's label and patient identifiers out of the field. The separate
**Slide identifier** field on **Staining and checking** also accepts case-local slide codes
such as `A1-1`. Use that field to record an eligible slide as checked.

On **Scan** and station pages that show **Identifier**, select **Use camera** over HTTPS and
allow the browser to use it. Center one complete QR code or Code 128 barcode. The page submits
the first readable identifier automatically. **Stop camera**, Escape or returning to
**Identifier** stops the preview. It also stops when you submit, leave the page or switch apps.
Camera images stay on the device. If the camera is blocked, unavailable or cannot read the
barcode, type the printed identifier or use a scanner that types into the field.

### Verify selected material

Open the station from the case's work page. In **Identifier**, enter or scan one full code,
then select **Verify identifier** or press Enter. At grossing and microtomy, a source match
lets you check its already recorded items. **Check source again** returns to the first step.

| Station and action | Who can use it | What to scan |
| --- | --- | --- |
| Grossing, **Scan at grossing** on a part | Pathologists, pathologists' assistants, laboratory supervisors and administrators | The container's part identifier, then any recorded active cassette from that part. Containers for the same part share its code. |
| Embedding, **Scan at embedding** on a block in Grossing | Histotechnologists, laboratory supervisors and administrators | The selected cassette. The page shows its originating part. |
| Microtomy, **Scan at microtomy** on a block or **Scan preparations** on a part in Slides | Histotechnologists, laboratory supervisors and administrators | The selected cassette, then its recorded slides. For a direct preparation, scan the part, then a slide made directly from it. |
| Staining, **Verify identifier** on a slide in Staining and checking | Histotechnologists, laboratory supervisors and administrators | The selected slide. |
| **Case assembly** from Staining and checking | Histotechnologists, laboratory supervisors and administrators | Each slide listed in the active inventory. |

**Match** shows the verified identifier. A known **Mismatch** shows the **Expected** and
**Scanned** identifiers. Only an expected label can pass. If a code is malformed, unknown or
outside your access, the page says **No record found**. Check the expected label and try again
in the cleared field. If **Work changed** appears, review the current selection before scanning
again.
Withdrawn blocks and rejected slides cannot pass a station check.

To record where you checked an item, choose an active internal place in **Verify at location**
before scanning. A confirmed match shows **Verified at** with the place and your name. The
choice clears after each submission. With the field blank, a match records you as the last staff
handler and keeps the item's location, even if it is Unknown or retired. Check each item
separately. A placement for a part or block applies to that item alone.

If **Work changed** or **Inventory changed** appears, the saved attempt is an observation. This
can happen if the work or the location you chose changed while the form was open. Review the
refreshed work or inventory and choose the location again before scanning.
A location the page never offered is refused before the scan is recorded. If there are no active
internal locations, leave the field blank to verify.

The system records the station, your account, the time, the result and any record it found.
It retains the earlier history and counts a retried submission once. Verification leaves the
histology work and case status unchanged. Signed-out and cancelled cases take no further
station checks, and a signed report stays as issued.

### Count slides for review

Open **Case assembly** on an open case. Check **Expected slides**, then select **Start inventory**
if the case has no current count. The list includes active slides intended for review,
including direct preparations. Slides set aside unstained and rejected slides stay out of
the count. If there are no slides for review, there is no count to start.

Scan each listed slide. The first match records who scanned it and when. **Already scanned**
preserves that attribution and the slide still counts once. The count is shared by staff
working on that case. **Start new inventory** starts everyone from zero and keeps the earlier
history. If **Inventory changed** appears, review the current list, select **Refresh inventory**
and scan all listed slides again. Review the current count before retrying if another person
changed it.

A full count leaves the case status as it was. Check **Outstanding work** for blocks without
slides or pending recuts.

## Record processing runs and embedding

Histotechnologists, laboratory supervisors and administrators use **Processing runs** for cassettes
on cases they can read. Other authorized staff can see each cassette's history under
**Processing and embedding** on its case. The client portal excludes this history.

### Review and start a run

1. Select **New processing run**. Enter the laboratory's **Processor** and **Program** names.
   Keep patient details out of both fields. Choose at least one active cassette on an open
   case under **Expected cassettes**. You can select individual cassettes from several cases.
2. Select **Review run**. Check the names and each full cassette identifier. **Change selection**
   returns to the form so you can revise your choices.
3. Select **Start run** to save the reviewed roster with your name and the start time. The
   roster stays fixed, even when staff add blocks to a case. If the work changes while you review,
   check the refreshed list. Resolve any unavailable cassettes and review again before starting.

### Scan cassettes and end the run

Check **Expected** above the scan field. The form starts on the first eligible missing cassette.
Use **Select for scan** on another eligible row to check that cassette instead. Enter or scan the
full identifier and select **Scan cassette** or press Enter. **Use camera** works as on other
[station pages](#scan-labels-at-the-bench). **Verify at location** starts blank for each scan.
If offered, choose an active internal location before scanning to record where you verified the
cassette. The processor name is a run label. The location comes from the scan's separate choice.

| Result | What you see and what to do |
| --- | --- |
| **Counted** | The first match records who scanned the cassette and when. The scan form advances to the next eligible missing cassette. |
| **Already counted** | A fresh matching repeat appears in **Scan history**. The count still uses the first matching operator and time. |
| **Mismatch** or **No record found** | A recognized mismatch shows the expected and scanned identifiers. Unknown or unavailable identifiers give a fixed message. Check the label and try again in the cleared field. |
| **Work changed** | Review the refreshed row and count, then scan again if the cassette is still eligible. |

Review **Expected cassettes** before selecting **End processing run**. **Missing** means the
cassette has no counted match on this run. **Other processing runs** links to runs that counted
the same cassette, with their dates and open or ended status. A repeat scan in this run appears
with its own count under the cassette's first match.

Confirm **End processing run** on the review page. If someone adds a scan or the cassette's other
counted runs change before you confirm, review the refreshed results and confirm again. A run can end with cassettes still missing,
including when none were counted. Closing a case or withdrawing a block makes that cassette
unavailable for new scans or embedding. Its existing history stays readable and staff can still
end the run. The ended run preserves the roster, scans, missing cassettes and who ended it and when.
Saved rosters, scans, counts, run closures and embedding entries cannot be edited or deleted from
these pages. An incorrect custody location or handler has a separate
[correction action](#record-or-correct-handling).

### Record embedding for a block

Select **Record embedding** on an eligible row of an open run or on an active cassette under
**Processing and embedding** on its open case. From **Slides**, use the block's
**Processing and embedding** link to reach the case panel. Check the full identifier and confirm
**Record embedding**. The saved entry names the staff member and time. A repeated confirmation
shows the original attribution. If the work changes before confirmation, review the refreshed
cassette status before retrying.

A cassette can have an embedding entry with or without a processing run. **Scan at embedding**
verifies identity. **Record embedding** is the separate action that saves the embedding entry.
Cutting and sign-out can proceed without these optional records. A signed report stays as issued.

## Track material custody

Open a case and find **Material custody**. Staff who can read the case see each part, block and
slide with its last recorded location, staff handler, handling time and entry type. Select an
identifier to open **Custody history**. **Recorded events** shows the oldest entries first,
including the recorder, scan result or handling action, and locations as named at the time.
**Unknown** means no location is recorded for the item now. The client portal excludes custody.

| What happened | What the history shows |
| --- | --- |
| General **Scan**, a mismatch, a stale scan or **Already scanned** at assembly, with the material identified | An observation on the item actually scanned. The last handling remains as recorded. |
| A recorded attempt finds no item | The scan result has no material location and appears in no item's history. |
| Successful station match | The last staff handler becomes the person who checked it. The current location updates when the operator confirmed a place. |
| A scan from before custody was introduced | **Location not recorded at this scan**. Existing case and material records start with Unknown until someone records a location. |

A rejected slide or withdrawn block can still be looked up, and its observations and handling
remain readable. Ordinary handling and corrections are available only for active material on open
cases. Use [Send-outs](#track-send-outs-and-returns) for linked dispatches and returns, including on
signed cases. The signed report stays as issued.

### Set up and retire locations

Laboratory supervisors and administrators open **Locations** under **Setup** and select
**New location**. Enter a name, a permanent code and a kind. The laboratory chooses its own
benches, processors, offices, storage and outside places. Edit a place to rename it, retire it by
clearing **Active**, or reactivate it. Each edit requires a reason. If the form is stale, use
**Reload location**, review the current details and make the change again.

A retired place keeps its code and history. It remains the current location of material last
recorded there until handling or a correction changes that fact. Staff can move material from a
retired location and can keep it when correcting only the handler. New moves require an active
destination. A location used in custody keeps its inside or outside classification.

### Record or correct handling

Laboratory supervisors, administrators, pathologists, pathologists' assistants and
histotechnologists can record and correct handling of parts, blocks and slides they can read.
Accessioning and client services staff can do so for parts.

1. In **Custody history**, select **Record handling**, check **Current custody**, and choose an
   active **Destination**. A first placement can start at **Unknown**. If no locations are active,
   a supervisor can add or reactivate one.
2. For a placement or move you handle yourself, leave **Receiving staff member** blank. For an
   internal handover, choose another active staff member. That person becomes the last staff
   handler. A handover at the same place also requires another receiver. For an outside transfer,
   leave the staff picker blank. The entry identifies you as the sender when you send the item out,
   or the receiver when you bring it back.
3. Select **Record handling** to return to **Custody history** with the new entry and current
   details. For an error in the most recent handling, select **Correct handling**. Change the
   location or handler, give a reason without patient details and select **Record correction**.
   The original stays readable. The correction keeps the original handling time and records its
   own author and time.

If **Custody changed** appears, review the current facts and make your choice again before saving.
Custody records where staff last recorded the item. Items' [retain-until
dates](#retention-rules-and-retain-until-dates) are a separate panel on the case, and so is
[archive filing](#file-blocks-and-slides-in-the-archive) once the case is signed out.
[Loans](#lend-blocks-and-slides) are recorded on their own pages. Legal chain of custody
with seals is outside this workflow.

## File blocks and slides in the archive

**Archive** (under Records, read by every staff role) lists the laboratory's archive boxes with
their room, cabinet and drawer and how many blocks and slides each holds. Histotechnologists,
Laboratory supervisors and Administrators add boxes, file items and move boxes.

1. Label the box, then select **New box** and enter the **Box code** printed on the label, the
   **Room**, the **Cabinet** and, if it has one, the **Drawer**. The code never changes once saved.
2. On the box's page, scan each block or slide label into **Identifier**. A scanner that ends with
   Enter files the item at once and leaves the field ready for the next. Only blocks and slides of
   signed-out cases are filed. A case number or part label, a withdrawn block, a rejected slide, an
   item out on a send-out or a loan or returned to a referring laboratory, and an item recorded at a
   location outside the laboratory are refused with the reason.
3. Scanning an item that is filed in another box moves it here; the other box lists it under
   **Left this box**. To take an item out without filing it elsewhere, select **Remove** beside it
   and give a reason, for example filed in error.
4. When a box changes place, select **Move box**, enter its new room, cabinet or drawer and a
   reason. Everything filed in it moves with it, and the box's **History** keeps each move.

To find an item, select **Find in archive** and scan its label, or a case number for every block
and slide of the case. Each row names the box and its position, or **Not filed**. The case page's
**Archive** panel lists the same for each block and slide once the case is signed out. An item sent out
or returned to a referring laboratory after it was filed keeps its box, with **Out on a send-out** or
**Returned to the referring laboratory** beside it. Filing does not change an item's last custody
location, and no filing is ever deleted: an item leaves a box only
by being filed in another or removed with a reason, and the box keeps both. The demonstration starts
with two empty boxes; sign out a case to file its blocks and slides.

## Lend blocks and slides

**Loans and retrievals** (from **Archive**, read by every staff role) lists each request to retrieve
blocks or slides of a case and the loan that answers it, with its status: **Requested**,
**Authorized, nothing sent**, **On loan**, **Overdue**, **Returned** or **Cancelled**. A loan is
overdue from the day after its return date, in the laboratory's time zone, while any item is still
out. Histotechnologists, Laboratory supervisors and Administrators record requests and loans.

1. Select **New request** and enter the full **Case number**, **Requested by** (a person or an
   organization, never a patient's name), **Needed by** and the **Purpose**. A request can wait for the case's sign-out; a
   cancelled case takes none. One request covers one case.
2. On the loan's page, select **Record loan** and enter the **Borrower**, **Return by** and the
   **Written authorization**: who authorized the loan in writing and where that document is kept.
   These details are written once.
3. Scan each block or slide label into **Identifier** as it leaves. Only blocks and slides of the
   loan's case, once it is signed out, are sent; an item of another case, a withdrawn block, a
   rejected slide and an item already out of the laboratory are refused with the reason. So is an
   item that an outstanding [order for further work](#order-and-complete-further-work) needs: the
   block or slide the order names, and the block a named slide was cut from. The refusal gives the
   order's number. Complete or cancel that order first. An item on
   loan stays filed in its box, shows **On loan** there and in the case's **Archive** panel, and
   cannot be filed again or lent twice until it is back.
4. When items come back, select **Record return**, scan each one and choose its **Condition**: **As
   sent**, **Damaged**, **Tissue used up** or **Other**. Anything but As sent needs a note. The item
   returns to the box it is filed in.

An item on loan cannot be sent to another laboratory, returned to the laboratory that sent it or used
for further work: those pages leave it out or show **On loan**, never the borrower. Once its return is
recorded it is available again, whatever its condition.

Until something is sent, **Cancel request** ends a request with a reason. Requests, loans, items
sent and returns are never deleted or changed; the loan's **History** shows who did each step and
when. Requested by, Borrower, Purpose and Written authorization stay on the loan and out of the
change history. An item on loan cannot be removed from its box. The Histotechnologist's dashboard counts **Retrieval requests** and **Overdue
loans**, each opening this list with that status. The demonstration has one request waiting on
DEMO-REQ-003's case; sign the case out to send its blocks and slides.

## Dispose of blocks and slides

**Disposals** (from **Archive**, read by every staff role) lists each disposal with its status:
**Authorized**, **Disposed of** or **Cancelled**. **Due for disposal** lists the cases whose blocks
and slides are past their [retain-until date](#retention-rules-and-retain-until-dates) today, in the
laboratory's time zone, oldest first. An item is due once its case is signed out or cancelled and
its date has passed, unless the case is on a retention hold, the item is a withdrawn block or a
rejected slide, it is on loan or out on a send-out, it was received from a referring laboratory
(owed back until its return, and away after it), an order for further work still needs it, or it is in
a disposal that is not cancelled. An outstanding order needs the block or slide it names and the block a
named slide was cut from; an order completed after sign-out still does until its addendum is signed.
Nothing is stored: retiring or lengthening a rule takes items off the list at once. Residual tissue,
clinical specimens, requisitions and reports are not disposed of here.

1. A holder of **Can authorize disposal** selects **Authorize disposal**, enters the **Method** (for
   example incineration by the clinical waste contractor) and keeps or clears each case offered.
   Every due block and slide of each chosen case is included; one disposal takes up to 100 cases.
   A case with an item recorded at a location outside the laboratory is refused until its return
   is recorded.
2. A Histotechnologist, Laboratory supervisor or Administrator collects each item from the box the
   disposal's page shows, disposes of it by the method, then selects **Record disposal** and gives
   the day it was done: today or earlier, not before the authorization. They are recorded as the
   person who carried it out. Each item is checked again on that day: one placed on a hold, lent,
   out on a send-out, needed by an order placed since, at an outside location or no longer past its date
   stops the record. Items stay free to order from until the disposal is recorded.
3. Once recorded, each item's filing ends with the reason *Disposed of* and the disposal's number,
   and the item shows **Disposed of** on its case's **Archive** panel and in **Find in archive**. It
   cannot be filed or lent again, sent to another laboratory or used for further work. Until then it shows **Authorized for disposal**.

Until it is recorded, a holder of Can authorize disposal can **Cancel disposal** with a reason; its
items can then be authorized again. Disposals and their items are never deleted or changed, and
the items' case records stay. The permission is not given to any account or group when an
installation is upgraded; the laboratory grants it in the admin console. The demonstration's
supervisor holds it. Nothing is due in the demonstration at first, as it signs out no case: sign a
case out and add a retention rule of one day from collection for blocks to see its blocks listed.

## Record bill-to and coverage details

Every staff role sees on a case's page, in the **Bill-to and coverage** panel, whether its
bill-to and coverage details are recorded, and when and by whom they last changed. Billing staff
and administrators also see **Bill to**, **Payer** and any **Secondary payer** there.

1. Billing selects **Record details** (or **Change details**) on any case that is not cancelled,
   signed-out cases included.
2. They choose **Bill to**: Client organization, Patient, Payer or Other, naming the laboratory's
   own option, such as a research study, in **Other bill-to party**.
3. They enter what the requisition gives of the primary and secondary coverage (payer, member and
   group numbers, subscriber and their relationship to the patient, effective dates) and an
   **Authorization reference**, and select **Save details**. Every field is optional; a change to
   recorded details needs a **Reason for change**.

Member numbers, subscribers, their relationship and the authorization reference are patient
information. Only staff who also hold **Can view patient information** see or change them, and
opening the form while any of them holds a value is a reveal: it leaves an access record for the
patient and asks the laboratory's **Confirm it is you** first where it is on. Without the
permission, billing staff see whether each is recorded and can change the other details, and
saving keeps them as they are. Each save is listed in the page's history with who, when and the
reason; the change history never holds the patient-information values.

Billing's dashboard counts **Cases without a bill-to party**: open cases with no bill-to party,
including those with coverage but no party. It opens **Cases** with Status Open and **Bill-to
party** None, a filter every staff role can use. In the demonstration, one case is billed to a
payer (recorded by `demo_admin`) and one to its client organization (by `demo_billing`, which
does not hold Can view patient information).

## Charge lines and their export

**Charge rules** (under Setup) say what the laboratory charges for. A supervisor selects **New
rule**, chooses **Charged for** (Part grossed, Block, Slide, Stain with its stain, Procedure with
its procedure, or Case signed out) and enters the laboratory's own **Code**, **Description**,
**Units** for each item and an optional **Component**, such as technical or professional. What a
rule is charged for never changes; the rest changes with a reason, and a rule is retired by clearing
**Active**. No code ships with the software. Billing staff and supervisors read the rules.

1. Billing opens a case's **Charge lines** from the line count in the case page's **Bill-to and
   coverage** panel and selects **Make lines from rules**. Each active rule gives one line for each
   item it finds: each part with its grossing (dated the day it was grossed), each block the
   laboratory made and did not withdraw, each slide it cut or prepared that was not rejected (dated
   the day it was cut), each slide of the rule's stain that was stained and not rejected (the day it
   was stained), each part obtained by the rule's procedure and not rejected at receipt (the day the
   case was received), or the case once its original report is signed (the day it was signed). A
   line copies the rule's code, description, units and component as they are then. Pressing again
   adds only what is missing, and a voided line is never made again.
2. **Add line** records a charge no rule gives, with its service date and a **Reason for adding**.
3. They check the lines **To review** against the case, select **Void** with a reason for any that
   does not apply, then **Mark N lines reviewed**. The lines are then **Ready**.
4. Under **Charge lines**, **Exports** lists each export. Billing staff who also hold **Can view
   patient information** select **New export**, give the first and last service date, and select
   **Export lines**: every ready line of that period goes into the export once (outside the
   demonstration, never a line of a demonstration case). **Download** gives the export's CSV file:
   each line with its case, client organization, ordering clinician, the patient's details and the
   case's bill-to and coverage details as they are when it is downloaded. Each download is a reveal
   of every case's patient, with an access record, after **Confirm it is you** where the laboratory
   asks for it.

A cancelled case takes no new line, but its lines can still be reviewed or voided. Outside the
demonstration, a demonstration case takes no line at all. An exported line no longer changes:
correct an exported charge in the billing system. The **Charge lines** list, which billing staff and
supervisors open, filters by **State** (To review, Ready, Exported, Voided) and service dates.
Billing's dashboard counts **Charge lines to review** and **Ready lines not exported** under Work,
and under At risk **Signed-out cases without a charge line**: cases signed out before the
laboratory's working day before today (yesterday while the working week is not set) with no line
that is not voided. It opens **Cases** with Status Signed out and **Charge line** None a laboratory
day after sign-out. The demonstration's rules use invented `DEMO-` codes; `demo_billing` has made
lines on two cases and reviewed one case's lines.

## Set up referral laboratories

Staff can open **Referral laboratories** under **Setup** and read each entry's address, linked
location and revision history. Laboratory supervisors and administrators can add and change
entries. The laboratory determines which sites are eligible for referral under its applicable
rules. The register records the laboratory's decision to keep an entry active.

1. In **Setup > Locations**, create an active location of the kind **Outside the laboratory**.
   Each location can have one register entry.
2. Open **Setup > Referral laboratories** and select **New referral laboratory**. Enter the site's
   **Name**, a unique local **Code** and its **Address**. Use free text for the address, including
   the state, province or region where applicable, and the country.
3. In **Outside location**, check the code, name and revision of the place you intend to link.
   Select **Create referral laboratory** to save the active entry and open its details. The
   code and linked place are permanent. Register another site with its own code and location.

Use **Search** to find a laboratory by name, code, address or current location. The **Status**
filter uses the register entry's **Active** or **Retired** status. Check the location message
separately.

| What you see | What to do |
| --- | --- |
| **Location needs review** | Select **Review location**. Compare **Reviewed location** and **Current location**. Give a **Reason for change** and select **Save changes** to record the current revision. This includes a location that was retired and restored, even if its name stayed the same. |
| **Location unavailable** | The location is inactive or internal. If the entry is active, **Retire referral laboratory** records a reason and keeps the last reviewed outside revision. To edit or restore the entry later, first return its location to active outside use. |
| **Referral laboratory or location changed** | Another change made the form out of date. Use **Reload this form**, review the current details and reenter any changes you still need. |

On an available location, use **Edit referral laboratory** to change a name or address, or clear
**Active** to retire the entry. Select **Active** to restore it, reviewing the current location
revision as part of the save. Every change needs a reason. **Revision history** keeps the name,
address, status and reviewed location as recorded at each change, with the author, time and reason.

See [Upgrade for the referral laboratory register](operations.md#upgrade-for-the-referral-laboratory-register)
or [try the register in the demonstration](#try-the-referral-laboratory-register-in-the-demonstration).

## Track send-outs and returns

Open **Send-outs** on the case to see each dispatch and its **Material** count and **Request
status**. The send-out number opens the original destination, the item roster, return attempts
and **Dispatch history**. The count of items still out and the report request status are tracked
separately. Use the count to follow up on outstanding returns. **Report request open** can
appear before and after a receipt. Open **Original reports** under **Report receipt** to see
whether an original is on file, and whether a report [still has to come](#follow-up-on-send-out-reports).
**Send-outs** in the sidebar lists the send-outs of every case.

| Action | Who can do it |
| --- | --- |
| Read **Send-outs**, its item custody links and history | All active laboratory staff who can open the case, including on a cancelled case |
| Record a send-out or return, correct details, cancel the report request or void a mistake | Pathologists, pathologists' assistants, histotechnologists, laboratory supervisors and administrators, subject to the action's conditions |
| Stop waiting for a replacement of a withdrawn original | Laboratory supervisors and administrators |
| Register a destination, review its location revision or set up an internal return location | Laboratory supervisors and administrators |

### Record the dispatch

1. In **Send-outs**, select **New send-out**. Choose an active **Referral laboratory** with an
   active outside location whose current revision the register has reviewed. Check the name,
   address and location under **Referral laboratory choices**. If your destination is missing,
   ask a supervisor to [review it in the register](#set-up-referral-laboratories).
2. Enter **Test as written**, **Date sent**, **Carrier** and **Tracking number**. Use a date from
   receipt through today in the laboratory's time zone. Enter the tracking number as written,
   including any leading zeroes. Leave patient names and identifiers out of fields and reasons.
3. Choose the exact blocks and slides sent. For a large roster, use one full identifier per line.
   The form gives reasons beside unavailable items. Material that is out, on loan or disposed of,
   has a recorded outside location, is withdrawn or rejected, or is committed to conflicting work is
   unavailable. On a signed case an outstanding order for a slide also holds the block it was cut from.
4. Select **Review send-out**. Check **Material to send**, the destination and transport details
   before selecting **Record send-out**. The case gets a numbered dispatch and each selected item
   gets a custody handover. The dispatch keeps the destination name, address and location revision
   you used even if the register changes later.

### Record each return

1. Under **Material sent**, find the item marked **Out** and select **Record return** on its row.
   Choose an active internal location under **Return to**. If none is available, a supervisor or
   administrator adds or restores one under **Setup > Locations**. You can still record a return
   from a retired referral site.
2. Scan or type the exact full **Item identifier**, including capitalization and hyphens, and
   select **Record return**. A match records **Returned** for that item, the internal destination
   and who received it. Each other item remains **Out** until it has its own return.
3. If **Scan did not match** appears, check the expected item and try again. A scan of a different
   item or a value with extra spaces cannot return anything. The page clears the scanned text.
   History keeps the expected item, outcome, staff member and time. The scanned text from a
   mismatch is discarded.

Use **Send-outs** on the case to find items still out, including after a report request was
cancelled. Its detail page reminds you to record each outstanding return. In **Material custody**,
the item shows **Out on a send-out** and the last recorded outside location. After a match the row
shows the return location and handling entry. **Processing and embedding** keeps prior run counts
and embedding history. An out cassette on an open case shows **Out on a send-out** and cannot be
selected for embedding. The action is available again when the returned cassette otherwise qualifies.

General lookup and custody history stay available while an item is out. Record its return from
the send-out before using it for ordinary handling or affected bench work, such as processing,
cutting, station verification, staining, checking, assembly or further work. Some steps use both a
slide and its source block. A returned slide may still have to wait for its block. Other items and
parts can continue when eligible. A part rejection or case cancellation that would strand a return
must wait until the affected material is accounted for.

### Correct, cancel or void a send-out

| Action | When to use it | What the record shows |
| --- | --- | --- |
| **Correct send-out details** | Change the test wording, date sent, carrier or tracking number on an open request. Enter a reason and save the correction. | A new attributed revision. The earlier details, destination and roster are kept. |
| **Cancel report request** | End an open request for a real dispatch before any original has been recorded. Enter a reason. | **Report request cancelled**. Prior dispatch details and custody stay recorded. Continue to record each outstanding return. |
| **Void mistaken send-out** | Correct a dispatch recorded in error, such as a wrong destination or roster. The request must be open, every item still in its original dispatch custody and the receipt history empty. Enter a reason and select **Void send-out**. | **Send-out voided** and linked custody corrections restore each prior active location or show **Unknown**. All earlier entries stay readable. Use a new send-out to record the correct dispatch if needed. |

Once any original has been recorded, cancellation and voiding stay unavailable, even if all
receipts have been withdrawn. **Correct send-out details** remains available on an open request.
Use **Original reports** to correct a receipt or record its withdrawal.

The return and void each resolve the original send entry permanently. **Dispatch history** and
the item custody histories keep the actions with their attribution. A subsequent ordinary
handling entry records any later movement separately.

### Follow up on send-out reports

**Send-outs**, in the sidebar, lists the send-outs of every case you can open. Every staff role can read it.
The ones that wait for a report come first, the earliest date sent at the top. The list shows the send-out
number, destination, test, dates, priority and how many items are still out. It never shows the patient, the
outside report's number or its PDF.

| Report | What it means |
| --- | --- |
| **Waiting** | The request is open and there is no current original. **Original withdrawn** says that the latest original was withdrawn. The days count from **Date sent** as last corrected, also after a withdrawal. |
| **Received** | The latest original was not withdrawn. This stays so when the original needs a review after a patient move, and when the case is cancelled later. |
| **No longer expected** | The request was cancelled, the send-out was voided, the case was cancelled, or someone stopped the wait. |

Returned material does not end the wait for a report.

An administrator sets **Days before a send-out report counts as late** in **Laboratory profile**, with a
reason. It starts unset. A waiting send-out is late when more than that many calendar days have passed since
its date sent, in the laboratory's time zone. With a limit of 7 days, material sent on the 1st is first late
on the 9th. The list then shows **Past limit** beside the days.

1. On the **Accessioning and client services** dashboard, select **Send-out reports past the laboratory's
   limit** under **At risk**. Without a limit, open **Send-outs** and set **Report** to **Waiting**.
2. Open the send-out and ask the other laboratory about its report.
3. Decide whether the client should be told of the delay. Record a call to them in the case's
   [Call log](#record-significant-findings-and-communications).
4. When the report arrives, [receive the original](#receive-original-send-out-reports). This needs **Can view
   patient information**. A received original still needs its [local
   summary](#sign-a-local-send-out-summary).
5. If no report will come, use **Cancel report request**. Accessioning staff cannot cancel: ask a
   supervisor, pathologist, pathologists' assistant or histotechnologist. A cancelled request cannot be
   reopened and takes no later original.

Once an original was recorded, a request can no longer be cancelled. If the latest original was withdrawn and
will not be replaced, a supervisor or administrator can open the send-out, select **Stop waiting** and give a
reason. This does not need **Can view patient information**, and it cannot be undone. The send-out then shows
who stopped the wait, when and why. Nothing else changes: the request stays open, another original can still
be received, and a signed summary still asks for its review. If a later original is withdrawn too, the
send-out waits again.

To try this, see [a late send-out in the demonstration](#try-a-late-send-out-in-the-demonstration) and the
[upgrade notes](operations.md#upgrade-for-send-outs-that-wait-for-a-report).

### When the case changes

Send-out actions are available before and after signing on a case that has not been cancelled.
An outstanding return adds no case-wide sign-out requirement. The usual readiness and signing
rules apply. Dispatches and returns on a signed case leave its report and original casework frozen.

After a case or part correction, a patient move, a new signed report version or a change to the
destination, material or send-out, an open form can show **Send-out review changed**. Select
**Reload this form** and review the current record before trying again. A patient move keeps the
dispatch on the case. Earlier entries keep the patient context at the time of the action.

When staff correct case receipt, review the date on any open send-out and correct it separately
if needed. A correction to a send-out checks its date against the current receipt. Cancelling its
report request keeps the recorded date and any remaining returns can still be recorded.

See [Upgrade for send-outs and returns](operations.md#upgrade-for-send-outs-and-returns) or
[try a partial return in the demonstration](#try-a-send-out-return-in-the-demonstration).

## Receive original send-out reports

In the staff workspace, open the case, then **Send-outs**, the numbered send-out and **Original
reports**. Receipt history shows the latest entry first, with who recorded it, when, and the
performing laboratory names and addresses in the order entered. Each send-out numbers its
receipts separately from the performing laboratory's report number.

| Action | Who can do it within current staff case access |
| --- | --- |
| Read receipt history | All active laboratory staff, including on a cancelled case |
| **Receive original report** or **Review original after patient move** | Accessioning and client services staff, laboratory supervisors and administrators with **Can view patient information** |
| **Reveal report number** or **Download original PDF** | Staff with **Can view patient information**. For a withdrawn receipt, only laboratory supervisors and administrators with that grant |
| **Withdraw original** | Laboratory supervisors and administrators with **Can view patient information** |

### Record the receipt

1. Select **Receive original report** on an open report request. You can receive the report
   before or after signing and while material is still out. If the required locations are missing
   from **Active performing laboratories**, ask a supervisor to
   [review the register](#set-up-referral-laboratories).
2. Enter **Report number** exactly as printed, including leading zeroes and spaces, up to 160
   characters. Select one complete **Original PDF** with a `.pdf` extension. The default file
   limit is 10 MiB. The application checks size and basic PDF structure. Check your copy
   before recording it.
3. Under **Performing laboratory codes**, enter one code per line in the order listed on the
   original. Enter each location once. Check the names and addresses under **Active performing laboratories**.
   The receipt keeps those exact location details even if the register changes later.
4. If prompted, compare the original with the patient now on the case and check the confirmation
   box. Leave **Replacement reason** blank for the first receipt. Select **Receive original
   report** to add the numbered entry. Receipt keeps the report request open for report handling.
   It records a separate history from returns, case signatures and issued PDFs.

On earlier send-outs, **No original reports received** appears until staff record a receipt here.
If the case, signed version, send-out, available laboratories or receipt history changed, select
**Reload this form** and check the current details. After a form error, enter the number again and
reselect the PDF. Keep patient details and the report number out of reasons.

### Open the number or PDF

From the receipt, use **Reveal report number** to see the exact number or **Download original PDF**
to save the original bytes. These are two protected reads with separate access records. If
**Confirm it is you** opens, finish the laboratory's confirmation and choose the action again
when you return to **Original reports**.

The actions and their links are staff-only. The application never sends the number, PDF or
either link to a client. Emergency access gives neither read. The upload name is discarded, and
a download has a generated name such as `attachment-123.pdf`. The application checks the saved
size and checksum before sending the PDF. Each successful read is recorded in the staff capacity
against the patient on the original receipt, even after a patient move.

### Replace, review or withdraw an original

| Situation | What to do |
| --- | --- |
| A corrected PDF or receipt detail arrives | Use **Receive original report** with the corrected information and a **Replacement reason**. This appends a new receipt and keeps the earlier one. The same PDF can correct the report number or set of performing locations. Re-entering the same current active PDF with the same number and set of locations is refused, including when only their order changes. |
| The case moved and history shows **Review needed after patient move** | Use **Review original after patient move** on the latest unwithdrawn original. Open the case to check the patient now on it and download the PDF for comparison. Select the confirmation and give a **Reason** only after comparing them. The review records only your comparison and reason for that patient move. The receipt and its protected reads retain the original patient association. |
| A receipt should be withdrawn | On an open request, select **Withdraw original** on the affected unwithdrawn receipt, including an earlier one, and enter a **Reason**. The history keeps the receipt, unchanged PDF and withdrawal decision. When the latest is withdrawn, there is no current original and earlier receipts do not take its place. |
| The original PDF needs to be restored after withdrawal | If the most recent receipt of those bytes on this send-out was withdrawn, a supervisor or administrator with **Can view patient information** can receive the file again with a replacement reason. This appends a new entry. The withdrawal stays in history. |

Authorized staff can still open superseded originals under the same protected-read rules.
A cancelled case keeps its receipt and access history available to eligible staff and closes
intake, review and withdrawal. Each receipt, review and withdrawal records who acted, when and
which patient was on the case at that action. See [Access review](#review-access-and-sign-findings)
for those changes and the separate protected reads.

See [Upgrade for original send-out reports](operations.md#upgrade-for-original-send-out-reports)
or [open the synthetic original in the demonstration](#try-an-original-send-out-report-in-the-demonstration).

## Sign a local send-out summary

On a signed-out case they can access, an active Pathologist with **Can sign out cases** and
**Can view patient information** can sign one local addendum for each send-out. Receipt and
material returns have their own histories. A return can still be outstanding when the summary
is signed.

1. On the case, open **Send-outs**, the numbered send-out and **Original reports**. Under
   **Send-out summary**, **Awaiting signed report** means the assigned pathologist must
   [issue the first report](#sign-out-a-case-and-issue-the-report) first. With a current eligible
   original and **Awaiting send-out summary**, select **Add addendum** here. The action opens
   the exact report version recorded at receipt, or the first signed report for an original
   received before sign-out. If that version was replaced, it uses the current replacement
   of that version.
2. Check **Supplements**, the numbered **Original report**, **Test as written** and the
   **Performing locations**. Select **Download original PDF** to read the original in another
   tab. If asked, complete **Confirm it is you**, then choose the download again. Enter up to
   10,000 characters in **Send-out summary** in your laboratory's own words. Preserve the
   performing laboratory's results and interpretation as issued, and leave out the outside
   report number, patient names and identifiers.
3. Select **Review addendum**. Check the numbered original, test, full names and addresses in
   their recorded order, local wording and proposed version. Check the copy recipients and any
   [printed call log](#choose-whether-the-call-log-prints). Enter **Your password** and, when
   asked, an **Authenticator or recovery code**, then select **Sign addendum**.
4. On the signed version and its **Download PDF**, find **Test**, each **Performing laboratory**
   with its address, **Local send-out summary** and the addendum signature. **Original reports**
   marks the summary **Issued** and links its signed version. **First summarized in** on a
   receipt identifies the first signed version that used that receipt.

If the original, target, test or other reviewed details change, return to **Original reports**
and review the current action before signing again. A first summary requires the latest original
to be present, verified and available for use. Earlier receipts stay in history. If the patient
changed before sign-out, authorized intake staff may need to
[review the original after the move](#receive-original-send-out-reports).

The outside PDF stays unchanged in protected staff history. Its number and PDF each open
through a separate protected read. Clients with current report access see the laboratory's
signed version, with the local summary, test, performing locations and signature. The original
and its private receipt or withdrawal details stay in the staff workspace. Follow the
laboratory's process for telling the authorized orderer the name and address of each performing
location. Issuing a report, making its PDF available and sending a case-number notice leave
separate records from that conversation.

### Correct a signed send-out summary

A replacement original, a withdrawal or a change to the printed test wording puts the signed
summary in **Review required**. Transport-only corrections leave the existing summary current.
If the signed local wording itself needs a correction, open its current unreplaced version.
Use the same two grants as for the addendum.

1. From **Original reports**, select **Amend report** beside the current version when review is
   required, or use **Amend send-out summary** from the signed version's notice. To correct local
   wording when there is no notice, open that summary's current version and select **Amend
   report**. Check **Replaces** before choosing a **Category**, entering a client-readable
   **Reason** without patient details and selecting **Open amendment**.
2. Check the original offered for correction, the test and all performing names and addresses.
   Read the authorized original PDF when available. If the page says **Original withdrawn**,
   enter a local explanation for report recipients. The private withdrawal reason stays in
   receipt history. Only a supervisor or administrator with **Can view patient information**
   can open the withdrawn number or PDF there. Enter the complete replacement **Send-out
   summary**, select **I reviewed this original and want to use it for the correction.** and select
   **Save changes**.
3. Select **Review amendment** and check **Review send-out correction**, the version you are
   replacing, the reason, copy recipients and any printed call log. Follow the usual
   [amendment signing steps](#open-save-and-sign-the-amendment). A change to the original or
   withdrawal makes a saved selection stale. Check and explicitly select the current original
   or withdrawal, save and review again. If another version replaced your target, follow
   **Replaced by**. A lost patient-information grant prevents further work on a draft that
   includes a send-out selection or needs send-out review.

The signed replacement and its PDF show **Corrected send-out summary** with the replacement
wording, test, locations and **Corrected in**, **Corrected by** and **Corrected at**. A signed
withdrawal explanation also shows **Outside report** as **Withdrawn**. The first local wording
and its signature appear under **Historical addendum**. Later replacements of this same summary
carry the signed correction and its attribution. Other addenda remain separate. Earlier signed
versions and PDFs stay as issued. Follow the usual [copy and delivery steps](#record-a-print-or-fax-delivery)
and [record any amendment contact](#record-who-was-told-about-an-amendment) on the issued version.

See [Try a signed send-out summary in the demonstration](#try-a-signed-send-out-summary-in-the-demonstration)
and [Upgrade for signed send-out summaries](operations.md#upgrade-for-signed-send-out-summaries).

## Record stain runs and controls

Histotechnologists, laboratory supervisors and administrators use **Stain runs** for special
stains, immunohistochemistry, in situ hybridization and other slides whose stain revision requires
a control. Start with eligible slides from open cases in your work scope. Each run uses one
frozen stain revision, even if the current catalog entry has changed. The laboratory sets the
catalog's control requirement and decides how to run and assess its controls.

1. Select **New stain run**. Enter the laboratory's **Stainer** name, choose the **Expected
   slides**, then select **Review run**. Verify each full slide identifier and the stain
   revision. Where asked, say whether the run is fluorescent, then select **Start run**.
2. Select the expected slide and scan or type its full label in **Identifier**. The first
   match counts the slide. A repeat is recorded as **Already counted**. Mismatches and
   unreadable labels leave the count unchanged. To verify a handling location, choose
   **Verify at location** before the scan. The location choice clears between attempts.
3. Select **End stain run** when at least one slide is counted and all counted slides are
   still eligible. Review the counted and unscanned slides. Enter the control slide reference
   and the result for each applicable reaction. For immunohistochemistry and fluorescent runs
   that require a control, record both positive and negative reactions. The choices are
   **Acceptable**, **Unacceptable** and **Missing**. Leave the reference blank only if every
   applicable reaction is **Missing**. When the revision requires no control, the form shows
   **Not required**.
   Keep patient details out of the stainer name, control reference and any reason.
4. Select **Review end of run** and confirm the exact roster and result with **End stain run**.
   The application records staining for any newly stained counted slides. Only counted slides
   receive the result. Unscanned slides stay on the roster as **Unscanned**.

If the roster changes or a slide becomes unavailable, review the current facts before
confirming again. A run with no count or a counted slide that became ineligible can be closed
with **Abandon stain run** and a reason. The roster and scan history are retained, and the
earlier result applies again to slides that remain eligible.

A counted slide waits for its open run to end. An unacceptable or missing required control
keeps the slide out of checking until it is counted in a completed run with an acceptable
result. Open **Control not acceptable** and select **Start new run** to propose the exact
slide for review. Planning the run leaves the slide in the repeat queue. Its first matching
scan on the new run removes it from the repeat queue while checking still waits for the result.
Both runs stay in history, each with the lots it used. In the synthetic demo, **Control not acceptable** lists slide
`A1-2` from requisition `DEMO-REQ-015` with an unacceptable control.

Staff can open **Staining and checking** or **Slides** on a case they can read to see the control
result and earlier recorded runs on each slide. The run number links to the full roster when
your role can open stain runs and you can read every case on that roster. The **Pathologist**
review and diagnosis pages show the slide's control result and the lots used for reference.

### Record and trace reagent and antibody lots

On the run, select **Record lot** for each reagent or antibody it used. Copy the **Material**,
**Manufacturer**, **Lot number** and **Expiry date** from the label. An expiry date earlier than
the day the run started is accepted and marked **Expired before the run**. Lots never decide
whether a run can end or a slide can be checked. The laboratory decides what to do about them.

Use **Correct** or **Remove** on an entry that is wrong and give the reason. The earlier entry
stays in the run's **Lot history**. You can still record, correct or remove a lot after the run
ends. Recording one then needs a reason too.

To find what a lot reached, open **Stain runs > Lots** and search for its number. Each run that
used it has a row. Select the lot number to list every slide counted on those runs, with its case
and control result. Signed-out and cancelled cases are included, and a slide stained again
with the same lot has a row for each run. Runs are matched by material name and lot number,
whatever the capitals, so search by number to find a material entered under another name. A run
whose lots were never recorded cannot be found this way.

In the synthetic demo, lot `DEMO-LOT-DETECT-01` was used on several antibody runs.

## Record stained slides and mark the case ready

**Staining and checking** lists the cases with slides to stain, to check or to cut again, and
those sent back to histology, the highest priority first and then the oldest receipt, with how
many slides wait at each step; it shows no patient. Filter it by priority, priorities ahead of the
default, and what the case waits for (staining, checking, cutting again, or sent back). Open a case to see its **Staining and
checking** page: the slides to stain, the slides to check, and every slide of the case with its
step and who took each step when.

A histotechnologist, laboratory supervisor or administrator can tick slides that came off the
stainer and select **Record stained**. Ending a [stain run](#record-stain-runs-and-controls)
also records staining for counted slides. Tick eligible slides checked against their block and
select **Record checked**. That batch action records the histology checks and leaves custody
as recorded.

Blocked stained slides stay visible under slides to check with the reason. An older unchecked
slide whose frozen stain revision requires a control may have a recorded staining step from
before stain runs were available. To check it, count it on a new run and record an acceptable
control. Existing slide checks and signed reports are kept as recorded.

For a single-slide check, type or scan its label (`S26-000123-A1-2`, or `A1-2` within the case)
into **Slide identifier** and select **Check slide** or press Enter. The page returns ready for
the next slide. A successful check records you as the last staff handler and keeps the item's
location. This field takes keyboard or scanner input. The camera on the
[station verification page](#scan-labels-at-the-bench) verifies identity, with an optional
custody location.

Each staining step is recorded once with who and when. A batch saves all the slides together.
If a slide was recorded meanwhile, was rejected or belongs to another case, the batch is refused,
the page explains the problem and the ticks are kept. An unstained slide is kept in histology: it is
neither stained nor checked and does not hold the case.

**Reject** records what is wrong with a slide (a folded or torn section, the wrong label, a broken
slide) and whether it is to be cut again. A slide to cut again holds the case, and its block
returns to **Microtomy** marked **Slide to cut again**. **Cut again** records one new slide from the
same block (or part) in its place, numbered next (`A1-3` in place of `A1-1`), as a recut with the
rejected slide's stain offered. Choose not to cut it again when the block is exhausted, and say so
in the reason. If the control result changes while you have the rejection form open, review
the current result before confirming the rejection again.

On the Grossing and Slides workflow, the case becomes **Ready for review** when every part is
grossed, every block has a slide, every slide but an unstained one is checked or rejected, and
every slide rejected to be cut again has
been cut again, with no outstanding [further-work orders](#order-and-complete-further-work).
Nobody sets the status: it leaves the histology queues by itself. A pathologist, a
pathologists' assistant or a supervisor can **Send back to histology** a case that is ready, with a
reason; it stays in histology, whatever its slides, until a histotechnologist or a supervisor
selects **Mark ready again**, which is refused while its slides are incomplete.

Write no patient name or identifier in a reason: it is kept as written in the history.

## Record gynecologic history and slides

New cases accessioned with any **Gynecologic cytology** case type use this route, including
laboratory-defined types. Earlier cases of the same kind keep their existing workflow,
material, history and reports.

1. In **Accession**, record the requisition answers as supplied under **Gynecologic history**.
   Enter the last menstrual period, prior abnormal reports, prior treatment, prior biopsy and
   any requested adjunct tests. Leave missing answers blank. A supplied negative stays as
   entered. **Requested adjunct tests** records text from the requisition. Orders are separate.
   Use **Add history field** for other questions supplied by the laboratory.
2. Set **Preparation** for each part to **Conventional** or **Liquid-based**. The part's
   **Site** supplies its source. On the case, **Gynecologic history** shows the current entry
   and preparation by part. Supervisors, accessioning and client services staff, and
   administrators can correct the history of an open case, including one on requisition hold.
   A correction needs a reason and preserves the earlier answers, preparation choices, recorder
   and time. A part with slides keeps its preparation. Rejected parts retain their prior history.
3. As a cytotechnologist or administrator, open **Slides** from the case and select **Record
   slide** for a remaining part with a recorded preparation. Review the part, source, preparation
   and next slide identifier, then choose a **Stain revision**. The slide gets the next direct
   slide number for the part, such as `A-1`. Staff with the relevant bench roles can print
   labels, record staining and checking, and reject or replace slides through the usual actions.
   Replacements keep the part's preparation. Required stain controls still apply.

The case is **In histology** while a remaining part has an active slide, including after
checking. If there are no more active slides and the case remains open, it returns to
**Accessioned**. Assignment remains available. This route skips routine grossing and blocks.
The case uses its own [screening and release](#record-and-release-gynecologic-screening)
actions after the slides are checked.

Authorized staff can read the gynecologic history, including on a closed case. Reads leave
access records. Access review retains the patient context at the read or change, including
after a patient move or merge. Keep patient names and identifiers out of the narrative fields
and correction reasons. The text stays in staff case history and the audit record.

## Record and release gynecologic screening

Use **Gynecologic screening** from a case on the gynecologic workflow. Cases that already used
this workflow at upgrade can be screened here. Older cases accessioned before the gynecologic
workflow keep their original material, history and route to signing.

### Set up choices and release authority

In **Reference data** > **Gynecologic choices**, laboratory supervisors and administrators
maintain **Adequacy** and **Interpretation**. Enter the laboratory's own codes and printable
wording. Mark **Negative** only for categories the laboratory classifies as negative and
**Allow cytotechnologist release** only for eligible negative categories. Both lists start empty.
Each edit needs a reason and keeps the previous revision. Retired choices remain in history.
Mark **High-grade or malignant** only for an interpretation the laboratory classifies that
way. The choice must have **Negative** and **Allow cytotechnologist release** cleared. See
[correlation and look-back](#correlate-gynecologic-findings-and-review-prior-cases) for how
issued reports use the classification. For **Unsatisfactory**, choose **Yes**, **No** or
**Unclassified** on an interpretation. **Yes** requires **Negative**, **Allow
cytotechnologist release** and **High-grade or malignant** to be cleared. Leave adequacy
choices unclassified. This setting applies to the whole case and part adequacy remains a
separate finding. [Review annual cytology statistics](#review-annual-cytology-statistics).

From the same page, open **Cytotechnologist release authority**. Select an active staff member
who directly holds the Cytotechnologist role and record a grant with a reason. A withdrawal also
needs a reason and remains available after the person loses that role. Personal authority
starts empty. To set up confirmation, give the explicit **Can sign out cases** and
**Can supervise cytology** capabilities to the appropriate direct Pathologists. The laboratory
decides who is qualified and which route its policies permit.

### Find gynecologic screening work

| Where to start | What opens |
| --- | --- |
| **Cytotechnologist** > **Work** > **Gynecologic cases to screen** | **Screening** > **Gynecologic** lists each open case on this workflow without current screening, including cases with blockers. The oldest wait starts at receipt. Cytotechnologists and administrators can use the queue. |
| **Pathologist** > **Cytology supervision** > **Gynecologic cases to confirm** | **Screening** > **Awaiting confirmation** lists each open case with current screening that requires confirmation. It includes cases needing assignment or reassignment. The oldest wait starts at the current screening time. The direct Pathologist role and both signing and supervision capabilities are required. |
| **Screening** > **My pending releases** | A direct Cytotechnologist's own current screenings eligible for unsigned direct release. This queue is available from Screening. |

The two dashboard figures each count cases once. Their priority counts open the matching queue
filtered ahead of the laboratory's default priority. Queues show case numbers, priorities and
times. **Non-gynecologic** remains the default for staff who can screen. Staff whose only queue
is **Awaiting confirmation** open it directly.

### Record or correct screening

1. Open the case from **Screening** and check **Current parts and slides**. Every remaining
   part needs a source, recorded preparation and matching direct slide. All active slides must
   be checked, with replacements complete, material returned and holds resolved. Rejected
   parts keep their recorded disposition. Private requisition answers remain optional.
2. Select **Record screening**. Choose one active **Interpretation** for the whole case and
   one **Adequacy** for each remaining part. Saving records the checked slides, chosen
   revisions, screener and time. When the laboratory has activated
   [workload limits](#record-and-review-screening-workload), the slides must fit your allowance.
3. While an entry still covers the case, its author can **Correct screening** or **Void
   screening** with a reason. Another eligible screener uses **Record new screening** with a
   reason. **Screening history** retains the earlier entries and who recorded them.
4. A retired, reworded or reclassified choice can make an entry stop covering the case, as
   can a patient move or merge, a history correction, a relevant part or slide change, or a
   hold. If coverage is lost, resolve any blockers and select **Record new screening**,
   including when you were the author. Check your current workload allowance, select the
   current choices or their replacements and give a reason. The new examination counts
   toward your workload. Recheck any affected rescreen result or decision and reopen the
   report preview before signing. Reports already signed keep their issued outcomes.

### Review and sign the gynecologic report

The current screening shows whether it awaits release by the screener, confirmation by
another pathologist or completion of [rescreening](#rescreen-negative-gynecologic-cases).
Saving screening leaves the case open. The case remains at its
material-based stage until signing or other casework changes the stage.

| Signing action | Who can sign |
| --- | --- |
| **Sign and release** | The author of the current screening, with direct Cytotechnologist membership and current personal release authority. The interpretation must still qualify as explicitly negative and releasable. Pathologist assignment and **Can sign out cases** are unnecessary on this route. |
| **Confirm and sign** | An assigned direct Pathologist other than the current primary screener, with **Can sign out cases** and **Can supervise cytology**. Use **Take this case** for unassigned work or take over an assigned case with a reason before reviewing. |

Both signing actions require any rescreening hold to be cleared first. A supervisory decision
on a changed category sends the case for confirmation even when the decision retains the
primary interpretation. Changes to the category's release setting or the screener's eligibility can send the case for
confirmation. If a call log will print and the screener cannot read it, the case also goes for
confirmation. A later permission expansion alone cannot turn a restricted interpretation
recorded at screening into a direct release.

Open **Review gynecologic report**. Check the report, printed call log if present and
copy recipients. The preview masks the patient's name and identifier value, and shows age
at collection as a range when recorded. Enter your password and, if your account has an
authenticator, an authenticator or recovery code. Sign using the action offered. If the
reviewed facts change, reopen the preview before signing. Holds, outstanding work and
incomplete material or report details can prevent issue.

Signing issues the original and closes the case. The report keeps the interpretation, part
adequacy, preparations and reviewed slides, and prints the screener and original signer
with their dates and times. Staff need **Can view patient information** to read the issued
content or download its PDF. Eligible client accounts can download it under the order or
current Portal copy's organization and site scope. Report-ready notices identify the case by
number. Private requisition answers and screening reasons stay in staff history. Keep patient
names and identifiers out of reasons and narrative fields. Case reads leave access records,
and access review retains the patient context at the time of each action.

To change an issued interpretation or adequacy, use **Gynecologic findings** in an
[amendment](#amend-a-signed-report). The direct Pathologist needs both signing and supervision
capabilities. Choose the applicable laboratory revisions and give a reason. The signed
amendment attributes the correction and keeps the original screening and issue attribution.
Earlier signed versions and their PDFs remain as issued.

## Rescreen negative gynecologic cases

### Set the selection percentage

An administrator opens **Setup > Rescreening policy** and saves a whole-number **Random
selection percentage** from 10 through 100 with a **Reason**. The laboratory supplies the
percentage and determines who may mark higher risk, perform independent review and make
supervisory decisions. A new or upgraded installation starts without a policy or new grants.

Before the first save, any open gynecologic workflow case with a recorded negative
interpretation waits for setup before either signing route can proceed. The first save
selects all those cases for rescreening, even if an earlier negative was corrected or voided.
A case with missing coverage needs current screening before it can be rescreened. Cases with
no negative screening history proceed under their existing checks. Prior signed versions
and cases on the earlier accession route keep their recorded history.

### Follow selection and higher-risk marks

After setup, each case joins one drawing group on its first negative screening, across
screeners and laboratory sites. A group closes at ten cases, after one elapsed hour when
**Draw rescreens** runs, or when the percentage changes. The previous percentage applies to
any group already open. A screener, rescreener or supervisor with access to a case awaiting a
draw can use **Gynecologic rescreening > Draw now** to close the whole group early. Review the
displayed deadline before confirming. Release waits while the draw is pending, including
during a job delay.

The draw rounds the percentage up to a whole case and also selects cases marked higher risk.
When the two selections overlap, the draw adds available unmarked cases in the same random
order. At 10 percent, a full group with two marked cases and eight unmarked cases selects
three cases. A group of one always selects its case. This applies to groups of first
negatives. The proportion among final reports can differ, since cases can be corrected,
cancelled or held after selection.

Use **Mark higher risk** when recording or correcting primary screening where offered. The
current primary author can also mark a case with a recorded negative later by giving a
reason. The mark survives subsequent screening changes and adds a hold even after an
unselected outcome. A late mark on a random winner can add an available unselected case from
the same group. If none is still open and eligible, the selection record retains that
outcome. A later update leaves earlier selection and review records in history.

### Find and record rescreens and decisions

| Where to start | Who can act and what opens |
| --- | --- |
| **Work > Screening > Negative cases to rescreen** | Staff with **Can rescreen gynecologic cytology** open **Rescreening > Waiting**. It counts eligible open cases awaiting review, excluding cases where the reader recorded the first negative or the current screening. Age starts at selection. |
| **Work > Cytology supervision > Rescreens that changed the category** | Staff with **Can supervise cytology** open **Rescreening > Changed**. It counts open cases awaiting a decision, including a prior unresolved change after a new matching rescreen. Age starts at the current rescreen. |

Both lists open **Gynecologic rescreening** from the displayed case number. They show case
number, priority and the relevant time. The ahead count opens the same queue filtered to
priorities ahead of the laboratory default. Staff with only the rescreening capability can
use **Waiting**, the case's scoped review and their own workload. Primary screening, the
general draft, patient identity and signing each require their existing authority.

1. Open **Gynecologic rescreening** from **Waiting** and review the **Current primary
   screening** and its checked slides. Select **Record rescreen**, choose an **Interpretation**
   and save. A later examination requires a **Reason**. The new examination counts its slides
   against [your workload](#record-and-review-screening-workload).
2. If you recorded the current rescreen, you can **Correct rescreen** or **Void rescreen**
   with a reason. A correction requires a different active interpretation. Both actions
   preserve the original record and its counted work. A void, replacement primary screening
   or loss of coverage can require a new independent review.
3. From **Changed**, select **Record decision**. Choose the current primary or rescreen
   interpretation and give a **Reason**. If a new review agrees after an unresolved change,
   explicitly acknowledge that result. Use **Correct decision** to change the decision for
   the same rescreen when there is another option. Give a reason.
4. Once the case is clear, select **Review gynecologic report** on **Gynecologic screening**.
   From the assigned case's review page, open **Gynecologic screening** first. A matching
   rescreen without an unresolved change keeps the existing release route. Any discrepancy
   decision requires **Confirm and sign** by an assigned direct Pathologist who is someone
   other than the current primary screener and holds both signing and supervision capabilities.
   An eligible signer can also record the decision.
   The issued interpretation and diagnoses use the selected wording. The original screener
   and signer remain attributed. The selection, risk mark, alternate interpretation and
   decision reasons stay in staff history.

**Rescreen history** and **Decision history** retain entries, recorders, times and reasons.
Opening the protected review leaves a case access record. Keep patient names and identifiers
out of reasons. The [upgrade guide](operations.md#upgrade-for-rescreening) covers scheduled
draws, preservation and reversal.

## Correlate gynecologic findings and review prior cases

Review starts when a gynecologic report is issued with an interpretation the laboratory
marked **High-grade or malignant** in **Reference data > Gynecologic choices**. The
classification follows the interpretation that appears in the issued report, including
one selected after rescreening. Reordering the choices leaves their classification intact.
The issued finding keeps the classification in effect when it was issued, even if the
laboratory later changes the choice. An issued amendment that changes the interpretation
uses the classification recorded for that change. Reports issued without the mark stay
unmarked after the upgrade or a later catalog edit.

| Review type | Cases the application offers |
| --- | --- |
| **Histology** | Signed local surgical pathology cases for the same patient, including cases signed before or after the gynecologic finding. Reviewers decide if the findings are associated. Consultations, outside reports and referral summaries are outside this list. There is no histology date limit. |
| **Five-year review** | Other signed gynecologic workflow cases for the same patient with a current issued **Negative** interpretation. Earlier structured negatives, including those signed before rescreening was available, can qualify. Older reports without a structured interpretation need separate review under the laboratory's process. |

For a five-year review, use the prior case's receipt time at original issue, including any
correction before signing. The lower bound is the start of the laboratory date five calendar
years before the opening finding was signed, inclusive. If that date would be 29 February
in a year without it, the bound is the start of 28 February. The prior receipt must be
strictly earlier than the signature that opened review. A qualifying case received in time
can appear after a later signature. A later signature alone cannot bring an older receipt
into the window.

The application compares case pairs and covers the parts of each case together. It finds
same-patient cases in this deployment, including linked patient records after a merge and
cases from different ordering sites. It excludes unsigned or cancelled candidates. The
laboratory decides which findings are associated and what material is available, including
specimens, reports or clinical information held in storage or elsewhere.
For reports signed before this feature, the application uses the case type's surgical or
consultation kind at upgrade. See [the upgrade checks](operations.md#upgrade-for-correlation-and-look-back).

### Find correlations and look-back reviews

Open **Records > Correlations and look-back reviews** with a current explicit **Can supervise
cytology** grant. Review pairs, decisions and their history require case access on both
sides. Case assignment, emergency access and signing authority alone give no access to
the queue. The **Open** tab shows one row per pending pair. **All** also shows current
findings with zero eligible comparisons and earlier findings with accessible review history.
In **All**, use **Status** and **Finding version** to tell findings for the same case
apart. Open a case number to see **Histology correlations**, **Five-year reviews** and
**Earlier comparisons**. In **Earlier comparisons**, **Finding version** identifies the
comparison case's report. When the local histology list is empty, there is no histology
outcome or pending histology pair.

On the dashboard, **Work > Cytology supervision > Correlations and look-back reviews open**
counts each pending pair once. The wait starts when the finding that prompted review was
signed, even if the comparison case became available later. The ahead count shows the
**Open** queue filtered to cases that opened review with priorities ahead of the laboratory
default. A pair counts as demonstration work if either case is marked as such.

The queues show case numbers, timing, priority and review type or status. On a pair, the
case number links to the protected case. Staff use **Can view patient information** and any
required confirmation for the ordinary identity reveal and to read signed report content.
Protected reads leave access records. Staff with **Can review access records** can find
one entry per change in **Access review**, with both case references and the patient
context at the time, including after a merge. Private decisions, causes and correction
reasons stay in protected history and out of the general audit payload, queues, notices
and client portal. Keep names and identifiers out of reasons and notes.

### Record or correct a comparison

1. Open an eligible pair and check its case and report numbers. **Finding version** identifies
   the report that supplied the finding. **Current shared version** identifies the latest
   original or amendment. When these are the same, the page shows **Finding and shared
   version**. A newer issue such as an addendum appears as **Latest issue**. Select
   **Record review** and check the **Shared report versions** the form will record.
2. Choose **Agreement**, **Minor discrepancy** or **Major discrepancy**. A discrepancy
   requires a cause and a separate **Affects current care** decision. Agreement accepts an
   optional note. For unrelated histology, choose **Not associated** and give a reason. This
   disposition closes the pair without treating it as an agreement or discrepancy.
3. To record **Yes** for **Affects current care**, a staff member with the direct
   Pathologist role and both **Can sign out cases** and **Can supervise cytology** opens or
   resumes the amendment as part of saving the review. A supervisor without signing
   authority leaves that action for an authorized pathologist. In a five-year review the
   target is the prior case's current shared report.
   For histology, choose the **Affected report** from the available reports. For a new
   draft, select an active **Amendment category** and enter a separate **Client-visible
   amendment reason**.
   To resume your own draft for that report, select **Resume my existing draft unchanged**
   and leave the category and client-visible reason empty if shown. If the draft's
   category has changed or been retired, update it in **Worklist > Amendments** before
   linking the draft. If **No active categories** appears, ask a laboratory supervisor
   or administrator to
   [set up a category](#set-amendment-categories-for-your-laboratory), then reopen the action.
   You can still save decisions that need no amendment.
4. Saving takes the pair out of **Open**. An opened or resumed draft takes its owner to the
   regular editor. Use **Continue amendment for** the listed report in **Amendment drafts**
   to return to your own linked draft while it is available, or open it from **Worklist >
   Amendments**. Some send-out reviews need **Can view patient information** before the
   report can be amended. A draft with a saved identification correction or send-out
   selection also requires that grant. An existing draft stays saved if your access
   changes. If **Amendment unavailable** appears, ask an authorized reviewer to record
   any decision that needs that amendment. Follow
   [the amended report workflow](#amend-a-signed-report) to review and sign it. The software
   does not issue a report or email a physician when the review is saved. Follow the on-page
   reminder to notify the physician and record the communication under the laboratory's
   process. The laboratory remains responsible for notification. The
   [ordering-client contact record](#record-who-was-told-about-an-amendment) is a separate action.
5. Use **Correct review** on a current pair to change a decision with a reason. **Review
   history** preserves the earlier decision, version references, author and time. A correction
   leaves linked drafts and issued reports in place. The history distinguishes a report
   issued from the linked draft from a separate replacement.

A later signature or a merge can add comparisons. An issued amendment with a newly recorded
**High-grade or malignant** interpretation opens a new set of comparisons and starts its
clock. A change to an unmarked interpretation retires the earlier pairs. An issued histology
amendment that changes a shared diagnosis or comment opens a fresh comparison. Addenda and
amendments that leave the relevant finding unchanged preserve the original comparison and
clock. If the evidence changes while the form is open, select **Return to review**, check
the updated evidence and reopen the action. If the pair is unavailable, use **Return to
open reviews** or check **Open** when sent back to the queue. Unsaved typing from an
out-of-date submission is cleared. Earlier recorded comparisons remain readable within
scope even when the pair has retired.

See [Upgrade for correlation and look-back](operations.md#upgrade-for-correlation-and-look-back)
and [the synthetic demonstration](#try-correlation-and-look-back-in-the-demonstration).

## Review annual cytology statistics

Active staff with **Can supervise cytology** open **Records > Annual cytology statistics**
at `/cytology/statistics/`. Supervisors and administrators need the grant too.
Choose a four-digit laboratory year and select **Show year**.
The current year opens by default. If the year is unavailable in the laboratory's time zone,
choose another year. Read the time zone, start, exclusive end and calculation time.
A full year ends at the next local January 1. A **Year to date** reading ends at the
calculation time. Both views exclude cancelled cases and include demonstration records only
in a sealed demonstration, where they carry the **Demonstration** mark.

| Measure | What the count covers |
| --- | --- |
| **Cases examined** | Distinct cases in the year the examinations were recorded. Includes primary screens, independent rescreens, unsigned work and readings later corrected or voided. Corrections and voids add no examination. A new examination in a later year contributes to that year's activity. |
| **Specimens by case type** | Each accessioned part once in the year of its first primary screening. Each primary screener who examined that part in that year gets credit once. The laboratory's case type code and workflow stand in for specimen type. Multiple preparations or slides and independent rescreens add no specimens. |
| **Cases first reported** and **Reported cases by category** | Each eligible case in the year of its first signed report. Gynecologic outcomes go to the primary screener linked to release. Non-gynecologic outcomes go to each contributing screener whose current preparation screening was used at issue. Gynecologic categories use the code and wording frozen at issue or in the latest signed interpretation correction. Non-gynecologic cases appear as **No structured category**. |
| **Negative**, **Unsatisfactory** and **Unsatisfactory status unknown** | Subtotals of first reports. An unsatisfactory case needs an explicit **Yes** on the issued interpretation. Unclassified interpretations and non-gynecologic cases count as unknown. Earlier settings, report text and part adequacy supply no inferred mark. |
| **Flagged cases with histology**, **Pending association** and **Discrepant cases** | For a current flagged gynecologic finding, signed local histology counts as associated after a current agreement or discrepancy review. A case is pending if it has an unreviewed candidate and no confirmed association. Unrelated or retired pairs and five-year reviews are excluded. One current minor or major discrepancy is enough to count the case once. |
| **Changed from negative** | At first issue, the primary interpretation was explicitly negative and a supervisory decision accepted the independent result in a different, non-negative category. A pending decision, a retained primary or a different negative category adds no case. Later amendments leave this measure tied to the release decision. |
| **Earlier reports without screening records** | A separate laboratory count for first reports on earlier cytology cases outside the structured workflows. It has no screener or inferred category. |

Compare each screener with the laboratory count on the same row. A case or part can count
for more than one person. For example, two screeners each examining the same case count
one each, and the laboratory still counts one. The laboratory value repeats on comparison
rows. Past authors stay in the counts. The page and CSV add usernames where names would
otherwise be ambiguous. A zero means no matching records and a dash marks a laboratory-only
row. Activity and first-report counts use different dates. The original issue, latest signed
interpretation and accepted rescreen may each come from a different time.

**Download CSV** uses the same year at `/cytology/statistics/download/?year=YYYY`. The request
checks access again and calculates a fresh reading. Refresh or download after an intervening
signature, review correction, merge or access change to use the current data. Selecting an
earlier year fixes the date range and still uses the current signed corrections and reviews.
Keep the calculation time with any copy used for a review. The year alone cannot reproduce
that copy.

The UTF-8 CSV uses quoted cells. It adds `Text ` (including the space) before
spreadsheet-sensitive text and before text that already starts with `Text `. For example,
`@Example` exports as `Text @Example` and `Text @Example` exports as `Text Text @Example`.
Preserve the added prefix when opening the file in a spreadsheet. The page shows the
original labels. Handle exported staff names and laboratory counts under the laboratory's
own file handling rules.

Use these counts to compare recorded work within the available coverage. Check gaps against
the laboratory's own records before drawing conclusions. See the [roadmap basis and
measure boundaries](roadmap.md#annual-cytology-statistics), the
[upgrade](operations.md#upgrade-for-annual-cytology-statistics) and the
[synthetic exercise](#try-annual-cytology-statistics-in-the-demonstration).

## Record and review non-gynecologic cytology

New cases accessioned with any **Non-gynecologic cytology** case type enter the Cytology
workflow. Earlier cases of the same kind follow their original Grossing and Slides workflow.
Those cases show a notice and keep their prior material, history and any signed reports.

In **Cases**, open the case and select **Cytology**. Cytotechnologists and administrators can
record work. Pathologists, pathologists' assistants and laboratory supervisors can review it.
The case opens before any preparation is recorded. Cancelled cases offer **Cytology history**
to the same readers. Closed cases retain their entries for review.

| On Cytology | What to record or review |
| --- | --- |
| **Parts** | Open the part letter. **Source** comes from accession. An authorized accessioning editor can correct it with a reason. Select **Record part details** or **Correct part details** to record **Volume (mL)** and **Adequacy**. Volume is optional. Enter a nonnegative decimal, with up to 12 digits before the decimal point and six after it. The application keeps the entered precision, including trailing zeroes. Blank means unknown. Enter the laboratory's adequacy wording before screening. A first entry needs a value. Changes preserve the earlier entry and require a reason. |
| **Record direct preparation** | Choose **Smear**, **Cytospin** or **Liquid-based preparation** under **Preparation type** and choose a current **Stain revision**. A direct slide is one preparation and gets the next part slide number, such as `A-1`. Existing bench slide actions keep their usual permissions. |
| **Record cell block** | Fill in **What the block holds**. The block gets the next block number, such as `A1`. Bench staff record and check its slides separately as `A1-1`, `A1-2` and so on. A block recorded in Grossing also counts as a preparation. |
| **Preparations** | Open the direct slide or cell block code to see its current checked slides, screening status and history. Follow **Slides** or **Staining and checking** when more bench work is needed. Use **Send-outs** to see material still away. |

These cases stay out of the routine grossing and fixative queues. When grossing is needed,
open **Grossing** from the case. The [usual grossing roles](#gross-description-and-blocks-submitted)
apply. An existing gross-only submission must be corrected before adding a cell block. Rejected parts take no new work. A requisition hold stops affected grossing and block
work and prevents sign-out. Screening can continue on otherwise eligible preparations.

### Find cases that need screening

On the **Cytotechnologist** dashboard, select **Non-gynecologic cases to screen** under **Work**.
The count opens **Screening**, also available in the menu to cytotechnologists and administrators.
The oldest wait starts at receipt. Open **Queue definitions** to see what the figure counts and
follow the ahead count to open the queue filtered to **Ahead of the default priority**.

An open case appears once when it has at least one active direct preparation or cell block
without current screening. Both preparations ready to screen and blocked ones count. Open the
case number to see the preparations and blockers in **Cytology**. Cases with no active
preparation, cases accessioned before the Cytology cutover and signed-out or cancelled cases
stay off the queue. The queue recalculates when you open or reload it. A case leaves the queue when every
active preparation has current screening. New material, a void or a change to the reviewed
material or part details can bring it back.

The initial order is laboratory priority, then oldest receipt first within a priority.
Use **Search** for all or part of the case number, or filter by **Priority** and **Priority order**.
On a phone, open **Filter and sort** to reach those controls. This list shows the case number,
priority and receipt time in the laboratory's time zone. Demonstration records are marked.

### Record screening against checked material

A direct slide must be checked. A cell block needs at least one checked, reportable slide and
no outstanding slide work, including requested replacements. Usual stain control checks apply.
Rejected slides, withdrawn blocks and slides set aside unstained are excluded from current screening
coverage. Use the usual reasoned withdrawal for an unused block or rejection and replacement for
a slide. Earlier materials keep their numbers and history. A slide of a different kind needs a new
preparation record.

Select **Record screening** on an eligible preparation. Check its part source, current part details
and checked slides. Fill in **Screening notes** if needed. Select **I reviewed the checked slides
listed above**, then **Record screening**. The entry records your name, time,
part facts and slides as reviewed. **Correct screening notes** and **Void screening** are
available to the author of the current entry when eligible and require a reason. Before voiding,
check the entry number and notes under **Screening to void**. A void makes the preparation pending.
Another screener records their own work under their own name. Every new entry after an earlier
screening requires a reason, and earlier entries stay under **Screening history**.

Once the laboratory activates [workload limits](#record-and-review-screening-workload), new
screening needs a personal limit and today's hours. Every checked slide captured on the
preparation counts toward the allowance.

A change to the source, part details, patient link or preparation roster can make screening out
of date. Review the current facts and record fresh screening when offered. Material away can
block an entry until it returns. When a form reports changed work, reopen the action and review
the current record before entering your changes again. Private screening notes and reasons stay
in staff history. Keep patient names and identifiers out of narrative fields. Cytology reads
leave access records. Access review keeps the patient context of each recorded action,
including entries made before a patient move or merge.

### Review and issue the cytology report

The case enters **In histology** when its first active preparation is recorded. To reach
**Ready for review**, each remaining part needs an active preparation, physical work and replacements
must be complete and every active preparation needs current screening. After **Send back to
histology**, authorized bench staff select **Mark ready again** when physical work is complete.
Any outstanding screening still needs to be recorded before the case becomes ready for review.

The assigned staff member must hold the Pathologist role directly and have **Can sign out
cases** to add, change or remove a diagnosis or sign out. In **Pathologist**, check **Cytology
screening** while reviewing or drafting the diagnosis. When facts or assignment change while a
draft form is open, reopen it and review current work. Screening access gives no diagnosis
draft access. The laboratory chooses who carries out and reviews screening.

On **Sign out**, compare **Cytology screening** with the **Cytology preparations** in the report
preview and check the recipients before confirming. Signing records your review of the listed
preparations. The signed report and PDF show the part source and adequacy, preparation codes and
kinds, checked reportable slide codes for cell blocks, and the signer, time and version under
**Original review**. Gross descriptions appear as recorded where present. Structured volume,
private screening notes, screening reasons, screening history and cell block notes stay with
staff. Ordinary report access and [case-number-only notices](#report-ready-notices) apply.

To correct printed adequacy, [amend the signed report](#amend-a-signed-report). Under **Cytology
adequacy**, enter the complete corrected wording for the affected part. The new issue shows the
correction with its own attribution and retains **Original review**. Earlier signed versions and
their PDFs remain available within the reader's grant.

## Record and review screening workload

**My workload** covers new primary screening on both cytology workflows and new gynecologic
rescreens in this deployment. Work recorded elsewhere stays with the laboratory to reconcile. Daily declarations
give a total for a laboratory date. They cannot establish how many hours fell inside an
arbitrary 24-hour span.

### Activate the laboratory policy

Before a policy is saved, recording new screening continues under the ordinary screening
checks and shows **Workload limits not set**. **My workload** already counts recorded slides
and lets screeners enter hours. A new or upgraded laboratory supplies its own values.

An administrator opens **Setup > Workload policy** and enters a positive whole-slide
**Laboratory maximum** and a positive **Reassessment period** in calendar months. The first save
activates the new screening checks immediately. Prior screening in the preceding 24 elapsed
hours counts from that point. An eligible supervisor can then assess personal limits. Every new
screening or rescreen needs a personal limit and the recorder's hours for the current laboratory date.
Missing hours on earlier dates remain available to enter. The new workload checks apply to new
screening. Corrections, voids and signing use their existing rules.

Later policy changes require a reason. A lower maximum applies as soon as it is saved, even if
an earlier assessment is higher. After activation, the policy requires both values on each save.
See [Upgrade for screening workload](operations.md#upgrade-for-screening-workload) for the
deployment time zone and reversal limits.

### Assess and review personal limits

Staff with **Can supervise cytology** open **Records > Workload limits**. Choose **Record
assessment** or **Update assessment** for an active screener or rescreener, including eligible administrators.
Enter a positive whole-slide **Personal limit** up to the laboratory maximum and an
**Assessment date** through today. The date must be at least the latest recorded assessment date
for that person. A later date can record a reassessment at the same limit. An update requires a
reason. A dated assessment becomes available when saved.

Select **Due for reassessment** for overdue assessments and those due through 14 laboratory
dates from today. The due date adds the policy's calendar months to the most recent assessment
date, using the last day of the resulting month if needed. **Unassessed** lists active screeners
without a limit separately. The dashboard is an on-screen reminder. Passing a due date leaves
the current assessment in effect. Select a screener's name to review their workload by date.
Staff with the supervision grant can also review former screeners' retained workload where
they have access to the record. The supervision grant does not let a supervisor enter someone
else's hours.

### Record or correct screening hours

As a cytotechnologist, administrator or staff holder of **Can rescreen gynecologic cytology**,
open **Records > My workload** and select **Record
hours** for today or choose a past laboratory date first. Enter your own **Screening hours**
to two decimal places or fewer, up to the actual length of that laboratory date. An optional
note can explain the entry. Blank hours leave the date unentered even if you saved a note.
Zero declares zero hours and gives zero allowance. You can record a half-slide circumstance
in the note. Every captured slide still counts as one. Keep patient names and identifiers
out of notes and reasons.

Use **Correct hours** with a reason to update a saved entry. **Days without hours** lists the
dates with your screening work and no hours in the latest declaration over the most recent
14 laboratory dates, including today. Open a date to enter the missing hours. For an older
date use **Choose a laboratory date**. After the policy is active, today's hours are required
before saving new screening.

### Review daily hours and rolling totals

| View | Time used | What it shows |
| --- | --- | --- |
| **Slides screened on this date** | The selected date in the laboratory time zone | The work recorded on that date, with a case number, recording time and slide count per entry. |
| **Slides in 24 hours** | The latest 24 elapsed hours, ending now for today or at the end of a past date | Slides still in that window, the hours used, limits, and the remaining allowance or slides above the limit. |

Each new examination counts once per captured slide, including each checked slide on a cell
block, across a gynecologic primary screening or on an independent rescreen. Fresh work after
lost coverage or a void counts again. Corrections and rescreening decisions add zero slides.
Voids, later case changes and reporting leave the original work in the count until it ages out.

The current laboratory date supplies the hours for the entire rolling total. Midnight changes
which hours apply. Each slide leaves the total 24 elapsed hours after recording. The application
multiplies the lower of the personal limit and laboratory maximum by the day's hours, capped at
eight, then divides by eight and rounds down to a whole slide. **My slides in the current 24
hours** appears on the dashboard when the allowance is available. If the allowance has been
reached or exceeded, new screening is blocked. A screening that needs more slides than remain
is refused as a whole.

For a past date, **Recorded by the end of this date** shows the policy, assessment and hours
available then. **Recalculated with current settings and hours** appears when later values change
the result for that date. A late entry, correction or lower limit can show **Slides above the
limit**. Earlier records remain saved. For today, new screening is refused until work fits the
applicable allowance. Expand **Hours history**, **Assessment history** or **Policy history** to
see the earlier entries with their recorders, times and reasons where entered.

## Assign a case to a pathologist

**Unassigned cases** lists the open cases (Ready for review, or a stage before it) that need a
pathologist: those with none assigned yet, and those whose pathologist can no longer take cases
because their account is inactive or no longer holds the Pathologist role. **Worklist** lists one
pathologist's open cases. Both put the cases ready for review first and those still in histology
after them, each group by priority and then by the oldest receipt, with the case type, the client,
the parts and the days since receipt. **Stage** narrows either list to one group. Rows show the
case number, the patient's number, sex and age range; holders of Can view patient information
reveal a patient's name one row at a time, and each reveal is recorded.

A laboratory supervisor or a pathologists' assistant opens a case's **Pathologist** page (from the
lists or the case page) and selects **Assign** to give it to a pathologist: an active account that
holds the Pathologist role. **Reassign** gives it to another pathologist and needs a reason. A
pathologist selects **Take this case** on a case nobody has (or **Take** on the unassigned list),
or **Take over** a colleague's case with a reason. A pathologist sees their own worklist; a
supervisor or pathologists' assistant chooses whose worklist to see.

Each assignment records who has the case, who assigned it and when, and the reason for a change.
Nothing is overwritten: the case's **Assignment history** keeps every assignment. A pathologist
who is later deactivated or loses the role keeps the cases assigned to them, and those cases also
appear on Unassigned cases, marked, until someone reassigns them. If someone assigned or took the
case after you opened the form, nothing is saved: the page says who has it now and keeps what you
typed.

Write no patient name or identifier in a reason: it is kept as written in the history.

## Emergency access to a case's patient information

Your laboratory writes its emergency access procedure: when staff who cannot see patient
information may still need it, and how each use is checked afterwards. The application supplies the
means. An administrator sets it up on **Security settings**, **Emergency access**, with a reason:
the time limit of a use (5 to 480 minutes), the roles whose staff are told by email, and the list
of reasons to choose from. Until a time limit is set, emergency access cannot be started. A
superuser gives **Can use emergency access** to the people the procedure names, in the admin
console.

1. On the case's page the holder selects **Use emergency access**. The page says what it gives, for
   how long and who is told. Choose a reason from the list, explain in your own words without the
   patient's name, identifiers or date of birth, confirm it is you, and select **Start emergency
   access**.
2. Back on the case, reveal what is needed: the patient's name, the age at collection, a container
   label, or download a requisition file. Each reveal is recorded as emergency access. Nothing else
   opens: not the patient's page, not another case, and no change.
3. Select **End emergency access** when done. Otherwise it ends at the time limit, and it stops at
   once if the permission is taken away, the account is deactivated, or the case is moved to
   another patient, cancelled or linked as a closed case by a patient merge.
4. An administrator other than the person opens **Emergency access** (under Setup), filters
   **Awaiting review** and **Used by** Someone else (the Administrator's dashboard opens it so,
   leaving out the administrator's own uses), reads who used it, why, and what each reveal was,
   and records the outcome and what they checked once the use has ended. Uses and reviews cannot
   be changed.

The notice names the case number only. Holders of Can view patient information need no emergency
access and cannot start it.

## Review access and sign findings

Staff with **Can review access records** can open **Access review** to see recorded reads,
emergency uses and changes across the laboratory, including recorded activity in the client
portal. No staff role grants this permission automatically.

1. Choose an activity and narrow it by person, patient number, kind of read, record type or
   date. To find one record, enter its exact key with the record type. Expand **References** to match entries from the same request.
   Open a username or patient number to see its report.
2. After a merge, follow **Linked patient reports** to open each number's own history. A case
   move or identifier transfer appears under both numbers. A duplicate identifier retired during
   a merge is also visible under both numbers. Earlier reads keep their original
   links when known. An older read with an unknown patient can still appear by person or
   record. To see the patient's current name on their report, select **Reveal**. This also
   requires **Can view patient information**, and the laboratory's reveal confirmation applies.
   Each reveal leaves an access record. Amendment draft and report activity follows the
   patient linked to the signed case, including after a merge. Draft opening, saves and signing
   can be traced by the report version involved.

   A patient's report also shows filing, loans, retention holds, billing details, charge lines, codes,
   slide images, case identifiers, second reviews, registry entries, sent reports and the case made from
   a portal order or linked to it. A disposal or a charge export can cover several patients: it appears in the report of
   each, with that patient's cases only, and the list for the whole laboratory gives the number of cases.
   A change to a paper receipt belongs to the case it was matched to then. A new match also names the
   earlier one. Reasons, borrowers, bill-to parties, codes and other systems' identifiers stay on
   their own pages.
3. For emergency access, expand the use number to check its end, read count and administrator
   review status. An administrator other than the user records the outcome separately under
   [Emergency access](#emergency-access-to-a-cases-patient-information) in **Setup**.
4. Check every entry on the page, including hidden columns and references. Select **Review and
   sign** and enter your findings. Leave out patient names, identifiers and clinical details.
   Enter your password again and an authenticator or recovery code if asked, then select
   **Sign findings**. The saved review opens.

Paging excludes the visits you make while using that list. An older entry can still appear if
the activity was recorded in a transaction that finished after the list opened. Select
**Latest activity** to start again with new entries, including your visits.

Signing checks the exact entries shown on that page, including emergency use status and read
counts. If an entry changed or the selection expired after eight hours, review the latest
entries and sign again. A saved review keeps the entries, filters, findings, signer, roles and
time exactly as signed. **Signed findings** opens saved reviews. The revealed name stays off
the signed review.

## Connect an AI assistant

Assistant access is off until an administrator switches it on in **Setup → Assistant access**,
selects the staff roles that may connect and allows an assistant, either by registering its exact
client ID and return addresses (**Add assistant**) or by listing a trusted metadata host. Each
change asks the administrator to confirm it is them and takes a reason. The
[assistant access guide](assistant-access.md) covers the deployment settings.

1. In the assistant, enter the **Server address** shown on Assistant access.
2. The browser opens **Connect an assistant**. Sign in if asked, check the assistant's name, the
   host it returns to (a warning says **Return to this computer** for a program on your own
   computer) and what it can read, confirm it is you and select **Approve connection**, or
   **Decline**.
3. The assistant can now ask whom it acts for (your name and roles and the laboratory's name)
   and list the laboratory's case types, procedures, fixatives, priorities, stains and client
   organizations, each row with the address of its page. A connection approved before these lists
   existed keeps only what it was approved for; approve a new one to use them.
4. Where the laboratory allows case work for this assistant, the page also offers **Also allow
   case work for this connection**. Case work is patient information: the assistant can find
   cases and open one as you, with the patient number, sex and age range but no name, identifier
   or narrative. Each case it opens appears in Access review as your read, **Read through
   assistant**. Leave it clear to connect without case work.
   Where the laboratory also allows clinical text, **Also allow clinical text for this
   connection** lets the assistant read, with case work, one case's clinical history, clinical
   diagnosis, part sites and gross descriptions. Each case it reads is also your read.
   Where the laboratory allows patient identity and you hold **Can view patient information**,
   **Also allow patient identity for this connection** lets the assistant reveal, with case work,
   one detail of one case's patient at a time: the name, other names, date of birth, address,
   phone or identifiers. It can also find one patient by patient number or an identifier's exact
   value, never by name. Each detail appears in Access review as your reveal, and each patient
   found as your read or as found by an identifier, **Read through assistant**. With both clinical
   text and patient identity allowed, the assistant can also read the diagnoses and text of one
   signed report version at a time, each also your reveal.
5. To stop, open **Assistant connections** in the account menu and select **End connection**.
   Administrators end anyone's connection with a reason under **All assistant connections**.

A connection ends after its longest life (30 days unless the laboratory sets 1 to 90) or after
days without use (7 unless set to 1 to 30), and when the laboratory switches access off or stops
allowing the person's role or the assistant. Every call is checked against the account as it
stands. Reviewers with **Can review access records** see each approval, refusal, renewal, ending
and call under **Access review → Assistants**, never what was asked or answered.

## Draft the diagnosis by part

The case's pathologist drafts its diagnosis from the case's **Pathologist** page, which shows the
clinical history and, for each part, its site, side, procedure, gross description, blocks and
slides. **Add a diagnosis** covers one part, or several parts together when one diagnosis describes
them, with the diagnosis in the laboratory's own wording, an optional **Microscopic description**
and an optional **Comment**. The form opens over the case page, with the clinical information and
each part's site and side, procedure, gross description, blocks and slides beside it. A part is
covered by one diagnosis at a time. **Change** edits a draft and the parts it covers; **Remove**
asks for confirmation, then takes the draft away and frees its parts. Each save is kept as a
revision in the case's **Draft history**, with its diagnosis, microscopic description and comment,
a removed draft included. **Preview the report** shows how the report would read from the drafts
now: each part with its site, side and procedure and its own gross description, and which parts
still have no diagnosis; it is not a report, and nothing is signed or sent. [Sign out a case and issue the report](#sign-out-a-case-and-issue-the-report) issues it.

Only the case's pathologist drafts. A pathologist who will not sign prepares the drafts of a case
assigned to them, and the case is then reassigned to the pathologist who signs. Pathologists,
pathologists' assistants and supervisors read drafts; other staff see that a diagnosis is being
drafted, and their pages read nothing of its wording.

If the draft was saved from another page after you opened it, the editor keeps what you typed
and shows the saved draft under **Saved meanwhile**. Saving again replaces that draft. If it
was removed meanwhile, you can save what you typed as a new diagnosis of the parts that are free.
If the case was reassigned, signed out or cancelled, you can copy your input while the patient
context is current and you still have access to drafts. If a move or merge changes that context,
the editor clears the input from the earlier reading and asks you to reopen the case or editor.

Write no patient name or identifier in a diagnosis, description or comment: they are kept as
written in the history.

## Record marker results

Use [the laboratory's IHC and ISH stains and result choices](#set-up-marker-reference-data).
The bench prepares and [checks each output](#record-stained-slides-and-mark-the-case-ready),
including any required stain control. Marker entry is optional. The laboratory supplies the
result wording, units and interpretation.

### Before first sign-out

1. As the assigned pathologist, open **Pathologist** on an open case. Find the checked output
   under **Marker results** and select **Record marker result**. Check the part, full output
   identifier, marker and its revision.
   Each checked slide has its own result, including a slide made for an individual or panel order.
2. Choose a **Result from list**, enter **Result text**, or do both. New selections use the
   laboratory's active choices. A saved choice can stay with its result even if the choice was
   changed or retired. Use up to 4,000 characters for the result text. Leave patient names and
   identifiers out of all marker fields and reasons.
3. If measured, enter **Intensity** or **Proportion** as plain decimals, with up to 12 digits
   before the decimal point and up to 6 after it. The report keeps the sign, zeros and decimal
   places you enter, such as the synthetic values `+0.00` and `1.250`. Optional units need
   their corresponding value and fit on one line. Select **Save marker result** to return to
   **Pathologist**.
4. Select **Preview the report** to check the current results. At first sign-out, review the
   part, output, values and recorder in **Marker results** before signing.

**Correct marker result** saves a new revision with a reason. To remove the current result from
report review, select **Withdraw marker result**, check the output, enter a reason and select
**Withdraw result**. Enter a reason if you record another result after withdrawal.
Reasons can have up to 1,000 characters. Each line break in a result or reason counts as one
character. **Marker history** keeps each revision, its recorder and time, and any reason.
Leaving the editor page clears unsaved entries. Reopen the marker editor to return to the
saved result or start a new entry.

A cancelled case, rejected part, rejected slide or invalidated order output can leave a result
in history without including it in a report. A replacement needs its own checked output and
result. If the form becomes stale because the case, patient, assignment, output or result changed,
the editor clears the submitted values. Reopen the available action and review the current
record before entering them again. The application records reads under the case's staff access
rules. Pathologists, pathologists' assistants and supervisors with case access may read draft
results. Entry and signing have their own permissions.

### For further work after sign-out

1. As a pathologist with **Can sign out cases** and access to the signed case, open an eligible
   IHC or ISH order in **Awaiting addendum** and select **Add addendum**. Check the completion's
   output and current report target.
2. Under **Addendum marker results**, select **Record marker result** or **Correct marker result**.
   The editor opens in a new tab. Save or withdraw the result there, then return to the addendum
   and select **Review addendum** to read the current result with the required
   **Further-work results** and **Addendum text**.
3. [Sign the linked addendum](#sign-an-addendum) when the intended completion, text and result
   are ready. The result for that completion prints with the addition. The ordinary case
   slide records and earlier signed reports stay as issued.

If a completion is withdrawn, an eligible signer can find the earlier results under
**Excluded marker results** on the order. A reported or invalidated completion offers no marker
editor. If the output, report target or result changes before you save or sign,
open the current eligible record and review again.

### Correct a printed marker result

Use [Amend report](#amend-a-signed-report) on the exact unreplaced version. In **Marker results**,
match the output identifier in parentheses. Enter replacements or use the matching **Clear**
boxes. Keep a list result, result text or both. Clear a unit when removing its value.
Use **Save changes** to keep your edits in the draft. Leaving the page clears unsaved entries.

When the form has more than ten marker outputs, it shows one numbered group at a time, with
up to ten outputs per group. Select **Save changes** before switching groups, then choose an
**Output group** and select **Show outputs**. **Review amendment** lists saved proposals from
every group under **Changed fields**. Check them before signing.

If a new **Source report** conflicts with saved changes in another group, check the new
source and select the confirmation naming it. You can open the affected group and revise its
edits. To save this group first, select **Leave the listed changes in the previous draft
revision**, then select **Save changes**. Saving carries the other saved edits forward
and leaves the listed edits in the previous revision. Reenter any you still want and review
the full draft again before signing.

Shared markers come from the **Source report**. A replacement can also correct an addendum
marker belonging to the issue under **Replaces**. A correction to a shared marker prints
the new value in **Marker results**. An addendum correction prints separately under
**Corrected addendum marker results** with the correcting signer, time and report number.
The issued addition keeps its original result and signature even when the amendment is
replaced again. To correct a marker from a separate addendum, amend that addendum's current
version. Every earlier PDF remains available to authorized readers.

The same signed-report access rules apply to marker results. Staff need **Can view patient
information** and any required confirmation to open the signed content or download its PDF.
Portal users can download signed versions within their current organization and site grants.
Report notices identify the case by number.

## Order and complete further work

Use **Order further work** on the case's **Pathologist** page or from **Diagnosis** on a
surgical case or a case accessioned through **Outside consultation** with eligible material.
Before sign-out, the assigned pathologist can order at **Ready for review** or **Further work**.
After sign-out, a pathologist with **Can sign out cases** can order
on a case they can access, including one a colleague signed. Open an unreplaced report version
and select **Order further work**, or open the order form from **Pathologist** and choose an
unreplaced **Report version**. Review the version even when the form fills it from the link.

Choose the active block or slide in **Source**, using its full identifier. Each request is
for one new output. A source slide cut from a block stays named on the order and the new
output comes from that block. A locally made direct slide, such as a smear, can be the
source for a catalog stain, which before sign-out makes a new direct slide of the same
kind on that part. A received slide needs its actual source block. An independently
received slide has no source block and is ineligible. A consultation return removes the
returned source and any linked slide that needs the returned block from the choices.
A block or slide that is [on loan](#lend-blocks-and-slides) or was [disposed
of](#dispose-of-blocks-and-slides) is left out too, with any slide cut from it. On a signed case so is a
slide whose block is out on a send-out. Record the return to order from the item again.

| Kind of work | Source and stain choice |
| --- | --- |
| **Level**, **Deeper section**, **Recut** | A block or a slide from a block. Choose an active routine **Stain revision**. |
| **Unstained slide** | A block or a slide from a block. Choose **No stain**. |
| **Special stain**, **Immunohistochemistry**, **In situ hybridization** | An eligible block or slide, including a locally made direct slide. Choose an active revision of the corresponding kind from the laboratory's catalog. |

Give a **Reason** and select **Order further work**. Leave patient names, identifiers and
clinical details out of the reason. **Further work** on the Pathologist page shows the
orders and their status. Each order keeps the selected source, orderer, time and applicable
catalog revision. That revision stays with its outputs and repeats even if the catalog entry
changes or is retired. **Next output** identifies the proposed new item separately from its
source. If the case or choices have changed, reload the form and review them again.

### Order a marker panel

The same case, source and pathologist rules apply to panels. A panel also needs a recorded
procedure on the source's part. An eligible individual order can use material without one.

1. Open **Order further work**. Under **Marker panels**, select an available panel.
2. Review the panel revision and every stain revision under **Markers in order**. In **Source**,
   select one active block or slide and review the part and procedure shown with it. After sign-out,
   choose one unreplaced **Report version** for all members.
3. Enter one **Reason** for the panel, leaving out patient names, identifiers and clinical details.
   Select **Order marker panel**. The application saves all the member orders together and opens
   the first order. **Other orders in panel** links to the other members.

The orders retain the panel revision, member sequence and exact stain revisions, selected source,
part and procedure as reviewed, and the shared reason. **Panel order** shows the first order number
and the member's position. On a signed case, every member keeps the same original **Requested
for** version.

If the case, roster or reviewed choices change, select **Reload panel form** when offered. Review
the current choices and enter the request again.
Sending a case back to histology and returning it to review also requires a fresh review, even
when the material is the same. If the panel is no longer available, return to **Order further work**
to see current panels and individual requests. Submitting the same reviewed request again opens
the first saved order if you still have access and authority and the source remains eligible,
even if the panel has since been retired.

Use the ordinary bench and follow-up steps below for each member. Each has its own output, status,
history and any required control evidence. Each open member blocks first sign-out. Cancelling a
member with a reason leaves the other orders in place. To replace it, place an individual request
using **Replaces order**. The original panel roster stays in the history. Before sign-out, rejecting
a member's completed output reopens that order and **Cut again** keeps the same stain revision
for its replacement slide. Rejecting the part removes its affected orders from active lists and
keeps their history. After sign-out,
each completed member can be reported in its own addendum through **Add addendum**. Signing it
reports that member only. If the target has been replaced, review its unreplaced successor when
adding the results. The signed casework and previously issued reports stay as recorded.

### Before sign-out

A histotechnologist, laboratory supervisor or administrator can open the order and select
**Record output**. This records a new slide in the case's ordinary slide history, using the
next available number. An unstained output completes the order at recording. For a stained
output, follow **Staining and checking** on the order. Use the usual
[staining and checking steps](#record-stained-slides-and-mark-the-case-ready), including the
[stain run and control requirements](#record-stain-runs-and-controls) for the pinned revision.
Checking the eligible output completes the order.

Rejecting a completed output before sign-out reopens its order. If it needs a replacement,
use **Cut again** for that slide. The order follows the replacement and keeps its stain
revision. When the source was rejected or an output was rejected without a replacement
request, the assigned pathologist cancels the order with a reason and can place a linked
replacement by selecting **Replaces order**. A reasoned cancellation preserves the order
and any existing output. That slide still counts under the ordinary readiness rules.

An outstanding order puts the case at **Further work** and blocks first sign-out.
Reassignment moves responsibility to the current pathologist and preserves the original
orderer. Completion or cancellation of the last open order lets the case return to its
ordinary stage. Unchecked slides and an unresolved return to histology can still hold readiness.
A requisition hold continues to block affected grossing and new blocks, and blocks sign-out.
A rejected part takes no further work. Part rejection and case cancellation drop affected
orders from active lists and preserve the recorded history.

### After sign-out

The case stays **Signed out**. **Record output** gives the work a number within its order,
such as `S26-000123-FWORK-1-1`. These separate records let staff add results while preserving
the signed case's assignment, diagnosis, slides and issued PDFs. Ordinary stations and stain
runs stay closed to signed-case work. Record each step on the order.

1. Record the new output. An unstained output goes straight to **Awaiting addendum**.
2. For stained work, use **Record staining**. For an available run, open **Start stain run**,
   identify the stainer and answer the fluorescence question when offered. Use **Check
   output identifier** with the full output identifier. Only the first exact match counts.
   **End stain run** records the applicable control reference and reaction fields.
3. The latest counted, ended run supplies the control evidence. A missing or unacceptable
   required control blocks completion until a fresh run records an acceptable result. An
   open run also blocks completion. **Abandon stain run** requires a reason and leaves any
   earlier ended evidence in effect. Once eligible, select **Complete order** to send the
   order to **Awaiting addendum**.
4. A pathologist with **Can sign out cases** can **Cancel order** with a reason before
   completion. End or abandon an open run first. For an unreported completion, **Withdraw
   completion** requires a reason. If the selected source is out on
   a send-out, record its return first. If a consultation return includes the source or the
   block linked to its source slide, withdrawal is unavailable. The same holds for the source and that
   block while either is on loan, until its return is recorded, and for good once either was disposed
   of. Withdrawing a completion
   returns the order to **Waiting for output** and requires a fresh output. Earlier steps
   stay in **History**.

An order takes no new output while its source, or the block its source slide was cut from, is out or on
loan. If either was disposed of, cancel the order. An output already recorded can still be stained and
checked.

From **Awaiting addendum**, select **Add addendum** on the order. An otherwise eligible
completion can still be reported after the consultation material is returned. Report one completed
order per linked addendum. If the requested version has been replaced, explicitly review its
unreplaced successor. The order still shows the original version under **Requested for**.
Enter **Addendum text** and the required **Further-work results**, leaving out patient names
and identifiers. You can also [record a marker result](#for-further-work-after-sign-out)
for a completed IHC or ISH order. The review adds the order and output identifiers to the results. Check the
target and wording, then [review and sign the addendum](#sign-an-addendum). The order is
**Reported** and links to the signed version under **Issued in**. The signed version links
back to the order. An [amendment](#amend-a-signed-report) of a linked addendum preserves its
issued addition and attribution. Further information can go in a separate addendum to an
eligible version. If a completion or version changes during review, open the current record
and check the proposal again before signing.

### Find further work

| View | Rows and links |
| --- | --- |
| Pathologist dashboard, **My cases waiting for further work** | Opens **Worklist > Further work**. Before sign-out, each case assigned to you with an open order appears once. After sign-out, each case with an open order you placed appears while you hold **Can sign out cases**. The earliest qualifying order sets the age. The case number opens **Pathologist** and the order number opens the order. |
| Histotechnologist dashboard, **Further work to cut and stain** | Select a request group name to open **Staining and checking > Further work to cut and stain** filtered to that **Request group**. One row per open order before or after sign-out. The oldest order in each group sets its age. **Levels and recuts** includes deeper sections and unstained slides. The other groups are **Special stains**, **Immunohistochemistry** and **In situ hybridization**. |
| **Worklist > Awaiting addendum** | A shared list for pathologists with **Can sign out cases**. The order number opens the completed order for signing. Issued and withdrawn completions leave this list. |

The two dashboard figures count only cases the reader can open. Select the count ahead of
default to open the same list with **Priority order** set to **Ahead of the default priority**.
The lists sort by current case priority, then oldest order by default. Search by case number,
filter by exact **Priority** or use **Ordered before** to show orders placed strictly before
a date in the laboratory's time zone. The lists show case and order numbers, request, sign-out
mode, order time and priority, with a demonstration mark where applicable. Patient information,
reasons and report text stay off the lists. Opening an order records the case history read.

## Record significant findings and communications

On the case's main page, select **More** > **Call log**. On the **Pathologist** page,
select **Call log** in the header or open **More** to find it. A signing review also links
to the log. Use the case number in the breadcrumb to return to the related case, whose
**History** shows case, part and file events. Call log changes and reasons appear in the
call log's own **History**. Pathologists,
accessioning and client services staff, laboratory supervisors and administrators can
read the log and record communications on cases they can access. Staff who hold **Can record
clinical results** or **Can review clinical results** can do the same on clinical cases only.
On an open case, the assigned pathologist can flag or retract a finding. After sign-out, any
pathologist with case access can do this. Clinical results have [a flag of their
own](#call-about-a-clinical-result). A cancelled case keeps its log available to read.

1. Select **Flag significant finding** and give a short description that distinguishes the
   finding. Flag each finding separately. Follow your laboratory's policy for deciding
   what to flag. A flag sends nothing and places no hold on sign-out.
2. After a completed exchange, select **Record communication**. Under **About**, choose the
   exact finding discussed or **Ordinary communication** for an unlinked exchange. In
   **Told by**, select the active staff member who spoke. The log records you separately as
   the recorder. Choose either **Clinician told** or **Client contact told**. The recipient
   must be active and serve the ordering site or whole ordering organization. Verify the
   recipient under your laboratory's policy. If there is no eligible recipient, check the
   case's ordering site and ask the staff who maintain the directory to check its entries.
3. Choose **Phone** or **In person** under **Method**. Enter the actual **Communication time**
   with seconds in laboratory time. It must be from receipt through now and at or after
   flagging for a linked exchange. If the exchange happened at the exact flag time,
   leave the time blank and select **Use the finding’s exact flag time**. If the clock showed
   the entered time twice, choose **Which occurrence?**.
4. Enter **What was communicated** and choose **Yes** or **No** under **Read back**. Leave
   patient names and identifiers, clinician names and contact details out of the free text.
   Select **Record communication**. A current linked entry marks that finding
   **Communication recorded**, regardless of read-back. Record each recipient's exchange
   separately. An ordinary communication leaves outstanding flags in the list.

Use this log for completed exchanges. Use [Amendment contacts](#record-who-was-told-about-an-amendment)
to record who at the ordering client was told about a particular amendment, and
[Delivery](#record-a-print-or-fax-delivery) to record a Print or Fax copy sent for a version.
The call log sends no message or report and adds no delivery or amendment contact record.

### Correct, void or retract a call log entry

Open **History** for the original entry, its recorder and any later entries that replace it.
Each **Correct communication**, **Void communication** or **Retract finding** requires a reason
and adds an entry. If a case, directory choice or history changed while the form was open,
cancel and reopen the action from the current call log.

- **Correct communication** keeps its original recording time and finding link. The corrected
  time is bounded by receipt, the flag if linked, and the first recording. If a speaker or
  recipient name was misspelled, correct it in the directory first. Then open the correction
  for the same conversation and give a reason. A new entry can pick up the corrected spelling
  for the same person. The earlier entry retains its recorded name.
- **Void communication** removes the entry from use. If it was the last current communication
  for an active flag, the flag becomes outstanding again. To change which finding the
  communication answers, void it and record it again with the correct choice under **About**.
- **Retract finding** removes the flag from the outstanding list and prevents new links to
  it. The flag and its existing communications remain in **History**. A still-current
  communication can be corrected or voided under the usual rules. Retract the flag and
  void its communication separately if both need to be taken out of use.

A case move to another patient or a change to the ordering site separates earlier entries,
even if the case later returns to the same patient or site. **Earlier patient or ordering site**
marks those entries. An earlier outstanding flag can still keep the case on the list. Review
it on the call log. You can retract an earlier flag or void an earlier communication under
the usual role rules. New communications can link only to a current finding for the present
patient and ordering site.

### Choose whether the call log prints

An administrator opens **Setup** > **Laboratory profile** and selects
**Edit call log on reports** in **Reports**. Choose **Do not print** (the default),
**After diagnoses** or **Before signature**. Give a reason and select **Save changes**.
If the profile has changed, reopen the form and check the current choice.

When printing is enabled, each proposed original report, addendum or amendment uses
the current eligible conversations for that case. These include ordinary communications
and current communications linked to retracted flags. The section excludes voided and
replaced entries and entries for an earlier patient or ordering site. If there are no
eligible conversations, the section is omitted. Each printed entry gives the actual
communication time and offset, method, professional names, what was communicated and
whether it was read back, in communication-time order. If a staff speaker had no
professional name when the entry was recorded, the report prints **Laboratory staff member**.
It also replaces names containing an `@` with **Laboratory staff member** or **Client representative**.
The recorder, recording time, flag descriptions, contact details and reasons for corrections
to the case log stay in staff records.

Before signing, review the proposed **Call log**, its placement and the warning that
authorized report recipients will see the printed names and what was communicated.
If the log or placement changes after review, review again before signing. Each issue
keeps the section it carried at signing. To correct an already printed conversation,
correct the case history first and [amend the signed report](#amend-a-signed-report).

## Record intraoperative consultations

Use **Cases > Specimen parts > Record consultation receipt** for an available part on an open
local surgical case. Accessioning and client services staff, supervisors, administrators and the
assigned pathologist can record or correct the receipt. Cytology and outside-material
consultations use their own workflows. An existing open surgical case can use this action for a
new consultation, including when its surgical case type has since been retired. The case keeps
a separate number for each receipt, even on the same part.

| Consultation type | Material to record with the preliminary result |
| --- | --- |
| Frozen section | Eligible local blocks from the part and their selected slides. The **Frozen** marker appears beside the block in the ordinary sequence. |
| Touch preparation | Eligible local touch slides recorded directly on the part. |
| Gross only | Leave material blank. |

Choose the part, type, actual **Received at** in laboratory time and an active staff member in
**Received by**. History keeps the receiving staff member and time separately from the recorder
and recording time. Without JavaScript, use the receiver list controls to move through pages of
20 on the receipt and correction forms. Open **Intraoperative consultations** from **Specimen
parts** to see the receipt and its status.

### Record the preliminary result and communication

The assigned staff member with direct **Pathologist** membership records the actual
**Preliminary diagnosis**, explicitly answers **Was the preliminary diagnosis deferred?**
and selects the exact numbered **Communication**. A recorded deferral can omit material.
Use **Record communication** or **Call log** if the conversation still needs recording.
An ordinary or finding-related communication can qualify. When selecting a new link, the
speaker must be an active direct Pathologist and the recipient a clinician with a current
affiliation serving the order site. It must be a current conversation on this case within the
same patient and ordering context, with an actual reporting time at or after consultation
receipt. The call log records the recipient, method, actual time, wording and explicit read-back
answer. **Receipt to report** shows the elapsed interval in the consultation history.
Selection lists reflect the current directory and roles. An inactive speaker or ended
affiliation cannot qualify a new link. Later directory or role changes leave a selected
conversation's recorded attribution intact. History does not establish past privileges.

Staff who can read the case can see the receipt and status. Preliminary wording and comparisons
use the same access as diagnosis drafts, and communication details require separate call-log
access. Issued wording uses the ordinary signed-report permissions. Keep patient names and
identifiers out of clinical text and reasons.

### Compare with the final diagnosis and resolve exceptions

The assigned direct **Pathologist** with **Can sign out cases** uses **Record correlation** to
compare the preliminary result with the exact covering draft, including a diagnosis shared by
several parts. Choose **Agreement**, **Deferred**, **Minor discrepancy** or **Major discrepancy**.
For a rejected part with no final diagnosis draft, review its recorded condition and disposition
and choose **Deferred**. Previously reported material remains in history with its status.
New links use eligible local material from the selected part. Held parts and material still
dispatched must be resolved before the affected comparison can authorize issue.

| If the record changes | What to do |
| --- | --- |
| The receipt is corrected, or the call is corrected or voided | Use **Correct preliminary result** to confirm the result against the current receipt and select an eligible current communication. Give a reason and use **Review correlation again** once the evidence is current. |
| A change to assignment, draft, case, part, material, hold or case work makes a comparison stale | Reopen the consultation from history, resolve the affected work and use **Review correlation again** with a reason. Check the current evidence again even if a change was reversed. |
| A receipt is unused, mistaken or belongs to an earlier patient or order | Use **Void consultation** with a reason if authorized. An accessioning recorder can void a pending receipt. A reported entry requires the assigned direct Pathologist. A receipt from an earlier context can only be voided. Start a new receipt for any consultation in the current context. |

Corrections append attributed revisions and require reasons. Open **Revisions of consultation**
for the earlier facts. Cancelled cases and signed-out cases retain read-only consultation history.

### Sign and correct the issued consultation

On the case's **Pathologist** page, choose **Sign out**. Each active receipt needs a current
result, effective communication and current comparison by the assigned signer against the
covering diagnosis or recorded rejection. The server checks these again at signature, along
with the ordinary case readiness, permission and reauthentication checks. A pending or stale
consultation prevents first issue.

The preview and signed document show a separate **Intraoperative consultations** section
with the consultation number, part, type, material identifiers and dispositions, receipt and
report times with offsets, preliminary wording and deferral, reporting professional and
correlation with reviewer and time. The consultation section is included regardless of
[Call log](#choose-whether-the-call-log-prints) placement. That setting controls the separate
communication details. The consultation section omits the recipient, method, conversation text,
read-back, receiver and internal correction reasons.

After issue, an authorized direct **Pathologist** with **Can sign out cases** uses **Amend report**
on an accessible signed version. Corrections can replace the preliminary wording, deferral,
communication or correlation. A change to preliminary facts, the linked communication or
the covering diagnosis or comment requires an explicit new correlation for each affected
consultation. When reviewing again, replace a superseded or voided communication with an eligible
current one. The amendment preserves the original receipt, material and review attribution.
**Corrected at** shows the laboratory time and offset of the correcting signature, even if a
subsequent report uses another time zone. Addenda and unrelated amendments carry the latest
signed consultation facts forward. Earlier signed versions and PDFs retain the original issue.

## Review and link previous cases

While drafting a diagnosis, the assigned pathologist can open **Previous cases**. It lists
earlier cases you can read for this patient at the same laboratory, newest receipt first.
For cases received at the same time, the one accessioned first counts as earlier. It includes
cases on former patient records linked by a local [merge](#duplicate-patients-and-merging).
A cancelled case stays outside this list. Select a case number to open the ordinary case
review in a new tab under its usual case and draft permissions. Your current editor stays open.
If the link is out of date, reopen the editor to check the pair again.

With **Can view patient information**, read **Signed diagnosis** by part group and any
**Supplemental findings** with their signed version numbers. If asked, choose **Confirm to
read signed diagnoses** and reopen the editor when ready. The diagnosis uses the original
signed report until an amendment is issued, then the latest signed amendment. Surviving
addenda and their preserved findings appear separately. **Local send-out summary** shows the
current signed wording and the version that signed it, including any signed withdrawal
explanation. Open the earlier case to read the full signed report, including the test and
performing locations. An earlier unsigned case shows **No signed report**. The editor limits
earlier-case content to the case number, report status
and the signed findings it can verify. Earlier draft wording, gross descriptions and identifying
details stay outside the editor. The system records each case shown and each version whose
signed content it returns against the patient recorded on that earlier case at the read.

To mark a case as relevant, select **Link previous case**. Both cases must be readable and
belong to the same patient. Eligible case types are surgical pathology, gynecologic cytology
and non-gynecologic cytology. The current case must still be open and assigned to you, and
you need **Can view patient information**. Check the case numbers, enter a **Reason** without
patient names or identifiers and select **Save link**.
The reason stays in private history. If the cases or the link changed meanwhile, review the
current pair before entering the reason again.

To correct a link while the current case is open, select **Review or withdraw link**, enter a
reason and select **Withdraw link**. To link a different case, start from its row in the editor.
An existing link can still be withdrawn if either case type changes. Moving either case to a
different patient ends the link for that patient assignment. The link and withdrawal each
keep their staff account, time and reason. Signed reports and PDFs keep their issued wording.

The assigned pathologist with the same capability can open **Previous-case link history** on
the current case's **Pathologist** page, including after sign-out. It shows recorded pairs
still in scope for the same patient assignment, with both linked and withdrawn entries.
Confirmation applies when the laboratory requires it. Each entry shown is recorded as a
history read. Sign-out closes the case to further link changes.

## Text snippets for gross and diagnosis

Pathologists, pathologists' assistants, laboratory supervisors and administrators can insert
snippets in **Gross description** when recording or correcting grossing. The assigned pathologist
can use them in **Diagnosis**, **Microscopic description** and **Comment** when drafting or
changing a diagnosis.

### Set up a snippet

Open **Text snippets** under **Setup** and select **New snippet**. Accounts assigned the
**Pathologist** role manage their own **Personal** snippets. Laboratory supervisors and
administrators manage **Shared** snippets. An account with both kinds of access can manage
shared entries and its own personal entries. Personal snippets and their history are private
to their owner.

| Field | What to enter |
| --- | --- |
| **Scope** | Choose **Personal** for your own use or **Shared** for staff who can edit the selected field. |
| **Narrative field** | Choose **Gross description**, **Diagnosis**, **Microscopic description** or **Comment**. |
| **Code** | Enter 1 to 24 characters. Start with a letter A–Z, then use letters, digits or hyphens. Leave off the slash. Codes match regardless of capitalization. |
| **Procedure** | For a shared gross snippet, choose an active procedure or **Any procedure**. Leave this blank for other snippets if the form shows it. A matching snippet can still serve parts recorded under a procedure that has since been retired. |
| **Snippet text** | Enter up to 2,000 characters of reusable plain text. Leave out patient names, identifiers and case details. |

Select **Create snippet**. The code, scope, field and procedure are fixed once created. To revise
the wording, open the code, select **Edit snippet**, enter the new wording and **Reason for
change**, then select **Save changes**. To take the wording out of use, select **Retire snippet**,
give a **Reason for retirement** and confirm with **Retire snippet**. **History** keeps the text,
who recorded it, when and the reasons. Leave patient information out of those reasons. A retired
entry keeps its code reserved for the same scope, owner, field and procedure. Retirement is
permanent. If the snippet changes while you edit it, the page keeps your input. Copy the text you
want to keep, then reload to review the current version before saving.

### Insert wording in a case

1. In an editable field, open **Available snippets** to see the codes and wording. If there are no
   choices, the field says **No snippets are available for this field.** If several entries share
   a code, your active personal snippet comes first. In **Gross description**, active shared
   wording for this part's procedure comes before active shared wording for **Any procedure**.
2. Type a code with its slash, such as `/DEMO-NOTE`. Put the cursor inside or just after the code,
   or select the whole code including the slash. Press **Alt+Enter** or tap **Insert snippet** on
   a phone. This replaces just the code and puts the cursor after the inserted wording. If
   scripting is unavailable, copy the wording from **Available snippets** into the field.
3. If the code is unavailable, the selection covers other text or the wording would put the field
   over its character limit, your text stays as typed. Review and edit inserted wording, then save
   the grossing or draft when ready.

The editor offers the choices it had when it was drawn. Reopen it to see changes to snippet wording
or retirement. If someone changes the part's procedure while a grossing form is open, the save is
refused and the form shows the current procedure and matching snippets with your typing preserved.
Review the procedure and any wording you inserted before saving again.

Insertion copies plain text into the field. Saving records the wording you reviewed. Later
edits and retirements leave saved case narratives, draft history and signed reports as recorded.

## Set up report templates

Open **Reference data > Report templates** to find a template by name or code. Staff can open
the saved **Definition preview** and **Version history**, including retired templates, and
download a version as a [template file](#move-a-template-to-another-installation). Laboratory
supervisors and administrators can create, edit, preview unsaved changes, retire and restore
templates, and import a template file. Client portal accounts have no access. Setup starts with
an empty template list.

1. Select **New report template**. Enter a name and a permanent code. The application saves
   letters in the code as capitals. **Protocol name** and **Edition** are optional labels,
   independent of the version number the application assigns. Use your laboratory's own wording
   or material it has permission to use. Keep patient details and copied protocol documents out
   of template fields and reasons. The application ships without publisher content.
2. Under **Scope**, pick an active case type and select **Add case type**. Use **Add procedure**
   to restrict the scope to particular active procedures. If procedures are listed, a matching
   case type and a matching procedure on the part are both required. An empty procedure list
   covers any procedure, including when none is recorded. Scope defines eligibility by the
   catalog entries you select. It sets no automatic default. Without JavaScript, use the search
   and paging controls in each list to find entries.
3. Give each section a name and at least one question. Add sections, questions and options as
   needed. Give siblings distinct positive order numbers, with the lowest first. Select
   **Update order** to review the resulting order. Mark each question **Required** or **Optional**
   under **When shown**.
4. For a conditional question, select **Choose condition** and pick one option from an earlier
   single-choice or multiple-choice question. **Always show** clears the condition. After changing
   earlier wording or options, use **Refresh conditions** to see the current choices. Replace or
   clear a rule before saving if its source has been removed or moved after the question.
5. Select **Preview**. The **Definition preview** shows every branch in order, with its required
   or optional label, choices, unit and condition. Use **Back to editor** to continue with your
   entries. Preview and editor refreshes leave the saved list intact. **Create report template**
   saves the first complete version as active.

| Answer type | What to define |
| --- | --- |
| Single choice | One or more distinct options. The eventual answer selects one. |
| Multiple choices | One or more distinct options. The eventual answer can include more than one. |
| Number with unit | One written unit on a single line. The question defines the unit for a future exact numeric answer. |
| Text | Question wording for an eventual text answer. |
| Date | Question wording for an eventual date answer. |

Choice labels in the same question must differ even when case is ignored. Both choice types
start without a preselected answer. A condition checks for one exact option in a single choice
or for that option among multiple choices. An unanswered or hidden source keeps the dependent
question hidden. **Required** applies only when the question is shown. Conditions have no
scripts, expressions or calculations.

| Template limit | Maximum |
| --- | --- |
| Sections | 30 |
| Questions across all sections | 200 |
| Options across all questions | 800 |
| Case types and procedures combined | 200 |
| Code | 20 characters |
| Template name, section name, protocol name or option label | 120 characters each |
| Edition | 80 characters |
| Question | 500 characters |
| Unit | 60 characters |

### Review, retire or restore a template version

To edit an active version, open **Edit**, enter a **Reason for change** and select **Save
changes**. Each saved change adds a version with the wording, order, status and reviewed case
type and procedure names, codes and revisions. The history keeps the signed-in author, time and
reason for each edit, retirement and restoration. The template code stays fixed. Renaming or
reordering a section, question or choice preserves its identity. New entries and questions
whose answer type changes get new identities. Earlier previews keep every original entry.
A template version carries no report signature.

If another person saves first, keep your editor open and use **current version in a new tab**
to compare it with your proposal. Start a new edit from the current version and apply the
changes you still want. The earlier form keeps your entries for comparison and cannot save them.

**Scope needs review** appears if a case type or procedure in the current definition has
changed or been retired. On **Edit**, review a changed active entry and select **Use current
revision**. Remove retired entries and choose a suitable active case type or procedure as needed.
Review the whole scope before saving. Saving and restoring require current active entries.

Use **Retire report template** and give a reason to take a template out of use. Retirement can
keep scope entries that need review. Use the status filter on the list to find retired templates.
Open any saved version from **Version history** to see its original wording and scope, even if
the template or a scope entry has since been renamed or retired. To make a retired template
active again, choose **Restore report template**, review the definition and scope and give a
reason. Restoration adds a new active version.

### Move a template to another installation

Any staff role can select **Download template file** on a template's page or on a version from
**Version history**. The file holds that exact version. On the other installation, a laboratory
supervisor or administrator opens **Report templates**, selects **Import report template**,
chooses the file and selects **Preview import**. Nothing is saved yet. The preview matches each
case type and procedure in the file by code to an active entry on this installation and shows
this installation's names, the source the file names, the file's SHA-256 and the whole
definition. **Import report template** creates a new active template at version 1. Its reason
starts with the file's SHA-256 and source, followed by the optional **Note**.

The import is all or nothing. Missing, retired or repeated case type and procedure codes and a
template code already used here are listed together. Once those are resolved, the first problem
in the definition is shown with its place, such as Section 2, question 1, unit, as the editor
would refuse it. No template is created until the whole file passes. A file only creates a new
template; it never changes an existing one. If a matched case type or procedure is renamed after
the preview, nothing is imported and the preview is shown again with the current entries. If one
is retired, nothing is imported and the file must be chosen again once the entry is active. The
preview stays valid for one hour for the person who made it.

The file is JSON in UTF-8 of at most 1024 KB, in the format `pl.report-template-file/1`. Every
object has exactly the entries listed. Codes are matched as capitals.

| Entry | Holds |
| --- | --- |
| `format` | `pl.report-template-file/1` |
| `source` | `laboratory` (the exporting laboratory's name, at most 160 characters), `code` and `version` (the template version exported) and `exported_at` (ISO 8601). Each is one line; `code` and `exported_at` are not blank. The importing installation records these as the file states them |
| `template` | `code`, `name`, `protocol_name`, `edition`, `case_types`, `procedures` and `sections` |
| `case_types`, `procedures` | Lists of `code` (at most 20 characters) and `name` (one line of at most 120 characters, shown only in messages). At least one case type. An empty procedure list covers any procedure |
| `sections` | In order, each with `key`, `name` and `items` |
| `items` | In order, each with `key`, `question`, `kind` (`single`, `multiple`, `number`, `text` or `date`), `required` (true or false), `unit` (text, empty except for a number), `options` and `condition` |
| `options` | In order, each with `key` and `label`. Only choice questions have options |
| `condition` | `null`, or `item_key` and `option_key` of an option of an earlier choice question |

Keys are text of at most 64 characters, each used once in the file. They only connect a condition
to its question and option: the import gives every section, question and option a new identity.
The [template limits](#set-up-report-templates) apply. A file in a protocol publisher's format
cannot be imported ([open decision 4](roadmap.md#open-decisions)).

This release covers authoring, preview and template files. Choosing a template for a case part,
recording answers, signed report output and completeness checks are planned under
[Structured findings on cases and reports](roadmap.md#structured-findings-on-cases-and-reports).
Existing cases, drafts and signed reports keep their recorded content.

## Ask for a second review

Before sign-out, the case's pathologist can ask another pathologist of the laboratory for their
opinion on one or more parts. On the case's **Pathologist** page, **Ask for a second review** (in
the **Second review** panel, shown once a part has a diagnosis draft) opens a form: choose the
**Reviewer** (another active account that holds the Pathologist role), tick the drafted **Parts**
and type the **Question**. The request records who asked, when, and the draft revision of each
draft covering those parts. The case stays assigned to its pathologist, who alone signs it out.

The request appears under **Second reviews asked of you** at the top of the reviewer's **Worklist**.
**Reply** shows the question and the current drafts of the parts; the reviewer chooses the
**Agreement with the draft** and records one reply, kept with the draft revisions it was given on.
If a draft of those parts is later changed or removed, the request is marked **Earlier draft**: the
reply was given on an earlier draft, and the pathologist can ask again. The same reviewer is not
asked twice about a part while their reply is awaited.

| Agreement with the draft | When to choose it |
| --- | --- |
| **Agreement** | You agree with the drafted diagnosis |
| **Minor discrepancy**, **Major discrepancy** | You do not. Your laboratory decides what makes a discrepancy minor or major: the software gives no definition and suggests no answer |
| **Opinion only** | Your reply does not say whether the drafted diagnosis is right: the question was about something else, such as which stain to order, you cannot tell yet, or no draft covers the parts any longer |

There is one answer for each request. When it covers several parts, choose the most serious answer among the
parts you compared, and **Opinion only** when you compared none. The answer is saved with the reply and is never
changed. It decides nothing by itself: after a major discrepancy, the same people may reply, close and sign.
Supervisors [see the answers by month](#review-monthly-quality-indicators). A reply given before the laboratory
had this version has no answer and shows **Not recorded**.

Before signing, the case's pathologist closes each request on the **Resolve or withdraw** page:
**Resolved**, after the reply, saying how the question was resolved, or **Withdrawn** at any time,
saying why. A request is closed once, and the pathologist the case is assigned to at that moment
closes it, also when a colleague asked it before a reassignment. While a request is open, the case
shows **Not ready to sign out**. The laboratory decides which cases to review: nothing selects them
automatically, and there is no second signature or review after sign-out.

Only staff who read diagnosis drafts (pathologists, pathologists' assistants, supervisors and
administrators) see the exchange. It never reaches a report or the client portal, and nothing in
it is changed or deleted. Write no patient name or identifier in a question, reply or note: they
are kept as written.

### Find the second reviews that wait for you

A pathologist's own **Worklist** lists them above the cases, and the Pathologist dashboard counts them
under **Work**. Each figure opens its panel, or the **Worklist** when nothing waits.

| Dashboard figure | Panel on the Worklist | What it holds |
| --- | --- | --- |
| **Second reviews asked of me** | **Second reviews asked of you** | Requests waiting for your reply, oldest first |
| **My second reviews to close** | **Second reviews to close** | Open requests on cases assigned to you that have their reply, oldest first, then those that can no longer get one |

No reply can come once the reviewer's account is inactive or no longer holds the Pathologist role, or
once the case is assigned to the reviewer. Select such a request to withdraw it, then ask someone else if you
still need an opinion. If the reviewer can reply again, the request goes back to their list. A row says when
a reply was given on an earlier draft. If you replied and the case was then assigned to you, you can only
withdraw that request.

An open request on a case in review is in one person's count at most: the reviewer's while they can reply,
then that of the pathologist the case is assigned to. A request that is still waiting for a colleague is in
none of your figures; the case shows it. If the case's pathologist can no longer take cases, a request that
can only be closed counts for nobody, and the case is under **Unassigned cases** until someone reassigns it.
Only people who hold the Pathologist role themselves have these rows. The panels and figures show no
question, reply, diagnosis or patient detail.

## Sign out a case and issue the report

The case's pathologist signs a case out from its **Pathologist** page. A clinical case has none: [sign
it out from its own page](#sign-out-a-clinical-case). **Sign out** is the main
action only when the case may be signed out now; otherwise the page shows **Not ready to sign out**
with each reason: the case is not [Ready for review](#record-stained-slides-and-mark-the-case-ready),
a remaining part has no diagnosis, there is an open requisition hold, a
[second review](#ask-for-a-second-review) is open, the case is assigned to someone else or to
nobody, or the signer lacks the role or the capability. Signing needs the Pathologist role together with **Can
sign out cases**, which no role implies, and the case must be assigned to the person signing:
nobody signs for another account. A pathologist who will not sign has the case reassigned to the
one who does. The [cytology review](#review-and-issue-the-cytology-report) also checks current
screening for every active preparation. Each active
[intraoperative consultation](#compare-with-the-final-diagnosis-and-resolve-exceptions) needs
a current result, effective clinician communication and correlation by the assigned signer.
Resolve missing or stale work in the consultation history before signing.

**Sign out** opens the sign page with the report laid out as it will be in the PDF and
its version number (`S26-000123-R1`). If a [call log prints](#choose-whether-the-call-log-prints),
check its conversations, placement and recipient warning. When the case has intraoperative
consultations, check their separate report section at every Call log setting. The patient's
name, identifier value and age are not shown there. Holders of Can view patient information can reveal the
name and the clinical age one at a time. Where the laboratory has [remote sites](#record-where-a-report-was-reviewed),
**Where you reviewed it** asks for the one the signer is at. Below the report, the signer enters **Your password** again, and **Authenticator or
recovery code** where the account has an authenticator app, and selects **Sign out**. A password or
code that is not accepted signs nothing, stays in the account's sign-in history and counts toward
the failed sign-in limit. If a slide, a draft, a deficiency or the assignment changed after the page
was drawn, or a record the report names (the patient, an identifier, the client, its site, the ordering
clinician, the laboratory's profile), the case call log, the intraoperative consultation history
or the signer's name, nothing is signed,
even when the change was undone. The page is drawn again from the case as it is now, marked
**Changed**, to read again before signing. The laboratory's profile and its address must be recorded first: the report names
where the work was done. A character the PDF cannot print refuses the signing with a message that
names the field holding it: the report prints Latin with its accented letters and extensions, Greek
and Cyrillic, with their digits, punctuation, symbols and accents, each proven to print as itself;
no-break, thin and other special spaces print as spaces. A letter typed in parts (a letter and a
separate accent) prints when the parts form a single character that the report prints, such as é or
ệ. When they form none, or one it does not print (b with a dot above forms ḃ, which is not on its
list), the signing is refused. On their own, these accents print: ^ ˘ ˙ ˛ ˍ and the Greek ΄ ΅ ͺ ᾽ ᾿
῀ ῁ ῍ ῎ ῏ ῝ ῞ ῟ ῭ ῾; any other accent typed on its own, such as ` ´ ¨ ˆ ˇ or a combining accent, is
refused. Other scripts (Chinese, Japanese, Korean, Arabic and Hebrew among them), emoji and
invisible marks (a zero-width space, a soft hyphen) are not supported yet.

Signing issues the report at once; nothing holds it back. In one step the application freezes the
report's content, renders its PDF, keeps both with SHA-256 checksums, records the sign-off with the
meaning Signed out and an audit event, and moves the case to Signed out. A signed case is closed:
it leaves the worklist, Unassigned cases and the dashboards' open work, and its diagnosis drafts,
assignment and histology no longer change: no grossing, block, photograph, slide, preparation,
staining, check, rejection, send-back or ready-again is recorded on it, and a form opened before
it closed is refused as out of date. If any step fails, none is kept. The report names the laboratory
and the address where the work was done, the case number, the patient, an identifier, sex and age,
the client and ordering clinician, the collection and receipt dates, the clinical history, the
signer and the signing time. The report includes each part's letter and recorded gross
description, plus the diagnosis, microscopic description and comment for remaining parts.
It lists the condition and disposition of failed or rejected parts.

A report version never changes. Its page, reached from **Report versions** on the case's
**Pathologist** page and on the case's own page, shows the number, kind, signer, time and, to
readers of the content, the checksums and the report exactly as signed, with **Download PDF**.
Staff need **Can view patient information** to read the content or download the PDF.
The application records access when staff open the content or download the PDF. Other staff who
may open the case see the version number, signer, time and whether a checksum is recorded.
The application refuses content or a PDF that fails its checksum check. Authorized portal
accounts can download a signed version within their [current grant](#what-a-portal-account-sees). Signing fixes the copy destinations for this version
and can trigger a [report-ready notice](#report-ready-notices). The signed report is available in
the portal before any email is sent.

Leave patient names and identifiers out of diagnoses, descriptions and comments. The report
prints those fields as written.

### Record where a report was reviewed

A laboratory that lets people review digital images and data away from it can print the place on the
report as a code. Laboratory supervisors and administrators use **Setup** > **Remote sites** > **New
remote site** to enter a permanent **Code**, a **Name** signers will recognize and the **Location**
the code stands for. Keep names and addresses out of the code: clients read it. Only those two roles
can open the list, because a location can be a home address.

While the list has an active site, every signing page shows **Where you reviewed it**: sign-out,
gynecologic release, addendum and amendment. It starts at **At the laboratory**. A signer who is
elsewhere chooses the remote site before entering their password. The report then prints **Reviewed
remotely** with the code and the version signed from there, such as `Remote site RS-01
(S26-000123-R1)`. An addendum also lists the remote reviews named on the version that
supplies its shared findings, and an amendment those of the version it replaces as well, whether or
not its own signer was at the laboratory. The choice is fixed once
signed and later versions repeat it, so check it first. If it was wrong, say so in an addendum.

**Used by** on the list, and on each site's page, names who signed from it, how many versions and
when. If a site moves, retire it with a reason and add another, so the code on earlier reports still
points to the right place. The laboratory decides which work may be reviewed remotely and by whom.
The application does not check. In the United States, the CMS memorandum on remote review
(QSO-23-15-CLIA, revised 2026-10-14) does not cover glass slides or cytology images.

### Download a report as data

Each signed version can also be downloaded as a JSON file, which another system can read. It holds
what that version's PDF prints, so treat it as patient information. The
[format guide](report-data.md) describes it for the people who set up the other system.

- **Staff** with **Can view patient information** open the version and select the file next to
  **Report data**.
- **Portal accounts** open the case and choose the file under **Report data**. They can download
  the versions whose PDF they can download.

Each download is recorded as access to the patient's information, as a PDF's is. The application
refuses to send a file if the signed content fails its checksum check.

The receiving system may need a code for each section. Laboratory supervisors and administrators use
**Setup** > **Report section codes** > **Edit section codes** to enter the codes they agreed with it,
the address of the code system if they come from one, and a reason. Leave a section blank if it has
no code. The software ships no codes. A change applies to reports signed after it. Earlier reports
keep the codes in force when they were signed, or none.

### Send signed reports to another system

An administrator can have the [data file](#download-a-report-as-data) of every signed report written to
a folder that another system, such as an interface engine, collects from.

1. Whoever runs the server [prepares the folder](operations.md#export-targets) and decides who can
   read it. Each file identifies the patient.
2. The administrator opens **Setup** > **Export targets**, selects **New export target** and enters a
   name and the folder's name. **On the server** says whether the folder was found.
3. From then on every signed report, addendum and amendment is queued for the target when it is
   signed. Earlier reports are not. The scheduled jobs write the file, usually within minutes.

**Setup** > **Outbound messages** lists each report and target. **Sent** means that the file is in the
folder, not that the other system has read it. If a file cannot be written, the software tries again
for about 16 hours and then marks the message **Failed**. The Administrator's dashboard counts failed
messages. Correct the problem, open the message, select **Resend message** and give a reason. The first
message stays in the history. A message that was sent can be resent the same way.

Files can arrive in another order than the reports were signed, and a file can be written twice under
the same name. The receiving system should go by the version's number and what it says it replaces.

When an administrator retires a target, later reports are not queued for it and messages still waiting
are marked **Not sent**. Demonstration cases are not sent either, except in the public demonstration.

The synthetic demo has one target. Sign a demonstration case, then open **Outbound messages** as
`demo_admin` to see it queued. It waits until the scheduled jobs run, and fails after eight attempts
if the deployment has no folder for it.

## Queue reportable tumors for a registry

A laboratory can keep the list of tumors each registry asks it to report. Signed reports that match
wait in **Reportable cases** until someone records what became of them. The software ships no list and
no deadline, and sends nothing to a registry.

1. A supervisor or an administrator opens **Setup** > **Reportable tumor lists**, selects **New list**
   and enters the registry and the document its list comes from.
2. **Add rules** takes codes or text, one on each line. A rule matches one diagnosis code, the codes
   that start with it, or text in the diagnosis. Codes come from the laboratory's own
   [code systems](#code-systems).
3. From then on, each report is matched when it is signed. Reports signed earlier are not, so check
   those another way.
4. Pathologists, pathologists' assistants and supervisors open **Records** > **Reportable cases**, the
   oldest first. Open a case, read its report, and select **Record report** with the date and how it was
   reported, or **Record as not reportable** with the reason.

Text is found anywhere in the diagnosis and in an addendum's text and results, in capitals or not, also
inside a longer word. "Carcinoma" finds "adenocarcinoma", and also "no carcinoma". Hyphens and spaces
differ, so enter both "in-situ" and "in situ". Codes match only the diagnoses someone
[coded](#code-part-sites-and-diagnoses) before sign-out. A diagnosis changed by an amended report keeps
its earlier codes, and gynecologic reports have none, so add text rules too. The microscopic
description, the comment, marker results, an intraoperative consultation and the codes of a part's site
are not read.

A case waits once for each registry. Every later report of a case that was queued before, addendum or
amended, is queued again, even if it does not match. It takes the place of one still waiting and keeps
its waiting time.

**Return to queue** takes back an outcome with a reason. The entry's history keeps both. Rules are never
changed: retire one with a reason and add another. Cases already queued stay in the queue.

In the demonstration, sign DEMO-REQ-003 as `demo_pathologist`. Its keratosis matches the invented list, so
the case waits in **Reportable cases** and on the supervisor's dashboard.

## Sign an addendum

An active staff account with the Pathologist role and **Can sign out cases** can sign an addendum
to an unreplaced report version on a signed-out case they can access. A qualified colleague can
sign under their own name. An addendum adds information to the signed case. For results from a completed
further-work order, start with [Add addendum on the order](#after-sign-out). To issue a
[local send-out summary](#sign-a-local-send-out-summary), start from **Original reports** on the
numbered send-out. To correct a printed detail, [amend the report](#amend-a-signed-report).

1. In **Report versions**, open the exact version to supplement and select **Add addendum**.
   An original, addendum or amendment can be supplemented more than once while it remains
   unreplaced. For a replaced version, follow **Replaced by**.
2. Enter **Addendum text** and any **Further-work results**. Leave patient names and identifiers
   out of both fields. Select **Review addendum** and check the target, proposed version number,
   signer, wording and copy recipients. Check any [call log](#choose-whether-the-call-log-prints)
   and its recipient warning. Use **Edit text** to make changes and review again.
3. Enter **Your password** and an **Authenticator or recovery code** if the account has an
   authenticator. Select **Sign addendum**. The newly signed version opens immediately. Under
   **Addendum to** it shows the new information and signature separately from the shared
   findings and their attribution. Those findings come from the original until an amendment
   is signed, then from the latest amendment, even when you supplement an older version.

If another version is signed, a copy recipient is withdrawn, or the call log or its print
placement changes before you sign, review the current proposal again. The form keeps your text
while you still have access. Enter the password and any
code again. If the selected version cannot be verified, tell your administrator. The application
keeps a new version only when the entire signature and release succeed.

The case's **Pathologist** page keeps the original sign-out and shows the latest version
separately. Versions link to the one they supplement and to any addenda that supplement them.
Earlier PDFs stay as issued. When an addendum supplements an earlier addendum, follow its
link to read the earlier addition.
Staff still need **Can view patient information** and any required first-reveal confirmation
to open the signed content or download its PDF. The addendum review itself omits patient identity.

## Amend a signed report

You need an active staff account with direct **Pathologist** membership and **Can sign out cases**.
You can correct an unreplaced original, addendum or amendment on a signed-out case you can
access, including one a colleague signed. Only the person who opens a draft can edit, review
or sign it. **Can view patient information** and any required confirmation are needed to
see or edit identifying fields, review or sign an identification correction, read signed
content or download a signed PDF. Emergency access does not provide this permission.

To replace local wording for an outside report, follow
[Correct a signed send-out summary](#correct-a-signed-send-out-summary).

### Set amendment categories for your laboratory

Laboratory supervisors and administrators use **Setup** > **Amendment categories** > **New
amendment category**. Give each category a permanent **Code** and a **Name** suitable for clients.
The software supplies categories only in the demonstration. Use **Edit** to rename or retire a
category with a reason. Signed reports keep the wording they used. If a category changed while
a draft was open, choose a current category, save and review again.

### Open, save and sign the amendment

1. Open the exact version under **Report versions** and select **Amend report**. Check
   **Replaces** and **Source report**. The source is the original until the first amendment, then
   the highest-numbered amendment, including one that corrected only the call log.
   It supplies the shared printed details even if you are replacing an older version. An amendment of an addendum, or of its replacement, carries
   forward that addition's text, results and original attribution. Read other addenda separately.
2. Choose a **Category**, enter a **Reason** and select **Open amendment**. Use wording clients
   can read and keep identifying details out of the reason and narrative fields. The draft is
   private and releases nothing. Resume it from **Amend report** on the same version or from
   **Worklist** > **Amendments**. **My amendments not signed** on the Pathologist dashboard
   opens the same work. A draft with a saved identification correction, a saved send-out
   selection or a required send-out review appears only while you have **Can view patient
   information**. A draft with a saved gynecologic findings correction requires **Can supervise
   cytology**. If the needed grant returns, the draft can reappear. Ordinary amendments
   use the permissions for the fields they change.
3. Enter replacements for the printed diagnosis or comment by part group, site by part, or
   collection date, collection time or clinical history. Use the appropriate **Clear** box to
   remove optional wording. If **Source report** includes **Consultation on outside material**
   or **Clinical results**, you can clear the optional printed site in **Part sites**. For example, leave **Site (A)**
   blank and select **Clear site (A)**. The part, its diagnosis, the case and earlier signed
   versions stay as recorded. Other workflows require replacement wording for a site correction.
   To correct a printed name or identifier, select **Edit patient
   identification** before typing other changes. Confirm it is you if asked. Enter identifying
   details only in those fields. Select **Save changes**. A collection date change keeps the age
   printed on the signed report. A correction with a collection time uses the laboratory's
   time zone at save through signing. To correct printed conversations, open **Call log** and
   make any case log correction there first. Back on the amendment, select
   **Correct printed call log** and **Save changes**. This can be the only correction.
   The printed conversations must differ from the version under **Replaces**. A placement
   change alone is insufficient. The **Cytology adequacy** section is available on
   [non-gynecologic cytology reports with recorded preparation review](#review-and-issue-the-cytology-report).
   For [gynecologic screening reports](#review-and-sign-the-gynecologic-report), choose
   replacement wording under **Gynecologic findings**. For a clinical case, choose a
   [corrected result](#correct-a-signed-clinical-result) under **Clinical results**.
4. Select **Review amendment**. Check the version it replaces, the shared source, the new number,
   category, reason, changed fields, signer and recipients. Every amendment uses the
   current [call log setting and conversations](#choose-whether-the-call-log-prints).
   Check the placement and recipient warning if it prints. If the replaced issue printed
   a log and the new issue omits it, review **Call log removed**. Enter **Your password** and an
   **Authenticator or recovery code** if the account has an authenticator. Select **Sign
   amendment** to issue the PDF and open the signed replacement. The previous reports and PDFs
   stay as issued, with **Replaces** and **Replaced by** links on the version pages. Use
   **Latest shared findings** in **Report versions** to find the corrected shared report.
   The case stays signed out and keeps its existing patient link, diagnosis drafts and assignment.

Leaving the editor discards unsaved entries. If the shared source changes, check the new source,
adjust your corrections, confirm the source and save again. A new version, recipient change
or change to the call log or its placement can make the review stale. Review again before signing.
If someone replaces your target first, your draft leaves the queue. Follow **Replaced by** and decide which version now needs a
correction. Proposed changes stay with the earlier draft.

### Record who was told about an amendment

Accessioning and client services staff, laboratory supervisors and administrators can record
human contact for an amended version on a case they can access. On the Accessioning and client
services dashboard, **Amended reports without a client notice** opens **Amended reports** with
**Client not told** selected. Each amended version with no current contact counts once, including
a replaced amendment. The oldest is measured from signing.

On the signed amendment, open **Amendment contacts** and select **Record client contact**.
Check the ordering organization and site. In **Told by**, select the staff member who made the
contact. For **Client contact**, select an active directory contact serving the site or the
whole ordering organization. Choose the **Method**. Enter the actual **Contact time**
in laboratory time, from original sign-out through now. Someone may have been told about the
error before the amendment was signed. Record each person separately. One current contact clears
the version from the queue. Follow your laboratory's policy for any other people who need to
be told.

Use **Correct client contact** or **Void client contact** with a reason to correct the history.
A void puts the version back in the queue if no current contact remains. If the form is out of
date, reopen the history before saving. Contacts stay private to staff with access. Automated
email notices, portal access and recorded deliveries have their own records. The contact entry
records who was actually told and sends nothing.

## Correct, move or cancel a case

Accessioning and client services staff and supervisors correct what was recorded at accessioning,
each time with a reason; the correction keeps what it replaced, who made it and when, and the case's
history lists it with the values before and after.

1. On the case's page select **Correct details** to correct the site, the ordering clinician, the
   submitter's reference, the priority, the collection date and time, the receipt or the clinical
   information. A new collection date copies the patient's sex and age on that day again. The
   client organization is not corrected: a case accessioned for the wrong organization is cancelled
   and accessioned again.
2. Select **Correct** beside a part to correct its site, laterality, procedure, fixative, containers,
   pieces or times. Its container label is shown and corrected only by staff who hold **Can view
   patient information**, and opening the form with it is a recorded reveal.
3. **Cancel case**, with a reason, keeps the case's number, parts and history and takes it out of
   the grossing, microtomy and staining queues, the worklists and every other list of work; no
   diagnosis is drafted on it any more. Its page says Cancelled; it is not reopened. Any emergency
   access in force on it ends, and the use still awaits its review.
4. A supervisor selects **Move to another patient**, finds the patient by number or identifier,
   checks both patients (holders of Can view patient information reveal each name and date of birth,
   each reveal recorded), gives a reason and confirms. The case takes the new patient's sex and age
   on its collection day, and the case's history and both patients' histories record the move by
   their numbers, never a name. Any emergency access in force on the case ends: it was started for
   the other patient.

A page opened before someone else's change saves nothing: it is drawn again with the case as it is
now and the details you changed applied, and a detail someone else changed too is shown with both
values for you to decide. A case moved to another patient meanwhile is named by that patient's
number before anything you typed is offered again. Each page carries a signed record of what it
showed you, which the server checks when you save: for you, for that case or part, and for at most
12 hours. That includes how each choice it showed read when it opened (the case's site, clinician,
priority and receiver, a part's procedure and fixative, the priorities, procedures and fixatives
offered, and on a move each patient's sex): one renamed before you save, or a list offered that
changed, is shown as it reads now before anything is saved.
Case corrections, patient moves and cancellation apply to open cases. To correct a printed
detail after sign-out, [amend the signed report](#amend-a-signed-report). Leave patient names
and identifiers out of reasons.

## Copy-to clinicians and report delivery records

Accessioning and client services staff, laboratory supervisors and administrators can choose
copy recipients, withdraw selections and record manual deliveries. The laboratory decides who
may receive a copy.

### Add or withdraw a copy recipient

1. On the open case, select **Copy recipients**, then **Add copy recipient**. Search for the
   clinician's active organization link. Check the exact organization and site, or **Whole
   organization**, and select **Portal**, **Print** or **Fax**. The original order stays separate.
2. Select **Review recipient** and check the clinician, organization, site and method together.
   For **Portal**, confirm **Share this case now**. Eligible accounts can immediately see the
   case, patient name and progress, including while the case is in progress. With current access,
   they can download its signed reports, including later addenda and amendments. A replacement
   PDF can contain corrected patient identification. Each PDF shows the patient details and ordering information signed
   for that version. Print and Fax create manual work at sign-out.
3. Select **Add copy recipient**. If the case or recipient details have changed, review the
   current case and destination before confirming again. **Sign out** shows the copy destinations
   separately from the report. An unavailable selection must be withdrawn before signing.
   If a clinician's organization link ended and was restored, make a fresh selection.

Use **Withdraw copy recipient** with a reason to end any selection before sign-out. After
sign-out, only a Portal copy can be withdrawn. Withdrawal ends that route immediately and
stops pending notices that rely on it. The ordering route and other eligible Portal copies can
still give access. After signing, the saved organization and site govern the copy, subject to
current portal grants. Addenda and amendments use the original signed destinations except
withdrawn recipients. Withdrawal ends that Portal path for all versions, including notices on retry.
A directory change cannot redirect a signed destination. If the system clock moves back,
a withdrawal can show the same time as the selection or latest signature and still takes
effect immediately. Cancelling an open case or moving it to another patient ends existing selections.
Moving the case back requires fresh selections.

### Record a print or fax delivery

From the signed version, open **Report delivery**. Under **Destinations**, match the version,
clinician, organization, site and method. Deliver the copy outside the application. Staff who
need the PDF must have **Can view patient information** and confirm their identity when the
laboratory requires it. Signing starts separate print and fax delivery work for each version.
Record delivery of each signed version even if you delivered earlier issues to the same
destination.

Select **Record delivery** on the destination's row. **Sent by** defaults to you. Select another
active staff member if they sent it. Enter the actual **Sent at** in laboratory time, from that
version's signing time through the current time. Include seconds for delivery in the signing minute. If a local time
occurs twice when clocks change, select the occurrence using its UTC offset. Enter and confirm
the actual fax number, postal address or hand delivery location in **Destination used**. Keep
patient names and identifiers out of the entry. The application records both the sender and
who entered the delivery.

Use **Correct delivery** to record a corrected detail for the same destination. Confirm the
destination used again and give a reason. **Void delivery** requires a reason and puts that
destination back on the waiting list. Recording again after a void also requires a reason. Earlier
entries and the signed version stay in the history. An out-of-date form must be reviewed again.
If the system clock is earlier than the signature or latest entry, wait for it to catch up before
recording, correcting or voiding a delivery.

### Find report versions awaiting delivery

Under **Work** on the Accessioning and client services dashboard, **Report versions not
delivered** opens **Versions not yet delivered by hand**. Each signed version counts once while
any Print or Fax destination is waiting, including after a void. The list opens oldest first by
signing time. Use **Priority order** to find versions ahead of the laboratory's default priority.
Select a version number to see the remaining destinations in **Report delivery**. Demonstration
versions are marked.

### Follow up on unopened reports

A practice that reads its reports in the portal can miss one: the notice did not arrive, or the one person
who reads reports is away. **Reports not opened**, in the sidebar, lists the signed versions that no portal
account of the ordering organization has opened. Accessioning and client services staff, supervisors and
administrators can open it.

An administrator sets **Days before an unopened report counts as late** in **Laboratory profile**, with a
reason. It starts unset. A version is late when more than that many calendar days have passed since it was
signed, in the laboratory's time zone. With a limit of 3 days, a report signed on the 1st is first late on
the 5th. An amendment of a version nobody opened keeps the time of the version it replaces.

1. On the **Accessioning and client services** dashboard, select **Reports not opened past the laboratory's
   limit** under **At risk**. Without a limit, or to see every version that waits, open **Reports not
   opened** from the sidebar. The oldest is first.
2. Select the version number to open **Report delivery**, then open the case. Call the practice, give the
   case number and ask them to open the report. If the list says **No portal account of the ordering
   organization can open it now**, send the report another way or have the practice's access renewed.
3. Record the call in the case's [Call log](#record-significant-findings-and-communications) as an
   **Ordinary communication**.

The call does not take the version off the list. It leaves when:

- an account of the ordering organization, at any of its sites, opens the case page that shows the version or
  downloads its PDF or data file;
- an amendment replaces it. The amendment is then listed in its place;
- a print or fax delivery of the version is recorded to the whole ordering organization, or to the site that
  ordered. Voiding that delivery lists the version again, unless an amendment has replaced it.

A copy sent to a destination that was not chosen before sign-out cannot be recorded as a delivery, so it does
not take the version off the list either.

**Report delivery** shows when the practice first opened a version, not which account did. Opening a report
does not prove that anyone read it. The list leaves out a report signed while no account of the practice had
access, even if access is given or renewed later, and every report signed before the application followed
openings. Reading by staff or by another organization that received a copy does not count.

## What a portal account sees

A portal account signs in at the same page and lands on **Home**. It shows the
organization's details, the sites and contacts the grant allows, and how to reach the
laboratory. Ask the laboratory to correct anything on file or to change the grant.

A current whole-organization grant covers non-cancelled cases ordered by or explicitly shared
with that organization by Portal copy. A grant for selected sites covers only cases ordered for or
shared with a site that is both active and listed in the grant. A route without a site requires
whole-organization access. Access is specific to the named organization and site. With no current
grant, including after its last day, Home shows organization details and active contacts who serve
the whole organization. Cases, reports and sites are unavailable.
The portal keeps staff notes and site instructions private.

### Find cases and download signed reports

1. Open **Cases** and search by the full case number or words from the patient's name. On a
   phone, use **Filter and sort**. The result shows the case number, patient name, collection
   date and status. **Your reference** is shown and searchable by full reference only when your
   current grant also gives you access through the order.
2. Select the case number to open **Signed reports**. The case page shows each version you
   can access, with its signer and signing time as issued. **Latest** marks the newest visible
   version. Follow **Replaced by** and **Replaces** when both versions are available. After
   an amendment, read **Current shared findings** with each version marked **Added findings
   still apply**. **Withdrawal explanation** marks a version with a signed explanation of
   an outside report withdrawal. Read that wording in its PDF. **Addendum to** and
   **Supplemented by** link available versions. Before sign-out the page shows **No signed
   report yet**.
3. Select **Download PDF** on the case page or next to a signed report in the list. If the
   laboratory cannot verify the PDF, contact it for a copy. A case or PDF outside your scope
   appears missing, even from an older link.
4. If another system needs the report, choose the JSON file under **Report data** on the case page.
   See [Download a report as data](#download-a-report-as-data).

Each signed PDF keeps the printed identity and findings as issued. **Case details** uses the
current patient record, so it can differ from the PDF. The portal records the patient names
shown, cases and versions opened, and report downloads as access by the client account. Search
terms stay out of page addresses and saved preferences.

### Submit an order in the portal

A supervisor, an administrator or accessioning and client services staff first let the account
order: on the organization's page open the account's **Portal access** and choose the clinician in
**Submits orders for**. The clinician must be active and linked to the organization or one of its
sites. Clear the field to end ordering. Access to cases and reports alone gives no right to order.

1. In the portal open **Orders** and select **New order**. The clinician the account orders for is
   named at the top.
2. Enter the patient, the examination requested, the collection date and any clinical
   information. Give the date of birth, or your patient number when it is not known. Choose the
   site the specimens come from.
3. Describe each specimen, with **Add specimen** for the next, and select **Submit order**. The
   order gets a request number starting with RQ. It cannot be changed afterwards.
4. Select **Download requisition**, print it and send it with the specimens. To correct or
   withdraw an order, contact the laboratory and give the request number. Staff then
   [close the order](#close-or-reopen-a-portal-order), which says Withdrawn or Replaced from then on.

Staff who accession cases find the order under **Portal orders** by its request number. The page
shows the request and its specimens. The patient's details are on the requisition, which needs
**Can view patient information**. When the specimens arrive,
[accession the case from the order](#accession-a-case-from-a-portal-order). If they already have a case,
[link the order to it](#link-a-portal-order-to-a-case-accessioned-without-it). The practice then sees
the case number on the order.

### Check work on portal Home

With whole-organization access or at least one active site in the grant, **Work** appears above
the organization directory. Each count opens its matching **Cases** queue. **Cases in progress**
includes cases still open from receipt, including those marked **Received** or **On hold**. Its oldest case is
measured from receipt.

**New reports** opens **Not opened by me**. It counts individual versions signed today or in the
preceding 29 dates in the laboratory's time zone, through the time under **Calculated**. It counts
a version until this account opens the case page showing it or downloads that version's PDF.
Browsing **Cases**, opening an email or another account opening the report leaves the count
as it was. The oldest version is measured from signing.

**Addenda and amended reports** opens **Addendum or amended**. It counts recent addenda and
amendments you can access in the same window, including ones you already opened. Each version
counts once and the oldest is measured from signing. An unopened version also appears in
**New reports**. Select **Queue definitions** for details.

### Check a requisition hold in the portal

Under **At risk** on **Home**, **Cases held for a requisition problem** opens **Cases** with
**On hold** selected. You can also select **On hold** from the **Queue** filter. Each case
appears once if it or any of its parts has an open hold. The same case also counts under
**Cases in progress**. The oldest hold is measured from when the laboratory raised it.

Open the case to read the laboratory's reason labels and contact the laboratory for the next
step. Laboratory staff record confirmation when they reach you. The portal shows the
labels for active holds and keeps notes, contact and decision history, and authorization files
private.

### Report-ready notices

Signing a report can send an email with the laboratory name, case number and a link to the
portal. The subject includes **Addendum ready** or **Report amended** for those versions.
Recipients can qualify through the order or a current Portal copy for that version. They
include active portal accounts with notices on and a grant that covers the destination. Active **Results and reports**
contacts with a valid email address also qualify if they serve the destination's active site
or the whole organization. A directory contact needs their own portal account and grant to
open a report.

A portal account starts with notices on. In **Report notices** on **Home**, select
**Turn off notices** or **Turn on notices** to change the saved choice. You can make this choice
without a current grant. If the setting changed since you opened Home, review the current
setting and try again. The application records the change. Portal access and security emails
follow their own rules.

The mailer combines recipients sharing a mailbox for the same version and prefers an eligible
portal account. An active portal account's opt-out blocks that shared mailbox across the
participating organizations, even if the account has no current grant. At each attempt the
application checks the queued recipient's current address, eligibility in the original
organization and the mailbox opt-out. Notices queued before copy recipients were introduced
continue to use the ordering organization alone. Turning on notices or adding a recipient
later applies to future releases. Email stays off in the demonstration. See
[email setup and retries](operations.md#email).

## Announcements

Administrators publish notices from **Announcements** for staff (the dashboard), clients (the
portal home) or the sign-in page. A notice has a title, a message, an importance and an optional
start and end time. Status (Scheduled, Showing, Ended or Withdrawn) is worked out from the times
and cannot be set by hand. **Withdraw** stops a notice at once and cannot be undone. The sign-in
page is public: put nothing about clients or the laboratory's operations there.

## Account administration

Only an account with Staff and Superuser status opens **Accounts & roles**. There a superuser
creates and changes accounts (name, email, organization for a portal account, roles, Active),
sets a person's password, ends sessions and removes a lost authenticator. A role group's page
holds its permissions; its members are chosen on each account's page.
Every save asks for confirmation (Confirm it is you) and is recorded with the values before and
after, never a password.

- **Deactivate** an account instead of deleting it. The page shows what the account holds, asks
  for a reason, ends every session of the account and records what it held. Roles and portal
  access stay on a deactivated account and give nothing until it is made active again.
- **End sessions** ends every session of an account without deactivating it, with a reason.
- **Mark a password as compromised** when someone else may know it: its sessions end, the
  password no longer signs the account in on its own, and the person must choose a new one.
- Where the deployment sends email, the account holder is told when an authenticator app is added
  or removed, when recovery codes are issued, and when a superuser marks their password.

## Time zones and notifications

Forms and pages use the deployment's time zone (`TIME_ZONE`). The laboratory profile records the
zone selected at setup; an administrator can align the profile's copy with
`setup_lab --sync-timezone`. Email notices identify the change and tell the recipient to sign in;
they never carry record content. A notice is recorded with the change and sent after it commits;
a failure leaves the change in place and the scheduled jobs retry it. With email off, notices are
recorded as not sent. [Report-ready notices](#report-ready-notices) use the same delivery queue.

## The public demonstration

The demonstration has example records for "Example Pathology Laboratory": one staff account per
role (`demo_admin`, `demo_supervisor`, `demo_pathologist`, `demo_pathologists_assistant`,
`demo_histotechnologist`, `demo_cytotechnologist`, `demo_client_services`, `demo_billing`) and two
portal accounts. `demo_client` belongs to Example Dermatology Associates and sees its whole
organization; `demo_client_site` belongs to Example Community Hospital and sees only its Outpatient
surgery center until a last day about three months ahead. The other client organizations are
Example Digestive Health Practice, Example Women's Health Clinic, Example Health System (the
community hospital's parent), Example Reference Laboratory and an inactive Example Former Client.
Invented patients (family names beginning "Demo-", identifiers beginning DEMO, each marked
Demonstration beside its number) show identifiers from two issuers, one naming an external system, a corrected identifier,
an estimated date of birth, a patient named by an identifier alone and an inactive patient. Every staff account except `demo_billing` holds Can
view patient information, so both views of a patient can be seen. `demo_supervisor` also holds
**Can review access records**, and `demo_pathologist` holds **Can sign out cases**.
Open Access review as the supervisor. The demo starts without signed reports. Sign in as
`demo_pathologist` and open **Worklist**. In a fresh demo, select the one case marked
**Ready for review**. You can also search **Cases** for `DEMO-REQ-003` and open its
**Pathologist** page. Select **Sign out** and enter the shared password.
Then sign in as `demo_client` and open
**New reports** or find the case in **Cases** to download the PDF. The demo records report
notices as unsent. To try an addendum, return to the signed version as `demo_pathologist`.
Select **Add addendum**, enter synthetic text, review it and sign with the shared password.
As `demo_client`, open **Addenda and amended reports** on **Home** and follow the version links
on the case page.

As `demo_pathologist`, open the original version again and select **Amend report**. Choose the
demo category **Other information relevant to care corrected** and correct a printed part site
with invented wording. Save, leave the page and resume from **My amendments not signed**.
Review and sign, then check the replacement link from the original. As `demo_client`, open
**Addenda and amended reports** and download the amendment. As `demo_client_services`, use
**Amended reports without a client notice** to record a simulated contact for that exact version.
As `demo_supervisor`, open the signing month under **Amended reports** in **Quality indicators**
and check the amendment activity in **Access review**.

The same synthetic case has a Print copy for Example-Moreno at the Northside office and a Fax copy
for Example-Hale at the whole organization. After sign-out, sign in as `demo_client_services`
and select **Report versions not delivered**. Open the signed version and record one simulated
delivery with an invented destination. The version still appears in the list. Record the other
and the version leaves the list. To try Portal sharing before sign-out, add a Portal copy to the same case for Mei Example-Tanaka
at Example Community Hospital's Outpatient surgery center. Sign in as `demo_client_site` and
open **Cases in progress**. To check the case after sign-out, return to that account and open
**New reports**.

Sign in as `demo_supervisor` and open **Quality indicators**. After the pathologist signs,
select the count under **All first sign-outs** for the signing month. On a fresh dashboard,
**Delayed cases** in the **In histology** row opens a case past the demo's 20-day limit.
This limit is an example.

To try [previous-case review](#review-and-link-previous-cases), start with a fresh demo. Sign in as
`demo_pathologist` and find `DEMO-REQ-016` in **Cases**. On its **Pathologist** page,
select **Take this case**, add a diagnosis for part A using invented wording, then
select **Sign out** and confirm with the shared password. Find `DEMO-REQ-001` next.
Take that case and select **Add a diagnosis**.
Under **Previous cases**, find the signed diagnosis from the earlier case. Select its case
number to check the report version in a new tab. In the editor, choose **Link previous case**
beside the earlier case, enter a synthetic reason and save. Reopen the diagnosis editor to
see **Review or withdraw link**. Record a withdrawal and check **Previous-case link
history** on the current case's **Pathologist** page.

To try requisition follow-up, sign in as `demo_client_services` and open **Deficiencies**.
`DEMO-REQ-004` has a part hold, a prior decision and a contact attempt. `DEMO-REQ-005` has a
whole-case hold. **Oral requests** includes a recent request and an older one past the
demonstration's one-day limit. Sign in as `demo_client` or `demo_client_site` and open the hold
queue on **Home** to see which example the portal grant covers.

To try a [late portal order](#follow-up-on-late-portal-orders), sign in as `demo_client_services` and select
**Portal orders past the laboratory's limit**. One order waits longer than the demonstration's 7-day limit.

To try [unopened reports](#follow-up-on-unopened-reports), sign a case of Example Dermatology
Associates as `demo_pathologist`, then sign in as `demo_client_services` and open **Reports not opened**.
Open the case as `demo_client` and the version leaves the list. The demonstration's limit is 3 days and it starts each day
without signed reports, so its dashboard figure reads 0.

The sign-in page lists the shared accounts and their password. `demo_admin` keeps a private
password. A daily job erases the database and seeds it again, so
nothing entered there lasts ([Public demonstration](operations.md#public-demonstration)). Use
synthetic data only. Sign in as the demonstration supervisor and search **Cases** for the complete
submitter’s reference DEMO-REQ-001. Open the result, then select **Grossing** or **Slides** and
**Print labels** to try the demonstration layouts. To try scanning the same case, enter the
full printed identifier in **Scan**, or open **Scan at grossing** from the part on **Grossing**.

In the same case, open the first part under **Material custody**. The demonstration starts it
at **DEMO-GROSS · Demo grossing bench**. In **Grossing**, open **Scan at embedding** for block A1.
Choose **Demo grossing bench** in **Verify at location** and enter the block's full identifier.
Return to **Material custody** and open the block's **Custody history**. The embedding check
records the bench and your handling. Select **Record handling** to hand the block to the demo
histotechnologist at **Demo slide cabinet**. Then use **Correct handling** to set the location
to **Unknown** with a reason such as “Destination entered in error.” The correction and the
original handover are both readable and the handover time is preserved. To try retirement,
record another move to the cabinet and then retire it in **Setup > Locations**. The block
still shows the cabinet, now marked **Retired**, and can be moved from it.

Sign in as `demo_histotechnologist` and open **Processing runs**. Search for **Demo processor B**.
Its open run expects cassettes from DEMO-REQ-001 and DEMO-REQ-012. The counted cassette has a repeat
scan and a saved embedding entry. Follow **Other processing runs** to see the earlier ended run
for **Demo processor A**. Back on the open run, check the missing cassette or open
**End processing run** to preview the roster. Select **Cancel** to leave the run open.

### Try the call log in the demonstration

- Sign in as `demo_pathologist` and open **My significant findings without a call**.
  In **Outstanding findings**, select the case number for `DEMO-REQ-014` to open
  its **Call log** and see **Outstanding**. Compare it with `DEMO-REQ-013` by searching
  for that submitter's reference in **Cases**. Open the result and select
  **More** > **Call log** to see **Communication recorded** and the
  seeded phone exchange with **Read back** set to **Yes**. As `demo_supervisor`, open
  **Significant findings without a call** for the outstanding case and then
  **Quality indicators** > **Significant findings communicated**. For the month of the
  flags, open **Call recorded** and **No call recorded** to compare the two flag records.
- As `demo_pathologist`, open **Clinical findings without a call**, or as
  `demo_histotechnologist`, open **Clinical results to review** and select **Outstanding
  findings**. Select the case number of `DEMO-REQ-CLIN-01` to see the flagged prothrombin time.
  Its result is on the case, under **Clinical tests**.
- As `demo_histotechnologist`, open **Clinical tests to perform**. `demo_supervisor` returned the rubella
  result of `DEMO-REQ-CLIN-01`. Select **Answer return** to correct it or confirm it.
- To try answering the outstanding flag, return to `DEMO-REQ-014` and select
  **Record communication**. Choose the outstanding finding and an eligible directory
  recipient. For a simulated phone exchange at the exact flag time, select
  **Use the finding’s exact flag time** and leave **Communication time** blank.
  Enter synthetic wording and choose a read-back answer. After saving, the case leaves
  the outstanding list. Void that entry with a synthetic reason to see the case return.
- In a fresh local demo where you have the private `demo_admin` password, set
  **Call log on reports** to **After diagnoses**. On the separate ready-to-sign case
  `DEMO-REQ-003`, record a synthetic **Ordinary communication** with an eligible recipient.
  As `demo_pathologist`, open **Sign out**, check the call section and warning, and sign.
  Use **Correct communication** in the case log to change the synthetic wording. Open the
  signed version and select **Amend report**. Choose a category and give a reason. Select
  **Open amendment**, check **Correct printed call log** and select **Save changes**.
  Review and sign the amendment. Download both PDFs to compare the earlier wording
  and the correction.

To try a snippet in a freshly seeded sealed demo, sign in as `demo_pathologist`. In **Cases**,
search for `DEMO-REQ-003`, open the case and select **Pathologist**. Open **Change** for the
diagnosis of part A. At the end of **Comment**, start a new line and type `/DEMO-NOTE`. Press
**Alt+Enter** or tap **Insert snippet** to see it become “Demonstration comment.” Select **Cancel**
to leave the example draft as it was. [Set up and use text snippets](#text-snippets-for-gross-and-diagnosis)

### Try further work in the demonstration

Use a fresh demonstration database. The seed adds the orders when it creates the example
case. Existing visits and changes to the example remain until the demo resets.

1. As `demo_pathologist`, open **Cases**, enter `DEMO-REQ-017` in **Search** and select **Apply**.
   Select the matching case number, then **Pathologist**. **Further work** shows order 1
   completed and order 2 waiting for output. As `demo_supervisor`, **Work in progress by stage**
   shows one case at **Further work**.
2. As `demo_histotechnologist`, select **Levels and recuts** in the dashboard's
   **Further work to cut and stain** table. In the filtered list, select the number for
   order 2. Select **Record output** and confirm the identifier ending in `A2-2`.
   Follow **Staining and checking**, select the new slide under **To stain** and choose
   **Record stained**. Select the slide under **To check** and choose **Record checked**.
   The order shows **Completed**.
3. Return as `demo_pathologist`. `DEMO-REQ-017` is now **Ready for review**. As
   `demo_supervisor`, the **Further work** row has no waiting case.
4. To try work after sign-out, find `DEMO-REQ-003` in **Cases** as `demo_pathologist`.
   Open **Pathologist** and sign out with the demonstration password. Open the newly signed
   version and select **Order further work**. Review
   **Report version**, choose an active block and **Unstained slide**, enter a synthetic
   reason and place the order.
5. As `demo_histotechnologist`, select **Levels and recuts** in the same dashboard table.
   Select the new order number, then **Record output**. The order gets a separate identifier
   and moves to **Awaiting addendum**.
   As `demo_pathologist`, open it from **Worklist > Awaiting addendum**, select **Add
   addendum**, and enter synthetic wording in **Addendum text** and **Further-work results**.
   Review the target and the order and output numbers, then sign. Check **Issued in**
   on the order and **Results from order** on the new version. You can still open the
   original version and its issued PDF.

### Try a marker panel in the demonstration

On a fresh demonstration, sign in as `demo_pathologist` and find `DEMO-REQ-016` in **Cases**.
Open **Pathologist** and select **Take this case**. In **Order further work**, select
**Demonstration marker pair** (`DEMO-PAIR`) under **Marker panels**. Review the IHC and ISH
members in that order, choose the block whose identifier ends in `A1`, and order with a
synthetic reason. The first order opens with a link to the second. The demo provides the
panel definition and starts this case with no submitted panel orders.

### Try marker results in the demonstration

On a fresh demonstration, sign in as `demo_pathologist`. Open **Cases**, enter `DEMO-REQ-017` in
**Search** and select **Apply**. Select the matching case number, then **Pathologist**. In
**Marker results**, one checked output has **Demonstration result A** with `+0.00` and `1.250`.
On the second checked output, select **Record marker result** and enter invented wording.
Correct the result with a synthetic reason, then expand **Marker history** to see both entries.

Follow the [further-work demonstration](#try-further-work-in-the-demonstration) to complete the
outstanding order and return the case to **Ready for review**. Use **Preview the report** to check
which results will print, then review and sign the case. The demo starts with no signed reports.

### Try the referral laboratory register in the demonstration

In a fresh or reset demonstration, sign in as `demo_supervisor` and open
**Setup > Referral laboratories**. Enter `DEMO-REFERRAL` in **Search**, select **Apply** and
open the laboratory name. Check its saved address and reviewed outside location,
`DEMO-OUTSIDE`. The spare outside location `DEMO-REFERRAL-ALT` is available under **Outside
location** when you select **New referral laboratory**. Use an invented name, address and new
code to register that site. Changes in an existing demonstration stay until it resets.

### Try a late send-out in the demonstration

In a fresh or reset demonstration, sign in as `demo_client_services`. Under **At risk**, **Send-out reports past
the laboratory's limit** counts one send-out. Its block left 12 days ago and the demonstration's limit is 7
days. Select the count, open the send-out and choose **Original reports** to receive an invented PDF. The
figure then reads 0.

### Try a send-out return in the demonstration

In a fresh or reset demonstration, sign in as `demo_histotechnologist` and search **Cases** for the
requisition reference `DEMO-REQ-020`. Open the case by its displayed number. Under **Send-outs**,
open the dispatch whose identifier ends in `-SEND-1`. The destination is Demo Kestrel Quay
Reference Laboratory. **Material sent** shows block A1 as **Out** and slide A1-1 as **Returned**
to Demo slide cabinet.

You can see the block's **Out on a send-out** status in custody and on the open case's processing
and bench pages. The A1 slides cannot be checked until the block is back. Eligible blocks A2 and B1
are still available to cut. In the send-out, select **Record return** for A1 and choose an active
internal location. Enter the full identifier displayed for A1, including the case number. Confirm
the remaining count is zero and follow the block's link to see its return in custody history.

### Try an original send-out report in the demonstration

In a fresh or reset demonstration, sign in as `demo_client_services`. In **Cases**, search by
submitter reference `DEMO-REQ-020` and open the displayed case number. Under **Send-outs**, open
that case's send-out ending in `-SEND-1`. **Report request open** is still shown. Under **Report
receipt**, select **Original reports** and find **Original 1**. Its performing
location is Demo Kestrel Quay Reference Laboratory as reviewed at dispatch.

Choose **Reveal report number**. Return to **Original reports** and choose **Download original
PDF**. Complete **Confirm it is you** if asked. The synthetic PDF says only “Demonstration
document.” You can follow the same case number for [the partial return](#try-a-send-out-return-in-the-demonstration).

### Try a signed send-out summary in the demonstration

Begin with a fresh or reset demonstration. The case starts unsigned, with one original already recorded.
Use invented wording and the displayed case number and full item labels throughout.

1. As `demo_histotechnologist`, search **Cases** for `DEMO-REQ-020`. Follow the
   [return walkthrough](#try-a-send-out-return-in-the-demonstration) to return A1 to an
   active internal location. A1-1 has already returned. [Cut one initial slide each](#cut-slides-and-order-stains-on-them)
   for A2 and B1. [Record staining and checks](#record-stained-slides-and-mark-the-case-ready)
   for all four slides (A1-1, A1-2, A2-1 and B1-1) to bring the case to **Ready for review**.
2. As `demo_pathologist`, find the same case, open its **Pathologist** page and select **Take
   this case**. [Draft a synthetic diagnosis for each part](#draft-the-diagnosis-by-part) and
   [sign out](#sign-out-a-case-and-issue-the-report) with the demo password. The case's first
   version ends in `-R1`.
3. Follow [Sign a local send-out summary](#sign-a-local-send-out-summary) from **Original
   reports** on the send-out ending in `-SEND-1`. Review **Original 1** and download its
   placeholder PDF. Enter a synthetic summary such as “Demonstration local summary.” Review
   and sign. Check `-R2` and its PDF for the test, Demo Kestrel Quay Reference Laboratory's
   full address, your wording and the signature.
4. To try a correction, as `demo_client_services` record a replacement original using the
   same synthetic placeholder PDF, a different invented report number and a replacement
   reason. As `demo_pathologist`, follow **Review required** on **Original reports** and
   [amend the issued summary](#correct-a-signed-send-out-summary) with synthetic wording.
   Review **Original 2**, check the selection and sign `-R3`. Then as `demo_supervisor`
   withdraw the latest original with an invented reason. Return as `demo_pathologist` to
   sign the explanation on the current summary as `-R4`. Compare its PDF with the earlier
   issues.

### Try outside consultation in the demonstration

Start with a fresh or reset sealed synthetic demonstration. Both cases belong to **Example
Reference Laboratory** (`EXREF`), site **Laboratory** (`LAB`), with **Tomas Example-Novak**
as the referring pathologist. Both start unsigned. Find them in **Cases** by their outside
case number.

| Outside case number | Starting inventory and work |
| --- | --- |
| `DEMO-REQ-007` | Tissue container A waits for grossing. Group B holds received block B1, its slide B1-1 and the independent unmarked slide B-1. |
| `DEMO-REQ-020` | Tissue containers A and B, local blocks and slides, delayed histology, a partial outbound send-out and a synthetic original send-out PDF. The outstanding outbound block and the two inbound containers have separate custody obligations. |

1. As `demo_supervisor` or `demo_histotechnologist`, open 007's **Outside consultation**.
   Open **Outside source** and use **Print container labels**, **Print cassette labels**
   and **Print slide labels**. As `demo_supervisor`, open B-1 by its local identifier and
   choose **Custody history > Record handling** to move it to **Demo slide cabinet**
   (`DEMO-CABINET`). To try a new accession, `demo_client_services` can choose **Example
   Reference Laboratory**, **Laboratory**, **Consultation**, **Tomas Example-Novak** and
   **Demo grossing bench** (`DEMO-GROSS`) on the [intake form](#accession-and-identify-the-received-items).
2. To sign 007, use `demo_pathologists_assistant` for part A's grossing and
   `demo_histotechnologist` for local slide work and checks. Once ready, `demo_pathologist`
   takes the case or receives assignment, reviews the inventory and source, and records a
   synthetic local diagnosis for the remaining parts. Complete any holds or open work and
   confirm identity to sign. To try further work, **Order further work** can use available
   B1 or its linked slide B1-1. For 020, use the
   [outbound return walkthrough](#try-a-signed-send-out-summary-in-the-demonstration) and
   finish the local slides and checks before signing.
3. On a signed case, `demo_supervisor` can open **Outside material returns** and choose
   **Record outside material return** and one item to try a partial shipment. Use **Demo
   Alder Quay receiving site** (`DEMO-REFERRAL-ALT`), review the shipment and confirm the
   destination for EXREF. Enter the date and an invented carrier, then select **Record
   return**. Check what is still owed. To try returning material from a cancelled
   case, cancel 007 first in a disposable synthetic installation.
4. To see the signed report in the ordering portal, a superuser in the isolated demo opens
   **Example Reference Laboratory > Portal accounts > Add portal account** and creates
   a synthetic account. As `demo_client_services` or `demo_supervisor`, use **Set access**
   with **Listed sites only** and **Laboratory**. You can link **Synthetic Send-out
   Coordinator** and set a last day for the grant.
   Sign in as the new account to open **Cases** and download the issued PDF.
   The seeded `demo_client` and `demo_client_site` belong to other organizations. A new
   EXREF account needs a current grant before it can see this case.

An older sealed demonstration keeps its cases and settings on upgrade and ordinary seed
reruns. Use a fresh isolated seed or an eligible reset for these examples.

### Try non-gynecologic cytology in the demonstration

On a fresh demonstration, sign in as `demo_cytotechnologist`. In dashboard **Work**,
**Non-gynecologic cases to screen** counts one case. In **Queue definitions**, the link
**1 ahead of Routine** opens **Screening** with its priority filter. The figure's main
link opens the full queue. **Screening** displays the assigned case number, which varies by
demonstration. Use the submitter reference `DEMO-REQ-018` if you search in **Cases**. Select the
case number in **Screening** to open **Cytology**. Part A already has volume and adequacy.
Smear `A-1` has current screening. Cell block `A1` has checked slides `A1-1` and `A1-2`
and is waiting for screening.

If you visit after midnight in the laboratory's time zone and before the daily reset, use
**My workload > Record hours** for the current date before recording new screening. The seed's
example hours belong to the date it ran. [Try screening workload in the demonstration](#try-screening-workload-in-the-demonstration).

1. Open `A1`. Review **Current checked slides** and select **Record screening**. On the form,
   select **I reviewed the checked slides listed above** and **Record screening**. Use only
   synthetic wording if you add a note. The case becomes **Ready for review**. Return to the
   dashboard and confirm the count is now zero. Open the figure to see **Nothing to screen**.
2. Sign in as `demo_pathologist` and find the case in **Cases** by `DEMO-REQ-018`. Open
   **Pathologist** and select **Take this case**. Select **Add a diagnosis**, review
   **Cytology screening** and enter an invented draft for part A. Save the diagnosis.
3. Select **Sign out**. Check the preparations and part A's adequacy, enter the demo password
   and confirm **Sign out**. Open the issued version under **Report versions** and check
   **Original review**.
4. To try a correction, select **Amend report** on the issued version. Choose a demonstration
   category, enter a synthetic reason and select **Open amendment**. Under **Cytology adequacy**,
   replace **Adequacy (A)** and select **Save changes**, then **Review amendment**. Enter the demo
   password and select **Sign amendment**. Compare the earlier report with the corrected version.

### Try gynecologic intake in the demonstration

On a fresh demonstration, search **Cases** for the submitter reference `DEMO-REQ-006`. The case
has synthetic history with supplied and unanswered fields, a requested adjunct test as text,
and a liquid-based part waiting for its first slide.

1. As `demo_client_services`, open **Gynecologic history**, select **Correct gynecologic
   history**, and add an invented answer and reason. After saving, open **Earlier gynecologic
   history** to review the original entry.
2. As `demo_cytotechnologist`, open **Slides** and use **Record slide** on part A. Choose an
   offered demonstration stain revision. The slide appears as `A-1` and the case enters
   **In histology**. Open **Staining and checking** to review the recorded slide.

### Try gynecologic screening and release in the demonstration

Use a fresh, sealed synthetic demonstration. These cases start unsigned. The choices and
grants in the examples apply only to the demonstration.

| Submitter reference | Account and starting point |
| --- | --- |
| `DEMO-REQ-006` | As `demo_cytotechnologist`, open **Gynecologic cases to screen**. This case is waiting for its first slide and has no screening. See [the intake exercise](#try-gynecologic-intake-in-the-demonstration). |
| `DEMO-REQ-021` | As `demo_pathologist`, open **Gynecologic cases to confirm** and select **Take this case**. On the case review page, follow **Gynecologic screening**, then select **Review gynecologic report**. Check the masked report and use **Confirm and sign**. |
| `DEMO-REQ-022` | As `demo_cytotechnologist`, open **Screening** > **My pending releases**. The matching independent rescreen is complete. Open the case with screening recorded by that account, select **Review gynecologic report** and use **Sign and release**. |

After signing either example, open the issued version to see the named screener and signer
and download the synthetic PDF. A demonstration upgraded in place keeps its prior choices
and grants. Start with a fresh isolated demonstration for this exercise.

### Try rescreening in the demonstration

Start with a fresh or reset sealed synthetic demonstration. Find the examples by submitter
reference in **Cases** when you need to match them to an assigned case number.

1. Sign in as `demo_supervisor`. In **Work**, open **Negative cases to rescreen** to see one
   waiting example, `DEMO-REQ-023`. Select its case number and open **Record rescreen**.
   To complete it, choose the same demonstration category as the current primary. The
   dashboard count drops to zero. If the laboratory date has changed since the seed, first
   record today's demonstration hours in **My workload**. The seed gives this account the
   rescreening grant without primary screening or cytology supervision authority. Its
   starting workload on the seed date is two slides with an allowance of 48.
2. Sign in as `demo_pathologist`. In **Work > Cytology supervision**, open **Rescreens that
   changed the category** to see one changed example, `DEMO-REQ-024`. Open its case number.
   The synthetic primary is category II and the independent rescreen is category I. Select
   **Record decision**, choose category I and enter an invented reason. The case leaves the
   Changed queue and becomes eligible for confirmation.
3. Open that case from **Gynecologic cases to confirm**. Use **Take this case**, open
   **Gynecologic screening** and select **Review gynecologic report**. Review the selected
   wording, enter the demo password and choose **Confirm and sign**. Open the issued version
   and its synthetic PDF to verify the selected wording and the screener and signer attribution.

A sealed demonstration from an earlier release keeps its records, grants and settings on
upgrade and on ordinary seed reruns. These examples arrive with a fresh seed or reset.

### Try correlation and look-back in the demonstration

Start with a fresh or reset sealed synthetic demonstration in an isolated installation.
Use the submitter references in **Cases** to find the assigned case numbers. The three cases
below share one synthetic patient, and the surgical case comes from a different ordering
organization. The seed leaves the reports unsigned. Leave `DEMO-REQ-021` unsigned for these
counts.

1. As `demo_cytotechnologist`, open **Screening > My pending releases** and find
   `DEMO-REQ-022`. Open **Review gynecologic report** and choose **Sign and release**.
   The issued interpretation is the synthetic negative choice `DEMO-II`.
2. As `demo_pathologist`, open **Rescreening > Changed** and find `DEMO-REQ-024`. Use
   **Record decision** to select the independent `DEMO-I` interpretation and enter an
   invented reason. In **Screening > Awaiting confirmation**, open the case, choose **Take
   this case**, and open **Gynecologic screening > Review gynecologic report**. Select
   **Confirm and sign**. The issued interpretation has the demonstration's
   **High-grade or malignant** mark.
3. From the pathologist's dashboard, open **Correlations and look-back reviews open**.
   **Open** has one **Five-year review** for the pair. **All** has one current finding,
   with an empty **Histology correlations** section on its page.
4. To add a later histology candidate, as `demo_histotechnologist` open `DEMO-REQ-015`
   in **Staining and checking**. Record staining for synthetic slides `A-1` and `A1-1`.
   Use **Start new run** from **Control not acceptable** for `A1-2` and start a separate
   run for `A1-3` from its slide row. In each run enter the matching synthetic identifier
   and finish the record with an invented control reference and an **Acceptable** result.
   Back in **Staining and checking**, record the four eligible slides checked. Leave
   the set-aside slide `A1-4` as recorded.
5. As `demo_pathologist`, open the ready surgical case and follow its separate
   **Pathologist** link. Use **Take this case**, save an invented diagnosis covering
   its one part and use **Sign out**. **Open** now has two rows, the prior five-year
   review and the new **Histology** comparison. **All** still has one current finding.
6. To try the amendment handoff, open the five-year review and select **Record review**.
   Enter a synthetic discrepancy and cause, choose **Yes** for **Affects current care**,
   and use `DEMO-DIAGNOSIS` with a separate invented client-visible reason. Saving opens
   the amendment editor for the issued `DEMO-REQ-022` report. The review leaves **Open**
   and the unsigned draft appears under **Amendments**.

An older sealed demonstration keeps its original choices and signatures on upgrade and
ordinary seed reruns. Use a fresh seed or the demo's next eligible reset to get the marked
example. The existing [stain run record walkthrough](#record-stain-runs-and-controls) and
[amended report workflow](#amend-a-signed-report) describe those application screens.

### Try annual cytology statistics in the demonstration

Start with a fresh or reset sealed demonstration in an isolated installation. The seed
leaves reports unsigned and interpretation classifications **Unclassified**. It gives
`demo_pathologist` **Can supervise cytology**. Sign the examples in the same laboratory year.

1. As `demo_pathologist`, select **Records > Annual cytology statistics** and show the
   laboratory year of the seed date. **Work recorded** includes `demo_cytotechnologist`
   and the independent rescreener, `demo_supervisor`. The two rescreened cases also appear
   in the primary screener's work, so the person counts overlap. **Cases first reported**
   starts at zero. Use **Download CSV** to check the year, calculation time and
   demonstration mark.
2. Follow steps 1 and 2 of [the correlation exercise](#try-correlation-and-look-back-in-the-demonstration)
   to sign `DEMO-REQ-022` and `DEMO-REQ-024`. Reopen statistics for the laboratory year in
   which you signed them. The two first reports are attributed to the primary screener.
   Both have unknown unsatisfactory status and `DEMO-REQ-024` contributes one
   **Changed from negative**.
3. As `demo_supervisor`, use **Reference data > Gynecologic choices** to add an
   interpretation `DEMO-STAT-Y` with invented printable wording and **Unsatisfactory**
   set to **Yes**. Leave the other interpretation marks cleared. As
   `demo_cytotechnologist`, use **Correct screening** on the unsigned `DEMO-REQ-021`.
   Its existing choice still covers the case. Select the new interpretation with an invented
   reason. As `demo_pathologist`,
   take, review and **Confirm and sign** the case. The laboratory now has one
   **Unsatisfactory** case.
4. As `demo_supervisor`, add `DEMO-STAT-N` with **No** and `DEMO-STAT-U` with
   **Unclassified**, giving each its own invented wording. As `demo_pathologist`,
   [sign a gynecologic interpretation amendment](#amend-a-signed-report) on
   `DEMO-REQ-021` using `DEMO-DIAGNOSIS` as the amendment category and
   `DEMO-STAT-N` under **Gynecologic findings > Interpretation**. Refresh statistics for
   the original issue year. **Unsatisfactory** returns to zero and the unknown total
   stays at two. Amend the latest version using `DEMO-STAT-U`. The unknown total becomes
   three, and **Cases first reported** and **Changed from negative** keep their counts.

### Try screening workload in the demonstration

Start with a fresh or reset sealed demonstration. It labels the laboratory maximum of 100
slides and reassessment period of six calendar months as examples. The demonstration
cytotechnologist starts with a personal limit of 64 slides and six hours for the seed date.
These settings belong to the synthetic laboratory.

1. Sign in as `demo_cytotechnologist`. On the seed date, **My slides in the current 24 hours**
   appears under **At risk** with a fresh count of five slides and an allowance of 48.
   Between local midnight and the next daily reset, first use **My workload > Record hours**
   to enter six example hours for the new date. The figure appears after you save today's
   hours. Prior slides still within 24 hours carry forward.
2. Open the figure to see **Slides in 24 hours**. Five seeded entries each contribute one
   slide and correspond to `DEMO-REQ-018`, `DEMO-REQ-021`, `DEMO-REQ-022`, `DEMO-REQ-023`
   and `DEMO-REQ-024`. To match the displayed case numbers to these references, search
   **Cases**. As `demo_supervisor`, use **My workload** to see the two independent rescreens
   on `DEMO-REQ-022` and `DEMO-REQ-024` before recording additional work.
3. Choose **Correct hours**, enter four example hours and a synthetic reason,
   and save. The allowance drops to 32. Open **Hours history** to see both declarations.
4. Sign in as `demo_pathologist`, which holds **Can supervise cytology** in a fresh example.
   Open **Workload limits**, select the cytotechnologist's name to see their history, or open
   **Due for reassessment** and **Unassessed** to see the two lists.

An in-place upgrade preserves the demo's existing rights and records. The workload examples
arrive with a fresh sealed seed or the next eligible demonstration reset.

### Try intraoperative consultations in the demonstration

In a fresh or reset demonstration, find **DEMO-REQ-003** in **Cases**. The local surgical case
is ready for review, with an assigned pathologist and a covering draft. It starts with no
consultations or calls. Use invented wording throughout.

| Receipt | Part | Material for the example | Correlation |
| --- | --- | --- | --- |
| Frozen section | A | Block A1 and checked slide A1-2 | Agreement |
| Gross only | A | Leave blank | Minor discrepancy |
| Touch preparation | A | Select **Yes** for preliminary deferral and leave material blank | Deferred |

1. As accessioning staff, use **Record consultation receipt** in **Specimen parts** and repeat
   from **Intraoperative consultations**. Choose the demonstration histotechnologist as
   receiver. Use laboratory times after the case receipt and allow time before now for the
   example conversations.
2. As the assigned pathologist, open **Intraoperative consultations** and **Record preliminary
   result**. When no communication is eligible, go to **Record communication**. Record an
   **Ordinary communication** for each receipt. Choose the demonstration pathologist as speaker
   and Jordan Example-Moreno, PA-C (Northside office) as clinician. Choose **Phone** as the
   method. Give each exchange a time on or after its receipt, distinct invented wording and
   an explicit **Read back** answer.
3. Return to **Intraoperative consultations**. Record each preliminary result using the exact
   numbered communication, the table's material choices and distinct invented wording. Use
   **Record correlation** on each and choose the example outcome. In **Slides**, find the
   **Frozen** marker beside A1.
4. In **Call log**, correct the Gross only communication and give a reason. The consultation
   shows the superseded link and **Result needs confirmation**. Use **Correct preliminary result**
   to choose the replacement, then **Review correlation again**. Give a reason for each change
   and open **Revisions of consultation 2**.
5. As the supervisor, open **Quality indicators** and verify that the three consultations
   appear as **Pending** under **Intraoperative correlation outcomes**. As the assigned
   pathologist, open **Pathologist > Sign out**, review the separate consultation section
   and copy recipients, then sign. Refresh the receipt month's quality counts as the supervisor
   to see one each under **Agreement**, **Minor** and **Deferred**.
6. For a separate timing exercise in a writable local demonstration, an administrator can set
   a temporary value and reason in **Edit intraoperative report limit**. Open the receipt month's
   timing counts as the supervisor. Clear the setting with a reason afterwards. The seeded
   demonstration starts with the target blank.

### Try report templates in the demonstration

On a fresh or reset sealed demonstration, sign in as `demo_supervisor` and open **Reference
data > Report templates > Demonstration — Paper shapes** (`DEMO-PAPER`). The invented **Paper
shapes exercise**, edition **1**, starts at active version 1. Its scope is **Surgical pathology**
(`SURG`) with any procedure, including when none is recorded.

| Question | What the preview shows |
| --- | --- |
| What shape is the paper? | Required single choice with Circle, Triangle and Rectangle. |
| What colours appear on the paper? | Optional multiple choices with Red, Blue and Yellow. |
| How wide is the paper shape? | Required number with the unit `mm`. |
| What pattern is drawn inside the circle? | Required text shown only if the first answer is Circle. |
| When was the shape made? | Optional date. |

On a disposable demonstration, open **Edit**, change the option label **Circle** and select
**Preview** to see the new wording and updated condition. Use **Back to editor** and cancel to leave version 1
as saved. Then select **Retire report template**, give an invented reason and open version 1 from
**Version history** to see its active status and original definition. As another staff role,
you can read the saved preview and history.

The example is added to a fresh sealed demonstration or by an eligible reset. Running
`seed_demo` again preserves edits and retirement. Running it on an earlier demonstration
leaves this example absent until reset. See [Public demonstration](operations.md#public-demonstration).

## Planned work

The [product scope](product.md) describes planned journeys. The
[roadmap](roadmap.md) lists the order of the remaining work.
