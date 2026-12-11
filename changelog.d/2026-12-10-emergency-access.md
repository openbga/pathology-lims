---
date: 2026-12-10
type: added
impact: high
title: Emergency access to a case's patient information
area: Patient information
link: emergency:list
highlight: true
---
Staff your laboratory names with the new permission Can use emergency access can open one case's patient information when they do not hold Can view patient information. On the case's page they select Use emergency access, choose a reason from your laboratory's list, explain in their own words and confirm it is them. For your laboratory's time limit, or until they end it, they can reveal that case's patient name, age at collection and container labels and download its requisition files; nothing else opens. Each reveal is recorded as emergency access, the roles you choose are told by email with the case number only, and an administrator other than the person reviews each use on the new Emergency access page. Nobody holds the permission and emergency access cannot be started until an administrator sets the time limit, who is told and the reasons on Security settings.

## Technical notes

Run migrations before serving requests. A new permission, Can use emergency access, is granted to nobody. Access records gain the emergency access use that let a staff member read, and the database refuses that mark on a client portal read. New tables keep each use, its early end and its review; the database refuses to change or delete them, refuses an end outside the use and a review by the person who used it or of a use still in force. Unapplying these migrations is refused while any of these records, the settings or their history exist. The demonstration gives the billing account the permission, sets 60 minutes, the Administrator role and four reasons as marked demonstration values when no settings exist, and adds two past uses once it is seeded from empty (the hosted demonstration's daily reset).
