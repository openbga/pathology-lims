---
date: 2026-12-24
type: added
impact: high
title: Sign in through the laboratory's own single sign-on
area: Accounts and security
---
Staff can sign in with the laboratory's own sign-in service once the laboratory sets it up. Each
person links their own account first, from **Single sign-on** in the account menu, and then uses
**Sign in with** the service's name on the sign-in page. Nobody can link another person's account.
The service never creates an account or gives a role.

An account's authenticator app is still asked for, and signing a report still asks for the
password. A person can unlink their account at any time, and an administrator with full access to
the admin console can unlink it with a reason. Client portal accounts keep signing in with their
password.

## Technical notes

Off unless `OIDC_ISSUER`, `OIDC_CLIENT_ID` and `OIDC_CLIENT_SECRET` are all set; setting only some
stops start-up. The other settings, the redirect address to register and the time limits are under
Single sign-on in the operations guide. New dependencies: Authlib (with joserfc) and Requests (with
urllib3, idna, charset-normalizer and certifi). Migration `accounts.0010_single_sign_on` adds one
table with database rules and new sign-in choices, and changes no existing row. Reversing it is
refused once an account was ever linked. No new role or capability.
