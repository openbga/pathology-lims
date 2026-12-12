---
date: 2026-12-12
type: added
impact: high
title: Find and merge duplicate patient records
area: Patients
link: patients:list
---
Supervisors with patient access can combine duplicate records while keeping both histories and preserving signed reports.

## Technical notes

Run `manage.py migrate` before serving requests. The migrations
`patients.0003_patient_merges`, `cases.0004_correction_merge` and `emergency.0004_end_for_merge`
protect merge history and distinguish emergency access ended by a closed case link.
Rollback is refused if it would discard a merge, a linked correction or that reason for ending access.
