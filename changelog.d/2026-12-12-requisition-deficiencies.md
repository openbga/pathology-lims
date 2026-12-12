---
date: 2026-12-12
type: added
impact: high
title: Track requisition holds and oral requests
area: Deficiencies
link: requisitions:deficiencies
highlight: true
---
Record case or part holds, client contacts and decisions. Follow up on oral requests and let authorized
clients see held cases and reason labels.

## Technical notes

Stop older web processes and other writers before upgrading. Older code lacks the requisition
checks for bench work and the updated report builder. Run `manage.py migrate` to apply
`core.0007_patient_at_read`, `core.0008_lab_oral_authorization_limit`,
`requisitions.0001_initial`, `requisitions.0002_history` and `requisitions.0003_report_guard`
before restarting processes on the new version. Run `manage.py setup_lab --admin-username owner`
with the username of an existing administrator to load the missing starter reasons.

The oral authorization limit starts unset. Administrators can set it in calendar days from
receipt. Written authorization can be added to an existing request after sign-out. Its downloads
require explicit patient information access. Reverse migrations protect recorded history.
