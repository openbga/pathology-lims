---
date: 2026-12-24
type: added
impact: high
title: Print where a report was reviewed remotely
area: Remote sites
link: catalog:remote-site-list
---
Add the laboratory's remote sites under Setup. Anyone signing away from the laboratory chooses the
site, and the report prints its code.

## Technical notes

Signing pages show Where you reviewed it once the laboratory has an active remote site, on sign-out,
gynecologic release, addenda and amendments. Later versions repeat the codes of the versions they
build on. Only Laboratory supervisors and Administrators can read the list, its locations and who signed
from each site. Migration `reports.0026_remote_sites` adds a table, one optional column on report
versions and database rules. It changes no signed report, and reversing it is refused once a remote
site is recorded. No new setting, dependency, role or capability.
