---
date: 2026-12-15
type: added
impact: high
title: Review histology and prior gynecologic cases
area: Correlations and look-back reviews
link: cytology:correlation
highlight: true
---
Review signed local histology and prior negatives after an eligible gynecologic finding is issued, and record each comparison.

## Technical notes

Pause older application instances and apply `catalog.0008_gynecology_correlation` and
`cytology.0009_correlation` at **READ COMMITTED**. Keep the laboratory time zone. Existing
interpretation revisions start unmarked and issued reports keep their original classification.
Before upgrading, review the kinds of case types used on signed reports. Correlation uses the
kind then in effect for earlier signed cases. Once a report of a type is signed, the type can
no longer switch between **Surgical pathology** and **Consultation**.
Keep the migrations applied once review history or related audit or access records exist, or
any catalog choice audit snapshot records the new flag, even as false. See the
[upgrade guide](https://github.com/openbga/pathology-lims/blob/main/docs/operations.md#upgrade-for-correlation-and-look-back).
