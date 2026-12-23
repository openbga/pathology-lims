---
date: 2026-12-23
type: added
impact: high
title: Trace a reagent or antibody lot to its slides
area: Stain runs
link: stain_runs:lots
highlight: true
---
Record the reagent and antibody lots used on a stain run, with manufacturer and expiry date. Open
Lots to go from a lot number to the runs, slides and cases it reached, signed cases included. Each
slide shows the lots used on each of its runs, and a lot that had expired before the run is marked.
Corrections and removals need a reason and keep the earlier entry.

## Technical notes

Histotechnologists, laboratory supervisors and administrators record and trace lots. Migration
`stain_runs.0005_lots` adds one table and its database rules. It changes no existing record, and
reversing it is refused once a lot is recorded. No new setting, dependency, role or capability.
