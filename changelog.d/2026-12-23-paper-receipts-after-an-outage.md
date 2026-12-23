---
date: 2026-12-23
type: added
impact: high
title: Match paper receipts to cases after an outage
area: Outage receipts
link: outages:list
highlight: true
---
Enter the temporary numbers from the paper receipt log once service returns, and match each to its
case or accession a new case from it. The list shows receipts without a match and those that name
the same case or a cancelled one. A supervisor resolves them and closes the list when its count
agrees with the paper log. Corrections need a reason and keep the earlier match.

## Technical notes

Accessioning and client services, laboratory supervisors and administrators see Outage receipts.
Only supervisors and administrators confirm a conflict, record a receipt without a case, close a
list or reopen it. The new `outages` app adds three tables and their database rules in migrations
`outages.0001_initial` and `outages.0002_database_rules`. They change no existing record, and
reversing the second is refused once a receipt is recorded. No new setting, dependency, role or
capability.
