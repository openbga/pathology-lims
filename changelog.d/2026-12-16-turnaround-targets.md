---
date: 2026-12-16
type: added
impact: high
title: Due dates from turnaround targets in working days
area: Turnaround targets
link: catalog:turnaround
highlight: true
---
Laboratory supervisors set the laboratory's working days and holidays, and a target in working
days for each case type and priority, counted from receipt or collection. Open cases then show
their due date on the case page, the case list, the worklist and the unassigned list. A Due filter
finds overdue cases and those due today. The Pathologist's dashboard counts overdue and due-today
cases beside My cases, and the Laboratory supervisor's Work in progress by stage has an Overdue / Due
today column. No working week or target is shipped: until the laboratory sets them, cases
have no due date.

## Technical notes

Migrations `catalog.0006_turnaround` (the working calendar and turnaround target tables) and
`catalog.0007_turnaround_rules` (triggers that keep both from deletion and keep a target's case
type and priority fixed). Unapplying 0006 is refused while the calendar, a target or their history
exists. Due dates are worked out on each request and never stored. No new setting, dependency or
role.
