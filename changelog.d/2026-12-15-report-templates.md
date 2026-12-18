---
date: 2026-12-15
type: added
impact: high
title: Author and preview report templates
area: Reference data
link: catalog:report-template-list
---
Supervisors and administrators can author report templates for their laboratory, and staff can preview their saved definitions and history.

## Technical notes

Back up PostgreSQL and apply `catalog.0010_report_templates` before serving requests.
The template list starts empty on existing installations. Reversal is refused once
template or audit history exists, including after retirement.
See [Upgrade for report templates](https://github.com/openbga/pathology-lims/blob/main/docs/operations.md#upgrade-for-report-templates).
