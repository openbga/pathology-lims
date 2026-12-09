---
date: 2026-12-08
type: added
impact: high
title: Ordering clinicians and their identifiers
---
Accessioning and client services staff and laboratory supervisors keep the clinicians who order work: their names and credentials, phone, fax, email and how to reach them first about an urgent finding, the client organizations and sites each works at, and their identifiers. An identifier is stored exactly as written under one of the laboratory's identifier schemes, such as a national provider number, a professional registration number or a client's own number. Staff find a clinician by the words of the name or by an identifier's exact value, and each organization's page lists its clinicians. When another active clinician already holds the same number under the same scheme, the page names that clinician and saves only once the person confirms it is someone different. If the clinician receiving the identifier or a listed holder changes, staff review the updated notice before confirming. Every staff role reads clinicians.

A clinician's names and contact details are recorded in the history only as given or changed, never their values. Clinicians, their identifiers and their links to organizations are deactivated or ended, never deleted, and an identifier's value never changes. A supervisor keeps the list of identifier schemes under Setup.

## Technical notes

Migrations clients.0003 and clients.0004 add the clinician, identifier, organization link and identifier scheme tables and their database rules. Directory writes require PostgreSQL READ COMMITTED or its equivalent READ UNCOMMITTED. Unapplying either refuses while any of those records or their history exist. setup_lab now also adds three starter identifier schemes (National provider number, Professional registration number, Client's own number) when the laboratory has none of those codes or names; on an existing installation run it again with --admin-username to add them, or add your own schemes under Setup, Identifier schemes. No scheme checks a national format: describe each in its own words.
