---
date: 2026-12-19
type: added
impact: medium
title: Let an allowed assistant read one signed report version's text
area: Assistant access
link: assistants:settings
---
Where an assistant allows both clinical text and patient identity, a person who holds **Can view
patient information** and approves both for a connection also lets it read one signed report
version at a time, by its number: who signed it and when, each diagnosis with its microscopic
description and comment, the clinical history and gross descriptions as signed, and an addendum's
or amendment's own text. It never sends the patient's names, identifier or age, and it names the
sections of the version it does not send. Each version read appears in **Access review** as
**Revealed patient information**, **Read through assistant**. Connections approved before this
change do not gain it: approve a new connection to use it.

## Technical notes

No migration, setting or dependency. The new look-up is `read_report_version`.
