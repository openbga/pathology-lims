---
date: 2026-12-12
type: added
impact: high
title: Track significant findings and calls
area: Cases
link: cases:list
---
Pathologists can flag separate findings. Staff can record who spoke, what was communicated and whether the recipient read it back.

## Technical notes

Run `python manage.py migrate` before using the call log. Reports migration 0012 adds
the case history and preserves every correction, void and retraction. It leaves
issued reports unchanged and refuses reversal once a call log entry or its audit event exists.
