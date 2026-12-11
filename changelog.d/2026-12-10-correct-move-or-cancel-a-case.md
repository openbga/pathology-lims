---
date: 2026-12-10
type: added
impact: high
title: Correct, move or cancel a case
area: Cases
link: cases:list
highlight: true
---
Accessioning and client services staff and supervisors can correct a case's accessioning details and a part's details with a reason; each correction keeps what it replaced and the case's history shows the values before and after. A container label is shown and corrected only by staff who can view patient information. A case can be cancelled with a reason: it keeps its number and records, shows as Cancelled and leaves the grossing, microtomy and staining queues, the worklists, the unassigned list and every dashboard figure. A supervisor can move a case to another patient with a reason; the move is recorded in the case's and both patients' histories by their numbers, never a name. Moving or cancelling a case ends any emergency access in force on it. A page opened before someone else's change refuses to save over it, and a case moved meanwhile is named by its new patient's number before anything typed is offered again.

## Technical notes

Run migrations before serving requests. A demonstration seeded by an earlier release keeps its cases as they are when `seed_demo` runs again: it adds no case and no work to them until the demonstration is reset, after which each example case carries its own identity. Cases gain when they were cancelled, and a new table keeps every correction; the database refuses to change or delete a correction, and refuses a change of a case's patient, collection day or copied sex and age, or its cancellation, without the correction recorded in the same transaction. Unapplying the migration is refused while any correction or cancelled case exists. For integrators: the four services in `cases.corrections` take the evidence their page was issued with (`issue`: signed, valid 12 hours, for one form, record and operator, with the revisions, the patient, a keyed digest of each value shown and a move's destination), never revision or patient arguments; each verifies it and compares it under its locks. `cases.selectors.readable_cases` now leaves cancelled cases out; `case_records` includes them. Cancelled is registered with `cases.status.register_stage(..., closed=True, first=True)`: `first` stages are tested before every other stage and kept out of the ordered `STAGES`; a stage registered with `closed=True` also closes a case to corrections, moves and cancellation. Emergency access ends gain a third cause (migration `emergency.0003`), recorded when a case is moved or cancelled; apps register what ends with a case through `cases.corrections.when_case_left`.
