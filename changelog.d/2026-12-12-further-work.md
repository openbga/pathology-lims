---
date: 2026-12-12
type: added
impact: high
title: Order further work from case review
area: Worklist
link: signout:worklist
---
Pathologists can request one new output from a block or slide. Histology can record the output and complete the order. Open orders block first sign-out.

## Technical notes

Pause requests and jobs, let active writes finish and stop the old processes.
Run `python manage.py migrate --noinput` before starting the updated application. Use PostgreSQL
`READ COMMITTED` for these changes.

`further_work.0001_initial` adds orders and events. `further_work.0002_history`
protects that history and blocks sign-out while orders remain open.
`reports.0014_further_completion` links an addendum to the completion it reports.
Existing slides and signed versions need no backfill. The database refuses to reverse
migrations that protect recorded order history or addendum links after use. See the
further-work upgrade in the operations guide.
