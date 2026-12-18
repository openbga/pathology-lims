---
date: 2026-12-17
type: added
impact: medium
title: Let an assistant list the laboratory's set-up
area: Assistant access
link: assistants:settings
---
A newly approved assistant connection can list case types, procedures, fixatives, priorities, stains
and client organizations, each row with its page address. **Assistant access** shows every field
each look-up returns. No case or patient information leaves.

## Technical notes

Migration `assistants.0003_lookup_records` adds the rows returned and the classes of the fields
sent to each assistant activity entry; unapplying it is refused once a look-up is recorded.
Connections approved earlier keep only `whoami`. No new setting or dependency.
