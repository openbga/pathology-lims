---
date: 2026-12-10
type: added
impact: high
title: Assign cases to pathologists and work from a worklist
area: Worklist
link: signout:worklist
highlight: true
---
Laboratory supervisors and pathologists' assistants assign a case to a pathologist from the case's Pathologist page, and reassign it with a reason. Pathologists take a case from Unassigned cases, or take over a colleague's case with a reason. Each pathologist's Worklist shows the cases ready for review first, then those still in histology, by priority and receipt, with the case type, client, parts and days since receipt. Unassigned cases lists the open cases with no pathologist, and those whose pathologist's account is inactive or no longer holds the Pathologist role. Every assignment is kept in the case's assignment history with who, by whom, when and why. Holders of Can view patient information reveal a patient's name one row at a time.

## Technical notes

Run migrations before serving requests. A new app, `signout`, adds one table of assignments: each row names the case, the pathologist, who assigned it and when, and from the second on the assignment it replaces and the reason. The database refuses any change or deletion of an assignment and keeps each case's assignments as one chain. Unapplying the two migrations is refused while any assignment exists. Cases are assigned only to accounts that hold the Pathologist role group themselves; the Administrator role assigns but is not assigned. The demonstration shows the worklists once it is seeded from empty (the hosted demonstration's daily reset).
