---
date: 2026-12-15
type: added
impact: high
title: Rescreen selected gynecologic cases before release
area: Rescreening
link: cytology:rescreening
highlight: true
---
Open selected cases for independent rescreening and record a supervisory decision on changed categories before a pathologist confirms and signs.

## Technical notes

Drain older writers and apply `accounts.0008_rescreen_gynecologic_cytology`,
`cytology.0008_rescreen` and `reports.0022_rescreen_release` before restarting the application and
scheduled jobs on the new release. The migrations preserve earlier records and issue no new grants
or policy. An administrator's first policy save selects open gynecologic cases with a recorded
negative. The existing scheduler runs `draw_rescreens` for due groups. See the
[upgrade guide](https://github.com/openbga/pathology-lims/blob/main/docs/operations.md#upgrade-for-rescreening)
for activation and reversal limits.
