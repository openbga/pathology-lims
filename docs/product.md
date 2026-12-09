# OpenBGA Pathology LIMS product scope

**This page is a stub.** The full product scope is being written and will replace it. What follows
states the intent the scope will be built from. Until the full scope exists, treat anything not
listed here as undecided.

## Who it is for

Small and medium pathology laboratories: independent pathology groups, reference and specialty
laboratories (dermatopathology, gastrointestinal, urological, gynecological cytology), the
pathology department of a small hospital and in-office histology laboratories. The United States
comes first. The software is built so that a laboratory elsewhere can run it: nothing should
hard-code a US-only identifier, payer, code set, date or name format. One laboratory is served by
each deployment.

## What it is for

Anatomic pathology comes first: surgical pathology and biopsies, histology and cytology. The core
record is a case for one patient, requested by an ordering clinician at a client organization (a
practice, clinic, hospital or another laboratory), with:

- its specimen parts, the blocks cut from each part, the slides cut from each block and the stains
  ordered on them, each with its own identifier, and where each one is and who last handled it;
- the gross description, the microscopic findings and the diagnosis, and structured data where a
  tumor is reported;
- the pathologist's sign-out;
- a versioned report, with addenda and amendments, that the client reads in a portal.

Clinical pathology (chemistry, hematology, coagulation, urinalysis, microbiology, serology) comes
later.

## What it does not do

- It stores and presents what people record. It does not interpret images or suggest diagnoses.
- It records what people did and refuses steps taken out of order. It does not make a laboratory
  accredited, certified, compliant or validated, and it is not presented as a medical device.
- It does not ship licensed content: procedure codes, clinical terminologies, staging manuals,
  cancer reporting protocols or report templates that need a licence. A laboratory enters or loads
  them under its own licence.
- Reports and patient details never travel by email.
- Blood bank and transfusion are outside the current scope, and whole-slide images are a later
  integration.

These positions are provisional until the full scope is written.

## What exists today

The frame: client organizations with sites, contacts and a portal, the laboratory profile, staff
roles with explicit capabilities, sign-in and session safeguards, the safeguards for patient
information, scheduled jobs, attachments, per-page help and a synthetic demonstration. See the
[workflows](workflows.md) for the journeys that work today and the
[safeguards reference](safeguards.md). The [roadmap](roadmap.md) is a stub too.
