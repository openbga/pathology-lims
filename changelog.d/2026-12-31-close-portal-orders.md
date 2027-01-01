---
date: 2026-12-31
type: added
impact: medium
title: Close portal orders that will not be accessioned
area: Portal orders
link: portal_orders:list
---
Select **Close order** on a portal order the practice withdrew or replaced with another one. The practice sees
Withdrawn or Replaced on its order, and **Reopen order** undoes it.

## Technical notes

A closed order takes no case, leaves **Not accessioned** and is listed under **Closed**. The practice can no
longer download its requisition. Migrations `portal_orders.0005_order_closing` and
`portal_orders.0006_order_closing_rules` add the closing and reopening records and the database rules that keep
them. Reversing 0006 is refused once an order has been closed. A new demonstration has a third order, closed as
replaced. No setting, dependency, role or permission changes.
