---
date: 2026-12-12
type: added
impact: high
title: Review access to records and sign your findings
area: Access review
link: access_review:workspace
---
Staff with Can review access records can trace reads, emergency uses and changes by person,
record, kind of read and date. Open a patient or person report and sign the entries on one
page with your findings. After a merge, follow linked patient numbers to review each record's
own history. Revealing a patient's name also requires Can view patient information.
Administrators continue to review emergency uses separately.

## Technical notes

The new access_review app is registered in INSTALLED_APPS. Run migrate before serving the new
pages. The accounts migration creates the permission without granting it to a role. The
synthetic demonstration grants it to its supervisor. The core and emergency migrations preserve
the patient link at the time of new reads and emergency starts. Older reads with an ambiguous
link after a case or identifier move stay outside patient reports. The access_review migration
adds append-only visit and finding records. Reversal is refused once it would discard those
records or new patient links.
