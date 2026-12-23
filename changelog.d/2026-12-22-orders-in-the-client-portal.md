---
date: 2026-12-22
type: added
impact: high
title: Surgical pathology orders in the client portal
area: Client portal
link: portal_orders:list
highlight: true
---
A client practice can now submit a surgical pathology order in the portal before the specimens
arrive. The laboratory first chooses, on an account's Portal access, the clinician it submits
orders for; access to cases and reports alone gives no right to order. The practice enters the
patient, the requested examination, the collection details, any history and each specimen. The
order gets its own request number and a requisition to print and send with the specimens, and it
cannot be changed afterwards. Supervisors, accessioning staff and administrators find submitted
orders under Portal orders. That page leaves out the patient's details: they are on the
requisition, which needs Can view patient information and is recorded each time it is downloaded.
Staff still accession the case themselves from the requisition.

## Technical notes

The new app `portal_orders` adds orders and their request number counter, with database rules that
refuse to change or delete an order. Migration `clients.0007_portal_ordering` adds the clinician
to portal access, empty for every existing account, and the rule that empties an account's access
when it moves to another organization now clears it too. Reversing `portal_orders.0002_database_rules`
is refused while orders exist. The demonstration seed adds two orders for a new demonstration
only. No new setting, dependency, role or capability.
