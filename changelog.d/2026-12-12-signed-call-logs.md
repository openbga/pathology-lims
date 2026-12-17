---
date: 2026-12-12
type: added
impact: high
title: Review call logs before signing reports
area: Worklist
---
When printing is enabled, review the conversations and their placement before issuing an original report, addendum or amendment.

## Technical notes

Apply the migrations before deploying the report signing changes. The laboratory's Call log on reports setting starts at Do not print. Keep it there until every instance that signs reports runs the updated code. Each new issue saves its own section. Earlier signed content and PDFs remain as issued. Current grants govern access to each version.

Migration `reports.0013_report_call_log` can be reversed only before any report version has printed a call log and before any amendment draft has saved a Printed call log correction. Disabling printing affects future issues. After either kind of record exists, keep the migration applied and roll forward. Preserve the signed issues and amendment history.
