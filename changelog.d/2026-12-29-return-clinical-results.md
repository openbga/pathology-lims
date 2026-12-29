---
date: 2026-12-29
type: added
impact: high
title: Return a clinical result to be checked again
area: Clinical results to review
link: clinical:to-review
pr: 137
---
Reviewers can return a clinical result with a reason instead of marking it reviewed. Staff who record results
then correct it or confirm it unchanged from Clinical tests to perform, and it waits for a review again.

## Technical notes

Apply migrations `clinical.0009_returned_results` and `clinical.0010_return_rules`. They add one table and change
no existing record. They cannot be reversed once a result is returned. Stop every web process of the earlier
release before anyone returns a result: that release still offers it for review, and the database refuses. No new
permission, dependency or setting.
