---
date: 2026-12-27
type: added
impact: high
title: Correct a signed clinical result
area: Cases
link: clinical:to-review
pr: 128
---
A wrong result of a signed clinical case can be corrected with a reason and reviewed by someone else. The
case says Not in the signed report until a pathologist selects Amend report and chooses the reviewed
result. The amended report prints it with the values it replaces and the version that corrected it.

## Technical notes

Migration `reports.0029_clinical_corrections` changes the database rules of signed clinical cases and no
existing record. Stop every web process of the earlier release before an amendment corrects a signed result:
that release prints it without what it replaces. Reversing the migration is refused once a result was
corrected after its report was signed. In report data files a clinical test gains `corrected_in` and
`replaced_results`. No new permission, dependency or setting.
