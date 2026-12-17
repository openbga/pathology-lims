# Assistant access

A laboratory can let staff connect an AI assistant to OpenBGA Pathology LIMS through the Model
Context Protocol (MCP). The assistant acts as the person who approved the connection and as nobody
else. In this release it can ask one thing: whom it acts for. Nothing about a case or a patient
reaches an assistant, and the application calls no AI model itself. Case look-ups are planned
([roadmap](roadmap.md#assistant-access-mcp-part-2-case-look-ups)).

This is the [roadmap](roadmap.md) item "Assistant access (MCP), part 1: connections", ported from
OpenBGA Lab Ops.

## Set up the deployment

1. Apply the migrations as part of the usual deployment. Set `PUBLIC_URL` to the public HTTPS
   origin, for example `https://lab.example`, with no path, query or fragment. The application
   uses it as the OAuth issuer and appends `/mcp` for the server address. Assistant access needs
   this setting even where the host supplies a public address for email links.
2. Serve the application at that origin and route these addresses from its root. With a TLS
   proxy, have it set `X-Forwarded-Proto: https` and overwrite any value the visitor sent. The
   protocol and token addresses accept an `Origin` header only when it equals the configured
   origin; a client that sends none is accepted.
3. Use `DEBUG=false` in production. Configure each proxy, platform access log and monitoring
   service to leave out query strings, headers and bodies on the OAuth and MCP addresses. The
   application logs only the route and the request ID.

Assistant access starts off. While it is off, or `PUBLIC_URL` is not an HTTPS origin, the
protocol, OAuth and discovery addresses answer as not found. On the sealed public demonstration
the operator must also name the allowed client IDs in `ASSISTANT_DEMO_CLIENTS`, separated by
commas; empty allows none.

## Choose who and what to allow

In **Setup → Assistant access**, open **Edit assistant access**. Select the staff roles that may
connect (none at the start; a person must hold a selected role directly, and the Administrator
role alone does not stand in for another role) and switch access on. Each change asks you to
confirm it is you and takes a reason. **Security settings** shows whether access is on and who
switched it last.

| Way to allow an assistant | What the administrator supplies |
| --- | --- |
| **Add assistant** | A display name, the exact public client ID and at least one exact return address. A registration takes the place of a metadata document for that ID, even while inactive. The ID is fixed once saved. |
| **Metadata hosts** | One exact public host name per line. The client ID must then be an HTTPS address with a document path on a listed host, port 443, no query or fragment. The document is fetched when a person whose account may connect opens the request or decides on it, over HTTPS, from public addresses only, without redirects, within 64 KiB and five seconds. It must name the same client ID and a public client using the authorization-code flow. |

Return addresses use HTTPS with a host name. A program on the person's own computer may use
`http://127.0.0.1` or `http://[::1]` with a fixed port; the approval page then warns
**Return to this computer**.

| Limit | How it works |
| --- | --- |
| Longest life | 30 days from approval at the start, 1 to 90. A later increase never extends an earlier approval. |
| Days without use | 7 at the start, 1 to 30, counted from the last call (or the approval). Renewing tokens alone does not count. |
| Calls per minute | 60 for each connection at the start. A call over the limit gets HTTP 429 with `Retry-After: 60`. |

A change never revives a connection. Switching access off ends every connection. Removing a role
ends the connections of people who no longer hold an allowed role; removing a host, renaming or
deactivating an assistant, or removing a return address ends the connections it affects;
shortening a limit ends those already past it.

## Approve and end connections

The person enters the server address shown on **Assistant access** in their assistant. In the
browser they sign in as always, with the second factor their account needs, check the assistant's
name, client ID and return host, confirm it is them and select **Approve connection**, or
**Decline**. The approval page lasts ten minutes.

Every call checks the account as it stands: a deactivated account, one that no longer holds an
allowed role, one whose password is marked as compromised or one missing a second factor its rule
requires gets no answer. A connection ends for good, as the account's sessions do, when the account
is deactivated, given a new password or has its password marked as compromised after the approval,
even if it is made active again or the mark is lifted. A password hash the application upgrades
at sign-in (after an upgrade that strengthens password hashing) also ends it, as it ends the
account's other sessions; the person then approves a new connection. The application's session
cookies are never accepted at the machine addresses. **Assistant connections** in the account menu
lists a person's connections and ends any of them; **All assistant connections** lets an
administrator end one with a reason. Signing out of the browser does not end a connection.

## Protocol and records

| Address | Purpose |
| --- | --- |
| `POST /mcp` | One UTF-8 JSON-RPC message, with a bearer access token. |
| `GET /.well-known/oauth-protected-resource/mcp` | The resource, the issuer and the `mcp:read` scope (RFC 9728). An unauthorized call gets a 401 pointing here. |
| `GET /.well-known/oauth-authorization-server` | The issuer, endpoints, grants, `S256` and client metadata document support (RFC 8414). |
| `GET`, `POST /oauth/authorize` | Sign-in and approval. The answer returns to the exact registered address with the issuer (RFC 9207) and any state. |
| `POST /oauth/token` | Authorization code with PKCE `S256`, and refresh. Both need the exact resource (RFC 8707). |

Credentials are kept only as SHA-256 digests. A code is good once, for five minutes. An access
token lasts at most 15 minutes and never past the connection's end. Each renewal replaces the
refresh token; presenting a replaced refresh token or a used code again ends the connection and
every token it issued. There is no registration of
clients by the clients themselves, no client secret and no revocation address.

The server speaks revision 2026-07-28 with one JSON answer to each request, no session and no
stream: clients send `MCP-Protocol-Version`, `Mcp-Method` and, for a tool call, `Mcp-Name`, which
must match the body. Clients of revisions 2025-11-25, 2025-06-18 and 2025-03-26 may open with
`initialize`. The one tool is `whoami` (**See whose account this is**): the person's name and the
roles they hold, the laboratory's name and the look-ups the connection may use (none in this
release).

**Access review → Assistants** lists, append-only, each approval, refusal, token exchange,
renewal, ending and call, with the time, the request ID, the outcome and, where known, the
account, the assistant and the connection. A request that names no known connection or account,
such as one without a valid token, leaves only its line in the access log. It never holds a request's or an answer's content, a
credential, a case or a patient. See the [safeguards](safeguards.md).
