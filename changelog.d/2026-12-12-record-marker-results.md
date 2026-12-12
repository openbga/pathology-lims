---
date: 2026-12-12
type: added
impact: high
title: Record and correct marker results
area: Worklist
link: signout:worklist
---
Pathologists can record an optional result for each checked IHC or ISH output. Corrections and withdrawals keep the earlier wording and the reason.

## Technical notes

Apply `signout.0007_marker_results` and the accompanying report migrations before enabling entry.
Drain older writers first. Each revision keeps the entered decimal text alongside a generated
PostgreSQL numeric value. Existing slides and reports need no backfill. The migration refuses
reversal once result history has been recorded.
