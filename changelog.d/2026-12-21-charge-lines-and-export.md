---
date: 2026-12-21
type: added
impact: high
title: Charge lines from the laboratory's rules, reviewed and exported for billing
area: Cases
link: billing:lines
highlight: true
---
Supervisors can now set charge rules under Setup: the laboratory's own code, description, units
and component for each part grossed, block, slide, slide of a stain, part obtained by a
procedure, or case signed out. No code ships with the software. On a case's new Charge lines page,
billing staff make the lines from the rules once per rule and item, add a line with a reason,
void one with a reason and mark the rest reviewed. Billing staff with Can view patient
information export every reviewed line of a period of service dates once, to a CSV file holding
the patient's and the case's bill-to and coverage details; each download is recorded as a read of
every patient in it. Billing's start page now counts Charge lines to review and Ready lines not
exported, and under At risk the Signed-out cases without a charge line a laboratory day after
sign-out, which opens the case list with the new Charge line filter. The case page's Bill-to and
coverage panel shows the case's charge line counts to billing staff and supervisors.

## Technical notes

Migration `billing.0002_charge_lines` adds charge rules, charge lines and charge exports. The
demonstration seed adds rules with invented `DEMO-` codes and lines on two demonstration cases. No
new setting, dependency, role or capability.
