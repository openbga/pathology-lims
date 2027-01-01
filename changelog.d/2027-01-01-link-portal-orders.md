---
date: 2027-01-01
type: added
impact: medium
title: Link a portal order to a case accessioned without it
area: Portal orders
link: portal_orders:list
---
When specimens were accessioned without their order, open the order and select **Link to a case**. The page
shows the order beside the case to compare before you save. The practice then sees the case number, and the
requisition counts as on file. **Remove link** undoes a wrong link, also after sign-out.

## Technical notes

Both actions need **Can view patient information** and a reason, and stay in the order's **History**. The
order and the case are never changed. Two migrations add the records and their database rules. They can be
reversed only while no order was linked this way. No setting, role or permission changes.
