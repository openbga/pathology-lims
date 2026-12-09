---
date: 2026-12-08
type: added
impact: high
title: OpenBGA Pathology LIMS first frame
highlight: true
---
Staff sign in to the laboratory's workspace, keep the laboratory profile, manage client organizations (practices, clinics, surgery centers, hospitals and referring laboratories) with their sites, contacts and portal accounts, and publish announcements. Client portal users sign in to their own organization's workspace. Administrators manage accounts, the eight staff roles, sign-in security and session limits.

The frame holds the safeguards for patient information that the records of a pathology laboratory will need, although it has no patient record yet. Staff see patient information only with the explicit capability Can view patient information, which no role includes. The second sign-in factor rule can require an authenticator app of everyone who holds it, and administrators can ask staff to confirm it is them before the first reveal in a session. Sensitive reads leave access records, browsers never store answers to signed-in sessions, and fields that hold patient information are kept out of typing kept at a sign-out, email, logs and change history. Cases, specimen parts, blocks, slides, stains, sign-out and reports are planned.

## Technical notes

For a local trial, start the Docker Compose app profile and run seed_demo, which creates Example Pathology Laboratory with one staff account per role and two portal accounts, and no patients. For a laboratory installation, configure PostgreSQL, run the migrations and use setup_lab to create the laboratory and its first administrator. The capability Can view patient information is granted in the admin console, to a person (with an optional last day) or to a role group. The confirmation before the first reveal is off until an administrator turns it on under Security settings.
