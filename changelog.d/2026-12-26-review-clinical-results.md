---
date: 2026-12-26
type: added
impact: high
title: Review the results of clinical tests
area: Cases
link: clinical:to-review
---
Staff with the new permission Can review clinical results work from Clinical results to review and mark
each result reviewed. Nobody reviews a result they recorded, and a corrected result needs a new
review.

## Technical notes

Migration `accounts.0012_review_clinical_results` declares the permission and grants it to nobody: a superuser
grants it in the admin console. `clinical.0005_clinical_result_reviews` and `clinical.0006_review_rules` add one
table and its database rules, and change no existing record. Results recorded earlier wait for a review.
Reversing the rules is refused once a review is recorded. In a new or reset demonstration the supervisor holds
the permission and has reviewed one result. No new dependency or setting.
