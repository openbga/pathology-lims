# OpenBGA Pathology LIMS operations

Use the [installation guide](../README.md) to set up the application. The procedures below
cover recovery, access controls and the optional public demonstration.

## What is protected

PostgreSQL holds the application state, including accounts and MFA credentials, client
records, attachment bytes, laboratory logos, audit events, access records, access review visits
and signed findings, case communication history, and patients' identifying details and
identifiers. Dumps and backups include the same information.
The application encrypts none of it. Back up the entire database. The container filesystem is
disposable.

Keep the database backup encrypted and restrict access. It contains the authentication
secrets and recovery codes stored by django-allauth, and the patients' protected health
information. Test restores in an isolated, access-controlled environment, never
with a copy of real patient records on a workstation. Back up the deployment configuration
and secret keys separately in a secret manager. Reusing the deployment's secret key on
recovery preserves signed sessions, tokens and the seal used by a demonstration database.

The database enforces restrictions on updating and deleting history. A database owner or
superuser can change the schema or disable triggers. Restrict database administration and
keep separately protected backups.

## Upgrade for patient merges

Take a database backup before upgrading. Apply migrations before the new application serves
requests. The Render Blueprint does this in its pre-deploy command. In a deployment that runs
migrations separately, use `python manage.py migrate --noinput`.

