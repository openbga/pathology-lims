---
date: 2026-12-10
type: added
impact: high
title: Correct, move or cancel a case
area: Cases
link: cases:list
highlight: true
---
Accessioning and client services staff and supervisors can correct a case's accessioning details and a part's details with a reason; each correction keeps what it replaced and the case's history shows the values before and after. A container label is shown and corrected only by staff who can view patient information. A case can be cancelled with a reason: it keeps its number and records, shows as Cancelled and leaves the grossing, microtomy and staining queues. A supervisor can move a case to another patient with a reason; the move is recorded in the case's and both patients' histories by their numbers, never a name. A page opened before someone else's change refuses to save over it.

## Technical notes

Run migrations before serving requests. Cases gain when they were cancelled, and a new table keeps every correction; the database refuses to change or delete a correction, and refuses a change of a case's patient, collection day or copied sex and age, or its cancellation, without the correction recorded in the same transaction. Unapplying the migration is refused while any correction or cancelled case exists. For integrators: `cases.selectors.readable_cases` now leaves cancelled cases out; `case_records` includes them. A stage registered with `cases.status.register_stage(..., closes=True)` closes a case to corrections.
