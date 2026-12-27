---
date: 2026-12-26
type: added
impact: high
title: Record limits and missing clinical results
area: Cases
link: clinical:work
---
Type < or > before a number for a result below or above a limit, or say why a result cannot be given.

## Technical notes

Migrations `clinical.0007_limits_and_reasons` and `clinical.0008_limit_and_reason_rules` add three columns to the
result values and replace their database rule. They change no existing record. Stop every web process of the
earlier release before staff record limits or reasons: it shows both as nothing written. Reversing either
migration is refused once a limit or a reason is recorded. A new or reset demonstration has a fourth specimen with one of
each. No new dependency or setting.
