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

Apply migrations before running the updated web and scheduled jobs processes. Update both before starting report notice delivery. Older web processes sign reports without queuing these notices, and older scheduled jobs cannot deliver them. Earlier signatures stay as issued and generate no notices. Existing accounts start with report notices on. Reversal stops if report notices, saved preferences or their history exist.

Set PUBLIC_URL to the laboratory's public HTTPS origin. If the mailer cannot use a public HTTPS origin, the notice fails with InvalidPortalOrigin and can be retried. Email stays off for demonstration cases and the sealed demo.

Let pending report notices finish before rotating SECRET_KEY on a standard installation. Deployments with custom Django settings can keep the previous key in SECRET_KEY_FALLBACKS until those notices finish so retries can recognize earlier delivery to the same mailbox. The standard environment configuration does not expose that setting.
