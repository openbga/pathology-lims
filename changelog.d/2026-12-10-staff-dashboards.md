---
date: 2026-12-10
type: added
impact: high
title: Dashboards for supervisors, accessioning and administrators
area: Dashboard
link: dashboard
---
The Laboratory supervisor's page shows work in progress by stage, cases sent back to histology and the share of slides rejected in the last 28 laboratory days beside the 28 days before. Supervisors and histotechnologists can list rejected slides by date under Staining and checking. Accessioning and client services sees open cases without a requisition file or an ordering clinician and clinicians without an urgent-findings contact, with the organizations without an active contact and the recently added organizations, which now appear on this page alone. Administrators see scheduled jobs and email notices that need attention, accounts without a required second factor and laboratory certificates to renew. The case list gains the Open status, a filter for priorities ahead of the default (each dashboard's ahead count opens it) and filters for cases without a requisition file or an ordering clinician, and the clinician list a filter for clinicians without an urgent-findings contact.

## Technical notes

Run migrations before serving requests. Migration `histology.0007` adds indexes on when slides were rejected and checked, which the Slides rejected figure counts by period. A stage that a later feature registers with `cases.status.register_stage(..., closed=True)` is left out of the case list's Open choice and of the supervisor's work in progress.
