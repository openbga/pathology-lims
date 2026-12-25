---
date: 2026-12-25
type: fixed
impact: medium
title: Easier pages for screen readers, keyboards and phones
---
Date fields announce their calendar, links beside other text are underlined, and links that sat too
close together have more room. The help panel of the account console is readable again. The project
publishes what it checked and the known problems.

## Technical notes

`docs/accessibility.md` lists the checks and the known problems. No migration, setting or runtime
dependency. The optional browser test group adds `axe-playwright-python`.
