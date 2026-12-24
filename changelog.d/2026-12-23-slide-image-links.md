---
date: 2026-12-23
type: added
impact: high
title: Open a slide's image from its case
area: Cases
link: cases:list
highlight: true
---
Link a slide to its image in the laboratory's image system. Pathologists open it in a new tab beside
the slide, on the case's review page and in a diagnosis draft. A wrong link is removed with a reason
and stays in the case's image history.

## Technical notes

An administrator first adds the image system under Setup > External systems. Histotechnologists,
laboratory supervisors and administrators then link slides from the case's Slide images page. The
application stores the address and never contacts the image system: staff browsers open it, so the
server needs no network access to it. The new `external_systems` app adds two tables and their
database rules in migrations `external_systems.0001_initial` and
`external_systems.0002_database_rules`. They change no existing record, and reversing the second is
refused once a link is recorded. No new setting, dependency, role or capability.
