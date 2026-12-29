---
date: 2026-12-29
type: changed
impact: high
title: Lent and disposed-of material stays out of later work
area: Loans and retrievals
link: archive:loans
pr: 139
---
A block or slide that is on loan or was disposed of can no longer be sent to another laboratory, returned to the
laboratory that sent it or used for further work. The pages say On loan or Disposed of. Record the loan's return and
the item is available again. A block or slide that an outstanding order still needs is neither lent nor due for
disposal, and refusing the loan names the order.

## Technical notes

Apply migration `archive.0007_material_rules`. It adds database triggers and no table or column, changes no existing
record and can be reversed. Stop every web process and job of the earlier release first: its forms still offer this
material, and the database would refuse them with an error. On a signed case, the block a named slide was cut from
now counts for send-outs too. No new permission, dependency or setting.
