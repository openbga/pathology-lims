---
date: 2026-12-12
type: added
impact: high
title: Print container, cassette and slide labels
area: Label layouts
link: labels:layout-list
---
Set the label stock for each type, open PDFs from Grossing or Microtomy and record the reason for each reprint.

## Technical notes

Sync dependencies and run migrations before serving requests. The labels migration cannot be unapplied after layouts or print history exist. The demonstration seeds trial stock for each label type. Production layouts start unset.
