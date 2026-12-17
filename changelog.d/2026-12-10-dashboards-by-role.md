---
date: 2026-12-10
type: added
impact: high
title: A dashboard for each role, starting with the histology bench
area: Dashboard
link: dashboard
highlight: true
---
The dashboard now opens on the page of your role. Staff with several roles switch between their own pages from the role menu in the page header, and the dashboard remembers the choice. Each page has a Work section and an At risk section. Pathologists' assistants and pathologists see Cases to gross and Specimens in fixative too long. Histotechnologists see Blocks to cut, Cases with slides to stain, Cases with slides to check, Cases with slides to cut again and Cases sent back to histology. Each figure shows how many are ahead of the default priority and how long the oldest has waited, and opens its list with the same count. A section that cannot be calculated shows an error and the others still show. The page shows when it was calculated and never shows patient details. The Grossing, Microtomy and Staining and checking queues can be filtered to priorities ahead of the default. Staining and checking and Microtomy can be filtered by what the work is waiting for. Grossing can be filtered to parts in fixative longer than the limit.

## Technical notes

Run migrations before serving requests. Migration `core.0004` adds the laboratory's Longest time in fixative before grossing (hours, empty by default) with a database check of 1 to 720; unapplying it is refused while a limit is set or a change of it is recorded. Only an administrator sets it on the laboratory profile, with a reason, and the profile's history records the change. The Specimens in fixative too long figure and the grossing filter stay hidden until it is set, and parts without a recorded time placed in fixative are not counted. The chosen dashboard page is saved per person as the `dashboard.role` preference, and the page checks the person's roles on every request.
