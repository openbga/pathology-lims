---
date: 2026-12-17
type: added
impact: high
title: Connect an AI assistant to your account
area: Assistant access
link: assistants:settings
highlight: true
---
Administrators can let staff connect an AI assistant through the Model Context Protocol. Assistant
access starts off, with no role and no assistant allowed. On **Setup → Assistant access** an
administrator switches it on, chooses the staff roles that may connect, registers assistants by
client ID and return address or lists trusted metadata hosts, and sets how long a connection lasts,
how many days without use end it and how many calls it may make in a minute. Each change asks
again who is making it and takes a reason. A person approves a connection in the browser after
signing in and confirming it is them; the assistant then acts as that person and can ask only whom
it acts for. Nothing about a case or a patient reaches an assistant. People end their own
connections under **Assistant connections** in the account menu, administrators end any with a
reason, and **Access review → Assistants** lists every approval, refusal, renewal, ending and call
without its content. **Security settings** shows whether assistant access is on and who switched
it.

## Technical notes

New app `assistants` with migrations `assistants.0001_initial` and
`assistants.0002_protect_history` (triggers that keep the activity append-only, a connection's
approved terms fixed and a credential used once; unapplying is refused once a setting,
registration or event exists). New middleware `assistants.middleware.ProtocolBoundaryMiddleware`
before the session middleware. New addresses at the root: `/mcp`, `/oauth/authorize`,
`/oauth/token`, `/.well-known/oauth-protected-resource/mcp` and
`/.well-known/oauth-authorization-server`, all answering 404 until access is switched on.
Assistant access needs `PUBLIC_URL` set to the deployment's HTTPS origin. New setting
`ASSISTANT_DEMO_CLIENTS`: on a sealed public demonstration, the client IDs allowed to connect,
separated by commas (none by default). Proxies should keep query strings, headers and bodies of
these addresses out of their logs. No new dependency.
