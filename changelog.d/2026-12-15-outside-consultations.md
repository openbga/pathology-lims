---
date: 2026-12-15
type: added
impact: high
title: Record consultations on outside material
area: Cases
link: cases:list
highlight: true
---
Staff can accession and label outside material, issue a consultation report to the referrer and record full or partial returns.

## Technical notes

Schedule an interruption and follow [Upgrade for outside consultations](https://github.com/openbga/pathology-lims/blob/main/docs/operations.md#upgrade-for-outside-consultations).
Stop earlier writers before applying the full migration plan. Existing cases keep their
original workflow and signed reports. New outside receipts, returns, relabelling
confirmations and signed reports have protected history and limit schema reversal.
A received wording correction requires fresh client confirmation on the same
deficiency before relabelling.
After `reports.0023_consultation_release`, `reports.0024_consultation_amendment_site`
allows a reasoned, reauthenticated amendment to clear an optional printed part site on
a marked consultation. Reversal is refused once any saved amendment revision clears a
part site, including unsigned or superseded revisions.
