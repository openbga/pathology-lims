---
date: 2026-12-25
type: added
impact: high
title: Queue reportable tumors for a registry
area: Reports
link: reportable:queue
---
Supervisors and administrators can keep a list of reportable tumors for each registry, with rules for
diagnosis codes and text. A signed report that matches waits in Reportable cases until staff record when
and how it was reported, or why it is not reportable. Later addenda and amended reports are queued again. The
software ships no list and sends nothing to a registry.

## Technical notes

Migrations `reportable.0001_initial` and `reportable.0002_database_rules` add the tables for lists, rules
and queue entries, and their database rules. They change no existing record, and reversing them is refused
once a case is queued. Reports signed before a rule was added are not matched. No new dependency, setting,
role or capability.
