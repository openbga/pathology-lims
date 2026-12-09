---
date: 2026-12-09
type: added
impact: high
title: Accession cases with their specimen parts
area: Cases
link: cases:list
highlight: true
---
Accession specimens under one case number, identify each part by letter and find the requisition by case number or submitter’s reference.

## Technical notes

Run migrations before serving requests. The new cases tables preserve issued case numbers and part identifiers. Once a case uses a case type, its prefix is fixed. A collection date before the recorded birth date still allows accession. The case retains the clinical age when it can be calculated. Every reader sees the collection-year age range. Staff with Can view patient information can reveal the stored clinical age on the case. The reveal follows the laboratory’s confirmation rule and records access against the patient.

The accession service returns the issued case identifier. Apps that update a case or its parts can lock them and read their ids, part letters, revisions and case status.
