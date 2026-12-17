---
date: 2026-12-12
type: fixed
impact: medium
title: Keep changes with the right patient after a case moves
area: Access review
link: access_review:workspace
---
Access review now orders new changes and case moves by the same clock, even when application
servers disagree about the time.

## Technical notes

Run `manage.py migrate` before rolling out the new application to all workers.
`core.0010_audit_event_database_clock` defaults new audit timestamps to the PostgreSQL
statement time. Existing rows stay unchanged. Older workers still supply their own times
during the rollout. Keep their clocks synchronized until they stop. Links based on older
timestamps remain estimates. An exact tie with a move leaves the patient unknown.
