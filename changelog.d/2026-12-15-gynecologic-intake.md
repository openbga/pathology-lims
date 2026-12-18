---
date: 2026-12-15
type: added
impact: high
title: Record gynecologic history and slides
area: Cases
link: cases:list
highlight: true
---
Record requisition history and preparation by part when accessioning a gynecologic case.
Review reasoned corrections and record direct slides for staining and checking.

## Technical notes

Pause requests and jobs, back up PostgreSQL and apply the full migration plan before
starting updated readers and writers. This upgrade adds `cytology.0004_gynecology`,
`cytology.0005_gynecology_history`, `histology.0009_gynecology_slides` and
`reports.0019_gynecology_gates`. Earlier cases keep their workflow and reports. After
the first accession on the new route, keep the migrations applied and roll forward.
The application accepts up to 7,500 request fields to fit a full 702-part accession and
its gynecologic history controls. Existing request-body and file-upload limits still apply.
See [Upgrade for gynecologic cytology](https://github.com/openbga/pathology-lims/blob/main/docs/operations.md#upgrade-for-gynecologic-cytology).
