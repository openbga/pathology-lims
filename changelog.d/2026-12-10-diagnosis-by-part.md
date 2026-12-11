---
date: 2026-12-10
type: added
impact: high
title: Draft the diagnosis by part
area: Worklist
link: signout:worklist
highlight: true
---
The case's pathologist drafts its diagnosis on the case's Pathologist page, beside the clinical history and each part's gross description, blocks and slides: one diagnosis for a part, or one covering several parts, with an optional microscopic description and comment. Drafts can be changed and removed until sign-out, and every save is kept in the case's draft history. Preview the report shows how the report would read from the drafts and which parts still need a diagnosis; nothing is signed or sent yet. Pathologists, pathologists' assistants and supervisors read drafts; other staff see that a diagnosis is being drafted.

## Technical notes

Run migrations before serving requests. Three tables are added to `signout`: diagnosis drafts, the parts each covers, and every revision of a draft. The database keeps a draft's case and author, lets its revision only grow, links a draft only to parts of its own case with one link in force per part, and refuses any change or deletion of a revision and any deletion of a draft or link. Unapplying the two migrations is refused while any draft exists. The demonstration shows a draft on the case its pathologist took once it is seeded from empty.
