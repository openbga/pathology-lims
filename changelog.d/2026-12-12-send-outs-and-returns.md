---
date: 2026-12-12
type: added
impact: high
title: Track send-outs and individual returns
---
Record the test and material sent to a referral laboratory and see which items still await a return scan.

## Technical notes

Drain older writers before enabling send-outs. Apply the referral migrations together, including
the checks on internal work. Existing custody entries stay unchanged. The send-out migration can
be reversed only before the first send-out.
