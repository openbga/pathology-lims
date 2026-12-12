---
date: 2026-12-12
type: added
impact: high
title: Track requisition holds and oral requests
area: Deficiencies
link: requisitions:deficiencies
highlight: true
---
Track client contacts and decisions on case or part holds, report specimen failures and follow
up on oral requests awaiting written authorization.

## Technical notes

Stop older web and worker processes before migrating. Older writers can miss holds that
block grossing and sign-out. Run
`manage.py migrate` for core.0007_patient_at_read, core.0008_lab_oral_authorization_limit,
requisitions.0001_initial, requisitions.0002_history and requisitions.0003_report_guard before
starting the new release. Run `manage.py setup_lab` to load the editable starter reasons.
The oral authorization limit starts unset. Administrators can set it in calendar days
from receipt. Written authorization downloads require explicit patient information access. File
withdrawal checks the supervisor's current account. Reverse migrations refuse to remove
protected history.
