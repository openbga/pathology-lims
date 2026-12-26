---
date: 2026-12-25
type: added
impact: medium
title: Add reference intervals to clinical tests
area: Clinical tests
link: catalog:clinical-test-list
---
Supervisors and administrators can add the laboratory's limits to a number in a clinical test, for every
patient or by sex and age, with their source. An interval never changes: retire it with a reason and add
another. The software ships no intervals.

## Technical notes

Migration `catalog.0013_reference_intervals` adds one table and its database rules. It changes no existing
record, and reversing it is refused while an interval or its history exists. While an interval is active,
its result field keeps its unit and its sex value cannot be marked as meaning unknown. No new dependency,
setting, role or capability.
