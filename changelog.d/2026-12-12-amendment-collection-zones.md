---
date: 2026-12-12
type: fixed
impact: low
title: Correct collection times in amended reports
---
Pathologists can save and sign collection time corrections when PostgreSQL lacks a time zone alias such as CET.

## Technical notes

Run `reports.0012_named_collection_time` with the usual migrations. PostgreSQL uses its own
zone file first. For a missing alias, it uses the IANA link recorded from the installed
`tzdata` package at migration time. Existing drafts and signed reports keep their original
zone and instant.
