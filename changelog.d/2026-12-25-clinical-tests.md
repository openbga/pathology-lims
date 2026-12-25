---
date: 2026-12-25
type: added
impact: high
title: Set up clinical sections and tests
area: Clinical tests
link: catalog:clinical-test-list
---
Supervisors and administrators can set up clinical sections such as chemistry or hematology, specimen types
with their containers, units, and tests with number, choice or text result fields. Each saved change to a
test keeps a numbered version, and every staff role can read them. The software ships no tests or units.
Orders and results for these tests are not included yet.

## Technical notes

Migration `catalog.0012_clinical_tests` adds the tables for sections, specimen types, units, tests, result
fields and test versions, and their database rules. It changes no existing record, and reversing it is
refused while one of these records or its history exists. No new dependency, setting, role or capability.
