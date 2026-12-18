---
date: 2026-12-15
type: added
impact: high
title: Record and review screening workload
area: My workload
link: cytology:workload
highlight: true
---
Screeners record their hours and review rolling slide counts. Once the laboratory activates its policy, new screening must fit each screener's allowance.

## Technical notes

Apply `cytology.0007_workload` before starting the updated application. No workload policy is set on upgrade. The first save in Workload policy activates checks for new screening and counts work already recorded in the previous 24 hours. Reversal is refused once workload history or a related audit event exists.
