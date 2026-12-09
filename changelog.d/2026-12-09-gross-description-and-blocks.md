---
date: 2026-12-09
type: added
impact: high
title: Gross description and blocks submitted
area: Grossing
link: histology:queue
highlight: true
---
Pathologists, pathologists' assistants and supervisors gross each specimen part from a grossing queue: the gross description, how the part was submitted, whether tissue is kept, inking and decalcification notes and gross photographs. Blocks are numbered in order within their part (A1, A2), keep their number for good and can be added later or withdrawn with a reason.

## Technical notes

Run migrations before serving requests. The new histology tables refuse deleting a grossing record or a block, changing a block's part or number, and a block whose number is not the next of its part. Cases now show the stages At grossing and In histology.
