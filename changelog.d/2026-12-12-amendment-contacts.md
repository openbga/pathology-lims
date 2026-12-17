---
date: 2026-12-12
type: added
impact: high
title: Track unsigned amendments and who was told
area: Amended reports
link: reports:amended_reports
---
Pathologists can resume their own unsigned amendments from Worklist. Accessioning staff can find amendments awaiting client contact and record who told whom, how and when.

## Technical notes

Run `python manage.py migrate` before starting the updated application. Reports migration 0011 adds the contact history and protects it against changes and deletion. Once an entry or its audit history exists, the migration cannot be reversed. Earlier signed amendments start with no recorded contact. An email notice, download or delivery never supplies a contact record.
