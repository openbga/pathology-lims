---
date: 2026-12-21
type: added
impact: high
title: Bill-to and coverage details on a case, and a Billing dashboard
area: Cases
link: dashboard
highlight: true
---
Billing staff and administrators can now record who a case is billed to (its client organization,
the patient, a payer or the laboratory's own option) and the coverage details from its
requisition: payer, member and group numbers, subscriber and their relationship to the patient,
effective dates, a secondary coverage and an authorization reference. Every field is optional.
Changing recorded details needs a reason, and each save is kept in the page's history. Member
numbers, subscriber details and the authorization reference are patient information: only staff
with Can view patient information see or change them, and opening them leaves an access record.
A new Bill-to and coverage panel on the case page tells every staff role whether details are
recorded. Billing's start page now counts Cases without a bill-to party, which opens the case list
with the new Bill-to party: None filter.

## Technical notes

New app `billing`, with migration `billing.0001_bill_to_and_coverage` (one table of details per
case). The demonstration seed records details on two demonstration cases. No new setting,
dependency, role or capability.
