"""Recheck active parties and chosen revisions before allocating a case number."""

import pytest
from django.core.exceptions import ValidationError

from cases.models import Case, CaseNumberCounter
from cases.services import accession_case
from catalog.models import CaseKind
from catalog.selectors import current_revision
from catalog.services import update_stain
from clients.models import ClientSite, ClinicianAffiliation, OrganizationType
from consultations import selectors
from consultations.intake import ItemError
from consultations.models import SourceRevision
from custody.models import Location, LocationKind
from histology.tests.conftest import he as he

from .arrivals import consultation_args as consultation_args
from .arrivals import item
from .test_intake import commit_checks

pytestmark = pytest.mark.django_db


def rejected(actor, args, key):
    with pytest.raises(ValidationError) as error:
        accession_case(actor=actor, **args)
    assert key in error.value.message_dict
    assert not CaseNumberCounter.objects.exists()


def test_exact_source_fields(accessioner, consultation_args):
    args = consultation_args()
    for reference in (None, "", " ", " Ref-1", "Ref-1\t", "Ref\x00", "a" * 61):
        rejected(accessioner, args | {"submitter_reference": reference}, "submitter_reference")
    for diagnosis in (None, "", "   \r\n", "A\x00B", "a" * 10001):
        changed = args["consultation"] | {"diagnosis": diagnosis}
        rejected(accessioner, args | {"consultation": changed}, "diagnosis")
    for changes, key in (
        ({"party": None}, "ordering_clinician"),
        (
            {"party": args["consultation"]["party"] | {"client_revision": True}},
            "ordering_clinician",
        ),
        ({"other": True}, "consultation"),
        ({"location_revision": "1"}, "location_revision"),
    ):
        rejected(accessioner, args | {"consultation": args["consultation"] | changes}, key)
    for field, limit in (("designation", 120), ("marking", 120), ("description", 1000)):
        rejected(accessioner, consultation_args(items=[item(**{field: "A" * (limit + 1)})]), field)
    assert not Case.objects.exists()


def test_only_a_new_consultation_requires_the_roster(
    accessioner, accession_args, consultation_args, consultation_type, surgical
):
    rejected(accessioner, accession_args(case_type=consultation_type), "case_type")
    rejected(accessioner, consultation_args(case_type=surgical), "case_type")
    current = consultation_args()
    consultation_type.kind = CaseKind.SURGICAL
    consultation_type.save()
    rejected(accessioner, current, "case_type")
    consultation_type.kind = CaseKind.CONSULTATION
    consultation_type.is_active = False
    consultation_type.save()
    rejected(accessioner, current, "case_type")


def test_recheck_site_and_affiliation_scope(
    accessioner, consultation_args, referring_pathologist, referring_lab, referring_site
):
    current = consultation_args()
    whole = referring_pathologist.affiliations.get()
    whole.is_active = False
    whole.revision += 1
    whole.save()
    other = ClientSite.objects.create(client=referring_lab, code="RED", name="Red office")
    ClinicianAffiliation.objects.create(
        clinician=referring_pathologist, client=referring_lab, site=other
    )
    rejected(accessioner, current, "ordering_clinician")
    rejected(accessioner, current | {"site": None}, "ordering_clinician")
    rejected(accessioner, current | {"ordering_clinician": None}, "ordering_clinician")
    site_link = ClinicianAffiliation.objects.create(
        clinician=referring_pathologist, client=referring_lab, site=referring_site
    )
    # Even a new eligible link cannot silently replace the party that staff reviewed.
    rejected(accessioner, current, "ordering_clinician")
    fresh = consultation_args()
    rejected(accessioner, fresh | {"site": other}, "ordering_clinician")
    rejected(accessioner, fresh | {"site": None}, "ordering_clinician")
    case = accession_case(actor=accessioner, **fresh)
    commit_checks()
    source = selectors.latest_source(accessioner, case.pk)
    assert source.affiliation_id == site_link.pk and source.site_id == referring_site.pk


@pytest.mark.parametrize(
    ("entry", "error"),
    [
        ("client", "client"),
        ("site", "site"),
        ("ordering_clinician", "ordering_clinician"),
        ("affiliation", "ordering_clinician"),
        ("organization_type", "ordering_clinician"),
    ],
)
def test_party_no_longer_eligible(accessioner, consultation_args, entry, error):
    args = consultation_args()
    if entry == "organization_type":
        row = args["client"]
        row.organization_type = OrganizationType.CLINIC
    else:
        row = (
            args["ordering_clinician"].affiliations.get() if entry == "affiliation" else args[entry]
        )
        row.is_active = False
    row.revision += 1
    row.save()
    rejected(accessioner, args, error)


def test_unsited_party_requires_reviewed_whole_organization(
    accessioner, consultation_args, referring_pathologist, referring_lab
):
    args = consultation_args(site=None)
    rejected(accessioner, args, "ordering_clinician")
    args["consultation"]["party"] = selectors.source_party(
        accessioner, referring_lab.pk, None, referring_pathologist.pk
    )
    accession_case(actor=accessioner, **args)
    commit_checks()
    assert SourceRevision.objects.get().site_id is None


def test_location_must_still_be_current_active_and_internal(
    accessioner, consultation_args, receiving_location
):
    current = consultation_args()
    location = receiving_location
    location.revision += 1
    location.name = "Changed office"
    location.save()
    rejected(accessioner, current, "location_revision")
    location.revision += 1
    location.is_active = False
    location.save()
    current["consultation"]["location_revision"] = location.revisions.get(revision=3).pk
    rejected(accessioner, current, "location_revision")
    away = Location.objects.create(name="External", code="EX", kind=LocationKind.EXTERNAL)
    current["consultation"]["location_revision"] = away.revisions.get().pk
    rejected(accessioner, current, "location_revision")


def test_stale_catalog_request_is_attached_to_the_item(
    supervisor, accessioner, consultation_args, he
):
    previous = current_revision(he)
    args = consultation_args(items=[item("a"), item("b", stain_revision=previous.pk)])
    update_stain(
        actor=supervisor,
        stain_id=he.pk,
        expected_revision=he.revision,
        reason="New example wording.",
        name="Changed local entry",
    )
    with pytest.raises(ItemError) as error:
        accession_case(actor=accessioner, **args)
    assert error.value.index == 1 and "stain_revision" in error.value.message_dict
    assert not CaseNumberCounter.objects.exists()
