---
date: 2026-12-18
type: added
impact: high
title: Let an allowed assistant read one case's clinical text
area: Assistant access
link: assistants:settings
---
An administrator can switch clinical text on for a registered assistant that already has case
work. A person can then allow clinical text, with case work, when approving a connection, so the
assistant can read one case's clinical history, clinical diagnosis and each part's site and gross
description. It is patient information, read one case at a time and never in a list. Each case
read appears in **Access review** as **Read through assistant**. Clearing the setting ends the
connections approved for it.

## Technical notes

Migration `assistants.0005_clinical_text` adds the clinical text setting to a registration and
whether a connection was approved for it, kept among the approved terms the database protects.
Every existing registration and connection starts without clinical text. No new setting or
dependency.
