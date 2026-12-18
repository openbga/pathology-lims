---
date: 2026-12-15
type: added
impact: high
title: Compare annual cytology counts
area: Annual cytology statistics
link: cytology:statistics
---
Compare each screener's recorded work and first-report outcomes with laboratory counts on a page or in a CSV.

## Technical notes

Drain older writers and apply `catalog.0009_gynecology_unsatisfactory` before resuming service.
Existing interpretations start unclassified. Staff use their existing **Can supervise cytology**
grant. Keep the migration applied once any choice or revision is classified or a choice audit
snapshot records the new field, even as null. See the
[upgrade guide](https://github.com/openbga/pathology-lims/blob/main/docs/operations.md#upgrade-for-annual-cytology-statistics).
