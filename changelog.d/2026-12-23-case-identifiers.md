---
date: 2026-12-23
type: added
impact: medium
title: Record the numbers other systems give a case
area: Cases
link: cases:list
---
Record an order number, encounter number or other identifier on a case, exactly as the other system
writes it. A wrong one is removed with a reason that stays in the case's identifier history.

## Technical notes

An administrator first adds the other system under Setup > External systems, and a laboratory
supervisor adds an identifier scheme used for cases. Accessioning and client services, laboratory
supervisors and administrators then use Other system identifiers on the case. Every staff role that
can open the case can read them, so a number that names the patient, such as a medical record or
patient account number, belongs on the patient instead. The case search does not find them.
Migrations `clients.0008_case_identifier_schemes`, `external_systems.0003_case_identifiers` and
`external_systems.0004_case_identifier_rules` add the scheme use, one table and its database rules.
They change no existing record, and reversing them is refused once a case scheme or identifier is
recorded. No new setting, dependency, role or capability.
