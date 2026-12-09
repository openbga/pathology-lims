---
date: 2026-12-09
type: added
impact: high
title: Stain and procedure catalog with revisions
---
A **Stains** tab under **Reference data** holds the stains and procedures the laboratory performs: routine stains, special stains, immunohistochemistry, in situ hybridization and other procedures, each with whether every run needs a control slide and a note for staff. One stain is the default for new blocks, normally the routine stain. The list filters by kind and status and searches by code or name. Every saved change of what a stain is becomes a numbered revision that never changes, shown on the stain's page with who saved it, when, why and its checksum, so slides and orders made later keep what they were made against. Stains are retired, not deleted, and every staff role can read the catalog; a Laboratory supervisor or an Administrator keeps it.

## Technical notes

Two migrations add the stain and its revisions to the `catalog` app. The database refuses a change or deletion of a revision, a revision that does not hold what its stain is when written, carries another checksum or skips a number, a change of what a stain is that commits without its revision, a change of a stain's code and the deletion of a stain; unapplying the migrations is refused while any stain, revision or its history exists. Revisions are JSON in the format `pl.stain-revision/1` with a SHA-256 of their canonical text. `setup_lab` loads no stains. The demonstration seed adds a catalog with hematoxylin and eosin as the default, unless the laboratory has marked a default stain of its own. A stain change waits for, and never deadlocks with, work that holds several stains in ascending id.
