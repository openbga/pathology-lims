---
date: 2026-12-26
type: added
impact: medium
title: Order clinical tests on a specimen
area: Cases
link: cases:list
---
Accessioning staff can order tests on each specimen of a clinical case and cancel an order with a reason. The
case page lists the orders under Clinical tests. Recording results is not included yet.

## Technical notes

Migrations `clinical.0001_clinical_orders` and `clinical.0002_database_rules` add one table and its database
rules, including one that keeps a specimen's type in line with the tests ordered on it. They change no existing
record. Reversing them is refused once an order is recorded. A new or reset demonstration has one clinical
case. No new dependency, setting, role or capability.
