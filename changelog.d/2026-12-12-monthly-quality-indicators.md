---
date: 2026-12-12
type: added
impact: high
title: Review monthly quality indicators
area: Quality indicators
link: quality-indicators
---
Compare case delays, requisition deficiencies and slide rejections across 13 calendar months
and open the records behind each count.

## Technical notes

Run `manage.py migrate` for core.0009_lab_case_delay and cases.0004_case_received_index.
The case delay limit starts unset. Administrators can set it in whole calendar days on
Laboratory profile. The current limit applies to every month and to the supervisor dashboard.
Only the demonstration laboratory starts with an example of 20 days. Reversing core.0009
is blocked while a value or its history exists.
