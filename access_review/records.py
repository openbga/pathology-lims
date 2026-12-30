"""The audited record types whose changes name no case and no patient, each with the reason.

A change is tied to its case or patient by the joins in access_review.activity. A record type
that no join names is listed here instead. A new workflow does one or the other: until then the
tests that record its changes fail (the repository's conftest.py), so that a patient's activity
report cannot leave a change out unnoticed."""

from . import activity

_REASONS = {
    "A user account or a group of accounts.": ("accounts.user", "auth.group"),
    "Laboratory set-up, the same for every case.": (
        "archive.box",
        "assistants.client",
        "assistants.policy",
        "billing.chargerule",
        "catalog.casetype",
        "catalog.clinicalsection",
        "catalog.clinicaltest",
        "catalog.fixative",
        "catalog.gynecologyauthority",
        "catalog.gynecologychoice",
        "catalog.markerchoice",
        "catalog.markerpanel",
        "catalog.priority",
        "catalog.procedure",
        "catalog.referenceinterval",
        "catalog.reporttemplate",
        "catalog.resultfield",
        "catalog.sexvalue",
        "catalog.specimentype",
        "catalog.stain",
        "catalog.turnaroundtarget",
        "catalog.unit",
        "catalog.workingcalendar",
        "codes.codesystem",
        "core.announcement",
        "core.lab",
        "core.labcertificate",
        "core.labcontact",
        "core.revealconfirmationrule",
        "core.secondfactorrule",
        "core.sessionlimit",
        "custody.location",
        "cytology.rescreenpolicy",
        "cytology.workloadpolicy",
        "emergency.emergencysettings",
        "external_systems.externalsystem",
        "labels.labellayout",
        "outbound.exporttarget",
        "referrals.laboratory",
        "reportable.reportablelist",
        "reports.amendmentcategory",
        "reports.remotesite",
        "reports.sectioncodes",
        "requisitions.deficiencyreason",
        "retention.retentionrule",
        "snippets.snippet",
    ),
    "A client organization, its people or their access.": (
        "clients.client",
        "clients.clientcontact",
        "clients.clientsite",
        "clients.clinician",
        "clients.clinicianaffiliation",
        "clients.clinicianidentifier",
        "clients.identifierscheme",
        "clients.portalaccess",
        "clients.reportnoticepreference",
    ),
    "One person's screening limit or day, across cases.": (
        "cytology.workloadday",
        "cytology.workloadlimit",
    ),
    "Selection for rescreening, kept out of patient reports on purpose.": (
        "cytology.rescreendraw",
        "cytology.rescreenenrollment",
    ),
    "A paper log's period and count. Each receipt on it is linked.": ("outages.outage",),
    "A whole run. Each cassette or slide counted on it is linked.": (
        "processing.end",
        "processing.run",
        "stain_runs.lot",
        "stain_runs.run",
    ),
    "A signed review, which keeps its own entries.": ("access_review.finding",),
}
WITHOUT_CASE = {label: reason for reason, labels in _REASONS.items() for label in labels}


def is_linked(label):
    """Whether a join in access_review.activity names the record type `label` for its changes, not
    only for reads of it."""
    joins = activity.ENTRIES + activity.LINKS
    return f"'{label}'" in joins.replace(f"s.source = 'read' AND s.object_type = '{label}'", "")


def is_accounted_for(label):
    return is_linked(label) or label in WITHOUT_CASE
