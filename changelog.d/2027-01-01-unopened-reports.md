---
date: 2027-01-01
type: added
impact: medium
title: See the signed reports the ordering practice has not opened
area: Reports
link: reports:unopened
---
**Reports not opened** lists the signed versions that no portal account of the ordering organization has opened,
so that staff can call the practice. An administrator sets **Days before an unopened report counts as late** on
**Laboratory profile**, and the Accessioning and client services dashboard then counts the late ones. **Report
delivery** shows when the practice first opened a version.

## Technical notes

The limit starts unset, which hides the figure and the filter. Reports signed before the upgrade are not listed.
Migrations `core.0018`, `core.0019`, `reports.0031` and `reports.0032` add the organization to new portal access
records, the setting and the follow-up of each signed version. Reversing them is refused once they hold records:
see the
[upgrade guide](https://github.com/openbga/pathology-lims/blob/main/docs/operations.md#upgrade-for-reports-the-practice-has-not-opened). Stop web processes of the earlier
release before reports are signed or read. A new sealed demonstration has a limit of 3 days. No dependency, role
or permission changes.
