---
date: 2026-12-18
type: added
impact: high
title: Let an allowed assistant reveal one detail of a case's patient
area: Assistant access
link: assistants:settings
---
An administrator can switch patient identity on for a registered assistant that already has case
work. A person who holds **Can view patient information** can then allow it, with case work, when
approving a connection, so the assistant can reveal one identifying detail of one case's patient
at a time: the name, other names, date of birth with the age today, address, phone or active
identifiers. Each detail sent appears in **Access review** as **Revealed patient information**,
**Read through assistant**. Removing the capability stops it at the next call; clearing the setting
ends the connections approved for it.

## Technical notes

Migration `assistants.0006_patient_identity` adds the patient identity setting to a registration
and whether a connection was approved for it, kept among the approved terms the database protects.
Every existing registration and connection starts without patient identity. No new setting or
dependency.
