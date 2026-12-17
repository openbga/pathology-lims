---
date: 2026-12-12
type: added
impact: high
title: Sign and correct send-out summaries
---
Pathologists can sign a local summary with the test and every performing laboratory’s name and address. Amendments preserve earlier signatures.

## Technical notes

Stop earlier report writers and run `python manage.py migrate` before signing summaries.
Migration `reports.0017` requires `referrals.0004`. It leaves earlier reports and PDFs intact
and refuses reversal once a signed summary or a saved correction exists.
