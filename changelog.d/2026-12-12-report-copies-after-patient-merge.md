---
date: 2026-12-12
type: changed
impact: medium
title: Check report copies after a patient merge
area: Patients
link: patients:list
---
A merge withdraws copy selections on open cases that move and keeps active recipients for signed reports and later addenda.

## Technical notes

Run `python manage.py migrate` before serving requests. The empty migration
`core.0012_merge_audit_clock_and_addendum` joins the audit clock and addendum
migration histories without changing tables or records.
