---
date: 2026-12-12
type: added
impact: high
title: Order further work from case review
area: Worklist
link: signout:worklist
---
Pathologists can request further work on a block or slide and report work ordered after sign-out in an addendum.

## Technical notes

Pause requests and jobs, let active writes finish and stop the old processes.
Run `manage.py migrate` before starting the updated application. Use PostgreSQL
`READ COMMITTED` for these changes.

`further_work.0001_initial` adds orders and events. `further_work.0002_history`
protects that history and blocks sign-out while orders remain open.
`reports.0014_further_completion` links an addendum to the completion it reports.
The migrations leave existing slides and signed versions unchanged. The database
refuses to remove recorded orders or issued links on reversal.
