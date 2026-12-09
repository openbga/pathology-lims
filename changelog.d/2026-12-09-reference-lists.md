---
date: 2026-12-09
type: added
impact: high
title: Case types, procedures, fixatives, priorities and sex values
---
A new **Reference data** page under Setup holds the laboratory's own lists that cases, their parts and patients will choose from: case types with the prefix of their case numbers (one to three capital letters, such as S for S26-000123), procedures, fixatives, priorities in the laboratory's order with one default for new cases, and patient sex values with one that means unknown. Every staff role reads them; a Laboratory supervisor or an Administrator adds, renames, reorders and retires records. Each record keeps a code that never changes once saved, is retired instead of deleted, and keeps every change with its reason in its history. Marking another priority as the default, or another sex value as meaning unknown, moves the mark there.

## Technical notes

Three migrations add the `catalog` app; the database refuses a change of a code and the deletion of any record, and unapplying the migrations is refused while any record or its history exists. `setup_lab` now loads a small starter of each list (for example Surgical pathology with prefix S, Routine as the default priority, and the sex values F, M, O and U), adding only codes that are missing and never changing a record that exists. Run it again on an existing installation with `--admin-username` so the starter is attributed; without it the command warns and loads nothing. The demonstration seed loads the same starter and a few records of the laboratory's own.