The patient, case and emergency access migrations protect the permanent merge records, their case
corrections and the end reason for emergency access on a linked closed case. PostgreSQL refuses
to reverse a migration if doing so would discard one of those records. Use the
[recovery procedure](#recover-production) if a restore is needed.

## Upgrade for access review

Back up PostgreSQL and apply migrations before serving the new application, as for patient
merges. The new **Can review access records** permission is left unassigned on an existing
installation. Grant it in the admin console to the staff who review records across the laboratory.
Grant **Can view patient information** separately to reviewers who need to reveal a patient's name.

The upgrade adds nullable patient links to the access record and emergency use tables.
New reads of cases, identifiers and related records capture the patient linked to the
record at the time it was read when that link could change. New emergency uses keep the case's patient at their start. Existing rows
remain as recorded. The review page uses case and identifier history for links it can establish.
Where an older read cannot be attributed reliably after a move, it remains in person and
record searches with an unknown patient and is omitted from patient reports.

The upgrade also adds append-only tables for review visits and signed findings. PostgreSQL
refuses to reverse the migrations if that would discard visits, findings or newly recorded
patient links. Use the [recovery procedure](#recover-production) if a restore is needed.

## Decisions the operator must make

Set recovery time and recovery point objectives, backup retention, an encrypted off-provider
destination and a restore-test schedule. Check that the provider's plan meets those
objectives. Give each person a separate account so that audit events identify the people
involved. Review the starter deficiency reasons and decide whether the laboratory will use
an oral authorization limit. See the [requisition follow-up workflow](workflows.md#record-requisition-deficiencies-and-oral-requests).
Decide separately whether to set a case delay limit in calendar days from receipt, and, if practices
order in the portal, [how long an order may wait for a case](workflows.md#follow-up-on-late-portal-orders).
If practices read reports there, decide [how long a report may wait to be
opened](workflows.md#follow-up-on-unopened-reports). If the laboratory sends tests out, decide [how long a
report may take](workflows.md#follow-up-on-send-out-reports) before someone asks for it.
The [monthly figures](workflows.md#review-monthly-quality-indicators) use the laboratory's
time zone. The delay figures apply the current limit to every month. Set up your own
[amendment categories](workflows.md#set-amendment-categories-for-your-laboratory) and decide
who records contact with the ordering client about an amended report.
Choose the laboratory time zone before recording screening hours, and plan when to activate
the laboratory's [screening workload policy](#upgrade-for-screening-workload).
Write the laboratory's record retention statement (Setup > Record retention), and enter the
periods that apply to it in Setup > Retention rules: none ships. The application never deletes
records by itself, and neither the statement nor the rules schedule anything.

## Take a backup

Use PostgreSQL 17 client tools. Configure connection details using PostgreSQL service
definitions and a protected password file. The examples use service names `pathology_lims_source`
and `pathology_lims_restore`. Give the second service its own empty database on an isolated
instance. Confirm the database and host before running a restore.

```sh
pg_dump --dbname=service=pathology_lims_source --format=directory --jobs=4 --no-owner --file=pathology-lims.dump
```

Encrypt and copy the backup to its destination. Record the time, application revision and
database version. To compare source and restored counts, suspend writes while taking the
dump and recording the source counts. Queries issued separately from the dump can otherwise
see a different snapshot.

## Restore into an isolated database

```sh
pg_restore --exit-on-error --no-owner --no-privileges --jobs=4 \
  --dbname=service=pathology_lims_restore pathology-lims.dump
```

Use a role with permission to create the objects in the empty database. Grant the application
role its usual privileges before testing. A provider's point-in-time recovery can also
supply an isolated restored database.

## Verify the restore

1. Start the same application revision with its database connection pointed at the restore.
   Keep outbound mail disabled. Run `python manage.py migrate --check`.
2. Compare these counts with the source summary taken while writes were suspended. An
   installation that captures additional business records can include their tables too.

   ```sql
   select 'accounts', count(*) from accounts_user
   union all select 'organizations', count(*) from clients_client
   union all select 'sites', count(*) from clients_clientsite
   union all select 'contacts', count(*) from clients_clientcontact
   union all select 'attachments', count(*) from attachments_attachment
   union all select 'audit events', count(*) from core_auditevent
   union all select 'access records', count(*) from core_accessrecord
   union all select 'sign-in history', count(*) from accounts_signinevent;
   ```
3. Check stored files and logos. Both queries should return zero.

   ```sql
   select count(*) from attachments_attachment a
   left join attachments_attachmentblob b on b.attachment_id = a.id
   where b.data is null or octet_length(b.data) <> a.size
      or encode(sha256(b.data), 'hex') <> a.sha256;
   select count(*) from core_lablogo where encode(sha256(image), 'hex') <> sha256;
   ```
4. Compare non-internal triggers against the original database and verify the restore
   serves `/ready/`. Sign in and open a known client organization. Record the result of the
   drill.

## Recover production

For a bad application release, check whether the previous revision works with the current
schema before redeploying it. Restoring an older database discards newer writes.

For data loss, stop writes and retain the damaged database. Restore to a separate database,
verify it and reconcile records created since the backup with the laboratory. Switch the
application to the verified database. Keep the old copy for the laboratory's recovery and
retention requirements.

## Upgrade for requisition follow-up

Plan a cutover for the web application and any workers, importers or demo reset job that write
to the same database. Stop older writers before running `python manage.py migrate --noinput`.
Older application code lacks the bench checks for requisition holds and rejected parts. A previous
release also lacks specimen disposition in its report builder and the new end-to-end sign-out
checks. Resume writers on the updated release after the schema is current.

Run `python manage.py setup_lab --admin-username owner`, using the username of an existing
administrator, to load missing starter deficiency reasons and attribute them to that account.
The command preserves existing entries. A supervisor or administrator can review the wording
under **Setup** in **Deficiency reasons**. The optional **Oral authorization limit** under
**Laboratory profile** starts unset. An administrator sets it in calendar days from receipt if
the laboratory wants an overdue figure.

The upgrade preserves signed reports and existing audit and access history. New case and
patient-linked attachment access records can include the patient key as it stood when read.
Older records receive no inferred patient links. Reverse migrations refuse to drop protected
history once relevant records exist. Use the [recovery procedure](#recover-production) if a
release must be rolled back.

## Upgrade for monthly quality indicators

Run `python manage.py migrate --noinput`. This adds the optional case delay limit and an
index on case receipt time. Allow time for the index build on a large case table.
The limit starts unset. Under **Laboratory profile**, an administrator can set or clear
**Days before a case counts as delayed** with a reason. The profile keeps a history of changes.
Once the limit or its history exists, the database refuses to remove the setting by reversing
the migration. Clearing the limit keeps the history.

## Upgrade for significant findings and the call log

1. Back up PostgreSQL. Stop older writers to the database, including application instances,
   workers and any scheduled demo reset, before running `python manage.py migrate --noinput`.
2. Resume on the updated release. Verify **Call log on reports** in **Laboratory profile**.
   New and upgraded laboratories start at **Do not print**. Keep it there until all report
   signing instances run the updated code.
3. If the laboratory elects to print, an administrator sets **After diagnoses** or
   **Before signature** with a reason. In a synthetic test installation, verify the placement
   on the signing review and the issued PDF. Restoring **Do not print** only affects future
   issues. Every PDF already issued keeps its original content.

| Migration | What it adds | When reversal is refused |
| --- | --- | --- |
| `core.0014_lab_call_log_placement` | Report placement setting and its revision history | After a placement change is recorded, including when staff restore Do not print |
| `reports.0012_call_history` | Append-only flags, completed communications and their corrections, voids and retractions | After a call log entry or its audit event exists |
| `reports.0013_report_call_log` | Frozen call sections on individual issues and the printed-call-log amendment choice | After any report issue has printed a call log or an amendment draft has saved a printed call log correction |

After any of those records exist, keep the affected migrations applied and roll forward.
Preserve issued reports and their history. See [the call log workflow](workflows.md#record-significant-findings-and-communications)
for the roles and review steps.

## Upgrade for further work

1. [Back up PostgreSQL](#take-a-backup). Pause requests and jobs, let active writes finish
   and stop all older writers, including application instances, importers and the demo reset.
2. Run `python manage.py migrate --noinput` with PostgreSQL's **READ COMMITTED** isolation.
   The migrations add order history and the link from a signed addendum to its completion.
   Existing slides and signed reports need no backfill.
3. Resume on the updated release. Rehearse the
   [synthetic further-work journey](workflows.md#try-further-work-in-the-demonstration) in an
   isolated demonstration database. Review the laboratory's active stain catalog, its control
   settings and who holds **Can sign out cases**.

| Migration | What it adds | When reversal is refused |
| --- | --- | --- |
| `further_work.0001_initial` | Orders and their events | If orders, events or their audit or access records exist |
| `further_work.0002_history` | History and first sign-out guards | If any orders or events exist |
| `reports.0014_further_completion` | The protected link from an addendum to a completed order | If an issued addendum has a linked completion |

Keep the affected migrations applied after use and roll forward. For recovery from a failed
release, follow [Recover production](#recover-production).

## Set up label printing

Deploy with the updated dependency lockfile and run migrations before serving requests. Labels
use the existing WeasyPrint renderer and its Pango and HarfBuzz system libraries. The Docker image
includes those libraries. For installations outside the image, follow the
[local development instructions](../README.md#local-development) for PDF dependencies. The
`labels.0001_initial` migration preserves recorded layout revisions and print history across
upgrades and refuses reversal once either exists.

Production layouts stay unset until a supervisor or administrator configures the laboratory's
stock. The demonstration seeds marked trial layouts with names omitted. Open a synthetic label
PDF and check the print at actual size (100%) with the laboratory's printer, stock and print
dialog. QR can fit where Code 128 needs wider stock. For devices that require their own printer
commands, the roadmap is [exploring direct printing](roadmap.md#exploring).
[Print specimen labels](workflows.md#print-specimen-labels)

## Set up station scanning

Apply `stations.0001_initial` before serving requests and collect static assets to include the
local QR and Code 128 reader. The migration creates append-only scan and inventory history.
Reversal is refused once it has scan, inventory or related audit records.

Use HTTPS for phone cameras. Preserve the application's page-specific Permissions-Policy
through the proxy. On supported browsers, the authorized lookup and station pages offer
**Use camera** when there is a scan form. Camera access requires browser permission. Keyboard
entry and scanners that type into the field work without camera access.

Test both label formats used by the laboratory on its actual phones and printed stock.
Check small labels, glare and rotation, and try manual entry after denying camera access.
[Scan labels at the bench](workflows.md#scan-labels-at-the-bench)

## Set up material custody

Run migrations before serving the updated application. `stations.0002_scanned_item_history`
adds the scan history index and `custody.0001_initial` adds the location catalog, its revisions
and append-only custody events. Earlier scans remain readable with **Location not recorded at
this scan**. The custody migration refuses reversal once any locations, custody history
or related audit records exist.

A supervisor or administrator adds the laboratory's own locations in **Setup > Locations**.
Station verification works with the location left blank. Recording a placement, move or
handover needs an active destination. Have staff reopen any station page left open from an
earlier release before confirming a location.
[Track material custody](workflows.md#track-material-custody)

## Upgrade for the referral laboratory register

[Back up PostgreSQL](#take-a-backup), pause requests and jobs and let active writes finish.
Run `python manage.py migrate --noinput` at PostgreSQL's **READ COMMITTED** isolation level
before serving the updated application. The `referrals.0001_initial` migration creates the register and its
revision history, linked to `custody.0001_initial` locations. Existing locations and their
custody history need no backfill.

Supervisors or administrators can then [register outside laboratory sites](workflows.md#set-up-referral-laboratories).
A fresh or reset demonstration has a synthetic registration and a spare outside location.
Ordinary laboratory setup starts with an empty register.

With writers stopped, preview a reversal for an unused register with
`python manage.py migrate referrals zero --plan`. PostgreSQL refuses reversal if a registration,
revision or related audit event exists, including history of retired entries. After use,
keep the migration applied and roll forward. Follow any additional guards for dependent
migrations listed in the plan. See [Recover production](#recover-production).

## Upgrade for send-outs and returns

1. [Back up PostgreSQL](#take-a-backup). Pause requests and scheduled jobs, drain active writes
   and stop all instances and workers using the older release. Keep them stopped during the
   upgrade.
2. Run `python manage.py migrate --noinput` at PostgreSQL's **READ COMMITTED** isolation level.
   Apply `referrals.0002_dispatch` and `referrals.0003_internal_work` together before serving
   requests on the updated release. The first adds dispatches, return attempts and the checks
   linking them to custody and audit history. The second adds checks on internal work and
   case or item changes that would strand a return. Existing register, custody and signed report
   records need no backfill.
3. Check the active referral laboratory and its reviewed outside location revision. Make sure
   an active internal location is available for returns. In an isolated synthetic installation,
   verify a dispatch, a partial return and the resulting custody and case counts. Check that an
   out item is unavailable for affected internal work and that earlier history remains readable.
   See [Track send-outs and returns](workflows.md#track-send-outs-and-returns).

With writers stopped, `python manage.py migrate referrals 0001_initial --plan` previews the
reversal of both send-out migrations while keeping the register. Both refuse reversal if any
dispatch, roster, revision or return attempt exists, or if a dispatch revision or return attempt
has an audit record. Voided or cancelled dispatches still count. After use, keep the migrations
applied and roll forward. See [Recover production](#recover-production) if the release needs
recovery.

## Upgrade for original send-out reports

1. [Back up PostgreSQL](#take-a-backup), pause requests and scheduled jobs, let active writes
   finish and stop instances and workers running the older release.
2. Run `python manage.py migrate --noinput` at PostgreSQL's **READ COMMITTED** isolation
   level before serving the updated release. `referrals.0004_sources` follows
   `referrals.0003_internal_work` and depends on `attachments.0002_database_rules`. It adds
   receipt, review and withdrawal history and checks linking each receipt to its protected
   PDF and audit evidence. Earlier dispatches, files and signed reports need no backfill.
   Start intake from the numbered send-out for an eligible existing or new request.
3. Check the active performing sites and reviewed locations in the
   [referral laboratory register](workflows.md#set-up-referral-laboratories). Check the
   staff roles and explicit **Can view patient information** grants. In an isolated synthetic
   installation, verify receipt, number reveal and PDF download with the laboratory's
   confirmation setting. Check the two access records and the effect of withdrawal.
   See [Receive original send-out reports](workflows.md#receive-original-send-out-reports).

With writers stopped, `python manage.py migrate referrals 0003_internal_work --plan`
previews reversal. PostgreSQL refuses reversal if an original receipt, protected attachment
or related receipt, review or withdrawal audit record exists. A withdrawn original still
counts. After use, keep the migration applied and roll forward. See
[Recover production](#recover-production).

## Upgrade for signed send-out summaries

1. [Back up PostgreSQL](#take-a-backup). Pause requests and scheduled jobs, drain active writes
   and stop all older instances and workers that can write reports. Keep the older writers
   stopped during the upgrade.
2. Run `python manage.py migrate --noinput` at PostgreSQL's **READ COMMITTED** isolation level
   before allowing staff to issue send-out summaries. `reports.0017_referral_summaries` depends
   on `referrals.0004_sources` and `reports.0016_join_marker_results_and_named_collection_times`.
   Existing signed originals, addenda, amendments and PDFs need no backfill. Earlier report
   branches retain their signed content and links.
3. In an isolated synthetic installation, check that the Pathologist has **Can sign out cases**
   and **Can view patient information** and can open the case. Follow the
   [demonstration journey](workflows.md#try-a-signed-send-out-summary-in-the-demonstration).
   Check the issued test, every performing laboratory name and address, and the attribution in
   both the signed report and PDF. Record a replacement or a withdrawal and sign the new wording
   on the current summary. Check that earlier PDFs remain readable and that a portal account
   sees only its authorized signed versions.

With writers stopped, `python manage.py migrate reports 0016_join_marker_results_and_named_collection_times --plan`
previews reversal. The tested reversal keeps earlier signed reports and their PDFs with no
signed send-out summary or saved send-out correction. PostgreSQL refuses reversal once either
exists, including a historical summary after replacement or withdrawal. After use, keep the
migration applied and roll forward. See [Recover production](#recover-production).

## Set up processing runs

Apply the `stations.0003_processing` and `processing.0001_initial` migrations before serving
requests. They add the Processing station and its append-only run and embedding records.
Earlier scans remain readable. The processing migration refuses reversal after processing
or embedding history exists.

Histotechnologists, laboratory supervisors and administrators can open **Processing runs**.
They enter the laboratory's processor and program names at run start. The workflow records
the roster, scans and embedding confirmations. Processor setup and operation stay with the
laboratory. An active internal location is needed only if staff choose to verify where they
handled a cassette. Camera scanning uses the same HTTPS and browser requirements as
[station scanning](#set-up-station-scanning).
[Record processing runs and embedding](workflows.md#record-processing-runs-and-embedding)

## Set up stain runs

`stain_runs.0001_initial` is additive. It creates the append-only run, roster, scan and
control records. Before applying `stain_runs.0002_checking_gate`, stop or drain all application
processes and other writers that can still record slide checks with older code. If the
deployment runs all pending migrations together, drain these writers before that step.
Apply both migrations before serving the updated application. Keep PostgreSQL transaction
isolation at `READ COMMITTED` for stain-run operations.

The upgrade retains recorded checks, their history and signed reports. It does no historical
backfill. An unchecked slide with an older staining entry still needs an acceptable result
from a newly recorded run if its stain revision requires a control. The migrations refuse
reversal once stain-run history exists.

`stain_runs.0005_lots` adds the table for reagent and antibody lots on runs. Apply it before serving
the updated application, which reads the table on every slide's control history. It is additive and
changes no existing record. Runs recorded earlier have no lots until staff enter them with a
reason. Its reversal is refused once a lot is recorded.

In **Setup > Reference data > Stains**, the laboratory sets the control requirement.
Each slide uses the stain revision recorded when it was made.
The laboratory chooses its stainer names, control references and assessment procedures.
Camera scanning uses the same requirements as [station scanning](#set-up-station-scanning).
[Record stain runs and controls](workflows.md#record-stain-runs-and-controls)

## Upgrade for marker reference data

1. [Back up PostgreSQL](#take-a-backup) and pause requests and jobs. Let active writes finish
   and stop all older writers, including any catalog importers and the demonstration reset job,
   before running migrations.
2. Run `python manage.py migrate --noinput` to apply `catalog.0006_marker_catalog` before
   serving the updated application. The migration adds optional stain fields and creates the
   marker result choice and panel histories. Earlier stain revisions and their checksums,
   recorded slides and orders, and signed reports stay as recorded.
3. Upgrade all stain revision readers before entering any of the new stain details, including
   any integrations that read revision data. Readers must handle both
   `pl.stain-revision/1` and `pl.stain-revision/2`. A new revision uses format 2 when at least
   one marker detail is filled in. Clearing all three details writes a new revision in format 1.

Reversal restores the earlier catalog rules at PostgreSQL's `READ COMMITTED` isolation level.
It is available only before marker details, format 2 revisions, marker choices, panels or their
audit history exist. Clearing details or retiring entries preserves that history. After use,
keep the migration applied and roll forward. For recovery, see [Recover production](#recover-production).

Laboratory supervisors and administrators can then enter the laboratory's own choices and panels
under **Setup > Reference data**. A new or freshly reset sealed demonstration has synthetic
examples. The laboratory setup command leaves both marker lists empty.
See [Set up marker reference data](workflows.md#set-up-marker-reference-data).

### Enable marker panel ordering

Follow the pause and backup steps above. Apply `further_work.0003_panel_orders` and its
prerequisites, including `catalog.0006_marker_catalog`, before accepting panel orders.
Existing individual orders need no backfill. Use PostgreSQL's **READ COMMITTED** isolation.
Once a panel order or its audit history exists, keep the migration applied and roll forward.

Review available panels and their member revisions before resuming ordering. In an isolated
fresh demonstration, [place a synthetic panel](workflows.md#try-a-marker-panel-in-the-demonstration)
and confirm that it creates one order for each member.

### Enable marker results on reports and addenda

1. [Back up PostgreSQL](#take-a-backup). Pause requests and jobs, let active writes finish,
   and stop older application instances, importers and the demo reset. Use PostgreSQL's
   **READ COMMITTED** isolation.
2. Run `python manage.py migrate --noinput` before enabling result entry. The report
   migrations must reach `reports.0016_join_marker_results_and_named_collection_times`.
   It joins `reports.0015_marker_results` and
   `reports.0015_join_further_work_and_named_collection_times` without changing records.
   The marker branch adds per-output revisions in `signout.0007_marker_results` and
   report guards in `reports.0015_marker_results`. The other branch brings in
   `reports.0012_named_collection_time`, which updates the named time zone check
   for collection corrections. Existing slides and issued PDFs need no backfill.
   Update readers of `pl.report/1` to accept the optional marker sections.
3. Resume on the updated release. Check the laboratory's [marker setup](workflows.md#set-up-marker-reference-data)
   and who holds **Can sign out cases**. In an isolated fresh demo, [try marker entry](workflows.md#try-marker-results-in-the-demonstration),
   check exact values in the signed PDF, and verify that a later correction leaves the earlier
   version as issued.

| Migration | When reversal is refused |
| --- | --- |
| `reports.0015_marker_results` | When marker result revisions or their audit events, signed marker sections or saved marker corrections exist |
| `signout.0007_marker_results` | When marker results or their audit or access records exist, or an issued report has a marker section |

With writers stopped, preview a marker-only reversal using
`python manage.py migrate signout 0006_previous_case_relation --plan`. The plan reverses
`reports.0016_join_marker_results_and_named_collection_times` before
`reports.0015_marker_results` and `signout.0007_marker_results`, keeping the named
collection time branch. Follow any additional guards for dependent migrations listed in the
plan. Once marker history exists, keep the migrations applied and roll forward. See
[Recover production](#recover-production).

## Upgrade for non-gynecologic cytology

1. Pause requests, scheduled jobs, importers and the demo reset. Let active writes finish
   and stop older application instances. [Back up PostgreSQL](#take-a-backup).
2. Use PostgreSQL's **READ COMMITTED** isolation and run `python manage.py migrate --noinput`
   with the updated release before restarting writers. Apply the whole migration plan.
   `cytology.0001_initial` installs accession-time routing. `cytology.0002_part_records`
   and `histology.0008_cytology_preparations` depend on it and both precede
   `cytology.0003_screening`. The release guards in `reports.0018_cytology_review`
   follow screening, `reports.0017_referral_summaries` and
   `stain_runs.0004_material_guards`. Update readers of `pl.report/1` to accept the
   optional `cytology` section before writers resume.
3. Resume on the updated release. New accessions with any non-gynecologic cytology case type
   enter **Cytology**. Previously accessioned cases keep the existing Grossing and Slides
   workflow. Existing cases, slides and issued PDFs require no backfill. To route future
   accessions differently after a case type has been used, create a new type for those cases
   using its own case number prefix. Check the laboratory's assignments and
   **Can sign out cases** grants. In an isolated fresh demonstration, try
   [screening, sign-out and adequacy correction](workflows.md#try-non-gynecologic-cytology-in-the-demonstration).

| Migration | When reversal is refused |
| --- | --- |
| `cytology.0001_initial` | A case uses the Cytology workflow, even before preparation work |
| `cytology.0002_part_records` | Part records or their audit or access history exist |
| `histology.0008_cytology_preparations` | A case on the workflow has a block or slide |
| `cytology.0003_screening` | Screening records, linked slide history or screening audit or access history exist |
| `reports.0018_cytology_review` | A signed version has a cytology review or an amendment revision has an adequacy correction |

Before the first new accession on this workflow, preview reversal with writers stopped using
`python manage.py migrate cytology zero --plan`. Review every dependent migration in the plan.
Once a new accession enters Cytology, keep the migrations applied and roll forward.
See [Recover production](#recover-production).

## Upgrade for gynecologic cytology

1. Pause web traffic, scheduled jobs, importers and the demonstration reset. Let active writes
   finish, stop older application instances and [back up PostgreSQL](#take-a-backup).
2. With PostgreSQL at **READ COMMITTED**, run `python manage.py migrate --noinput` with the new
   release. Apply the entire plan before starting any updated readers or writers. The four
   migrations below build on [non-gynecologic cytology](#upgrade-for-non-gynecologic-cytology).
3. Start the updated application and resume work. New gynecologic accessions take the new route.
   Earlier cases keep their original workflow, material and reports. The upgrade needs no
   backfill, package change or new access grant. A case type already in use keeps its route.
   Create a new type with a distinct prefix if future accessions need a different route.
   Try the [intake and first slide](workflows.md#try-gynecologic-intake-in-the-demonstration)
   in an isolated fresh demonstration.

The application accepts up to 7,500 request fields to fit all 702 parts, up to 50 additional
history rows, and the intake controls. Keep this capacity when overriding Django settings.
The existing request-body and file-upload limits still apply.

| Migration | What it adds | When reversal is refused |
| --- | --- | --- |
| `cytology.0004_gynecology` | Accession-time routing after `cytology.0003_screening` | A case uses the new route, even without history or material |
| `cytology.0005_gynecology_history` | Attributed history and preparations after `cytology.0004_gynecology` and `reports.0018_cytology_review` | A history revision or its audit or access records exist |
| `histology.0009_gynecology_slides` | Direct slide and material guards after `histology.0008_cytology_preparations` and `cytology.0005_gynecology_history` | A case uses the new route |
| `reports.0019_gynecology_gates` | Diagnosis, send-back and report guards after `reports.0018_cytology_review` and `cytology.0004_gynecology` | A case uses the new route |

With traffic and jobs paused, preview reversal using
`python manage.py migrate cytology 0003 --plan` and review any additional dependent migrations.
An allowed reversal removes the new route and history tables and their guards, and restores
the prior slide guard. Restart the earlier application after the schema reversal is complete.
After the new route is in use, keep all four migrations applied and roll forward.
See [Recover production](#recover-production).

## Upgrade for gynecologic screening and release

1. Pause web traffic, scheduled jobs, importers and any demonstration reset. Allow active
   writes to finish, stop older application instances and [back up PostgreSQL](#take-a-backup).
2. With PostgreSQL at **READ COMMITTED**, inspect `python manage.py migrate --plan`, then run
   `python manage.py migrate --noinput` from the new release. Apply the complete plan before
   starting any updated readers or writers. The release depends on the existing
   [gynecologic intake migrations](#upgrade-for-gynecologic-cytology).
3. Resume on the updated release. Cases on the gynecologic workflow can be screened when they
   meet the current checks. Older cases outside that workflow keep their original route and
   signed versions. The upgrade requires no backfill, new package or new runtime setting.
4. Review the laboratory's setup before staff begin screening. A normal installation starts
   with empty adequacy and interpretation lists, no personal release authority and no new
   account or group grants. A laboratory supervisor or administrator records the choices and
   names authorized screeners. The laboratory assigns the new supervision capability explicitly
   to eligible pathologists. Rehearse both routes with
   [a fresh isolated demonstration](workflows.md#try-gynecologic-screening-and-release-in-the-demonstration).

| Migration | Dependencies and change | Reversal |
| --- | --- | --- |
| `accounts.0007_supervise_cytology` | Adds the capability after `accounts.0006_review_access_records`. | Removes the permission and any account or group grants for it. |
| `catalog.0007_gynecology_settings` | Adds revisioned lists and personal release decisions after `catalog.0006_marker_catalog` and the user model. | Refused if gynecologic choices, revisions, authority or their audit history exist. |
| `cytology.0006_primary` | Adds checked-slide screening after both new settings migrations, `cytology.0005_gynecology_history`, `histology.0009_gynecology_slides` and the patient merge and case correction migrations. | Refused if screening, its linked slide history or screening audit or access records exist. |
| `reports.0020_gynecology_release` | Adds signed release after the new capability, settings and screening migrations and `reports.0019_gynecology_gates`. | Refused if release links or versions with gynecologic content exist. |
| `reports.0021_gynecology_amendments` | Adds signed findings corrections after `reports.0020_gynecology_release`. | Refused if a gynecologic finding correction has been saved on an amendment revision. |

Keep all five migrations applied and roll forward once the laboratory uses the feature.
For an unused installation, inspect the full dependent plan before considering reversal.
For example, `python manage.py migrate reports 0019 --plan` shows the report rollback.
Check the plans for screening, settings and accounts separately in dependency order. Pause
all traffic and jobs, keep PostgreSQL at **READ COMMITTED**, and restart earlier application
code only after any authorized schema reversal completes. See [Recover production](#recover-production).

## Upgrade for screening workload

1. Pause web traffic, scheduled jobs, importers and any demonstration reset. Allow active
   writes to finish, stop older application instances and [back up PostgreSQL](#take-a-backup).
2. Verify the deployment's `TIME_ZONE`. With PostgreSQL at **READ COMMITTED**, inspect
   `python manage.py migrate --plan`, then run `python manage.py migrate --noinput` from
   the new release. `cytology.0007_workload` depends on `cytology.0006_primary` and
   `reports.0021_gynecology_amendments`. Apply the complete plan before starting updated
   readers or writers.
3. Resume on the updated release. The migration adds policy, assessment and hours histories
   and counts existing screening in place. It requires no backfill, new capability grant or
   new runtime setting. Existing screening work and report versions remain available.
4. Coordinate activation with the people who record and supervise screening. Screeners can
   record their own hours before activation. The first save in **Setup > Workload policy**
   turns on workload checks and makes it possible for staff with **Can supervise cytology**
   to record personal limits. Screening saved before activation counts if it falls within
   the current 24 elapsed hours. See [Record and review screening workload](workflows.md#record-and-review-screening-workload)
   for setup, blocked work and the supervision lists.

Recorded workload dates bind to the deployment's time zone. A declaration can establish that
zone before the policy is saved. After the policy is saved, a different `TIME_ZONE` blocks
new screening and workload edits. An earlier declaration in a different zone can also block
policy setup. Keep the recorded zone in the deployment configuration. The application has no
editor to convert previously recorded workload dates.

Keep the migration applied and roll forward once any policy, assessment, hours entry or related
audit event exists. PostgreSQL refuses reversal in those cases, including when a screener has
only entered hours before activation. For an unused installation, inspect the dependent plan
with `python manage.py migrate cytology 0006 --plan`. Reversal of the unused workload migration
preserves prior screenings. Pause readers, writers and jobs and keep PostgreSQL at
**READ COMMITTED** for a schema reversal. See [Recover production](#recover-production).

## Upgrade for rescreening

1. Pause web traffic, scheduled jobs, importers and demonstration resets. Allow active writes
   to finish, stop older application instances and [back up PostgreSQL](#take-a-backup).
2. Keep PostgreSQL at **READ COMMITTED** and preserve the recorded workload `TIME_ZONE`.
   Inspect `python manage.py migrate --plan`, then run `python manage.py migrate --noinput`
   from the new release. Apply the whole plan before resuming updated readers or writers.
3. Resume the web service and [scheduled jobs](#scheduled-jobs) from the same release. In
   **Setup > Scheduled jobs**, check that **Draw rescreens** runs. The first negative cases
   on a workflow without a policy wait for setup. The upgrade creates no selections, reviews,
   grants or policy values. Existing access, case routes, issued versions and PDFs retain
   their recorded state.
4. When the laboratory is ready to enable draws, assign the explicit rescreening capability
   to the intended staff. If its workload policy is active, eligible staff need current
   assessments and today's declared hours to record new rescreens. An administrator saves
   the first percentage in **Setup > Rescreening policy**. This selects open gynecologic
   workflow cases with any recorded negative for independent review, including those with a
   superseded negative. It preserves the first negative, actual marks and existing coverage
   requirements. See [Rescreen negative gynecologic cases](workflows.md#rescreen-negative-gynecologic-cases).

| Migration | Dependencies and change | Reversal |
| --- | --- | --- |
| `accounts.0008_rescreen_gynecologic_cytology` | Adds the explicit permission after `accounts.0007_supervise_cytology`. | Removes the permission and its account and group grants. |
| `cytology.0008_rescreen` | Adds append-only selection and review records and extends workload after `cytology.0007_workload`, `accounts.0008_rescreen_gynecologic_cytology` and `jobs.0003_report_notice_organization`. | Refused while selection, policy or review data or related audit or access records exist. |
| `reports.0022_rescreen_release` | Adds nullable result and decision links to the original release after `reports.0021_gynecology_amendments` and `cytology.0008_rescreen`. | Refused while a release links to a rescreen result or decision. |

Once selection or review history exists, keep all three migrations applied and roll forward.
For an unused installation, inspect the rollback dependency plans, beginning with
`python manage.py migrate reports 0021 --plan`, then `python manage.py migrate cytology 0007 --plan`
and `python manage.py migrate accounts 0007 --plan`. Pause readers, writers and jobs for
reversal. Start earlier application code after the authorized schema reversal completes.
See [Recover production](#recover-production).

A previously sealed demonstration preserves its records and settings. Use a fresh isolated
demonstration or its next eligible reset for the [synthetic rescreening exercise](workflows.md#try-rescreening-in-the-demonstration).

## Upgrade for correlation and look-back

1. In **Reference data > Case types**, review the kind of each type already used on signed
   reports. For earlier reports, correlation uses the kind in effect at upgrade. Earlier
   reports have no reliable record of whether the type was **Surgical pathology** or
   **Consultation** when signed. Check any known historical changes against the laboratory's
   records before relying on those cases for correlation.
2. Pause web traffic, scheduled jobs, importers and demonstration resets. Allow active writes
   to finish, stop older application instances and [back up PostgreSQL](#take-a-backup).
3. Use PostgreSQL at **READ COMMITTED** and preserve the deployment's laboratory `TIME_ZONE`.
   This zone determines the five-year receipt boundary. From the new release, inspect
   `python manage.py migrate --plan` and run `python manage.py migrate --noinput`. Apply the
   full plan before resuming readers, writers and scheduled jobs on the new release.
4. Review the intended staff's existing **Can supervise cytology** grants and case access.
   A reviewer who opens or resumes an amendment also needs direct Pathologist membership
   and **Can sign out cases**. A laboratory supervisor or administrator sets interpretation
   marks in **Reference data > Gynecologic choices**. If a classification change ends
   coverage for an unsigned case, an eligible screener uses **Record new screening** with
   current choices and a reason. The new examination counts toward the screener's workload.
   See [correlation and look-back](workflows.md#correlate-gynecologic-findings-and-review-prior-cases).

| Migration | Dependencies and change | Reversal |
| --- | --- | --- |
| `catalog.0008_gynecology_correlation` | After `catalog.0007_gynecology_settings`, adds the default-off interpretation flag to choices and revisions and checks catalog history and compatibility. | Refused if any choice or revision is flagged or any catalog choice audit snapshot explicitly records `requires_correlation`, even as false. |
| `cytology.0009_correlation` | After `catalog.0008_gynecology_correlation`, `cytology.0008_rescreen` and `reports.0022_rescreen_release`, with existing account, case, patient merge and audit dependencies. Adds the signed-case projection, append-only review history and database guard on switching between **Surgical pathology** and **Consultation** after the first report of the type is signed. | Refused if any review or correlation audit or access record exists. When reversal is allowed, it removes the database guard even if signed reports already exist. The catalog service enforces the restriction until earlier application code is running. |

An empty installation gets an empty review history and queues. On upgrade, existing choice
revisions default to unmarked. Earlier issued reports and PDFs, audit records and grants
are preserved. Earlier issued structured negatives can qualify as prior cases once a
flagged finding is issued. The upgrade creates no reviews, classification marks, grants,
new job or extra configuration.

After upgrade, use a new case type with its own prefix to change between **Surgical
pathology** and **Consultation** for future cases once a report of the existing type is
signed. Renaming and retiring a type remain available. The existing restrictions on
switching into or out of cytology after accession still apply.

Both reversal checks must allow a full rollback. If either check refuses reversal, roll
forward. For an unused installation, pause readers, writers and jobs and inspect the
dependency plan with
`python manage.py migrate cytology 0008 --plan`, then `python manage.py migrate catalog 0007 --plan`.
Use **READ COMMITTED** and resume earlier application code only after authorized reversal
completes. See [Recover production](#recover-production).

A previously sealed demonstration keeps its choices, grants, existing cases and versions.
Its older example findings remain unmarked, even after an ordinary seed rerun. The
[synthetic correlation exercise](workflows.md#try-correlation-and-look-back-in-the-demonstration)
uses a fresh isolated seed or eligible reset. Seeding prepares the examples through screening
and rescreening and leaves sign-out to the person following the exercise.

## Upgrade for annual cytology statistics

1. Pause web traffic, scheduled jobs, importers and demonstration resets. Let active
   requests finish, stop older application instances and [back up PostgreSQL](#take-a-backup).
2. At **READ COMMITTED**, inspect `python manage.py migrate --plan` and apply the full
   plan with `python manage.py migrate --noinput` before starting the updated application.
   Preserve the laboratory `TIME_ZONE` used for year boundaries.
3. Review the existing **Can supervise cytology** grants. Eligible staff can read the
   page and download as soon as the upgrade is live. There is no activation setting,
   grant migration, new scheduled job or dependency to install. On a sealed
   demonstration, the [exercise](workflows.md#try-annual-cytology-statistics-in-the-demonstration)
   uses the fresh seed's existing grant and unsigned examples. A previously seeded
   demonstration keeps its settings and records.
4. A laboratory supervisor or administrator sets **Unsatisfactory** on the applicable
   interpretations in **Reference data > Gynecologic choices**. New choices without a
   classification and all existing revisions start **Unclassified**. This cutover
   supplies neither historical classifications nor case-level marks derived from part
   adequacy. Earlier signed text, PDFs and classifications stay as issued. If a choice
   change ends coverage on an unsigned case, the original author or another eligible
   screener uses **Record new screening**. Select the current choices and give a reason.
   The new examination counts toward the screener's workload. If a pending amendment
   uses the changed interpretation, reopen it, select the current choice and review
   again before signing. Check any linked rescreen and decision that used a changed
   interpretation.
   [Screening and release](workflows.md#record-and-release-gynecologic-screening).

| Migration | Change | Reversal |
| --- | --- | --- |
| `catalog.0009_gynecology_unsatisfactory` | Follows `catalog.0008_gynecology_correlation` and extends its choice revision and release compatibility checks with a nullable laboratory designation on choices and revisions. Audit history from older writers remains readable. | Refused if any choice or revision has a recorded Yes or No, or any choice audit snapshot contains `is_unsatisfactory`, including an explicit null. |

A newer writer can record the key as null during a catalog edit even when the field is
left **Unclassified**. Keep the migration applied and roll forward once the reversal
guard applies. If reversal is allowed, pause readers and writers, inspect
`python manage.py migrate catalog 0008 --plan`, and reverse at **READ COMMITTED** before
restarting earlier application code. See [Recover production](#recover-production).

## Upgrade for outside consultations

1. Schedule an interruption. Pause web traffic, scheduled jobs, importers and demonstration
   resets. Drain active writes and stop instances running the earlier release.
   [Back up PostgreSQL](#take-a-backup) while writes are paused.
2. From the updated release, at PostgreSQL **READ COMMITTED**, inspect
   `python manage.py migrate --plan` and run `python manage.py migrate --noinput`.
   Apply the full plan before starting the updated application or jobs and resuming traffic.
   Keep earlier application instances stopped after cutover. The trigger that marks new
   consultation cases requires the source and inventory in the same accession transaction.
3. Review the active **Consultation** case types, their prefixes, **Referring laboratory**
   client records, the sites they order for and the current clinician affiliations. Check
   the authorized staff and designated internal and external custody locations. Use
   [an isolated synthetic demonstration](workflows.md#try-outside-consultation-in-the-demonstration)
   to verify receipt, local labels, signature, site access and material return.

| Migration | Change | Reversal |
| --- | --- | --- |
| `consultations.0001_initial` | Adds the marker, source and item receipt history. | Refused if a marker or a consultation audit or access record exists. |
| `cases.0006_consultation_parts`, `histology.0010_received_material` | Support groups without a physical container, and received blocks and slides with no invented local processing or cutting. | Depend on reversing the consultation rules first. |
| `consultations.0002_intake_rules`, `consultations.0003_material_rules` | Mark new consultation cases at accession, enforce complete receipts and protect the boundaries of local work and readiness. | Refused once any case has a consultation marker. |
| `requisitions.0004_receipt_confirmation` | Binds new relabelling confirmations to the receipt corrections recorded on that case. Existing conversations and decisions keep their data. | Refused if a client confirmation exists on a marked consultation, even when no item was corrected. |
| `consultations.0004_returns` | Protects original received inventory, return history, custody and availability for new work. | Refused when a return batch or its audit history exists, including a voided return. |
| `reports.0023_consultation_release` | Checks the current consultation evidence and freezes its signed section with the original referring party. | Refused if any signed version belongs to a marked consultation. |
| `reports.0024_consultation_amendment_site` | Allows an amendment to clear the optional printed site of a part when the source report has the frozen consultation section. | Refused once any saved amendment revision clears a part site, even if it is unsigned or a later report restores the value. |

Only newly accessioned cases take the outside-material route. Earlier cases of the
**Consultation** kind remain unmarked and continue through their previous workflow,
whether open or closed. Their numbers, receipt and work history, signatures and PDFs are
preserved. The upgrade creates no earlier receipts, work, shipments or portal grants.

Following a received item's wording correction, use fresh client confirmation on the
same deficiency before relabelling. An unversioned confirmation recorded before this
migration on a corrected receipt cannot authorize relabelling. Conversations and decisions
already recorded remain readable, including the original times of attempts and reached
contacts. After cutover, a confirmation recorded before the correction is stale even
if the recorded times match.

For an unused installation with readers, writers and jobs stopped, inspect the dependency
plan with `python manage.py migrate consultations zero --plan` and check that each dependent
reversal can complete before running the plan. Resume the earlier release only after an
authorized full reversal. Once there is consultation history, keep the migrations and
roll forward. See [Recover production](#recover-production) for database recovery.

A sealed demonstration keeps its earlier records on upgrade or reseeding. A fresh
isolated installation or an eligible reset creates the new synthetic receipts with no
signed reports or recorded deliveries. See
[Try outside consultation in the demonstration](workflows.md#try-outside-consultation-in-the-demonstration).

## Upgrade for intraoperative consultations

1. Schedule an interruption. Pause web traffic, scheduled jobs, importers and demonstration
   resets. Drain active writes and stop earlier application instances.
   [Back up PostgreSQL](#take-a-backup) while writes are paused.
2. At PostgreSQL **READ COMMITTED**, inspect `python manage.py migrate --plan` and run
   `python manage.py migrate --noinput` from the updated release. The release registers the
   `intraoperative` app. Apply the entire plan, including the report guards, before starting the
   updated application and jobs or restoring traffic. Keep earlier writers stopped after cutover.
3. Verify access and sign-out in an isolated deployment using
   [the synthetic walkthrough](workflows.md#try-intraoperative-consultations-in-the-demonstration).
   Review the existing staff roles, assignments, sign-out grants and clinician affiliations.
   This release adds no role or grant. The administrator can set the optional intraoperative
   reporting target in **Laboratory profile > Time limits**. It starts blank and is independent
   of both the case delay limit and the Call log placement.

| Migration | Change | Reversal |
| --- | --- | --- |
| `intraoperative.0001_initial` | Adds numbered consultations and their receipt, result, material and correlation history after the existing case, material and outside-consultation release schema. | Refused if a consultation entry or matching audit or access history exists. |
| `intraoperative.0002_guards` | Adds the PostgreSQL history, eligibility, revision, material and audit guards. | Refused under the same history conditions. |
| `reports.0025_intraoperative_release` | Requires current consultation evidence before first issue, protects the signed section and validates corrections. Depends on `intraoperative.0002_guards` and `reports.0024_consultation_amendment_site`. | Refused under the consultation history guards, including when entries have been voided. |
| `core.0015_lab_intraoperative_report_limit` | Adds the initially blank reporting target and its range constraint after `core.0014_lab_call_log_placement`. | Refused if a target is set or an audited target change exists, even after clearing the setting. |

Existing cases retain their workflow and history. The migrations infer no past consultations
from calls, material or reports. Eligible open surgical cases can record new entries after
cutover. Earlier signed content, signatures and PDFs retain their issued data.

For an unused installation, stop readers and writers and inspect the reversal plans with
`python manage.py migrate intraoperative zero --plan` and
`python manage.py migrate core 0014_lab_call_log_placement --plan`. Review each dependent
reversal before proceeding. Once protected consultation or target history exists, keep the
migrations and roll forward. See [Recover production](#recover-production) for database recovery.

In a fresh or reset synthetic demonstration, `DEMO-REQ-003` supplies a ready case and draft.
The consultations, calls and timing target are set separately during the exercise.

## Upgrade for report templates

1. Schedule a cutover. Pause writes, including scheduled jobs and demonstration resets, and
   [take an encrypted PostgreSQL backup](#take-a-backup). Keep the deployment configuration
   and secrets in their separate backup.
2. Review `python manage.py migrate --plan` and apply the full plan with
   `python manage.py migrate --noinput` before the updated application serves requests.
   `catalog.0010_report_templates` adds the template and version tables with database guards
   for permanent codes, attributed versions and immutable history.
3. Open **Reference data > Report templates** on the updated installation. The list starts
   empty. Existing staff roles already control access. Check authoring, preview and history in
   an isolated installation using [the synthetic walkthrough](workflows.md#try-report-templates-in-the-demonstration).

The migration adds no starter templates or case data. Earlier cases, drafts, signatures and
issued reports keep their existing content. Back up the complete database after the laboratory
starts using templates so the backup includes both definitions and attributed history.

On an unused installation, stop readers and writers and inspect the reversal with
`python manage.py migrate catalog 0009_gynecology_unsatisfactory --plan`. PostgreSQL refuses to
reverse the migration once a template, version or associated audit event exists, including after
retirement. Keep the schema and roll forward once it holds history. See
[Recover production](#recover-production) if database recovery is needed.

## Upgrade for disposal

Back up PostgreSQL and apply migrations before the updated application serves requests, as for the
other upgrades. `accounts.0009_authorize_disposal` declares the **Can authorize disposal**
permission without giving it to any account or group; grant it in the admin console to the staff
who authorize disposals. `archive.0005_disposals` adds the disposal tables and
`archive.0006_disposal_rules` the database guards that keep a disposal and its items and write
their record and cancellation once. Nothing is due until the laboratory has active
[retention rules](workflows.md#retention-rules-and-retain-until-dates) for blocks or slides, and no
disposal is created by the upgrade.

On an unused installation, inspect the reversal with
`python manage.py migrate archive 0004_loan_rules --plan`. Reversing `accounts.0009` removes the
permission and every grant of it. Once a disposal exists, keep the schema and roll forward. See
[Recover production](#recover-production) if database recovery is needed.

## Upgrade for later work on lent or disposed-of material

Back up PostgreSQL and apply `archive.0007_material_rules` with the web processes and jobs of the
earlier release stopped. It adds database triggers and no table or column, and locks the tables of
orders, send-outs, consultation returns, loans and disposals while it adds them. That release does not
leave lent or disposed-of material out of its choices, so a form it still served would be refused by
the database with an error.

The upgrade changes no record and does not stop at one that already conflicts, such as a send-out of a
block that is on loan. That send-out can still be returned, corrected, cancelled or voided, and the loan
returned. An outstanding order whose source is lent or disposed of takes no new output and says why; it
can be cancelled.

The migration can be reversed at any time with `python manage.py migrate archive 0006_disposal_rules`:
it removes the triggers and keeps every record. The current application still checks before it saves.

## Upgrade for outage receipts

Apply `outages.0001_initial` and `outages.0002_database_rules` before the updated application serves
requests. They add the tables for [paper receipts after an outage](workflows.md#enter-paper-receipts-after-an-outage)
and the database guards that keep each receipt and its history. They change no existing record and
add no permission. Reversing them is refused once a receipt is recorded: keep the schema and roll
forward.

## Upgrade for external systems and slide image links

Apply `external_systems.0001_initial` and `external_systems.0002_database_rules` before the updated
application serves requests. They add the tables for
[slide image links](workflows.md#link-slides-to-their-images) and the database guards that keep each
link. They change no existing record and add no permission. The server needs no network access to the
image system: staff browsers open it. Reversing the migrations is refused once a link is recorded:
keep the schema and roll forward.

## Upgrade for case identifiers from other systems

Apply `clients.0008_case_identifier_schemes`, `external_systems.0003_case_identifiers` and
`external_systems.0004_case_identifier_rules` before the updated application serves requests. They
allow [identifier schemes](workflows.md#ordering-clinicians) for cases, and add the table for
[case identifiers](workflows.md#record-identifiers-from-other-systems) with its database guards. They
change no existing record and add no permission. Reversing them is refused once a case scheme or
identifier is recorded: keep the schema and roll forward.

## Upgrade for patient identifiers from other systems

Apply `patients.0004_identifier_external_system` before the updated application serves requests. It
adds an optional [external system](workflows.md#patients) to patient identifiers, makes it part of the
rule that keeps one active copy on a patient, and guards it against change. It replaces a unique index,
and reading or changing patient identifiers waits until the migration finishes, as does changing an
external system. Stop the earlier application first: it would correct or merge an identifier without
regard to its system. It changes no existing record and adds no
permission. Reversing it is refused once an identifier names a system: keep the schema and roll forward.

## Upgrade for remote review records

Apply `reports.0026_remote_sites` before the updated application serves requests. It adds the table
for [remote sites](workflows.md#record-where-a-report-was-reviewed), an optional site on each report
version, and the database rules that check them. Signing and reading reports waits until it finishes.
It changes no signed report and adds no permission. Signing pages stay as they were until the
laboratory adds a site. Reversing it is refused once a remote site is recorded: keep the schema and
roll forward.

## Upgrade for report data files

Apply `reports.0027_section_codes` before the updated application serves requests. It adds one table
for the [report section codes](workflows.md#download-a-report-as-data) and its database rules. It
changes no signed report and adds no permission. Reports signed before the upgrade can be downloaded
as data too, without section codes. Reversing it is refused once codes are recorded: keep the schema
and roll forward.

## Upgrade for export targets and outbound messages

Apply `outbound.0001_initial` and `outbound.0002_database_rules` before the updated application serves
requests. They add the tables for [export targets](#export-targets) and outbound messages, with the
database guards that keep each message. They change no existing record and add no permission. Nothing
is sent until an administrator adds a target. Update the web service and the scheduled jobs together:
an older web process signs reports without queuing them. Reversing the migrations is refused once a
message is recorded: keep the schema and roll forward.

## Upgrade for clinical test results

Back up PostgreSQL and apply migrations before the updated application serves requests.
`accounts.0011_record_clinical_results` declares the **Can record clinical results** permission without
giving it to any account or group. Until a superuser grants it in the admin console, nobody can
[record a result](workflows.md#record-clinical-test-results). `clinical.0003_clinical_results` adds the
result tables and `clinical.0004_result_rules` the database guards that keep them. No existing record
changes.

Reversing `accounts.0011` removes the permission and every grant of it. Reversing `clinical.0004` is
refused once a result is recorded: keep the schema and roll forward.

## Upgrade for the review of clinical results

Back up PostgreSQL and apply migrations before the updated application serves requests.
`accounts.0012_review_clinical_results` declares the **Can review clinical results** permission without
giving it to any account or group. Until a superuser grants it in the admin console, nobody can
[review a result](workflows.md#review-clinical-test-results). `clinical.0005_clinical_result_reviews`
adds the review table and `clinical.0006_review_rules` its database guards. No existing record changes:
results recorded before the upgrade wait in Clinical results to review.

Reversing `accounts.0012` removes the permission and every grant of it. Reversing `clinical.0006` is
refused once a review is recorded: keep the schema and roll forward.

## Upgrade for clinical result limits and reasons

Back up PostgreSQL and apply `clinical.0007_limits_and_reasons` and
`clinical.0008_limit_and_reason_rules` before the updated application serves requests. They add three
columns to the result values and replace the database guard on them. No existing result changes.

Stop every web process of the earlier release before staff record limits or reasons in the new one.
The earlier release shows both as nothing written. When someone corrects such a result there, it asks
for a number or a choice again and drops the reason of a text field without asking. For the same
reason, do not go back to it once a limit or a reason is recorded. Reversing either migration is
refused then: keep the schema and roll forward.

## Upgrade for the retention of clinical specimens

Back up PostgreSQL and apply `retention.0003_clinical_specimens` before the updated application
serves requests. It lets a retention rule cover clinical specimens and changes no existing rule.
Until the laboratory adds such a rule, clinical cases show **No rule** beside each specimen and the
Retention rules page names clinical specimens among the items without a rule. The earlier release
can run on the new schema: it leaves clinical specimens off the case, shows a rule for them under
its internal name and refuses to change or retire it. Reversing the migration is refused once such a
rule exists, retired or not: keep the schema and roll forward.

## Upgrade for reports of clinical results

Back up PostgreSQL and apply `reports.0028_clinical_release` and `retention.0004_clinical_reports`
before the updated application serves requests. The first adds the database rules of a clinical case's
report and changes no existing report, case or result. The second changes only a help text. A clinical
case whose results are all reviewed shows **Ready for review** at once. If it is signed without
another change, [Time in each stage](workflows.md#review-monthly-quality-indicators) counts its whole wait under
Grossing: when it became ready was not recorded.

Stop every web process of the earlier release before a clinical case is signed: that release cannot
show or print the results of a signed one. Reversing `reports.0028` is refused once a clinical case has
a signed report: keep the schema and roll forward.

## Upgrade for corrections of signed clinical results

Back up PostgreSQL and apply `reports.0029_clinical_corrections` before the updated application serves
requests. It lets a signed clinical case take the correction of a result and its review, and lets an
amendment print it. It changes no existing report, case, draft or result.

Stop every web process of the earlier release before an amendment corrects a signed result: that release
shows and prints the corrected result without saying that it was corrected or what it replaces. Reversing
the migration is refused once a result was corrected after its report was signed: keep the schema and roll
forward.

## Upgrade for calls about clinical results

Back up PostgreSQL and apply `reports.0030_clinical_result_flags` before the updated application serves
requests. It lets a flag in the call log name a clinical result. It changes no existing entry, result or
report, and grants no permission: accounts that already hold **Can record clinical results** or **Can
review clinical results** can open the call logs of clinical cases after the upgrade, and record,
correct and void communications there.

Stop every web process of the earlier release before a result is flagged: that release shows the flag as
words, and does not say that a later result exists. Reversing the migration is refused once a result is
flagged: keep the schema and roll forward.

## Upgrade for returned clinical results

Back up PostgreSQL and apply `clinical.0009_returned_results` and `clinical.0010_return_rules` before the
updated application serves requests. They add one table with its database guards and replace the guard on
reviews. They change no existing result or review, and grant no permission: accounts that hold **Can review
clinical results** can return a result after the upgrade, and accounts that hold **Can record clinical
results** can confirm one.

Stop every web process of the earlier release before a result is returned. That release still offers a
returned result for review, which the database then refuses with an error, lets staff correct it without
showing the return, and leaves it out of Clinical tests to perform. Reversing `clinical.0010` is refused
once a result is returned: keep the schema and roll forward.

## Upgrade for reports the practice has not opened

Back up PostgreSQL and apply `core.0018_access_record_client`, `core.0019_lab_unopened_report_limit`,
`reports.0031_report_follow_up` and `reports.0032_report_follow_up_rules` before the updated application
serves requests. They add the organization to each new portal access record, the
[limit for unopened reports](workflows.md#follow-up-on-unopened-reports), which starts unset, and one table with
its database guards. They change no existing access record or report, and grant no permission. Reports signed
before the upgrade are never listed as unopened.

Stop every web process of the earlier release before reports are signed or read in the portal. A report signed
there is never listed, and a report a practice opens there stays listed until it is opened again. Reversing
the migrations is refused once a portal read names its organization, a limit was set or a signed version is
followed: keep the schema and roll forward.

## Upgrade for send-outs that wait for a report

Back up PostgreSQL and apply `core.0020_lab_send_out_report_limit` and `referrals.0005_wait_stops` before the
updated application serves requests. They add the [limit for send-out
reports](workflows.md#follow-up-on-send-out-reports), which starts unset, and one empty table with its database
guards. They change no existing send-out or original, and grant no permission. Whether a send-out waits is
worked out when it is read, so those recorded before the upgrade are listed and counted too.

The earlier release can keep serving requests while the upgrade runs: it does not read the new table, and an
original it receives ends a wait as usual. Reversing the migrations is refused once a limit was set or a wait
was stopped: keep the schema and roll forward.

## Upgrade for agreement on second reviews

Back up PostgreSQL and apply `signout.0009_second_review_agreement` before the updated application serves
requests. It adds one empty column to the replies to second reviews and a check on its values. It changes no
existing reply and grants no permission.

The earlier release can still save a reply while the upgrade runs. That reply, like every earlier one, has no
answer: it shows **Not recorded** and is counted so under **Second review agreement**. Reversing the migration
is refused once an answer is recorded: keep the schema and roll forward.

## Security settings

Setup > Security settings shows administrators the values this deployment runs with, among them
the session limits, the failed sign-in limit, `SECURE_HSTS_SECONDS`, `CONTENT_SECURITY_POLICY` and
whether email sign-in codes are available. The session limits, the second-factor rule and the
confirmation before revealing patient information are set on that page; deployment settings are
changed on the host, not on that page. Its Patient information group shows who can view patient
information, what is kept out of email, logs and audit details, and that browsers keep no copy. The page compares
the configuration files as they were when the application started, so restart the application
after changing them, and do not replace them while it starts or runs. Bytecode compiled in
unchecked-hash mode is not compared with its source, so do not ship the configuration that way.
The [safeguards reference](safeguards.md) separates what the application does from what stays
with the laboratory and its host.

## Marking a password as compromised

A superuser marks a password as compromised in the admin console. The mark ends the account's
sessions and the password no longer signs the account in on its own; the person must choose a new
password. After signing in through single sign-on, the person first gives
a code from the authenticator app or a recovery code. The marked password cannot confirm their
identity. If the account has no enrolled authenticator app, the superuser sets a new password on the
account's password page. Server processes of an earlier release neither enforce nor lift a mark: while a
deployment is still replacing processes, or after rolling back, mark passwords only once every
process runs the current release, check open marks after a rollback, and for an urgent case clear
Active on the account until the deployment has finished. Removing a password hasher from
`PASSWORD_HASHERS` that a mark's stored hash uses stops that password being refused as a new one;
Security settings then reports the setting as changed.

## Sign-in history

Each account's sign-ins, sign-outs and refused or failed attempts are kept in the table
`accounts_signinevent`. Database triggers write each session's sign-in and sign-out and refuse to
change or delete an entry. Refusals by the failed sign-in limit add at most one entry a minute for
each account, step and address, so a flood of refused attempts does not add a row each. A wrong
password or code that is checked adds one entry to the history of the account it is recorded for
(at sign-in, a wrong password whose name matches no account, or several, adds none; on
re-authentication it belongs to the signed-in person). At sign-in the failed sign-in limit bounds
the passwords and the second factor's codes checked, and each emailed sign-in allows a few wrong
codes in all, resends included; the account menu's Change password has a limit of its own (five a
minute for each account), and the admin console's own Change password has none. Entries are kept,
with no retention period and no setting to remove them; accounts are deactivated, not deleted, and
an account deleted by other means leaves its history in place, under its id. Do not delete
accounts: if one were deleted and the account id sequence then reset (Django's `loaddata` does),
a new account could be given the deleted one's id and would list its entries. The browser and
address recorded are those the request reported; the address follows
`ALLAUTH_TRUSTED_PROXY_COUNT` or `ALLAUTH_TRUSTED_CLIENT_IP_HEADER` (see below), so behind a proxy
without either, every entry shows the proxy's address. Each person reads their own entries of the
last 90 days, at most 100, on Sign-in history.

## Access records

The table `core_accessrecord` holds one row for each sensitive read that feature pages note
(`core.access`): the account, the capacity (laboratory staff or client portal), what kind of read
(a record opened, its change history, who opened it, a file downloaded, patient information
revealed, or a patient found by an identifier), the record's model label and id, the request ID and
the time, never what was shown. Each reveal of a patient's detail or identifier, each patient shown
by a search by name and each patient found by an identifier writes one. The possible duplicates
list and merge comparison also record access for each patient shown. A trigger refuses to change or
delete a row. Records are kept with no retention period and no setting to remove them. Every file
download (`attachments:download`) writes one. Staff with **Can review access records** can
find these rows in the [Access review workspace](workflows.md#review-access-and-sign-findings).
The workspace also keeps a record of review visits. If the database refuses to write an access
record, the page is not sent and the request
fails with a server error, logged by `pathology_lims.request` with its request ID. A portal case
page records the case and each signed version shown. Patient names shown and PDF downloads also
leave records in the client capacity. Amendment draft and report reads follow the signed case's
patient link in Access review, including after a merge. Change events (`core_auditevent.request_ref`) keep the same
request ID.

Send-out changes and linked custody events retain the patient context at the time of the
action. The activity view uses that recorded context after a patient move. Return mismatches
record the expected item, outcome, staff member and time. The submitted mismatch text is
discarded. See [Track send-outs and returns](workflows.md#record-each-return).
An original report's number reveal and PDF download each record staff access for the patient
on the receipt. Receipt, review and withdrawal audit events, including the file changes,
are attributed to the patient on the case when that action was recorded.

This release sends no Django error report: `config/logging.py` replaces Django's handlers,
including the one that mails `ADMINS`, and with `DEBUG` off the error page shows nothing of the
request. A deployment that adds a mail handler or another reporter of Django's error report gets
the request's posted values, the names of uploaded files and the variables of the code that
failed, which can include personal data of staff, clients and patients. A password asked for again and a
sign-in's credentials are hidden from such a report in this application's own code, but Django's
sign-in passes the password to its authentication backend as an argument its report filter does
not hide.

## Sign-in limits behind a proxy

Failed sign-ins, password resets and sign-in code requests are rate limited. By default the
address is the connecting peer. If a proxy serves everyone, requests can share one
per-address limit. Set `ALLAUTH_TRUSTED_PROXY_COUNT` to the number of trusted proxies
appending to `X-Forwarded-For`, or set `ALLAUTH_TRUSTED_CLIENT_IP_HEADER` to a header
your platform overwrites with the visitor's address. Verify the selected value from a known
client. Make sure visitors cannot supply that value themselves. The counters are kept in the
database table `pathology_lims_cache`, which a migration creates, so every worker and instance shares
them. Their keys are HMACs made with `SECRET_KEY`: the table holds no name or address, and
rotating the key starts every count afresh. Every write or deletion removes the entries that have
expired, and none is removed to make room; an expired entry stays until the cache is next
written, which a sign-in attempt does and opening a page does not. A completed sign-in with a
second factor, and a password reset, clear the failures counted for their network address, and
the reset those counted for the account's email addresses. Replacing `CACHES` with a per-process
cache would give each worker its own counters again, and the Security settings page would say the
configuration changed. The same setting chooses the address recorded for each session at sign-in
and shown on Where you are signed in, and for each entry of the sign-in history; without it, every
session shows the proxy's address.

## Single sign-on

Staff can sign in through the laboratory's own OpenID Connect provider instead of typing their
password. It is off until `OIDC_ISSUER`, `OIDC_CLIENT_ID` and `OIDC_CLIENT_SECRET` are all set;
setting only some of them stops the application at start-up. Until then nothing offers it and its
addresses answer as not found. The public demonstration has no provider.

To turn it on, register the application at the provider as a confidential client that uses the
authorization code flow with PKCE (S256), with the redirect address
`<public address>/accounts/single-sign-on/callback/`, and set the settings below. The public
address is the one emailed links use: `PUBLIC_URL`, else Render's `RENDER_EXTERNAL_URL`, else the
first host in `ALLOWED_HOSTS` that is not a local one, over https. The redirect address is the same
whichever of the deployment's host names a browser used, so set `PUBLIC_URL` to the address people
use: a sign-in or a link started on another host name returns to the public address, where that
browser's session is not, and is refused as expired.

| Setting | Meaning |
| --- | --- |
| `OIDC_ISSUER` | The provider's issuer address, exactly as its discovery document states it: https, written in URL characters, no query or fragment. Plain http is accepted only on this machine's loopback address (`localhost`, `127.0.0.1`) and only with `DEBUG` on, for a developer's own provider; with `DEBUG` off it stops start-up |
| `OIDC_CLIENT_ID` | The client identifier the provider issued |
| `OIDC_CLIENT_SECRET` | The client secret. Keep it in the host's secret settings, never in a file in Git. The application never shows, logs or records it in the audit history |
| `OIDC_PROVIDER_NAME` | The name on the button, "Sign in with <name>" (default "single sign-on") |
| `OIDC_SCOPES` | Space-separated scopes; must include `openid` (default `openid profile email`, used only for a label the person and administrators recognize the link by) |
| `OIDC_TOKEN_AUTH_METHOD` | `client_secret_basic` (default) or `client_secret_post` |
| `OIDC_PROMPT` | Sent at each sign-in: `login` (default) asks the provider to authenticate the person every time, so a session someone left open at the provider is not used; empty leaves it to the provider. Linking always sends `login` |
| `OIDC_ENDPOINT_HOSTS` | Comma-separated host names the provider's endpoints may use besides the issuer's own host, where its discovery document names another host for the token endpoint or the keys |
| `OIDC_SECOND_FACTOR_AT_PROVIDER` | `false` (default): the account's authenticator app is still asked for after the provider, and the laboratory's second-factor rule applies. `true`: the laboratory states that its provider asks every linked person for a second factor itself, so the application does not ask again and the rule does not hold such a session. Set it only if the provider enforces that |

The application reads the provider's discovery document from
`<issuer>/.well-known/openid-configuration` once a process and again after a day, and its keys when
a token names a key it has not seen. The document must name `OIDC_ISSUER` as its issuer, and every
endpoint (authorization, token, keys) must be https, also on loopback and on a host listed in
`OIDC_ENDPOINT_HOSTS`, on the issuer's host or such a host; only a plain http loopback issuer with
`DEBUG` on may have plain http loopback endpoints.

There is no single time limit for a whole discovery, keys or token request. The system resolver
looks up the provider's name under its own time limit.
Each address tried gets up to 10 seconds to connect. The TLS handshake, each wait for response
headers and each read of the body also get up to 10 seconds. The application accepts only an
uncompressed body of at most 1 MiB. It never follows redirects. No answer in time, no
connection, a redirect, a server error (5xx) or a larger answer means the provider is unavailable:
the person is told single sign-on is not available right now, the sign-in log records
`signin.sso_unavailable`, and this server process waits 30 seconds before asking the provider again.
Restart the application after changing any of these settings. ID tokens must be signed with an asymmetric
algorithm (RS256 and the like); HS256 and unsigned tokens are refused, as is a subject that is not 1
to 255 ASCII characters.

Each staff member links their own account on Single sign-on in the account menu, after confirming
it is them; nobody can link another person's account, and no account is created, changed or given
a role by the provider. The link is the provider's issuer and subject, never an email address.
Links are kept in `accounts_singlesignonlink`; the database refuses to delete one or change what it
links, and an ended link stays with when it ended. A link made with another issuer signs nothing
in: after moving to another provider, people unlink and link again. A superuser ends a person's
link on the account's page in the admin console. Unlinking does not end sessions already open: use
End sessions there for that. An assistant connection the person approved also stays, until it is
ended or expires.

A person who signed in through the provider proves who they are again, with their password here or
a code from their authenticator app, before setting a password, opening Email addresses or changing
their second factor. A password marked as compromised does not count.

When upgrading from a release without single sign-on, set these settings after every process runs
the new release: an earlier process does not apply the rule above.

To turn single sign-on off, remove the three settings and restart. The links stay, and sign in
again only if the same issuer is configured again.

## Browser security headers

The default Content Security Policy restricts resources to the application's origin.
The Permissions Policy allows same-origin camera access only on authorized pages with a scan
form. It disables microphone, geolocation, payment and USB access on all pages.
`CONTENT_SECURITY_POLICY` replaces the entire policy. Review any replacement before deployment.

## Request size

The application rejects declared bodies larger than `MAX_REQUEST_BODY_BYTES` (12 MiB
by default). Configure a body-size limit at the reverse proxy to cover requests without
a declared length. Stored files are also checked for type, count and size in the application.

## HTTPS policy

With `DEBUG=false`, HTTP redirects to HTTPS and cookies are secure. The default
`SECURE_HSTS_SECONDS` is one hour. Increase it once every applicable host works over HTTPS.
Enable `SECURE_HSTS_INCLUDE_SUBDOMAINS` only if all subdomains support HTTPS.

## Email

Production mail is disabled until configured, and the configuration is provider-neutral: set
the SMTP values in [.env.example](../.env.example) and verify delivery with a test account.
Store credentials in the host's secret settings. Set `PUBLIC_URL` to the laboratory's public
HTTPS origin, for example `https://portal.example.com`. Leave credentials, a path, a query and
a fragment out of the origin. If unset, notice links use the Render external URL or an allowed
host. Report-ready delivery fails with `InvalidPortalOrigin` when it cannot use a public HTTPS
origin. Correct the setting in the web service and scheduler before the next retry.
"Email me a sign-in code" and password reset by email are offered only once a real
`EMAIL_BACKEND` is set.

Security notices give the laboratory name, username, sign-in factor change and time. They
carry no code or secret. A [report-ready notice](workflows.md#report-ready-notices) gives the
laboratory name, case number and portal link. Reports and patient details stay in the application. Eligible recipients are
recorded when a report version is signed. A notice for an amendment says the report was amended.
On each attempt, the mailer checks the queued recipient's current address,
eligibility in their original organization and the mailbox opt-out. A recipient who no longer
qualifies is marked as not sent. Signing and portal release are complete before delivery.
Administrators can see notices waiting to retry or failed under **Scheduled jobs**. Report-ready
entries there omit the case and recipient details. The `pathology_lims.notifications` log
records the notice ID and error class. For account notices it also records the recipient's
account ID. Email addresses and mail server messages stay out of the log.

With the dummy email backend, for demonstration cases or in the sealed demo, eligible
report-ready notices are recorded as not sent and are never sent later. Other notices also
stay unsent when the dummy backend is in use. `EMAIL_TIMEOUT` (10 seconds by default) bounds
each wait for the mail server. The attempt after a change stops after its first failed send or
once it has spent one timeout. The rest wait for scheduled jobs. A run of `send_notices` stops
after three failed sends in a row and leaves the rest for the next run. If a process stops
after the mail server accepted a message but before success was saved, a retry can send it again.

### Upgrade for report-ready notices

To start notices at a known cutover, pause sign-out and stop the previous scheduled jobs process.
Apply the database migrations before starting the updated web and scheduled jobs processes.
Resume sign-out with both processes on the new release. A sign-out on an older web process
issues the report without queuing these notices. An older scheduler cannot deliver the new notice
type and can use up retry attempts if it picks one up. Use the same database, public origin, mail
settings and signing key for both updated processes.

Existing reports, signatures and access records stay as recorded. In-scope historical reports
are available in the portal, and the New reports count uses their original signing time. No
notice is queued retroactively for a report signed before cutover. Existing accounts begin with
notices on. Once report notices, saved preferences or their history exist, the migrations that
would remove them refuse to reverse.

Before rotating `SECRET_KEY` on a standard installation, let pending report-ready notices finish.
A keyed marker lets a retry recognize a mailbox that already received the same version. A
deployment that supplies custom Django settings can keep the previous key in
`SECRET_KEY_FALLBACKS` until any such notices finish. The standard environment configuration
does not expose that setting.

### Upgrade for copy recipients and report delivery

Pause sign-out and stop all older application processes and notice workers before applying
`jobs.0003`, including any scheduled jobs process that sends notices. Older processes lack the
queued notice's original organization check. Run `python manage.py migrate`, then start the
updated application and workers before resuming sign-out.

Existing signed PDFs and their ordering access stay as issued. Queued notices from before
this upgrade use only the ordering organization. The release queues no retroactive notices
and adds no copy destinations to earlier versions. The reports migrations must remain applied
once a copy has been selected. The jobs migration must remain applied once any notice records
its original organization.

### Upgrade for signed addenda

Pause report signing and stop the previous application processes and notice workers, including
scheduled jobs that can send notices. Run `python manage.py migrate` to apply
`core.0011_addendum_signed` and `reports.0008_report_addenda`. Start the updated application and
workers before resuming signing. Keep all processes on the new release before the first addendum
so readers and notice workers recognize the new version and signature meanings.

Existing signed content, PDFs and deliveries stay as issued. The upgrade queues no notices
retroactively. Once an addendum is signed, the migrations that add the version and signature
meanings must remain applied.

### Upgrade for amended reports

Take a database backup. Pause report signing and stop all older application processes and
notice workers, including scheduled jobs that send notices. Run
`python manage.py migrate --noinput` to apply `core.0013_amendment_signed` and reports migrations
`0009_amendments` through `0011_amendment_contacts`. Start the updated application and
notice workers before resuming signing. All readers and workers need the new report kind and
signature meaning before the first amendment issues.

Earlier signed reports, PDFs and delivery records remain available as issued. Existing releases
get no retrospective notices or client contact entries. A supervisor or administrator enters the
laboratory's categories under **Setup** > **Amendment categories** before the first amendment.
Keep these migrations applied once the laboratory has amendment categories, drafts, releases or
contact history. If you need to restore, use the [recovery procedure](#recover-production).

### Upgrade for previous-case links

Take a database backup and run `python manage.py migrate --noinput` before starting the
updated application. The `signout.0006_previous_case_relation` migration adds an empty
table and database guards for append-only link and withdrawal history. Existing cases,
patient links and signed reports keep their recorded values. Reversing the migration
requires the absence of link records and their audit and access entries. Once the feature
has recorded history, keep the migration applied and use the [recovery
procedure](#recover-production) if a restore is needed.

## Scheduled jobs

Run `python manage.py run_scheduled_jobs` every five minutes from the host's scheduler, with the
same image, settings and database as the web service. One run sends waiting email notices and
retries those that could not be sent (`send_notices`), and removes typing kept across a sign-out
once 24 hours have passed since that sign-out (`remove_kept_typing`). It also runs
**Draw rescreens** (`draw_rescreens`), which closes a pending group after one elapsed hour
under the scheduled-job account. A busy or delayed run leaves the case on hold. The next
eligible run can close the due group, as can a qualifying case entry or an authorized
**Draw now**. Last, it writes the files of signed reports to the [export targets](#export-targets)
(`send_outbound`), which nothing else does. Without the schedule, notices are
still sent once right after each change, and kept typing is no longer given back after its 24
hours but stays in the database until a run removes it. Feature work adds its periodic jobs to
`jobs/registry.py`.

- Overlap is safe: a run that starts while another holds the lock prints that nothing was done and
  exits normally.
- A failed job exits with an error status, so the scheduler can alert. The `pathology_lims.jobs`
  logger records each job's counts and any error's class and frames.
- The Scheduled jobs page (Setup) shows each job's last run and warns when no run started in the
  last 30 minutes. It has no settings.
- Use `--job <name>` to run one job by hand, for example `--job send_notices`.

On Render, a cron job with the web service's image works: schedule `*/5 * * * *`, command
`python manage.py run_scheduled_jobs`, and the web service's `DATABASE_URL`, `SECRET_KEY`,
`TIME_ZONE`, `PUBLIC_URL` and mail settings. It is a separate paid service that `render.yaml`
does not create. Deploy it from the same release as the web service. A Render cron job cannot use a
persistent disk, so it cannot write to [export targets](#export-targets): run the scheduled jobs where
the folders are.

## Export targets

An [export target](workflows.md#send-signed-reports-to-another-system) is a folder on the server that
another system collects report data files from. Set `OUTBOUND_ROOT` to one folder that holds a folder
for each target, for the web service and the scheduled jobs alike:

1. Create `OUTBOUND_ROOT` and a folder in it for each target, named with lower-case letters, digits,
   hyphens and underscores. The scheduled jobs write the files. If they run in another container or
   machine than the web service, both need the same disk.
2. Give the folder the group of the collecting system and the setgid bit, for example
   `chgrp engine <folder>` and `chmod 2770 <folder>`, and let the account that runs the scheduled jobs
   read and write it. Files have mode `0640`. Without the setgid bit they keep the job's own group and the
   collecting system cannot read them, while the message says Sent.
3. Protect the folder as you protect the database: each file holds the patient's identity and the whole
   report. Encrypt the disk, and keep the folder out of any web root and out of logs and backups that do
   not have the same protection.
4. Have the collecting system remove or archive each file. The application never deletes one, and
   ignores what is in the folder.

For a network share:

- Mount it first, at `OUTBOUND_ROOT` or above, and create the targets' folders on the share. Keep the
  directory under the mount point empty and not writable by the job's account, for example owned by
  root with mode `0555`. A lost mount is then a missing folder and a failed attempt. If a target's
  folder also exists on the server's own disk, files go there and the message says Sent.
- If you mount a share at one target's own folder, the same applies to the directory under it. The job
  must not run as root, which can write there anyway.
- Mount it with a short timeout. For NFS, `soft,timeo=50,retrans=2` gives up after some seconds, where
  the defaults can take minutes. The scheduled jobs run one after another, so a share that hangs would
  stop every job, email notices included. It would also hold up the Export targets page and retiring the
  target.

Files are named after the report version (`S26-000123-R1.json`) and appear whole: a name that starts
with a dot is still being written. The collecting system must skip those. One run tries at most 500
messages. Once a target's folder is missing, or three files in a row cannot be written to it, the run counts
a failed attempt for each of that target's due messages without trying the folder again. The last
attempt of a message always tries it. After an outage of about 16 hours these messages are Failed, and
an administrator resends each one with a reason.

If a run is cut off, or the disk reports an error after the file is in place, the file can be in the
folder while its message says Waiting, Failed or Not sent. Look in the folder and check with the
collecting system before you conclude that a report did not leave. A run that is killed can also leave a
hidden `.part` file, which holds patient information. Remove any that stay once the scheduled jobs have
run again.

Without `OUTBOUND_ROOT` every attempt fails, and after eight the message is marked Failed. The
`pathology_lims.outbound` log records the message, the target's id and the error's class.

## Logs

`pathology_lims.request` records the generated request ID, HTTP method, matched route, status
and duration. Use the `X-Request-ID` response header to correlate an error. Change events
(`core_auditevent.request_ref`) and access records (`core_accessrecord.request_ref`) keep the same
ID, so a log line can be matched with what that request changed or read.
`pathology_lims.signin` records sign-ins, failures, explicit sign-outs and sessions ended by the
session limits (`signout.inactivity`, `signout.maximum`), a deactivation (`signout.deactivated`),
a new password (`signout.new_password`), the person from another of their sessions
(`signout.signed_out_elsewhere`), a superuser (`signout.administrator`) and a password marked as
compromised (`signout.password_compromised`). For single sign-on it records an answer from the
provider that was not accepted or an identity that signs nothing in (`signin.sso_refused`, with a
fixed word for why) and a provider that could not be used (`signin.sso_unavailable`, with the
step). Under the product's logging configuration (`config/logging.py`) no log line holds a token, a
code, the PKCE verifier or anything the provider says about the person: Authlib's exchange logging
is switched off whatever level is set, and Django's `django` loggers stay at INFO, so the SQL Django
logs only at DEBUG with `DEBUG` on, which a release refuses (`check --deploy`), is not written. A
deployment that raises those loggers to DEBUG writes what the database is sent, the identity at the
provider among it. Treat usernames as personal data. Set access and
retention limits for platform and proxy logs too. Keep credentials, bodies, URLs carrying tokens
and personal data, patient information above all, out of operational logs. The request log and the
sign-in log hold no path, query string, body or form value.

## Software bill of materials

Each release published on GitHub carries a software bill of materials (SBOM) of the container
image, in SPDX and CycloneDX formats, and each run of the security checks keeps one for 90 days
([What is checked](../SECURITY.md#what-is-checked)). It lists the operating-system packages,
Python, and the Python and browser packages in the image. An image built later, by you or by a
host that builds from the Dockerfile, can contain newer operating-system packages from the
updated base image. To describe what you run, generate an SBOM from your own image and scan it,
from a checkout of the release you deploy (its `.syft.yaml` and `.grype.yaml` apply):

```sh
mkdir -p build
syft scan docker:pathology-lims:local --config .syft.yaml --output cyclonedx-json@1.6=build/pathology-lims.cdx.json
grype sbom:build/pathology-lims.cdx.json --config .grype.yaml
```

The project's checks cover its source and image, not your host, configuration or network.

## Text snippet migrations

Apply `snippets.0001_initial` and `snippets.0002_editorial_history` with the normal deployment
migration command. The first creates the snippet and revision tables. The second adds the
PostgreSQL rules that protect identities and editorial history. Both refuse reversal when a
snippet, snippet revision or snippet audit event exists, including after retirement. Keep the
migrations applied once the laboratory has used snippets.

## Public demonstration

Use a dedicated deployment with synthetic data: the seed creates "Example Pathology Laboratory",
client organizations, staff accounts, two portal accounts, the reference lists, clinicians and
invented patients marked as demonstration records; every staff account but `demo_billing` holds
Can view patient information. Never put a real
patient record or a real pathology report on a demonstration. The demo starts with no signed
reports. A fresh `DEMO-REQ-018` has [one screened preparation and one awaiting screening](workflows.md#try-non-gynecologic-cytology-in-the-demonstration).
A fresh `DEMO-REQ-006` has [gynecologic history and a liquid-based part awaiting its first slide](workflows.md#try-gynecologic-intake-in-the-demonstration).
A fresh sealed seed also adds [gynecologic screening examples](workflows.md#try-gynecologic-screening-and-release-in-the-demonstration)
at `DEMO-REQ-021` for pathologist confirmation and `DEMO-REQ-022` for release by the original
screener. The examples include demonstration-only choices and grants. Upgrading or rerunning
the seed preserves existing accounts, choices and release decisions. The examples are available
in a fresh demonstration or after an eligible demonstration reset.
A fresh sealed seed also creates [example screening workload settings and hours](workflows.md#try-screening-workload-in-the-demonstration).
An in-place upgrade preserves existing rights and adds no example policy. The seed enters
hours for its own laboratory date. Visitors between local midnight and the daily reset
must enter hours for the new date before saving new screening.
A fresh sealed demonstration or eligible reset creates the invented
[Paper shapes template](workflows.md#try-report-templates-in-the-demonstration).
An upgrade or repeat seed on an earlier demonstration leaves the example absent until reset.
Repeat seeds keep visitor edits and retirement.
The first seed also adds example case and part holds, administrative follow-up, oral requests
and two manual copy destinations for the ready-to-sign case. The sealed demo also
seeds example amendment categories. Use the [demo workflow](workflows.md#the-public-demonstration)
to sign and amend the existing sample case. The demonstration marks six example limits:
24 hours in fixative before grossing, one day for oral authorization, 20 days for case delays, 7 days
for portal orders without a case, 3 days for reports the practice has not opened and 7 days for the report of a
send-out. One block was sent out 12 days ago and has no report. One case in histology starts past the case delay limit. The demo records any eligible report-ready notices as unsent. To display shared sign-in credentials,
run `seed_demo --announce-accounts` with a public `DEMO_PASSWORD` and a different,
private `DEMO_ADMIN_PASSWORD`. The seed checks that announced accounts have the expected
permissions, organization and site access. It publishes credentials only when it can verify
that the demonstration was initialized from an empty database. Run again, the seed continues
only the example cases it recognizes by their own identity, whatever visitors corrected since; on
a demonstration whose cases an earlier release seeded, it adds no case and no work until the next
reset. The demo adds three sample locations and places the first part of its newly seeded
DEMO-REQ-001 at the demo grossing bench. Rerunning the seed preserves visitor changes to
existing locations and custody. On a fresh seed, **Processing runs** shows the ended run for
Demo processor A and the open run for Demo processor B. Rerunning the seed preserves the
processing and embedding records.

The seed adds invented text snippets only to a sealed demonstration database. A regular
laboratory adds its own wording under **Setup**, **Text snippets**.

For a scheduled reset, set `ALLOW_DEMO_RESET=true` **only on the demonstration reset job**.
The reset (`reset_demo --noinput --announce-accounts`) erases application records, including
sessions, sign-in history, audit history and access records, and reseeds in one transaction. It
requires an empty or sealed demonstration database and matching migrations. A laboratory
initialized with `setup_lab` is ineligible. `DEMO_RESET_NOTE` is the last sentence of the sign-in
page announcement.

`render.demo.yaml` defines an optional paid cron job (`openbga-pathology-lims-demo-reset`) for
an existing demonstration web service and database. The job shares their source revision,
database connection and signing key. Set both demo passwords when configuring it. Its default
schedule is 08:00 UTC daily. Change the schedule and the public reset notice together. A regular
deployment uses `render.yaml`; its deploy button creates no reset job.

Deploy each release to the web service and reset job together. If using automatic deploys,
point both services at the same branch and enable deployment after CI passes. A web deploy
applies migrations. Seed changes take effect on the next demonstration reset.

The project's public demonstration follows `develop` on both services. Render deploys each push to
`develop` once the commit's GitHub checks pass: the secret scan and the `deploy check`, which
builds the image, migrates, resets the demonstration and starts the server
([Contributing](../CONTRIBUTING.md#github-checks)). If either fails or is cancelled, the
demonstration stays on its last good commit. That branch and deploy trigger are set on the two
Render services, not in `render.yaml` or `render.demo.yaml`: those Blueprints are what a laboratory
deploys from, so they stay on `main` with automatic deployment off. Keep the web service and the
reset job on the same branch and trigger; the reset refuses a schema from another release.
