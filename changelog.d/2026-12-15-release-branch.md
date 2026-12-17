---
date: 2026-12-15
type: changed
impact: medium
title: Use the release branch for installations
---
New clones open on the development branch. Use main for released versions.

## Technical notes

The Docker trial instructions and both deployment templates select main explicitly.
If your installer clones the repository without specifying a branch, add --branch main.
