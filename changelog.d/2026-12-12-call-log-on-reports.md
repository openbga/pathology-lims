---
date: 2026-12-12
type: added
impact: medium
title: Choose where the call log prints
area: Laboratory profile
link: lab-profile
---
Administrators can choose whether the call log appears on future report issues and where it prints.

## Technical notes

Migration `core.0014_lab_call_log_placement` adds the placement and its revision. Existing and new laboratories start with **Do not print**. The migration cannot be reversed after a placement change is recorded.
