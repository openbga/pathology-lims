---
date: 2026-12-12
type: added
impact: high
title: Order a panel of markers
---
Pathologists can order a panel together and track each marker separately, including its own
addendum after sign-out.

## Technical notes

Apply catalog migration 0006 and further_work migration 0003 before accepting panel orders.
Existing orders stay unchanged. Once a panel order or its audit exists, keep the migration
in place to preserve that history.
