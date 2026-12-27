---
date: 2026-12-27
type: added
impact: high
title: Sign a report of clinical results
area: Cases
link: cases:list
pr: 127
---
A clinical case is Ready for review once every test has a reviewed result. A pathologist with Can sign out
cases selects Sign out on the case page and signs a report of the results by specimen. This closes the
case, and the client reads the report in the portal. Reference intervals are not printed. A signed
result cannot be amended yet: state a corrected value in an addendum.

## Technical notes

Migration `reports.0028_clinical_release` adds the database rules of a clinical case's report and changes no
existing record. Stop every web process of the earlier release before a clinical case is signed. Reversing the
migration is refused once one is. `retention.0004_clinical_reports` changes a help text. Clinical cases whose
results are all reviewed show Ready for review after the upgrade. Report data files gain a `clinical_results`
section, which a laboratory can give a code. No new permission, dependency or setting.
