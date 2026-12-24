---
date: 2026-12-24
type: added
impact: medium
title: Name the system a patient's identifier comes from
area: Patients
link: patients:list
---
Choose the external system beside an identifier's scheme and issuer when you record or correct it. A
merge keeps it with the identifier.

## Technical notes

The External system field appears on the new patient, accession, add identifier and correct identifier
forms once an administrator has added a system under Setup > External systems. Search, the check for
another patient with the same number and Possible duplicates match whatever system is named. A merge
retires a copy only when both identifiers name the same system or neither names one. One patient can
hold the same number from two named systems, but staff cannot record it once with a system and once
without: use Correct to name it. Migration
`patients.0004_identifier_external_system` adds one optional column, replaces the unique index on active
identifiers and adds a database rule. It changes no existing record, and reversing it is refused once an
identifier names a system. No new setting, dependency, role or capability.
