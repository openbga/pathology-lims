---
date: 2026-12-12
type: changed
impact: high
title: Keep stain history after part rejection
area: Stain runs
link: stain_runs:runs
---
Part rejection stops new slide counts and checks. Access review shows one result entry for each counted case.

## Technical notes

Pause incoming requests and jobs, let active writes finish and stop the old web and worker processes. Run `manage.py migrate` with the updated release. It applies `stain_runs.0003_rejected_parts` after `stain_runs.0002_checking_gate` and `requisitions.0003_report_guard`, then `stain_runs.0004_material_guards` once the station, custody and processing migrations through `processing.0001_initial` are in place. Start only the updated processes after all migrations finish, then resume requests and jobs.

Existing records stay intact. The database requires READ COMMITTED for new bench work. Reversal of `0004` is blocked once a part rejection, inventory, scan, custody event, run or embedding exists.
