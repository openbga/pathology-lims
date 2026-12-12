---
date: 2026-12-12
type: added
impact: high
title: Record stain runs and controls
area: Stain runs
link: stain_runs:runs
---
Count slides on a stain run, record its control result, and find slides that need another run before checking.

## Technical notes

`stain_runs.0001_initial` adds the run, scan and control records. Drain all processes still
writing slide checks with older code before applying `stain_runs.0002_checking_gate`. Apply
both migrations before serving the updated application. Run the workflow with PostgreSQL
`READ COMMITTED` isolation.

Existing checks and signed reports are retained. The upgrade does no historical backfill.
Unchecked slides whose recorded stain revision requires a control need a newly recorded,
completed run with an acceptable result before they can be checked.
