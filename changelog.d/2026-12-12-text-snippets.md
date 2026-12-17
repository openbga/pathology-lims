---
date: 2026-12-12
type: added
impact: medium
title: Insert reusable text in narrative fields
---
Type a short code to insert text in a gross description, diagnosis, microscopic description or
comment. Pathologists can keep personal snippets, and supervisors and administrators can maintain
shared snippets, including wording for a specific grossing procedure. Editing or retiring a
snippet preserves its history and leaves the wording already saved in a case intact.

## Technical notes

Apply the database migrations to create the snippet and revision tables and their PostgreSQL
history rules. Reverse those migrations only while the database has no snippets or snippet
history. The demonstration seed adds invented examples to sealed demonstration databases.
