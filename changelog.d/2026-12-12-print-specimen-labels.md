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

Sync the updated dependency lockfile and run migrations before serving requests. QR and Code 128 labels use the existing WeasyPrint system libraries. The labels migration cannot be unapplied after layouts or print history exist. Production layouts start unset. The demonstration seeds marked trial stock with names omitted.
