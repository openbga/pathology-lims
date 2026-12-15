---
date: 2026-12-15
type: added
impact: high
title: Record and review intraoperative consultations
area: Cases
link: cases:list
highlight: true
---
Record surgical consultations, link preliminary results to clinician communications and sign
the comparisons in the final report. Supervisors can review monthly outcomes and optional timing.

## Technical notes

Follow [Upgrade for intraoperative consultations](https://github.com/openbga/pathology-lims/blob/main/docs/operations.md#upgrade-for-intraoperative-consultations).
Stop earlier writers and apply the full migration plan before serving traffic. The
`intraoperative` app adds `0001_initial` for consultation history and `0002_guards`
to protect it. `reports.0025_intraoperative_release` adds signing and amendment checks.
`core.0015_lab_intraoperative_report_limit` adds the initially blank reporting target.

Consultation entries and their audit or access history can prevent schema reversal.
A set target or a recorded target change also prevents reversal of its migration.
The upgrade adds no past consultations and preserves earlier signed reports.
