---
date: 2026-12-20
type: added
impact: high
title: Disposal of blocks and slides with an authorization
area: Archive
link: archive:disposals
highlight: true
---
A new Disposals page, opened from Archive, lists each disposal of blocks and slides with its status,
method and dates, and Due for disposal lists the cases whose blocks and slides are past their
retain-until date, oldest first. An item is due once its case is signed out or cancelled, unless the
case is on a retention hold or the item is on loan, out on a send-out or received from a referring
laboratory. Staff with the new
Can authorize disposal permission authorize a batch of cases with the method of disposal and can
cancel it with a reason until it is carried out. A histotechnologist, laboratory supervisor or
administrator then records the day they carried it out: each item is checked again, leaves its
box, shows Disposed of on its case and is not filed or lent again. Until then it shows Authorized
for disposal. Nothing is deleted, and each item's records stay.

## Technical notes

Migrations `accounts.0009_authorize_disposal` (the Can authorize disposal permission, given to no
account or group on upgrade), `archive.0005_disposals` (the disposal and disposal item tables) and
`archive.0006_disposal_rules` (triggers that keep disposals and their items and write the record and
the cancellation once). The demonstration seed gives the permission to the demonstration
supervisor. No new setting, dependency or role.
