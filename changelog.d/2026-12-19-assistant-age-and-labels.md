---
date: 2026-12-19
type: added
impact: medium
title: Let an allowed assistant reveal a case's clinical age at collection and a container label
area: Assistant access
link: assistants:settings
---
Where an assistant allows patient identity, a person who holds **Can view patient information** and
approves it for a connection also lets it reveal one case's clinical age at collection, as the case
froze it at accession, and one part's container label, by the case number and the part's letter,
as the case's page reveals them. A cancelled case's values are revealed too; a consultation case's
parts carry no container label. Each value sent appears in **Access review** as **Revealed patient
information**, **Read through assistant**, with a read of the case. A case with no age at
collection, or a part with no label, sends no value. Connections approved before this change do
not gain these look-ups: approve a new connection to use them.

## Technical notes

No migration, setting or dependency. The new look-ups are `read_collection_age` and
`read_container_label`.
