---
date: 2026-12-12
type: added
impact: high
title: Choose copy recipients and record report delivery
area: Cases
link: cases:list
---
Choose copy recipients, confirm immediate portal access and track each signed version’s print and fax deliveries.

## Technical notes

Stop older application and notice workers before applying jobs.0003 so only workers that check the original organization process queued notices. Run `python manage.py migrate`, then start the updated application and workers.

Reports migrations 0006 and 0007 add copy selections, withdrawals, signed destinations and manual delivery history. Jobs migration 0003 ties queued report notices to their original organization. Existing signed versions keep their original PDFs and ordering access. Older notices remain limited to the ordering organization. Keep the reports migrations once a copy has been selected and the jobs migration once any notice records its organization.
