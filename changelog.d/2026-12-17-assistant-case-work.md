---
date: 2026-12-17
type: added
impact: high
title: Let an allowed assistant find and open cases
area: Assistant access
link: assistants:settings
---
An administrator can record the laboratory's agreement for a registered assistant and switch case
work on for it. A person can then allow case work when approving a connection, so the assistant can
find cases and open one with its parts, blocks, slides, assigned pathologist and report versions.
Case work is patient information: it shows the patient number, sex and age range, never a name,
identifier or narrative. Each case opened appears in **Access review** as **Read through
assistant**.

## Technical notes

Migration `assistants.0004_case_work` adds the agreement statement and the case-work setting to a
registration and whether a connection was approved for it, kept among the approved terms the
database protects. Migration `core.0015_assistant_reads` marks an access record with the assistant
connection it was made through. Every existing registration and connection starts without case
work. No new setting or dependency.
