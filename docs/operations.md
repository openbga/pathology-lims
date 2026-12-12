# OpenBGA Pathology LIMS operations

Use the [installation guide](../README.md) to set up the application. The procedures below
cover recovery, access controls and the optional public demonstration.

## What is protected

PostgreSQL holds the application state, including accounts and MFA credentials, client
records, attachment bytes, laboratory logos, audit events and access records, and the patients'
identifying details and identifiers, and so do its dumps and backups.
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

## Decisions the operator must make

Set recovery time and recovery point objectives, backup retention, an encrypted off-provider
destination and a restore-test schedule. Check that the provider's plan meets those
objectives. Give each person a separate account so that audit events identify the people
involved. Write the laboratory's record retention statement (Setup > Record retention): the
application never deletes records by itself, and the statement schedules nothing.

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

In **Setup > Reference data > Stains**, the laboratory sets the control requirement.
Each slide uses the stain revision recorded when it was made.
The laboratory chooses its stainer names, control references and assessment procedures.
Camera scanning uses the same requirements as [station scanning](#set-up-station-scanning).
[Record stain runs and controls](workflows.md#record-stain-runs-and-controls)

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
password. Server processes of an earlier release neither enforce nor lift a mark: while a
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
by a search by name and each patient found by an identifier writes one. A trigger refuses to change or
delete a row. Records are kept with no retention period and no setting to remove them. Every file
download (`attachments:download`) writes one; this release has no page that lists the rows. If a
record cannot be written (the database refuses the insert), the page is not sent and the request
fails with a server error, logged by `pathology_lims.request` with its request ID. Change events
(`core_auditevent.request_ref`) keep the same request ID.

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
Store credentials in the host's secret settings. Set `PUBLIC_URL` to the external HTTPS origin
so sign-in links reach the correct deployment. "Email me a sign-in code" and password reset by
email are offered only once a real `EMAIL_BACKEND` is set.

Reports and patient details never travel by email, and a notice about a case names its number
only. Notices today are the security notices about a person's sign-in factors (an authenticator added
or removed, new recovery codes, a password marked as compromised). Each names the laboratory, the
username, what changed and when, never a code or secret. Each is recorded with the change and sent
after the change commits. An SMTP failure leaves the change in place: the notice waits and the
scheduled jobs retry it. The `pathology_lims.notifications` logger records each failed attempt
with the notice id, the recipient's account id and the error's class, never an address or the
server's message. Administrators see failed notices and those waiting to be retried on the
Scheduled jobs page. With `EMAIL_BACKEND` set to the dummy backend, notices are recorded as not
sent and are never sent later, even after mail is configured. `EMAIL_TIMEOUT` (10 seconds by
default) bounds how long a send waits for the mail server. The attempt right after a change stops
at the first notice the server does not take, and once one timeout has been spent, so a slow
server delays a save by about one timeout, and the rest wait for the scheduled jobs. A run of
`send_notices` stops after three failed sends in a row and leaves the rest for the next run.

## Scheduled jobs

Run `python manage.py run_scheduled_jobs` every five minutes from the host's scheduler, with the
same image, settings and database as the web service. One run sends waiting email notices and
retries those that could not be sent (`send_notices`), and removes typing kept across a sign-out
once 24 hours have passed since that sign-out (`remove_kept_typing`). Without it, notices are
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
`TIME_ZONE` and mail settings. It is a separate paid service that `render.yaml` does not create.
Deploy it from the same release as the web service.

## Logs

`pathology_lims.request` records the generated request ID, HTTP method, matched route, status
and duration. Use the `X-Request-ID` response header to correlate an error. Change events
(`core_auditevent.request_ref`) and access records (`core_accessrecord.request_ref`) keep the same
ID, so a log line can be matched with what that request changed or read.
`pathology_lims.signin` records sign-ins, failures, explicit sign-outs and sessions ended by the
session limits (`signout.inactivity`, `signout.maximum`), a deactivation (`signout.deactivated`),
a new password (`signout.new_password`), the person from another of their sessions
(`signout.signed_out_elsewhere`), a superuser (`signout.administrator`) and a password marked as
compromised (`signout.password_compromised`). Treat usernames as personal data. Set access and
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

## Public demonstration

Use a dedicated deployment with synthetic data: the seed creates "Example Pathology Laboratory",
client organizations, staff accounts, two portal accounts, the reference lists, clinicians and
invented patients marked as demonstration records; every staff account but `demo_billing` holds
Can view patient information. Never put a real
patient record or a real pathology report on a demonstration. To display shared sign-in credentials,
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
