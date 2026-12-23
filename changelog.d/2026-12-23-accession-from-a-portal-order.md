---
date: 2026-12-23
type: added
impact: high
title: Accession a case from a portal order
area: Portal orders
link: portal_orders:list
highlight: true
---
Open a portal order when its specimens arrive and select Accession case. The form starts from what
the practice wrote; staff compare the patient and containers with the order before saving. An order
gets one case, and the practice sees the case number on the order. Portal orders can list those not
accessioned yet. The order's requisition counts as on file for the case.

## Technical notes

Accessioning from an order needs Can view patient information. Migrations
`portal_orders.0003_order_accession` and `portal_orders.0004_order_accession_rules` add the link
between an order and its case and the database rules that keep it; reversing 0004 is refused while a
link exists. Cases without a requisition file, on the dashboard and the case list, no longer counts
cases accessioned from a portal order. No new setting, dependency, role or capability.
