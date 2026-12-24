---
date: 2026-12-24
type: added
impact: medium
title: Download a signed report as data
area: Reports
link: reports:section_codes
---
Download any signed report version as a JSON file that another system can read. Staff find it on the
version's page and clients on the case page in the portal. It holds what the PDF prints.

## Technical notes

The format is `pl.report-data/1`, described in the report data guide. The file is built from the
signed content when it is downloaded, for the people who can download the PDF, and each download is an
access record. Laboratory supervisors and Administrators can set a code for each section under Setup,
Report section codes. A report keeps the codes in force when it was signed, and no codes ship with the
software. Migration `reports.0027_section_codes` adds one table and its database rules. It changes no
signed report, and reversing it is refused once codes are recorded. No new setting, dependency, role
or capability.
