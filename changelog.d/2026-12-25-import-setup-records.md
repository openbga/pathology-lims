---
date: 2026-12-25
type: added
impact: high
title: Import and export organizations, clinicians and reference lists
area: Import and export
link: dataimport:index
---
Supervisors and administrators can add and correct client organizations, clinicians, case types,
procedures, fixatives and stains from a CSV file. Accessioning and client services staff can do this
for organizations and clinicians. A review shows what each row would change, and the import saves every
row or none. The same page downloads the current records in the same format.

## Technical notes

Files hold at most 200 rows and 1024 KB, and a clinicians file at most 800 identifiers and account
codes. The upload is not stored: it returns with the confirmation, signed
for the account that reviewed it, for one hour. No migration, new dependency, setting, role or capability.
