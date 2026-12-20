---
date: 2026-12-20
type: added
impact: high
title: Loans and retrievals of blocks and slides
area: Archive
link: archive:loans
highlight: true
---
A new Loans and retrievals page, opened from Archive, lists each request to retrieve blocks or
slides of a case and the loan that answers it, with its status, case and dates. Histotechnologists,
laboratory supervisors and administrators record who asked, why and by when, then the borrower, the
written authorization and the return date. They scan blocks and slides of the signed-out case out
and back in, recording each item's condition. An item on loan stays filed in its box and shows On
loan there and on the case page; it is not filed again or lent twice until it is back. A loan is
overdue from the day after its return date while anything is out. The Histotechnologist's
dashboard counts open retrieval requests and overdue loans. A request is cancelled with a reason
until something is sent, and nothing is deleted.

## Technical notes

Migrations `archive.0003_loans` (the loan and loan item tables) and `archive.0004_loan_rules`
(triggers that keep loans and loan items from deletion and write the request, the loan's details,
the cancellation and each return once). The demonstration seed adds one retrieval request on a
demonstration case while the laboratory has no loan. No new setting, dependency or role.
