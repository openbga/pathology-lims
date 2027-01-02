# OpenBGA Pathology LIMS: free, open-source laboratory information management for pathology laboratories

[![Checks](https://github.com/openbga/pathology-lims/actions/workflows/checks.yml/badge.svg?event=pull_request)](https://github.com/openbga/pathology-lims/actions/workflows/checks.yml)

OpenBGA Pathology LIMS is a free, open-source laboratory information management system for
anatomic pathology laboratories. It is being built for small and medium laboratories: independent
pathology groups, reference and specialty laboratories, the pathology department of a small
hospital and in-office histology laboratories. The aim is to take a case from the client that
requested it through its specimen parts, blocks, slides and stains to the pathologist's sign-out
and a versioned report that the client reads in a portal. Each deployment serves one laboratory.

The project has its frame and the first records of a pathology laboratory: client organizations,
the clinicians who order work for them, and patients with their identifiers, whose identifying
details only staff with an explicit permission reveal, one at a time and each recorded. Staff can
accession a case with its requisition and specimen parts, record and resolve requisition holds,
gross parts into blocks, record cassette processing and embedding, cut slides, print labels,
record stain runs and their controls, check the slides, and assign the case to a pathologist.
The pathologist drafts the diagnosis and signs out the case to issue its report as a PDF.
A pathologist with sign-out permission can sign an addendum to a specific report version.
Authorized clients can download the original and any addenda as soon as they are issued,
within their portal access. See the [product scope](docs/product.md),
the [roadmap](docs/roadmap.md) and the
[safeguards](docs/safeguards.md).

[Project site](https://openbga.github.io/pathology-lims/) · [Try the public demo](https://openbga-pathology-lims.onrender.com/) · [Deployment guide](#deploy-to-render) · [Roadmap](docs/roadmap.md)

## What you can do today

| Area | Features |
| --- | --- |
| Client organizations | Keep the physician and specialty practices, clinics, surgery centers, hospitals, referring laboratories and other organizations the laboratory serves, with a specialty, parent organizations such as a health system or practice group, sites, contacts and an account owner. Addresses are international free text. Search and filter the list, and read a timeline of every change to an organization. |
| Ordering clinicians | Keep the clinicians who order work, with credentials, phone, fax, email and how to reach them first about an urgent finding; the organizations and sites each works at; and identifiers stored exactly as written under the laboratory's own schemes (a starter list is added at setup). Find a clinician by name or by an identifier's exact value. A number another clinician already holds under the same scheme is saved only once the person confirms it is a different clinician. |
| Cases | Accession a case for a new or recorded patient. Record the sending organization, clinician, receipt details and specimen parts. Find the numbered case and its attached requisition in Cases. Correct accessioning details and parts with a reason, cancel a case (it keeps its number and leaves every work queue), and, as a supervisor, move a case to another patient; each correction keeps what it replaced. |
| [Consultation cases on outside material](docs/workflows.md#record-a-consultation-on-outside-material) | Record the referring order and each received tissue container, block or slide. Print local labels, record local work and sign a consultation report for authorized portal accounts. Track each original item's custody and return to the referrer. |
| [Intraoperative consultations](docs/workflows.md#record-intraoperative-consultations) | Record frozen section, touch preparation or gross only consultations on eligible surgical cases. Link the preliminary result to its clinician communication, compare it with the final diagnosis and include the signed comparison in the issued report. |
| Requisition follow-up | Record problems on a case or part, contact the referring practice and document a decision to accept, relabel with client confirmation or reject material. Holds prevent affected grossing and case sign-out. Record and track written authorization for oral requests, including follow-up after sign-out. [Requisition workflow](docs/workflows.md#record-requisition-deficiencies-and-oral-requests) |
| Outage receipts | After an outage, staff enter the temporary numbers from the paper receipt log and match each to its case or accession a new one. A supervisor resolves conflicts and closes the list against the paper count. [Enter paper receipts after an outage](docs/workflows.md#enter-paper-receipts-after-an-outage) |
| Patients | Record patients with a number of their own (`PT-000123`), names, date of birth or an age, sex from the laboratory's list, address and phone, and identifiers stored exactly as written under the laboratory's own schemes with who issued them and, if known, the external system they come from. Every staff role sees a patient's number, sex and age range; staff granted **Can view patient information** reveal each identifying detail on its own, each reveal recorded, and search by name. Anyone finds a patient by number or by an identifier's whole value. A number another patient already holds under the same scheme is saved only once the person confirms it is a different patient. |
| Duplicate patients | Staff with **Can view patient information** can review possible matches, with an access record for each patient shown. Supervisors with the same grant can [merge duplicate records](docs/workflows.md#duplicate-patients-and-merging) with a reason. Both histories stay readable. Open cases move to the patient kept, and closed cases and issued reports stay with their original patient. |
| Specimen labels | Staff print container, cassette and slide labels from Grossing or Microtomy for one open case at a time. Supervisors set the stock size and barcode for each type. The system records issued PDFs and requires a reason for reprints. [Print specimen labels](docs/workflows.md#print-specimen-labels) |
| Station scans | Staff open cases, parts, blocks and slides by their full identifiers. Bench staff verify labels at stations and see which slides are missing from a case inventory. Use a keyboard, scanner or phone camera. [Scan labels at the bench](docs/workflows.md#scan-labels-at-the-bench) |
| Processing runs | Histology staff review an expected cassette list, count matching scans, and see missing cassettes and repeats. Staff record embedding separately by block. [Record processing runs and embedding](docs/workflows.md#record-processing-runs-and-embedding) |
| Slide images | Bench staff link a slide to its image in the laboratory's own image system, and staff open it in a new tab from the case. Administrators register the system's address. The application stores the link and never fetches the image. [Link slides to their images](docs/workflows.md#link-slides-to-their-images) |
| Identifiers from other systems | Staff who accession cases record the numbers other systems give a case, such as an order or encounter number, exactly as written with the system and scheme, and any staff role finds the case by the whole number. [Record identifiers from other systems](docs/workflows.md#record-identifiers-from-other-systems) |
| Stain runs | Bench staff review the slides for one stain revision, count matching labels, and record the control result. A required control must be acceptable before a slide can be checked. Staff can record the reagent and antibody lots a run used and trace a lot to its slides. [Record stain runs and controls](docs/workflows.md#record-stain-runs-and-controls) |
| Material custody | Staff see the recorded location, last handler and history for each part, block and slide. Authorized staff record placements, handovers and corrections. Supervisors maintain the laboratory's locations. [Track material custody](docs/workflows.md#track-material-custody) |
| Send-out tracking and returns | Authorized staff record a dispatch to a registered referral laboratory and scan each block or slide back. The case shows what is still out, with separate request status and custody history. One list shows every send-out and which reports are late. [Track send-outs and returns](docs/workflows.md#track-send-outs-and-returns) |
| [Original send-out reports](docs/workflows.md#receive-original-send-out-reports) | Authorized staff record the outside lab's unchanged PDF, exact report number and ordered performing locations. Receipt and corrections stay in staff history. Opening the number or PDF requires **Can view patient information** and records each read separately. |
| [Signed send-out summaries](docs/workflows.md#sign-a-local-send-out-summary) | Pathologists with **Can sign out cases** and **Can view patient information** sign a local addendum with the test and every performing location's name and address. Amendments can correct the summary or explain a withdrawal while preserving the earlier signatures and PDFs. |
| [Further work ordered from the microscope](docs/workflows.md#order-and-complete-further-work) | Pathologists order one new output from a block or slide. Histology completes open orders before first sign-out. After sign-out, bench staff record separate outputs and authorized pathologists report the results in an addendum. The dashboard figures link to waiting cases, open orders by request and cases at Further work. |
| [Marker panel ordering](docs/workflows.md#order-a-marker-panel) | Supervisors and administrators set up ordered IHC and ISH panels. Pathologists can order a panel from one source before or after sign-out and follow each member through its own order. |
| [Marker results](docs/workflows.md#record-marker-results) | Pathologists record optional results by checked IHC or ISH output and review them for first sign-out or a linked addendum. Corrections retain earlier values and attribution. |
| [Gynecologic intake](docs/workflows.md#record-gynecologic-history-and-slides) | Accession new gynecologic cases with requisition history and a preparation for each part. Keep reasoned corrections and record numbered direct slides for staining and checking. |
| [Gynecologic screening and release](docs/workflows.md#record-and-release-gynecologic-screening) | Record the laboratory's adequacy and interpretation choices against checked slides. An eligible screener releases their own work, or a different assigned pathologist with signing and supervision authority confirms and signs. |
| [Gynecologic rescreening](docs/workflows.md#rescreen-negative-gynecologic-cases) | Hold selected negative cases before signature, record independent rescreens and send changed categories for a supervisory decision and pathologist confirmation. |
| [Correlation and look-back](docs/workflows.md#correlate-gynecologic-findings-and-review-prior-cases) | After a gynecologic report is issued with a finding the laboratory marked **High-grade or malignant**, staff with **Can supervise cytology** review signed local histology and eligible prior negative cases. An authorized pathologist can open an amendment draft for a discrepancy that affects care. |
| [Annual cytology statistics](docs/workflows.md#review-annual-cytology-statistics) | Staff with **Can supervise cytology** compare each screener's recorded work and first-report outcomes with distinct laboratory counts. The page and CSV show the laboratory year and gaps in coverage. |
| [Non-gynecologic cytology](docs/workflows.md#record-and-review-non-gynecologic-cytology) | On newly accessioned cases, cytotechnologists record part volume and adequacy, direct slides and cell blocks, and screening linked to checked slides. The assigned pathologist with **Can sign out cases** reviews the preparations and signs the report with its recorded adequacy. |
| [Screening workload](docs/workflows.md#record-and-review-screening-workload) | Screeners and rescreeners enter their own hours and see their slides in the current 24 hours. Administrators set the laboratory policy, and staff with **Can supervise cytology** assess personal limits. Once the policy is active, new screening and rescreens must fit the allowance. |
| Sign-out and reports | The case's pathologist drafts the diagnosis by part and, holding **Can sign out cases**, signs the case out with their password and an authenticator or recovery code if configured. A pathologist with the same permission can [sign an addendum](docs/workflows.md#sign-an-addendum) to a version they can access. The same permission lets a pathologist [amend a signed report](docs/workflows.md#amend-a-signed-report) with a reason. Each signed version and its PDF stay as issued. Staff with **Can view patient information** can read and download them, and each download is recorded. |
| [Significant findings and the call log](docs/workflows.md#record-significant-findings-and-communications) | Pathologists flag findings. Staff who record or review clinical results can [flag one that needs a call](docs/workflows.md#call-about-a-clinical-result) before the report is signed. Staff with case access and an eligible role record completed phone or in-person communications, including who spoke, who received the message and whether it was read back. Pathologists and supervisors can open outstanding cases from their dashboards. Printing starts off and can be enabled for future report issues. |
| Previous cases | The assigned pathologist can open earlier cases while drafting. With **Can view patient information**, they can review signed findings and link or withdraw a relevant histology or cytology case with a reason. [Previous-case workflow](docs/workflows.md#review-and-link-previous-cases) |
| [Text snippets](docs/workflows.md#text-snippets-for-gross-and-diagnosis) | Insert reusable wording by short code in a gross description, diagnosis, microscopic description or comment. Pathologists keep personal snippets. Supervisors and administrators maintain shared snippets, including gross text for a procedure. |
| [Structured report templates](docs/workflows.md#set-up-report-templates) | Supervisors and administrators create, preview and version laboratory-authored definitions for selected case types and optional procedures. Staff can read saved previews and history. [Recording answers and signing structured findings](docs/roadmap.md#structured-findings-on-cases-and-reports) are planned. |
| Report delivery | Choose copy recipients by clinician, organization, exact site and method. Portal copies share the case immediately with eligible accounts. Track print and fax deliveries against each signed version and [record who was told about an amendment](docs/workflows.md#record-who-was-told-about-an-amendment). [Report delivery workflow](docs/workflows.md#copy-to-clinicians-and-report-delivery-records) |
| Client portal | Give referring practices whole-organization or selected-site access, with an optional last day. Clients can find cases, download signed PDFs and open new reports, recent addenda and amendments, cases in progress or cases on hold from Home. With email configured, eligible recipients receive a case number and portal link. Portal users can turn report notices off on Home. |
| [Quality indicators](docs/workflows.md#review-monthly-quality-indicators) | Supervisors and administrators can compare monthly case delays, requisition deficiencies, slide rejections, report amendment rates, communications about significant findings, agreement on second reviews and intraoperative correlation outcomes. Select a count to see the records behind it. The case delay limit and intraoperative reporting target are optional laboratory settings. |
| Laboratory setup | Keep the laboratory profile: address, logo, certificates as recorded, laboratory director, and security and privacy contacts. Publish announcements for staff, clients and the sign-in page. State the laboratory's record retention. |
| Accounts and security | Staff roles (Administrator, Laboratory supervisor, Pathologist, Pathologists' assistant, Histotechnologist, Cytotechnologist, Accessioning and client services, Billing) and explicit capabilities with end dates. Authenticator apps and recovery codes, a laboratory rule for who must have a second factor, optional [single sign-on for staff](docs/operations.md#single-sign-on) through the laboratory's OpenID Connect provider, session limits, sign-in history, a list of where an account is signed in, deactivation records, and a password rule that refuses common passwords and any password a superuser marked as compromised. |
| Access review | Staff with **Can review access records** can [review activity and sign findings](docs/workflows.md#review-access-and-sign-findings) for recorded reads, emergency uses and changes. Revealing a patient's name requires a separate grant. |
| Patient information safeguards | The capability **Can view patient information**, a second-factor rule for the staff who hold it, an optional confirmation before the first reveal in a session, access records for sensitive reads, answers to signed-in sessions that browsers never store, and patient fields kept out of kept typing, email, logs and audit payloads. Emergency access: holders of **Can use emergency access** open one case's patient information for the laboratory's time limit, with a reason and Confirm it is you, each reveal recorded and each use reviewed by an administrator. [Safeguards](docs/safeguards.md) lists what exists and what arrives later. |
| Records and history | Attributed change history that the database refuses to alter, and files stored in the database with content inspection. |
| Operation | Scheduled jobs and an email outbox with retries, per-page help in the application, What's new, phone layouts in light and dark themes, and a resettable public demonstration with synthetic data. |

## Hosted demo

The public demo has example records for "Example Pathology Laboratory". Its sign-in page lists
shared accounts and a password. Choose `demo_client_services` to work with the client
organizations, requisition holds and invented patients (every staff account except
`demo_billing` may reveal their details) or `demo_client` to see a dermatology practice's portal. The demo starts with no
signed reports and sends no report-ready email. To try an addendum, an amendment or a download, follow the
[demo sign-out walkthrough](docs/workflows.md#the-public-demonstration). Use synthetic data
only. See the [requisition examples](docs/workflows.md#the-public-demonstration) to try a part or
case hold and oral authorization follow-up. The ready-to-sign case also has print and fax
copy recipients for a [delivery walkthrough](docs/workflows.md#the-public-demonstration).
Sign in as `demo_supervisor` to find a delayed
case by stage and check monthly figures in **Quality indicators**. As the pathologist or
supervisor, open [an outstanding finding](docs/workflows.md#try-the-call-log-in-the-demonstration)
from the dashboard. Try completing an order on `DEMO-REQ-017` and reporting results
after sign-out on `DEMO-REQ-003`. [Further-work demonstration](docs/workflows.md#try-further-work-in-the-demonstration). On a fresh demo,
[order a marker panel](docs/workflows.md#try-a-marker-panel-in-the-demonstration) on `DEMO-REQ-016`,
[record a marker result](docs/workflows.md#try-marker-results-in-the-demonstration) on `DEMO-REQ-017`
or use the submitter reference `DEMO-REQ-020` to [try a send-out return](docs/workflows.md#try-a-send-out-return-in-the-demonstration), [open an original report](docs/workflows.md#try-an-original-send-out-report-in-the-demonstration) and [sign a local summary](docs/workflows.md#try-a-signed-send-out-summary-in-the-demonstration).
On a fresh demo, [record screening and sign out](docs/workflows.md#try-non-gynecologic-cytology-in-the-demonstration)
on `DEMO-REQ-018`, or [review gynecologic history and record a first slide](docs/workflows.md#try-gynecologic-intake-in-the-demonstration)
on `DEMO-REQ-006`. A fresh demonstration also has [gynecologic cases for confirmation
and direct release](docs/workflows.md#try-gynecologic-screening-and-release-in-the-demonstration)
at `DEMO-REQ-021` and `DEMO-REQ-022`. Try [both rescreening dashboard actions and confirmation
after a decision](docs/workflows.md#try-rescreening-in-the-demonstration) on `DEMO-REQ-023` and
`DEMO-REQ-024`. On a fresh demonstration, [issue the examples and review a pair](docs/workflows.md#try-correlation-and-look-back-in-the-demonstration)
using `DEMO-REQ-022`, `DEMO-REQ-024` and the later surgical case `DEMO-REQ-015`.
On a fresh or reset sealed demonstration, [try outside consultation](docs/workflows.md#try-outside-consultation-in-the-demonstration)
with `DEMO-REQ-007` for mixed received material or `DEMO-REQ-020` for received tissue and
a separate outbound send-out. The examples start unsigned. Example Reference Laboratory's
ordering portal requires a synthetic account and explicit grant in an isolated demo.
Use a fresh or reset demo to [try intraoperative consultations](docs/workflows.md#try-intraoperative-consultations-in-the-demonstration)
on `DEMO-REQ-003`, from three separate receipts to signed outcomes and monthly counts.
On a fresh or reset sealed demonstration, sign in as `demo_supervisor` and
[preview the invented Paper shapes template](docs/workflows.md#try-report-templates-in-the-demonstration).
As `demo_cytotechnologist`, see five example screening slides in
[My workload](docs/workflows.md#try-screening-workload-in-the-demonstration). The public
demonstration's independent rescreener, `demo_supervisor`, starts with two.
As `demo_pathologist`, [compare the synthetic screeners' annual counts and download the CSV](docs/workflows.md#try-annual-cytology-statistics-in-the-demonstration).
The public demo resets daily. Between midnight in the laboratory's time zone and the reset,
enter today's hours before saving new screening.
[Open the demo](https://openbga-pathology-lims.onrender.com/) or follow the [snippet demo journey](docs/workflows.md#the-public-demonstration).

## Try it with Docker

With Docker Compose installed, run these commands in Bash or Zsh. The application and
PostgreSQL listen on your machine's loopback interface. This configuration is for evaluation.

```sh
git clone --branch main https://github.com/openbga/pathology-lims.git
cd pathology-lims
docker compose --profile app up --build --wait
# Type a password of at least 15 characters, not a common or predictable one, and press Enter.
read -rs DEMO_PASSWORD
export DEMO_PASSWORD
docker compose --profile app exec -e DEMO_PASSWORD web python manage.py seed_demo
unset DEMO_PASSWORD
```

Open <http://127.0.0.1:8000> and sign in with the password you chose. The seed creates the
following accounts. Running it again preserves their passwords and records.

| Account | Where to start |
| --- | --- |
| `demo_admin` | Laboratory profile, security settings, announcements, scheduled jobs and the admin console (its own password, never listed on the sign-in page) |
| `demo_supervisor` | Quality indicators, delayed cases by stage, client organizations, sites, contacts, portal access, clinicians, identifier schemes, deficiency reasons and Access review. Open `DEMO-REQ-023` from **Negative cases to rescreen** on a fresh demonstration. |
| `demo_client_services` | Client organizations, sites, contacts, portal access, clinicians and requisition follow-up |
| `demo_pathologist` | Read client organizations, clinicians and the laboratory profile. Draft diagnoses and sign out assigned cases with Can sign out cases. In a fresh demo, take `DEMO-REQ-021` from **Gynecologic cases to confirm** or decide `DEMO-REQ-024` from **Rescreens that changed the category**. |
| `demo_histotechnologist` | Open **Processing runs** and search for Demo processor B to see an open run with a missing cassette, a repeat and an embedding entry. |
| `demo_cytotechnologist` | Open **Non-gynecologic cases to screen** from dashboard **Work**. In **Screening**, open the single case to review a screened smear and a cell block awaiting screening. From **Cases**, open `DEMO-REQ-006` and choose **Slides** to record a gynecologic direct slide. On a fresh demo, find `DEMO-REQ-022` in **My pending releases**. |
| `demo_pathologists_assistant`, `demo_billing` | Read client organizations, clinicians and the laboratory profile |
| `demo_client` | Portal of Example Dermatology Associates, whole organization. On a fresh demo it submits orders for Avery Example-Hale and has two under **Orders** |
| `demo_client_site` | Portal of Example Community Hospital, its surgery center only, until a last day about three months ahead |

The example client organizations also include a digestive health practice with an endoscopy suite,
a women's health clinic, a health system with a community hospital (sites Main campus and
Outpatient surgery center), a reference laboratory and an inactive former client, and invented
clinicians at those organizations, whose family names begin "Example-", and invented patients,
whose family names begin "Demo-". Stop the trial with `docker compose --profile app down`. Its database stays in a named volume.

## Local development

Install Python 3.14, uv and PostgreSQL 17, or run PostgreSQL with the included Compose file.
PDFs are rendered by WeasyPrint, which needs Pango and HarfBuzz from the operating system:
`brew install pango` on macOS, or `apt-get install libpango-1.0-0 libpangoft2-1.0-0
libharfbuzz-subset0 fonts-dejavu-core` on Debian or Ubuntu. Without them the application still
runs, and asking for a PDF fails with a message saying so. With Homebrew on macOS, start Python
directly so that it finds the libraries (`uv run` drops the variable):
`DYLD_FALLBACK_LIBRARY_PATH=/opt/homebrew/lib .venv/bin/python manage.py runserver 127.0.0.1:8000`.

For development, work from the `develop` branch of your clone:

```sh
uv sync --frozen
docker compose up --wait db
export DEBUG=true
export DATABASE_URL=postgresql://pathology_lims:pathology_lims@127.0.0.1:55432/pathology_lims
uv run python manage.py migrate
uv run python manage.py collectstatic --noinput
uv run python manage.py runserver 127.0.0.1:8000
```

To load the same synthetic records, export a private `DEMO_PASSWORD` in a second terminal with
the same development settings, then run `uv run python manage.py seed_demo`. For a blank
laboratory, follow the setup below instead. Test commands are in the
[contributor guide](CONTRIBUTING.md#verify-your-change).

## Set up your laboratory

On a fresh PostgreSQL database, export the deployment settings from your secret manager or
process environment. Set `DEBUG=false`, a random `SECRET_KEY`, `DATABASE_URL`, `TIME_ZONE`
and your HTTPS host and origin. See [.env.example](.env.example) for setting names. Django
reads environment variables directly. Run these commands with the application's Python:

```sh
python manage.py migrate --noinput
python manage.py collectstatic --noinput
python manage.py setup_lab --lab-name "Your Lab Name" \
  --admin-username owner --admin-email owner@yourlab.example
```

The command prompts privately for the first administrator's password, which needs at least 15
characters and must not be a common or predictable password. For unattended setup, supply
`SETUP_ADMIN_PASSWORD` in the environment. Sign in at `/accounts/login/` and open
**Accounts & roles** to create staff accounts. An administrator creates each account. Each account
can enrol an authenticator app, and **Security settings** chooses which accounts must have one.
The eight roles are listed in **Workflows**, with what each does.

`setup_lab` also loads a small starter of the reference lists (case types with their case number
prefixes, procedures, fixatives, priorities, patient sex values and deficiency reasons). Under
**Setup**, review **Reference data** and **Deficiency reasons**, enter your laboratory profile
and set the security settings. An administrator can set the laboratory's **Oral authorization
limit** on **Laboratory profile**. A supervisor or administrator enters the laboratory's
[amendment categories](docs/workflows.md#set-amendment-categories-for-your-laboratory) under
**Setup** before pathologists open amendments. The administrator can
[choose where the call log prints](docs/workflows.md#choose-whether-the-call-log-prints) on new
reports, addenda and amendments. It starts at **Do not print**.
Add the laboratory's bench and storage places under **Locations** before recording material
moves. Supervisors and administrators can also [register referral laboratories](docs/workflows.md#set-up-referral-laboratories)
by outside location under **Setup**.
Under **Reference data > Report templates**, supervisors and administrators can
[set up report templates](docs/workflows.md#set-up-report-templates). The list starts empty.

**Can view patient information** is granted to a person or a role group in the admin console, and no
role has it; so is **Can use emergency access**, which can be used only once Security settings has
an emergency access time limit, the roles told and your reasons. Grant **Can review access records**
separately to staff who review activity across the laboratory. Add client organizations, sites
and contacts, then grant portal access to the
appropriate organization or sites. For report-ready notices, configure SMTP and set
`PUBLIC_URL` to the laboratory's public HTTPS origin. See [email setup](docs/operations.md#email).
Review the starter **Identifier schemes** and record the clinicians who order work, then the
patients. The help icon on each page explains its fields and permissions.

## Deploy to Render

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/openbga/pathology-lims/tree/main)

The [Blueprint](render.yaml) creates a paid Docker web service and PostgreSQL 17 database.
Review the estimate in your own Render account before creating them. It generates the secret
key, connects the database, collects static assets during the build and runs migrations before
deploying. Automatic deploys are off. In the web service shell, run the `setup_lab` command
above to create the first administrator.

When upgrading an installation to the stain-run release, schedule the migration with
[Set up stain runs](docs/operations.md#set-up-stain-runs).

Render's assigned HTTPS hostname is configured automatically. For a custom domain, set
`ALLOWED_HOSTS` and `CSRF_TRUSTED_ORIGINS`. Configure SMTP for password resets, sign-in email
and report-ready notices. Set `PUBLIC_URL` to the laboratory's public HTTPS origin; [assistant
access](docs/assistant-access.md) also needs it. To retry
notices and remove kept typing on time, run
`python manage.py run_scheduled_jobs` every few minutes, for example from a Render cron job
([Scheduled jobs](docs/operations.md#scheduled-jobs)). The process and database health endpoints
are `/health/` and `/ready/`. Back up PostgreSQL and test a restore before storing laboratory
or patient records. See [Upgrade for patient merges](docs/operations.md#upgrade-for-patient-merges),
[upgrade steps for requisition follow-up](docs/operations.md#upgrade-for-requisition-follow-up),
[upgrade steps for copy recipients and delivery](docs/operations.md#upgrade-for-copy-recipients-and-report-delivery),
[Upgrade for access review](docs/operations.md#upgrade-for-access-review),
[Upgrade for gynecologic cytology](docs/operations.md#upgrade-for-gynecologic-cytology),
[Upgrade for gynecologic screening and release](docs/operations.md#upgrade-for-gynecologic-screening-and-release),
[Upgrade for screening workload](docs/operations.md#upgrade-for-screening-workload),
[Upgrade for rescreening](docs/operations.md#upgrade-for-rescreening),
[Upgrade for correlation and look-back](docs/operations.md#upgrade-for-correlation-and-look-back),
[Upgrade for outside consultations](docs/operations.md#upgrade-for-outside-consultations),
[Upgrade for intraoperative consultations](docs/operations.md#upgrade-for-intraoperative-consultations) and
[Upgrade for report templates](docs/operations.md#upgrade-for-report-templates)
for migration and rollback behavior. For the separate, destructive demo reset job, see
[Public demonstration](docs/operations.md#public-demonstration).

## Documentation

| Guide | Contents |
| --- | --- |
| [Product scope](docs/product.md) | Who the product is for and what is in scope |
| [Workflows](docs/workflows.md) | Roles, and the staff and client journeys the application supports today |
| [Roadmap](docs/roadmap.md) | What is built and what is planned, in order |
| [Operations](docs/operations.md) | Hosting, backups, restore, mail and public demos |
| [Safeguards reference](docs/safeguards.md) | What the application records or enforces for sign-in, sessions, access, history and patient information, what arrives with the first patient record, and what stays with the laboratory and its host |
| [Architecture](docs/architecture.md) | Application boundaries, storage and integrity |
| [UI standards](docs/ui-standards.md) | Interface conventions and phone support |
| [Accessibility](docs/accessibility.md) | What was checked on the pages, and the known problems |

## Contributing

See the [contributor guide](CONTRIBUTING.md) and [Code of Conduct](CODE_OF_CONDUCT.md).
Please report vulnerabilities privately using the [security policy](SECURITY.md), which also
lists the security checks every change goes through.

## Project and support


OpenBGA Pathology LIMS is part of [OpenBGA](https://github.com/openbga) and an open-source project of [BGASoft](https://bgasoft.com), a laboratory software company.

**Community use.** The software is provided as is under the AGPL-3.0-only licence. The project does not include a support commitment: issues and pull requests are welcome and are answered on a best-effort basis.

**Enterprise support.** BGASoft offers paid support and services for organizations that run this software. Are you looking for support? Contact [bgasoft.com](https://bgasoft.com). Please do not use GitHub issues for support requests of that kind.

## Licence

Copyright (C) 2026 BGASoft Inc. and OpenBGA contributors.

OpenBGA Pathology LIMS is free to use, with no licence fee and no per-user pricing. Its source is
published under the GNU Affero General Public License version 3 only (AGPL-3.0-only), so anyone
may use, study, change and share it under that licence. BGASoft offers optional paid
[hosting](https://bgasoft.com/openbga/) and
[support and implementation](https://bgasoft.com/services/open-source-support/).

If you deploy a modified version, set `SOURCE_CODE_URL` to the corresponding source so users
can reach it from the application's footer. The trademark notice and bundled component licences accompany the
software. See [LICENSE](LICENSE), [NOTICE](NOTICE) and [Third-party notices](THIRD_PARTY_NOTICES.md).
