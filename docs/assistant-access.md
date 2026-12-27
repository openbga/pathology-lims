# Assistant access

A laboratory can let staff connect an AI assistant to OpenBGA Pathology LIMS through the Model
Context Protocol (MCP). The assistant acts as the person who approved the connection and as nobody
else. It can ask whom it acts for and read the laboratory's set-up: case types, procedures,
fixatives, priorities, stains and client organizations. Where the laboratory switches
[case work](#case-work) on for one registered assistant and a person approves it for their
connection, the assistant can also find cases, open one, and read the grossing queue, the
microtomy queue and the person's own worklist. Where the laboratory also switches
[clinical text](#clinical-text) on and the person approves it too, the assistant can read one
case's clinical history, clinical diagnosis, part sites and gross descriptions. Where the
laboratory switches [patient identity](#patient-identity) on and a person who holds **Can view
patient information** approves it, the assistant can find one patient by patient number or an
identifier's exact value and reveal one identifying detail of one case's patient at a time,
including a case's clinical age at collection and a part's container label. With both clinical text and patient identity approved, it can read the
[signed text](#signed-text) of one report version at a time. Case work, clinical text and patient
identity are patient information. The application calls no AI model itself.

This covers the [roadmap](roadmap.md) items "Assistant access (MCP), part 1: connections" and
part 2, the laboratory set-up and case work, ported from OpenBGA Lab Ops, and the clinical text,
patient identity, finding a patient, the clinical age at collection, container labels and signed
text from part 3.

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

A registered assistant also has a **Patient information** section: an **Agreement statement**,
**Allow case work**, **Allow clinical text** and **Allow patient identity**, all empty or off at
the start (see [Case work](#case-work), [Clinical text](#clinical-text) and
[Patient identity](#patient-identity)). An assistant named by a metadata document never gets any of
them.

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
shortening a limit ends those already past it. Clearing **Allow case work**, or changing or
clearing the agreement statement, ends the connections approved for case work through that
assistant. Clearing **Allow clinical text** or **Allow patient identity** ends those approved for
it.

## Approve and end connections

The person enters the server address shown on **Assistant access** in their assistant. In the
browser they sign in as always, with the second factor their account needs, check the assistant's
name, client ID and return host, confirm it is them and select **Approve connection**, or
**Decline**. Where the assistant allows case work, the page says it is patient information and
offers **Also allow case work for this connection**, clear at the start; approving without it
connects without case work. Where the assistant also allows clinical text, the page offers **Also
allow clinical text for this connection**, clear at the start, which needs case work: checking it
alone keeps the page open with a message. **Also allow patient identity for this connection** works
the same way, and appears only where the assistant allows patient identity and the person holds
**Can view patient information**. A person who approves both clinical text and patient identity
also gets the [signed text](#signed-text) look-up, which the page lists under them. The approval
page lasts ten minutes.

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
`initialize`.

## Look-ups

Each look-up has fixed wording, a described input and a described answer, and is read-only. The
wording and the server's answers never contain instructions taken from a record.

| Tool | What it returns |
| --- | --- |
| `whoami` (**See whose account this is**) | The person's name and the roles they hold, the laboratory's name and the look-ups the connection may use. |
| `list_case_types` | Code, name, kind of work, case number prefix, whether active, page address. By name. |
| `list_procedures`, `list_fixatives` | Code, name, whether active, page address. By name. |
| `list_priorities` | Code, name, whether it is the default for a new case, whether active, page address. In the laboratory's order. |
| `list_stains` | Code, name, kind, whether a run needs a control slide, whether it is the default for a new block, whether active, page address. By name. |
| `list_client_organizations` | Name, account code, whether active, page address. By name. |

A set-up list returns active records unless the assistant sends `include_retired: true`. A list comes in pages
of at most 50 rows: `limit` (1 to 50, 50 when left out) and `offset`, with `next_offset` for the
next page or null on the last. Offsets count rows as the list stands at each call, so a record
added or retired between pages can shift a row onto the next page or back. Every staff role reads
these records in the application, so every person who may connect can use them; the call still
checks the account's role. A stain's note and marker details, and a client's contacts, addresses
and internal notes, are not returned.

Every field a look-up can return is declared with a class, **Your account**, **Laboratory
set-up**, **Case work (patient information)**, **Clinical text (patient information)** or
**Patient identity (patient information)**. A field with no class is never returned: the
server refuses to build such an answer, and a test fails the build first. **Assistant access**
lists every look-up with its fields and their classes from the same declarations, and says whether
case work, clinical text, patient identity and signed text are on and for which assistants. A connection keeps
the look-ups it was approved for: one
approved before the set-up look-ups existed can still ask only `whoami`, and the person approves a
new connection to use them.

## Case work

Case work is patient information: a case number with its dates points to one patient's record
whether or not a name is sent. It starts off and reaches an assistant only when all of these hold
at the moment of the call:

1. An administrator opened the registered assistant under **Setup → Assistant access**, recorded
   in **Agreement statement** that the laboratory has a written agreement covering patient
   information sent to the service behind it, and selected **Allow case work**, with a reason. The
   application keeps the statement with who recorded it and when, and judges nothing: whether an
   agreement is needed, and whether this one covers the use, is the laboratory's decision. Case
   work needs the assistant to be active: clearing **Active** switches it off.
2. The person selected **Also allow case work for this connection** when approving it, after
   confirming it is them.
3. The assistant still allows case work. Each call checks it again, so clearing the setting or
   changing the statement stops case work at the next call, and also ends those connections.

| Tool | What it returns |
| --- | --- |
| `find_cases` | Cases by exact case number, the submitter's exact reference, case type code, stage (or `open`, every stage before sign-out), priority code, assignment (`to_me`, or `to_nobody`, which leaves out clinical cases) and the days received (`received_from`, `received_to`, YYYY-MM-DD in the laboratory's time zone). Each row: case number, whether a demonstration record, case type, stage, priority, when received, collection date, patient number, sex, age range at collection, assigned pathologist and page address. Newest received first, in pages of at most 50. |
| `open_case` | One case by its number: the same details, its parts by letter, procedure and fixative (the specimen type on a clinical case), its blocks (whether withdrawn), its slides with their kind, stain and state, and its report versions with their kind, signing time, whether latest, what replaced them and page address. A cancelled case comes with its details and parts only: its blocks, slides and report versions are not read, as in the application. A case with more than 500 of any of these answers that it is too large; open it in the application. |
| `grossing_queue` | The **Grossing** queue: open cases with a part still to gross, by priority and then oldest received first, optionally by case type code and priority code. Each row: case number, whether a demonstration record, case type, priority, when received, the number of parts to gross, whether a requisition hold stops the case, and the address of the case's grossing page. |
| `microtomy_queue` | The **Microtomy** queue: blocks of open cases needing new slides (no slide yet, or a block received from outside without a slide for review) or a rejected slide cut again, by the case's priority, then oldest received first, then part and block, optionally by priority code and `waiting` (`first_slides` for new slides, or `cutting_again`). Each row: case number, whether a demonstration record, priority, when received, the block, its part, whether a slide is to be cut again, and the address of the case's slides page. |
| `read_worklist` | The person's own **Worklist**: open cases assigned to them now, ready for review first, then waiting for further work, then still in histology, each by priority and then oldest received first, optionally by `group` (`ready`, `further_work` or `histology`). Each row: case number, whether a demonstration record, case type, group, stage, priority, when received, patient number, sex, age range at collection and the address of the case's review page. |

Every staff role reads every case in the application, a cancelled one too, so every person who may
connect can use case work; a case number that names no case answers **No case has this number**.
The queues and the worklist list what their pages list, in the order the pages start in, and leave
out cancelled and signed-out cases as the pages do. The grossing and microtomy queues return no
patient number, sex or age, because their pages show none. Only an account that holds the
Pathologist role itself has a worklist: `read_worklist` is offered at approval and listed only to
such an account, and it reads only that person's own cases. A supervisor or pathologists'
assistant who chooses whose worklist to see does so in the application. If the person loses the
role, the look-up leaves the connection's list at the next call.
The patient appears as the pages show it to every reader: the patient number, sex and the age as a
range. No name, patient identifier (such as a record number from another system), date of birth,
clinical age or container label is returned, and these look-ups search by none of them. Some of it
is [patient identity](#patient-identity), revealed one detail at a time behind its own setting,
where a patient can also be found by an identifier's exact value. These
look-ups return no
narrative either: clinical history and diagnosis, a part's site, a block's note, a reason, the
diagnosis and the report's text. Some of it is [clinical text](#clinical-text), read one case at a
time behind its own setting. Nothing is changed through an assistant.

Each case opened is an access record for the person, as a staff read, marked with the assistant it
was sent to: **Access review** shows it as **Read through assistant** and the assistant's name. It
is written with the call, so a failed answer leaves none. A list, even one found by case number, is not
recorded as a read of each case: its entry under **Access review → Assistants** keeps the number
of rows and the class.

## Clinical text

Clinical text is the narrative of one case. It is a further setting on top of case work, off at the
start, and reaches an assistant only when all of these hold at the moment of the call:

1. The registered assistant allows case work (above), and an administrator also selected **Allow
   clinical text** for it, with a reason. Without case work it stays off: clearing **Allow case
   work** or **Active** clears it too.
2. The person selected both **Also allow case work for this connection** and **Also allow clinical
   text for this connection** when approving it.
3. The assistant still allows clinical text. Each call checks it again, so clearing the setting
   stops clinical text at the next call, and also ends those connections. Connections approved
   for case work alone go on.

| Tool | What it returns |
| --- | --- |
| `read_case_text` | One case by its number: the clinical history and clinical diagnosis from the requisition, and each part by letter with its site and gross description (null for a part not grossed). A cancelled case comes without gross descriptions, as its grossing page no longer opens. A case with more than 500 parts answers that it is too large. |

It returns what the case's page and its grossing page show every staff role, one case at a time and
never in a list. It returns no name or identifier, but narrative can contain anything a person
typed, so the laboratory decides whether its agreement covers it. Each case read is an access
record for the person, as for `open_case`: **Access review** shows it as **Read through
assistant**, and the call's entry keeps the classes **Case work** and **Clinical text**. The signed
diagnosis and the text of a report version are not returned here: a report version names the
patient, so they come only as [signed text](#signed-text).

## Patient identity

Patient identity is a patient's identifying details. It is a further setting on top of case work,
off at the start, and reaches an assistant only when all of these hold at the moment of the call:

1. The registered assistant allows case work (above), and an administrator also selected **Allow
   patient identity** for it, with a reason. Without case work it stays off: clearing **Allow case
   work** or **Active** clears it too.
2. The person holds **Can view patient information**, within the grant's end date, and selected
   both **Also allow case work for this connection** and **Also allow patient identity for this
   connection** when approving it. The page offers patient identity only to a holder.
3. The assistant still allows patient identity and the person still holds the capability. Each call
   checks both again: clearing the setting stops it at the next call and ends those connections;
   removing the capability, or its end date passing, stops it at the next call. Case work goes on.

| Tool | What it returns |
| --- | --- |
| `find_patient` | One patient by `value`, a patient number (PT-000123) or the whole value of one of the patient's active identifiers, compared as **Find a patient** compares them (spaces, hyphens and letter case do not matter; part of a value finds nothing), optionally only identifiers of one `scheme`, by its code or name, which then matches no patient number; without one, a value that is a patient's number finds that patient by number alone. A blank scheme is any scheme. Never by name. The patient number, whether a demonstration record, sex, age range, whether active, whether the patient number matched, the names of the identifier schemes whose value matched, and the address of the patient's page. When more than one patient holds an identifier with the value it answers so, sends no patient and records nothing: name the scheme, or use **Find a patient** in the application. |
| `read_case_patient` | One detail, asked for by name, of the patient of one case by its number: `name`, `other_names`, `birth_date` (with the age today), `address`, `phone`, or `identifiers` (each active identifier with its scheme, issuer and value). The detail's lines come as the patient's page shows them when revealed, with the case number, the patient number and the address of the patient's page. |
| `read_collection_age` | The clinical age at collection of one case by its number, as the case froze it at accession and its page shows it when revealed: years from two years on, months or days below that, marked estimated when the date of birth was, or the page's **Clinical age unavailable** when the date of birth is after the collection day. With the case number, whether a demonstration record, the patient number and the address of the case's page. Nothing when the case has no age at collection. |
| `read_container_label` | The container label of one part, by the case number and the part's letter, as the case's page shows it when revealed. With the case number, whether a demonstration record, the patient number, the part's letter and the address of the case's page. Nothing when no label was recorded. A consultation case's parts carry no container label, as on its page: the look-up says so. |

`find_patient` answers with what the patient's page shows every staff role, and the schemes that
matched, never an identifier's value or issuer, nor the patient's cases. Each match is recorded
before the answer is built, for the person and marked with the assistant: a match by patient number
as a read of the patient, as its page records one, and a match by identifier as **Found by an
identifier**, as **Find a patient** records one. The call's entry keeps the class **Case work**,
and **Patient identity** when an identifier matched, never the value searched for.

Each `read_case_patient` call is a reveal on the patient page's terms: one detail of one patient,
never a list. The
confirmation the laboratory may ask before the first reveal of a session (**Security settings**) is
the one the person gave when approving the connection. Emergency access never applies through an
assistant. Each value sent is recorded before the answer is built: a reveal of the patient, or of
each identifier, and a read of the case, all for the person and marked with the assistant.
**Access review** shows each as **Revealed patient information** or a read, **Read through
assistant**, on the person's and the patient's pages beside what the application showed them; the
call's entry keeps the classes **Case work** and **Patient identity**, never a value.

`read_collection_age` and `read_container_label` are reveals on the case page's terms: one value of
one case to a call, a cancelled case's too, where the person may open the case. The age sent is
recorded as a reveal of the patient and a label as a reveal of the part, as the case's page records
them, each with a read of the case, for the person and marked with the assistant; an unavailable age
is recorded as the page records it. A case with no age at collection, or a part with no label, sends
no value and records only the read of the case.

A patient cannot be found by name, and no look-up answers for several patients at once. A
connection approved before a look-up existed never gains it: the person approves a new one.

## Signed text

Signed text is the narrative of one signed report version. It comes with approving both clinical
text and patient identity, as a report version names the patient, and reaches an assistant only
when all of these hold at the moment of the call:

1. The registered assistant allows case work, clinical text and patient identity (above).
2. The person holds **Can view patient information**, within the grant's end date, as the version's
   page asks before it shows the content, and selected **Also allow case work**, **Also allow
   clinical text** and **Also allow patient identity for this connection** when approving it. A
   connection approved before signed text existed never gains it: the person approves a new one.
3. The assistant still allows clinical text and patient identity and the person still holds the
   capability. Each call checks them again, so clearing either setting, removing the capability or
   its end date passing stops signed text at the next call.

| Tool | What it returns |
| --- | --- |
| `read_report_version` | One signed report version by its number, as `open_case` lists it (S26-000123-R1): its kind, who signed it and when, whether it is the latest and what replaced it; who signed the findings it carries and when (for an addendum, the version it supplements, as the page's original or amended report signature shows); each diagnosis with the parts it covers, its microscopic description and comment; the clinical history and each part's gross description as signed; an addendum's text and further-work results with its signer and time; an amendment's category, reason and changed fields; and the address of the version's page. It leaves out the report's header facts, among them any remote site it was reviewed at. `not_sent` names the narrative sections of the version it does not send: **Consultation on outside material**, **Send-out summary details**, **Marker results**, **Intraoperative consultations**, **Cytology preparations**, **Gynecologic screening**, **Clinical results**, **Call log**, and **Specimen condition and disposition**. |

It reads the version as its page reads it for a holder of the capability, one version at a time
and never in a list, and refuses a version whose stored content no longer matches its checksum. It
never returns the patient's names, identifier or age from the report (use `read_case_patient`), nor
the report's header facts, the client, clinician, collection and receipt, which `open_case` and the
version's page show.
Emergency access never applies, as it never opens a version's content. The confirmation before the
first reveal of a session is the one given at approval. Each version read is recorded before the
answer is built as the page records it, a read of the version and a reveal of its content, for the
person and marked with the assistant: **Access review** shows them as **Read through assistant**,
and the call's entry keeps the classes **Case work** and **Clinical text**, never a value. The
report's PDF is not sent.

## History of assistant activity

**Access review → Assistants** lists, append-only, each approval, refusal, token exchange,
renewal, ending and call, with the time, the request ID, the outcome and, where known, the
account, the assistant and the connection. An approval for case work, clinical text or patient
identity keeps those classes; signed text comes with the last two. A look-up's entry
names it and, for a list, the number of rows returned, and keeps the classes of the fields it sent;
never its arguments or its answer. A request that names no known connection or account,
such as one without a valid token, leaves only its line in the access log. It never holds a request's or an answer's content, a
credential, a case or a patient: the case an assistant opened is in the person's access record. See the [safeguards](safeguards.md).
