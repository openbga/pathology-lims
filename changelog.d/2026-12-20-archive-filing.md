---
date: 2026-12-20
type: added
impact: high
title: Archive boxes and filing of signed-out blocks and slides
area: Archive
link: archive:boxes
highlight: true
---
A new Archive page lists the laboratory's archive boxes, each with the code on its label and its
room, cabinet and drawer. Histotechnologists, laboratory supervisors and administrators add boxes
and scan blocks and slides of signed-out cases into them; scanning an item into another box moves
it there, and moving a box, with a reason, moves everything filed in it. An item can be removed from
a box with a reason. Every staff role can find where a block or slide is filed by scanning its
label or a case number, and a new Archive panel on the case page lists each block and slide with its
box. Filings and moves are kept in each box's record.

## Technical notes

New app `archive`, with migrations `archive.0001_initial` (the box and filing tables) and
`archive.0002_database_rules` (triggers that keep boxes and filings from deletion, keep a box's code
fixed and write a filing's end once). The demonstration seed adds two empty boxes while the
laboratory has none. No new setting, dependency or role.
