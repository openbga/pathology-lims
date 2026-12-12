---
date: 2026-12-12
type: added
impact: high
title: Report further work in an addendum
---
Pathologists can link a completed order to its signed results. Earlier reports and PDFs stay as issued.

## Technical notes

Drain old writers before enabling further work. Run `python manage.py migrate` to apply reports.0014 after further_work.0002. Earlier versions need no backfill. The migration cannot be reversed after an addendum reports a linked order.
