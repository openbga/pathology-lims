---
date: 2026-12-26
type: added
impact: high
title: Record the results of clinical tests
area: Cases
link: clinical:work
---
Staff with the new permission Can record clinical results work from Clinical tests to perform, record a result
for each field of an ordered test and correct one with a reason. The case page shows the results to supervisors,
pathologists, administrators and those staff. Results are not compared with reference intervals, reviewed or
reported yet.

## Technical notes

Migration `accounts.0011_record_clinical_results` declares the permission and grants it to nobody: a superuser
grants it in the admin console. `clinical.0003_clinical_results` and `clinical.0004_result_rules` add two tables and
their database rules, and change no existing record. Reversing them is refused once a result is recorded. A new
or reset demonstration records two results, one of them corrected. No new dependency or setting.
