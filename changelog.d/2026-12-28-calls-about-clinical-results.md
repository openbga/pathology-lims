---
date: 2026-12-28
type: added
impact: medium
title: Flag a clinical result that needs a call
area: Call log
link: reports:outstanding_findings
pr: 135
---
Staff who record or review clinical results, and pathologists who can sign out cases, flag a result that needs
a call to the client and record the call, before or after the report is signed. Outstanding findings lists the
clinical cases that still need one.

## Technical notes

Apply migration `reports.0030_clinical_result_flags`. It changes no existing record and cannot be reversed once
a result is flagged. No new permission, dependency or setting. Accounts that hold Can record clinical results or
Can review clinical results can now open the call logs of clinical cases and record communications there.
