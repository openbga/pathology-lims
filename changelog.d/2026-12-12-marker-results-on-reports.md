---
date: 2026-12-12
type: added
impact: high
title: Sign and correct marker results
---
Pathologists can review marker results on reports and addenda. Amendments identify who corrected a result and preserve the original signature.

## Technical notes

Apply `reports.0015_marker_results` after `signout.0007_marker_results` and
`reports.0014_further_completion`. Stop old writers before enabling result entry.
The existing report format gains optional marker sections. Earlier reports and PDFs
remain unchanged. PostgreSQL refuses reversal once marker history is recorded.
