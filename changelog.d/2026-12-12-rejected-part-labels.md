---
date: 2026-12-12
type: changed
impact: medium
title: Keep rejected parts off new labels
---
You can print during a hold. Rejecting a part stops new labels for its containers, cassettes
and slides. Access review traces requisition changes and label issues to the case.

## Technical notes

Run `manage.py migrate` before serving requests. The `cases.0005_merge_received_index_and_correction_merge`
migration joins the case receipt index and patient merge migrations without changing stored data.
