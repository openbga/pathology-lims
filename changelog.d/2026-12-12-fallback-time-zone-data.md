---
date: 2026-12-12
type: fixed
impact: low
title: Provide fallback time zone data
---
Deployments with incomplete system time zone data can load missing named zones such as EET.

## Technical notes

Python uses the system time zone database first and falls back to the installed `tzdata` package
when a zone is missing.
