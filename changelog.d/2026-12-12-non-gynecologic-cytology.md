---
date: 2026-12-12
type: added
impact: high
title: Screen and review non-gynecologic cytology
area: Cases
link: cases:list
highlight: true
---
Record preparations and screening on new non-gynecologic cases, then issue a signed report
with the preparation review and each part's adequacy.

## Technical notes

Pause all case writers and apply the full upgrade before accepting new accessions. Apply
`cytology.0001` through `0003`, `histology.0008` and `reports.0018` with their dependencies.
The route is fixed at accession and existing cases keep their original workflow. Readers
of `pl.report/1` must accept the optional `cytology` section. Keep the migrations applied
and roll forward after the first accession on the new workflow.
