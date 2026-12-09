# OpenBGA Pathology LIMS roadmap

**This page is a stub.** The full roadmap is in progress and will replace it. The domain features
are being scoped, and no item below has a date or an order yet.

## Built

The frame ([workflows](workflows.md), [architecture](architecture.md)):

- the application shell, sign-in, accounts with eight staff roles, explicit capabilities, a
  second-factor rule, session limits, sign-in history and the account administration console;
- client organizations with a specialty, parents, sites, contacts and a change timeline, and a
  client portal whose accounts see the whole organization or listed sites, until an optional
  last day;
- the laboratory profile, announcements, record retention, What's new, per-page help, scheduled
  jobs with an email outbox, and attachments;
- the patient-information safeguards that can be exercised without a patient record
  ([safeguards](safeguards.md));
- a resettable public demonstration with synthetic data.

## Planned

Anatomic pathology first: cases for surgical pathology, histology and cytology, with specimen
parts, blocks, slides and stains, each with an identifier and a known location, pathologist
sign-out, and versioned reports with addenda and amendments that clients read in the portal.
With the first patient record come the safeguards that cannot be tested without one: the reveal
views, emergency access, person-level keys and masking, and access review.

Later: clinical pathology sections, and integrations such as whole-slide images.

The full scope is in [product](product.md), also a stub.
