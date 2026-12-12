---
date: 2026-12-12
type: added
impact: high
title: Amend a signed report
---
Pathologists with Can sign out cases can correct a signed report and keep every earlier version available.

## Technical notes

Run migrations and replace the application and notice workers before issuing amendments.
A supervisor must enter the laboratory's amendment categories. The migrations refuse
reversal once a category or amendment history exists.

Correcting the printed collection date or time keeps the age recorded on the signed
report. It does not recalculate age from the current patient record.
When a correction includes a collection time, the draft keeps the deployment time zone
and the instant it used on save. Changing `TIME_ZONE` later leaves that choice in place.
The receipt keeps the date and offset on the original report.
