---
date: 2026-12-26
type: added
impact: medium
title: Accession clinical cases with their specimens
area: Cases
link: cases:list
---
Accessioning staff can open a case of a clinical case type and record each specimen with its type, such as
serum or urine. Custody, container labels, requisition follow-up, corrections and cancellation work as for
other cases. Supervisors add the case type with the kind Clinical pathology. Ordering tests and recording
their results are not included yet, so a clinical case stays open until it is cancelled.

## Technical notes

Migration `catalog.0014_clinical_case_types` adds the kind, and `cases.0008_clinical_specimens` adds one
table and its database rules. They change no existing record. Reversing the first is refused while a case
type of that kind exists, and reversing the second while a clinical case exists. The part list of the assistant look-up `open_case` gains `specimen_type`, empty
outside clinical cases. No new dependency, setting, role or capability.
