---
date: 2026-12-12
type: changed
impact: medium
title: Keep stain history after part rejection
area: Stain runs
link: stain_runs:runs
---
Part rejection stops new slide counts and checks. Access review shows one result entry for each counted case.

## Technical notes

Apply `stain_runs.0003_rejected_parts` after `stain_runs.0002_checking_gate` and `requisitions.0003_report_guard`. It preserves earlier checks and results. Reversal is blocked once a stain run exists.
