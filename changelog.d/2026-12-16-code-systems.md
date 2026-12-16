---
date: 2026-12-16
type: added
impact: medium
title: Record code systems and load their concepts from a CSV file
area: Code systems
link: codes:system-list
---
Laboratory supervisors can record each code system the laboratory uses under its own licence, with
its canonical address and a licence note, and load its concepts from a CSV file under a version.
A faulty file is refused with its lines listed. Concepts a later version leaves out are retired and
kept, and every load records who made it, the file's checksum and what changed. Every staff role
can look up the concepts. No code system is shipped with the product.

## Technical notes

Adds the `codes` app and its migrations `codes.0001_code_systems` and `codes.0002_database_rules`
(triggers that keep code systems and concepts from deletion and keep loads and concept changes
append-only). No new setting, dependency or role.
