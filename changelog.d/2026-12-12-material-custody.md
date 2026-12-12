---
date: 2026-12-12
type: added
impact: high
title: Track where material was handled
area: Locations
link: custody:location-list
highlight: true
---
See current locations and last handlers for parts, blocks and slides. Record locations during station checks, handovers and corrections.

## Technical notes

Apply the new custody migrations before serving the updated application. They add the location catalog,
its revisions and append-only custody events in PostgreSQL. Earlier scans remain in history with no
recorded location. Supervisors can add the laboratory's locations in Setup.
