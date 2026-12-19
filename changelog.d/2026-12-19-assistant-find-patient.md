---
date: 2026-12-19
type: added
impact: medium
title: Let an allowed assistant find one patient by number or identifier
area: Assistant access
link: assistants:settings
---
Where an assistant allows patient identity, a person who holds **Can view patient information** and
approves it for a connection also lets it find one patient by patient number or by the exact value
of an identifier, optionally of one scheme, never by name. It answers with the patient number, sex,
age range, whether the patient is active and which identifier schemes matched. A value that is a
patient's number finds that patient by number; naming a scheme searches identifiers only. When
more than one patient holds the identifier it sends no patient and records nothing. Each patient found appears
in **Access review** as **Opened the record** or **Found by an identifier**, **Read through
assistant**. Connections approved before this change do not gain it: approve a new connection to
use it.

## Technical notes

No migration, setting or dependency. The new look-up is `find_patient`.
