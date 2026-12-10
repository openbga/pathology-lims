---
date: 2026-12-09
type: changed
impact: low
title: Expand the synthetic demonstration data to 20 cases
area: Cases
link: cases:list
---
The demonstration seed now creates 16 synthetic patients and 20 cases spanning every client organization, case type, priority, grossing stage and slide kind.

## Technical notes

The expanded data takes effect on a fresh `seed_demo` or the next `reset_demo` run. The first three demonstration cases (`DEMO-REQ-001` through `DEMO-REQ-003`) keep their original shapes, and the grossing and microtomy queues stay under one page so existing workflows and journeys remain predictable.
