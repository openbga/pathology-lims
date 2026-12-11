---
date: 2026-12-10
type: added
impact: high
title: Sign out a case and issue the report
area: Worklist
link: signout:worklist
highlight: true
---
The case's pathologist signs a case out from its Pathologist page once it is Ready for review, every part has a diagnosis and every slide is checked. Signing needs the Can sign out cases permission and the signer's password entered again, with the authenticator code where the account has one. It issues the case's report at once as version `S26-000123-R1`: the report's content and its PDF are kept as signed, with SHA-256 checksums, and never change. The case becomes Signed out and leaves the worklists. The case's pages list its report versions. Staff with Can view patient information read a version and download its PDF, and each download is recorded; other staff see the version's number, signer and time, and that a checksum is recorded. Addenda, amendments and reports in the client portal come later. In the demonstration, `demo_pathologist` can sign out DEMO-REQ-003.

## Technical notes

Run migrations before serving requests. `accounts` 0004 adds the capability Can sign out cases (`sign_out_cases`); no role implies it, so grant it to the pathologists who sign. `core` 0005 adds the sign-off meaning Signed out, and unapplying it is refused while any sign-off has that meaning. `reports` 0001 and 0002 add the report, its versions, their content and PDFs, and the database rules that refuse any change or deletion of a report, version or PDF and check each version's number, checksums and sign-off as it is written; unapplying them is refused while any report, version or PDF, or any audit event or access record of one, exists. The case stage Signed out is closed: a signed case leaves the worklist and the open-work counts, and its diagnosis drafts and assignment no longer change. The PDF is rendered by WeasyPrint, which needs the Pango, HarfBuzz and DejaVu font libraries described in the PDF rendering note; the PDF tests run with `REQUIRE_WEASYPRINT=1`. The demonstration seed now grants `demo_pathologist` the capability and signs nothing.
