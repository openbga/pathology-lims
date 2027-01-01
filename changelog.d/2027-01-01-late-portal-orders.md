---
date: 2027-01-01
type: added
impact: medium
title: See the portal orders that have waited too long for a case
area: Portal orders
link: portal_orders:list
---
An administrator sets **Days before a portal order counts as late** on **Laboratory profile**. The Accessioning
and client services dashboard then counts the late orders, and **Portal orders** can be filtered to them. Each
order without a case shows how many days have passed since collection.

## Technical notes

The limit starts unset, which hides the figure and the filter. Migration `core.0017_lab_portal_order_limit`
adds the setting. Reversing it is refused once a limit was set. A new sealed demonstration has a limit of 7 days
and one more order, which is late. No dependency, role or permission changes.
