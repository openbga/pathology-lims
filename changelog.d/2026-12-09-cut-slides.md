---
date: 2026-12-09
type: added
impact: high
title: Cut slides and order stains on them
area: Microtomy
link: histology:microtomy
highlight: true
---
Histotechnologists and supervisors cut slides from the microtomy queue, one block or a whole case at a time, each slide numbered from its block (A1-1, A1-2) with its kind and its stain from the catalog, the default stain filled in. Touch preparations and smears made from a part are numbered from the part (A-1). Each slide keeps who cut it, when, and the catalog revision of its stain.

## Technical notes

Run migrations before serving requests. The new slide table refuses deleting a slide, changing its block, part, number, kind or stain, and a slide whose number is not the next of its block or part. A block with a slide can no longer be withdrawn.
