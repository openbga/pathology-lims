---
date: 2026-12-21
type: added
impact: high
title: Ask another pathologist for a second review before sign-out
area: Worklist
link: signout:worklist
highlight: true
---
On a case's review page, the case's pathologist can select Ask for a second review to ask another
pathologist about one or more drafted parts, with a question. The request appears under Second
reviews asked of you on the reviewer's worklist, and the reviewer records one reply. The question
and the reply are kept with the draft revisions they were about. A reply is marked as given on an
earlier draft when the drafts change afterwards, and the pathologist can ask again. Before signing,
the case's pathologist resolves each request after its reply or withdraws it, with a note: an open
request holds the sign-out. Asking changes neither the assignment nor who may sign. Only staff who
read diagnosis drafts see the exchange, and it never reaches a report or the client portal.

## Technical notes

Migration `signout.0008_second_review` adds second review requests, their parts and draft
revisions, replies and closures. The database refuses any update or deletion of these rows. No new
setting, dependency, role or capability. The demonstration has one pathologist account, so its
Ask for a second review page says there is no other pathologist to ask.
