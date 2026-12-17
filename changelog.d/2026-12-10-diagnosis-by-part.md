---
date: 2026-12-10
type: added
impact: high
title: Draft the diagnosis by part
area: Worklist
link: signout:worklist
highlight: true
---
The case's pathologist drafts its diagnosis from the case's Pathologist page, in a form beside the clinical history and each part's site and side, gross description, blocks and slides: one diagnosis for a part, or one covering several parts, with an optional microscopic description and comment. Drafts can be changed, and removed after a confirmation, until sign-out; every save is kept in the case's draft history with all three texts. Preview the report shows how the report would read from the drafts, each part with its own source and gross description, and which parts still need a diagnosis; nothing is signed or sent yet. Pathologists, pathologists' assistants and supervisors read drafts; other staff see that a diagnosis is being drafted. A save refused because the draft or the case changed meanwhile keeps what was typed.

## Technical notes

Run migrations before serving requests. Three tables are added to `signout`: diagnosis drafts, the parts each covers, and every revision of a draft. The database keeps a draft's case and author, links a draft only to parts of its own case with one link in force per part, and refuses any change or deletion of a revision and any deletion of a draft or link. At commit it also checks that every change of a draft is saved with the revision of its next number, holding the draft's texts, author, time, removal and the parts it covers, that the first revision is the draft's creation, and that part links change only with their draft's changes, which they name by revision number; these checks refuse writes at an isolation stricter than READ COMMITTED, and the drafting pages show such a refusal as an ordinary message. A change takes one time from the database's clock; times never go backwards and may be equal, and the case's draft history is in the order the saves were made. Unapplying the three migrations is refused while any draft exists. The demonstration shows a draft on the case its pathologist took once it is seeded from empty.
