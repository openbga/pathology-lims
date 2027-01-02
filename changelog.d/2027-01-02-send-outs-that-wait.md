---
date: 2027-01-02
type: added
impact: medium
title: See which send-outs still wait for a report
area: Send-outs
link: referrals:dispatch-list
---
**Send-outs** lists the send-outs of every case, those that still wait for the other laboratory's report first.
An administrator sets **Days before a send-out report counts as late** on **Laboratory profile**, and the
Accessioning and client services dashboard then counts the late ones. When a withdrawn original will not be
replaced, a supervisor or administrator can use **Stop waiting** on the send-out.

## Technical notes

The limit starts unset, which hides the figure and the filter. Send-outs recorded before the upgrade are listed
too. Migrations `core.0020` and `referrals.0005` add the setting and the stopped waits. Reversing them is refused
once they hold records: see the
[upgrade guide](https://github.com/openbga/pathology-lims/blob/main/docs/operations.md#upgrade-for-send-outs-that-wait-for-a-report).
A new sealed demonstration has a limit of 7 days and one send-out that is late. No dependency, role or permission
changes.
