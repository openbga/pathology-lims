---
date: 2026-12-09
type: added
impact: high
title: Record stained slides and mark the case ready
area: Staining and checking
link: histology:staining
highlight: true
---
Histotechnologists and supervisors record slides stained and checked against their block on a case's Staining and checking page, several at a time or one slide by its label typed or scanned. A slide can be rejected with a reason and cut again from the same block in its place. A case becomes Ready for review by itself once every block has a slide and every stained slide is checked, and it leaves the histology queues. Pathologists, pathologists' assistants and supervisors can send a ready case back to histology with a reason; histology marks it ready again.

## Technical notes

Run migrations before serving requests. Slides gain who stained, checked and rejected them, and when; each step is kept once recorded, a rejected slide has no further step, and a slide cut again names the rejected slide it replaces. A new table records cases sent back to histology; it refuses deletion and keeps who sent a case back, when and why. Unapplying the two migrations is refused while any of these records exist. The demonstration shows the case ready for review once it is seeded from empty (the hosted demonstration's daily reset); seeding an existing demonstration again adds the staining of its first case only.
