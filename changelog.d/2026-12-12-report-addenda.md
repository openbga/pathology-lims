---
date: 2026-12-12
type: added
impact: high
title: Sign an addendum to a report
---
Pathologists with Can sign out cases can issue additional findings while keeping earlier versions and their findings available.

## Technical notes

Run migrations before enabling addenda. Replace older application and notice workers before
issuing the first addendum. The database prevents reversing these migrations once an
addendum has been signed.
