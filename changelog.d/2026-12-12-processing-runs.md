---
date: 2026-12-12
type: added
impact: high
title: Record cassette processing runs
area: Processing runs
link: processing:runs
---
Review an expected cassette list, count matching scans, see missing and repeated cassettes, and record embedding separately.

## Technical notes

Apply the `stations.0003_processing` and `processing.0001_initial` migrations to add the Processing station and its append-only run and embedding records. Existing scans remain available.
