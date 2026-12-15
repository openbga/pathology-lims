---
date: 2026-12-15
type: added
impact: high
title: Record and release gynecologic screening
area: Screening
link: cytology:screening
highlight: true
---
Record screening against checked slides, then issue the report by personal release or assigned pathologist confirmation.

## Technical notes

Apply the entire migration plan before restarting the application. The release adds the
explicit **Can supervise cytology** capability, laboratory choice and personal authority
histories, primary screening, report release and signed findings corrections. Normal
installations receive no choices or grants. Cases already on the gynecologic workflow
gain screening. Older cases keep their original route and reports.

Set up the laboratory's wording and authorizations before using the workflow. Keep the
migrations applied and roll forward once the laboratory has recorded settings, screening
or release history. See [upgrade for gynecologic screening and release](https://github.com/openbga/pathology-lims/blob/main/docs/operations.md#upgrade-for-gynecologic-screening-and-release).
