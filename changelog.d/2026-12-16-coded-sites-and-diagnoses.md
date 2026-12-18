---
date: 2026-12-16
type: added
impact: medium
title: Code part sites and diagnoses with the laboratory's code systems
area: Code systems
link: coding:uncoded
---
A case's new Coding page shows each part's site and diagnosis with the codes chosen for them from
the code systems the laboratory has loaded. The text staff wrote stays the record. Accessioning
staff, supervisors and pathologists code a part's site, and the case's pathologist codes each
diagnosis draft. Each code keeps the code system, version, code and display text as they were when
chosen, so a later load does not change it. Removing a code needs a reason, and the code stays in
the case's code history. Codes stop changing once the case is signed out. Uncoded diagnoses lists
the drafts of open cases that have no code yet. Gynecologic cytology cases show only site codes
and their history because screening uses a separate report workflow.

## Technical notes

Adds `codes.CodedValue` with migrations `codes.0003_coded_values` and
`codes.0004_coded_value_rules` (triggers that keep coded values from deletion and from any change
but one removal, and check that a value names a part or draft of its own case and its concept's
code). The pages are mounted at `/coding/`. The demonstration seed now runs the code systems after
the sign-out seed and codes one example case's site. No new setting, dependency, role or
capability.
