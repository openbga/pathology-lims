---
date: 2026-12-12
type: added
impact: high
title: Get an email when a report is ready
area: Client portal
link: portal:home
---
Eligible portal users and Results and reports contacts receive a case number and portal link. Portal users can turn notices off on Home.

## Technical notes

Run migrations before starting the updated web and scheduled jobs processes. Existing accounts start with report notices on. Earlier reports generate no notices. Reversal stops if report notices, saved preferences or their history exist.

Set PUBLIC_URL to the laboratory’s public HTTPS origin. A missing or invalid public origin leaves the notice for retry with InvalidPortalOrigin. Email stays off for demonstration cases and the sealed demo.

Successful delivery saves a keyed marker for the mailbox and report version. When rotating the Django secret key, keep the previous key in SECRET_KEY_FALLBACKS until pending report notices finish so retries can recognize earlier deliveries.
