---
date: 2026-12-19
type: added
impact: high
title: Retention rules, retain-until dates and retention holds
area: Retention rules
link: retention:rules
highlight: true
---
Laboratory supervisors and administrators set how long the laboratory keeps reports, requisitions,
histopathology and cytology slides, blocks and residual tissue, counted from collection, receipt or
the signed report, each with the source the laboratory relies on. A new Retention panel on the case
page lists each report version, the requisition, and each part, block and slide with its
retain-until date, the latest date its active rules give; residual tissue is kept at least until the
case closes. Supervisors and administrators can place a retention hold on a case, and later release
it, each with a reason: held items are kept whatever their dates. No period is shipped, and the
application deletes nothing when a date passes.

## Technical notes

New app `retention`, with migrations `retention.0001_initial` (the rule and hold tables) and
`retention.0002_database_rules` (triggers that keep rules and holds from deletion, keep a rule's
item type fixed and write a hold's release once). Retain-until dates are worked out on each request
and never stored. No new setting, dependency or role.
