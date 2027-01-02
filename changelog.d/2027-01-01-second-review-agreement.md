---
date: 2027-01-01
type: added
impact: medium
title: Record whether a second reviewer agreed with the draft
area: Quality indicators
link: quality-indicators
---
The **Reply** page of a second review now asks for **Agreement with the draft**: **Agreement**, **Minor
discrepancy**, **Major discrepancy** or **Opinion only**. The case shows the answer with the reply, and your
laboratory decides what makes a discrepancy minor or major. Supervisors find the answers by month under **Second
review agreement** in **Quality indicators**, with the share in agreement, and each count opens its replies.

## Technical notes

Migration `signout.0009_second_review_agreement` adds one empty column to the replies. Earlier replies, and those
the earlier release saves during the upgrade, show **Not recorded**. Reversing it is refused once an answer is
recorded: see the
[upgrade guide](https://github.com/openbga/pathology-lims/blob/main/docs/operations.md#upgrade-for-agreement-on-second-reviews).
No setting, dependency, role or permission changes.
