---
date: 2026-12-24
type: added
impact: high
title: Send signed reports to another system
area: Reports
link: outbound:messages
---
Administrators can add an export target, a folder that another system collects from. Each report signed
after that is written there as a data file. Outbound messages shows what was sent and what failed, and
resends a message with a reason. The Administrator's dashboard counts failed messages.

## Technical notes

Migrations `outbound.0001_initial` and `outbound.0002_database_rules` add two tables and their database
rules. They change no existing record, and reversing them is refused once a message is recorded. Nothing
is sent until an administrator adds a target. The new setting `OUTBOUND_ROOT` names the folder that holds
one folder for each target, for the web service and the scheduled jobs alike. The new scheduled job
`send_outbound` writes the files, in the `pl.report-data/1` format. They hold patient information:
protect the folder like the database. The operations guide says how to set it up. No new dependency, role
or capability.
