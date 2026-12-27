---
date: 2026-12-26
type: added
impact: medium
title: Set how long clinical specimens are kept
area: Retention rules
link: retention:rules
---
Supervisors can add retention rules for clinical specimens, counted from collection or receipt. A clinical
case lists each specimen with its retain-until date. The date does not wait for test results.

## Technical notes

Migration `retention.0003_clinical_specimens` widens the item types a rule accepts and changes no existing
rule. Until a laboratory adds a rule for clinical specimens, its clinical cases show No rule beside each one and
Retention rules lists them among the items without a rule. Reversing the migration is refused once such a rule
exists. A new or reset demonstration has one. No new permission, dependency or setting.
