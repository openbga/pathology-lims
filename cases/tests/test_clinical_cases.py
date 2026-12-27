"""Clinical cases: accessioned with specimen types instead of tissue details, corrected as such, and
kept out of every tissue and diagnosis step. Synthetic data only."""

import re
from datetime import timedelta
from html import unescape

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.db.models import ProtectedError
from django.urls import reverse
from django.utils import timezone

from cases import corrections
from cases.models import Case, CaseCorrection, ClinicalSpecimen, Part
from cases.selectors import case_facts, part_rows
from cases.services import (
    CLINICAL_CASE,
    SPECIMEN_TYPE_NOT_OFFERED,
    SPECIMENS_ONLY_CLINICAL,
    SPECIMENS_REQUIRED,
    PartError,
    accession_case,
    lock_case_parts,
)
from cases.status import status_of
from cases.tests import issued
from cases.tests.test_correction_pages import details
from cases.tests.test_pages import data as data
from catalog.models import CaseKind, CaseType, SpecimenType
from catalog.services import CLINICAL_FIXED, update_case_type
from core.models import AuditEvent
from histology.selectors import grossing_cases
from signout.models import Assignment
from signout.previous_cases import previous_cases
from signout.selectors import unassigned_cases
from signout.services import take_case

LABEL = "Invented Label Rowan"
REASON = "The tube was read wrongly at receipt."


@pytest.fixture
def clinical(db):
    return CaseType.objects.create(
        code="CLIN", name="Clinical laboratory", kind=CaseKind.CLINICAL, prefix="L"
    )


@pytest.fixture
def serum(db):
    return SpecimenType.objects.create(code="SERUM", name="Serum", container="Red-top tube")


@pytest.fixture
def urine(db):
    return SpecimenType.objects.create(code="URINE", name="Urine", container="Sterile cup")


@pytest.fixture
def clinical_args(accession_args, clinical, serum, urine):
    def build(**changes):
        return accession_args(
            **{
                "case_type": clinical,
                "parts": [
                    {"specimen_type": serum, "container_label": LABEL, "containers": 2},
                    {"specimen_type": urine, "site_text": "Midstream"},
                ],
                **changes,
            }
        )

    return build


@pytest.fixture
def case(accessioner, clinical_args):
    return Case.objects.get(pk=accession_case(actor=accessioner, **clinical_args()).pk)


def evidence(actor, part, *, label=LABEL):
    """What the page correcting `part` shows now."""
    specimen_type = part.clinical_specimen.specimen_type_id
    return corrections.issue(
        actor=actor,
        form="part",
        case_id=part.case_id,
        revision=part.case.revision,
        patient=part.case.patient_id,
        part_id=part.pk,
        part_revision=part.revision,
        values={
            "specimen_type": specimen_type,
            "site_text": part.site_text,
            "containers": part.containers,
            **corrections.specimen_choices(specimen_type_id=specimen_type)[0],
        },
        label=label,
    )


# --- Accessioning -------------------------------------------------------------------------------


def test_specimens_are_lettered_and_recorded_with_their_type(accessioner, case, serum, urine):
    assert case.number.startswith("L")
    assert status_of(accessioner, case) == "accessioned"
    rows = part_rows(accessioner, case.pk)
    assert [(r.designator, r.specimen_type, r.site_text, r.containers) for r in rows] == [
        ("A", "Serum", "", 2),
        ("B", "Urine", "Midstream", 1),
    ]
    assert {(r.procedure, r.fixative, r.laterality) for r in rows} == {("", "", "")}
    added = AuditEvent.objects.filter(action="part.added").values_list("after", flat=True)
    assert {event["specimen_type"] for event in added} == {serum.pk, urine.pk}
    assert LABEL not in str(list(added))


def test_the_case_type_decides_what_a_part_records(
    accessioner, accession_args, clinical_args, clinical, surgical, serum, punch, formalin
):
    tissue = accession_args()["parts"]
    for args, message in (
        (clinical_args(case_type=surgical), SPECIMENS_ONLY_CLINICAL),
        (accession_args(case_type=clinical), SPECIMENS_REQUIRED),
    ):
        with pytest.raises(ValidationError) as refused:
            accession_case(actor=accessioner, **args)
        assert refused.value.message_dict == {"case_type": [message]}
    # Tissue details beside a specimen type, and a part without one, are each the part's refusal.
    for parts, index in (
        ([{"specimen_type": serum, "procedure": punch}], 0),
        ([{"specimen_type": serum, "laterality": "left"}], 0),
        ([{"specimen_type": serum}, {"site_text": "Left arm"}], 1),
        ([{"specimen_type": serum}, *tissue], 1),
        ([{"specimen_type": serum, "containers": 0}], 0),
        ([{"specimen_type": punch}], 0),
    ):
        with pytest.raises(PartError) as refused:
            accession_case(actor=accessioner, **clinical_args(parts=parts))
        assert refused.value.index == index
    assert not Case.objects.exists()


def test_a_retired_specimen_type_is_refused_for_a_new_case(accessioner, clinical_args, urine):
    SpecimenType.objects.filter(pk=urine.pk).update(is_active=False)
    with pytest.raises(PartError) as refused:
        accession_case(actor=accessioner, **clinical_args())
    assert refused.value.index == 1
    assert refused.value.error.message_dict == {"specimen_type": [SPECIMEN_TYPE_NOT_OFFERED]}


def test_only_accessioning_roles_accession_one(billing, pathologist, clinical_args):
    for user in (billing, pathologist):
        with pytest.raises(PermissionDenied):
            accession_case(actor=user, **clinical_args())


# --- What the database refuses ------------------------------------------------------------------


def refuses(change, match):
    with pytest.raises(DatabaseError, match=match), transaction.atomic():
        change()
        with connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")


def test_the_database_keeps_a_specimen_whole(
    accessioner, case, accession_args, serum, urine, punch, formalin
):
    part = case.parts.get(designator="A")
    tissue = Part.objects.get(case_id=accession_case(actor=accessioner, **accession_args()).pk)

    def new_part(**extra):
        return Part.objects.create(
            case=case, sequence=9, designator="I", created_by=accessioner, **extra
        )

    refuses(lambda: new_part(), "names its specimen type")
    for extra in (
        {"procedure": punch},
        {"fixative": formalin},
        {"laterality": "left"},
        {"pieces": 1},
        {"fixed_at": timezone.now()},
        {"containers": None},
    ):
        refuses(lambda extra=extra: new_part(**extra), "no tissue details")
    refuses(
        lambda: ClinicalSpecimen.objects.create(part=tissue, specimen_type=serum),
        "Only a part of a clinical case",
    )
    specimens = ClinicalSpecimen.objects.filter(pk=part.pk)
    refuses(lambda: specimens.update(specimen_type=urine), "only with the correction")
    refuses(lambda: specimens.update(part=tissue), "keeps its part")
    refuses(lambda: specimens._raw_delete("default"), "never deleted")
    with pytest.raises(ProtectedError):
        serum.delete()


def test_the_database_refuses_tissue_work_on_a_specimen(accessioner, case):
    from histology.models import Block, Grossing, Slide

    part = case.parts.get(designator="A")
    for model in (Grossing, Block, Slide):
        fields = {
            field.attname: field.get_default() if field.has_default() else None
            for field in model._meta.concrete_fields
            if not field.primary_key
        }
        fields["part_id"] = part.pk
        refuses(
            lambda model=model, fields=fields: model.objects.bulk_create([model(**fields)]),
            "no grossing, blocks or slides",
        )


@pytest.mark.parametrize("to_clinical", [True, False])
def test_a_used_case_type_keeps_its_side(
    supervisor, accessioner, accession_args, clinical_args, clinical, surgical, to_clinical
):
    used, kind = (surgical, "clinical") if to_clinical else (clinical, "surgical")
    unused = CaseType.objects.create(code="FREE", name="Unused", kind=used.kind, prefix="X")
    accession_case(actor=accessioner, **(accession_args if to_clinical else clinical_args)())
    with pytest.raises(ValidationError) as refused:
        update_case_type(
            actor=supervisor,
            case_type_id=used.pk,
            expected_revision=used.revision,
            reason=REASON,
            kind=kind,
        )
    assert refused.value.message_dict == {"kind": [CLINICAL_FIXED]}
    refuses(lambda: CaseType.objects.filter(pk=used.pk).update(kind=kind), "cannot switch")
    changed = update_case_type(
        actor=supervisor,
        case_type_id=unused.pk,
        expected_revision=unused.revision,
        reason=REASON,
        kind=kind,
    )
    assert changed.kind == kind


# --- Kept out of tissue work and diagnosis ------------------------------------------------------


def test_it_is_in_no_grossing_queue_and_waits_for_no_pathologist(
    accessioner, histotechnologist, supervisor, case, accession_args
):
    tissue = accession_case(actor=accessioner, **accession_args())
    assert set(unassigned_cases(supervisor).values_list("pk", flat=True)) == {tissue.pk}
    assert set(grossing_cases(histotechnologist).values_list("pk", flat=True)) == {tissue.pk}


def test_tissue_work_and_assignment_are_refused(histotechnologist, pathologist, case):
    with pytest.raises(ValidationError, match=CLINICAL_CASE), transaction.atomic():
        lock_case_parts(actor=histotechnologist, case_id=case.pk)
    with transaction.atomic():
        _case, parts = lock_case_parts(actor=histotechnologist, case_id=case.pk, clinical=True)
    assert [part.designator for part in parts] == ["A", "B"]
    with pytest.raises(ValidationError):
        take_case(actor=pathologist, case_id=case.pk, seen=None)
    assert not Assignment.objects.exists()
    assert case_facts(pathologist, case.pk) is None
    assert case_facts(pathologist, case.pk, clinical=True).clinical_workflow


TISSUE_PAGES = (
    "histology:case",
    "histology:slides",
    "histology:staining-case",
    "signout:case",
    "signout:diagnosis-new",
    "coding:case",
    "cytology:case",
    "cytology:gynecology",
    "external_systems:images",
)


def test_the_case_page_shows_specimens_and_offers_no_tissue_page(client, make_user, case, serum):
    person = make_user(
        "everything", "supervisor", "pathologist", "histotechnologist", "client_services"
    )
    client.force_login(person)
    page = client.get(reverse("cases:detail", args=[case.pk]))
    text = page.content.decode()
    main = text[text.index("<main") : text.index("</main>")]
    for shown in ("Specimen type", serum.name, "Midstream", "Container label", "Containers"):
        assert shown in main, shown
    for absent in ("Laterality", "Procedure", "Fixative", "Pieces", "Residual tissue", LABEL):
        assert absent not in main, absent
    for route in TISSUE_PAGES:
        path = reverse(route, args=[case.pk])
        assert path not in main, route
        assert client.get(path).status_code == 404, route
    for route, args in (
        ("external_systems:identifiers", [case.pk]),
        ("labels:print", [case.pk, "container"]),
        ("cases:cancel", [case.pk]),
        ("cases:correct", [case.pk]),
        ("cases:move", [case.pk]),
        ("reports:call_log", [case.pk]),
        ("reports:copies", [case.pk]),
        ("reports:sign", [case.pk]),
    ):
        path = reverse(route, args=args)
        assert path in main, route
        assert client.get(path).status_code == 200, route
    # Nothing the page links to is missing for a clinical case.
    links = {unescape(link) for link in re.findall(r'href="(/[^"]*)"', main)}
    assert len(links) > 10
    assert {link: 200 for link in links} == {link: client.get(link).status_code for link in links}
    for kind in ("cassette", "slide"):
        assert client.get(reverse("labels:print", args=[case.pk, kind])).status_code == 404


def test_a_cancelled_clinical_case_keeps_its_page(client, accessioner, supervisor, case):
    issued.cancel_case(
        actor=supervisor,
        case_id=case.pk,
        expected_revision=case.revision,
        expected_patient=case.patient_id,
        reason=REASON,
    )
    client.force_login(accessioner)
    page = client.get(reverse("cases:detail", args=[case.pk]))
    assert page.status_code == 200 and b"This case was cancelled" in page.content
    assert client.get(reverse("histology:case", args=[case.pk])).status_code == 404


def test_an_earlier_clinical_case_is_not_offered_for_comparison(
    accessioner, pathologist, accession_args, clinical_args, received
):
    earlier = received - timedelta(hours=1)
    collected = timezone.localdate(earlier)
    accession_case(actor=accessioner, **clinical_args(received_at=earlier, collected_on=collected))
    tissue = accession_case(
        actor=accessioner, **accession_args(received_at=earlier, collected_on=collected)
    )
    current = accession_case(actor=accessioner, **accession_args())
    take_case(actor=pathologist, case_id=current.pk, seen=None)
    offered = previous_cases(pathologist, current.pk)
    assert [item.case.pk for item in offered.rows] == [tissue.pk]


# --- The accession form -------------------------------------------------------------------------


@pytest.fixture
def form(data, clinical, serum):
    """The posted form drawn for a clinical case type, with one specimen."""
    kept = {key: value for key, value in data.items() if not key.startswith("part-0-")}
    return {
        **kept,
        "case_type": clinical.pk,
        "part-0-specimen_type": serum.pk,
        "part-0-site_text": "",
        "part-0-container_label": LABEL,
        "part-0-containers": "1",
    }


@pytest.fixture
def url(accessioner, client, clinic):
    client.force_login(accessioner)
    return f"{reverse('cases:new')}?client={clinic.pk}"


def test_the_form_takes_specimens(client, url, form, serum):
    saved = client.post(url, form)
    case = Case.objects.get()
    assert saved.status_code == 302 and saved.url == reverse("cases:detail", args=[case.pk])
    part = case.parts.select_related("clinical_specimen").get()
    assert part.clinical_specimen.specimen_type_id == serum.pk
    assert part.container_label == LABEL


def test_the_form_draws_the_fields_of_the_chosen_case_type(
    client, url, data, clinical, surgical, serum, form
):
    first = client.get(url).content.decode()
    assert "Show fields for case type" in first and "part-0-specimen_type" not in first
    blank = {**data, "case_type": clinical.pk}
    for name in ("site_text", "procedure", "fixative"):
        blank[f"part-0-{name}"] = ""
    drawn = client.post(url, {**blank, "show_case_type_fields": "1"}).content.decode()
    assert "part-0-specimen_type" in drawn and "part-0-procedure" not in drawn
    assert "part-0-preparation" not in drawn
    # Saving a form drawn for another kind draws the right fields instead.
    assert "part-0-specimen_type" in client.post(url, blank).content.decode()
    back = client.post(
        url,
        {
            **form,
            "case_type": surgical.pk,
            "part-0-specimen_type": "",
            "part-0-container_label": "",
        },
    ).content.decode()
    assert "part-0-procedure" in back and "part-0-specimen_type" not in back
    added = client.post(url, {**form, "add_part": "1"}).content.decode()
    assert "part-1-specimen_type" in added and LABEL in added
    assert not Case.objects.exists()


def test_entered_rows_are_discarded_only_when_asked(client, url, data, form, clinical, surgical):
    for posted, wanted, kept, new in (
        (data, clinical, "Example tissue", "part-0-specimen_type"),
        (form, surgical, LABEL, "part-0-procedure"),
    ):
        posted = {**posted, "case_type": wanted.pk}
        blocked = client.post(url, posted).content.decode()
        assert "Discard material entries" in blocked and kept in blocked and new not in blocked
        discarded = client.post(url, {**posted, "discard_case_type_fields": "1"}).content.decode()
        assert new in discarded and kept not in discarded
    assert not Case.objects.exists()


def test_a_part_left_out_and_a_retired_type_are_said_on_the_form(client, url, form, serum):
    missing = client.post(
        url,
        {
            **form,
            "part-TOTAL_FORMS": "2",
            "part-0-specimen_type": "",
            "part-0-container_label": "",
            "part-1-specimen_type": serum.pk,
            "part-1-containers": "1",
        },
    )
    assert missing.context["formset"].errors[0]["specimen_type"]
    SpecimenType.objects.filter(pk=serum.pk).update(is_active=False)
    retired = client.post(url, form)
    assert retired.context["formset"].errors[0]["specimen_type"]
    assert not Case.objects.exists()


# --- Correcting a specimen ----------------------------------------------------------------------


def test_a_specimen_is_corrected_with_a_reason(client, supervisor, case, serum, urine):
    client.force_login(supervisor)
    part = case.parts.get(designator="A")
    path = reverse("cases:correct-part", args=[case.pk, part.pk])
    page = client.get(path)
    names = {field.name for field in page.context["form"].visible_fields()}
    assert names == {"specimen_type", "site_text", "container_label", "containers", "reason"}
    hidden = {field.name: field.value() for field in page.context["form"].hidden_fields()}
    posted = {
        **hidden,
        "specimen_type": urine.pk,
        "site_text": "Left arm",
        "container_label": LABEL,
        "containers": "2",
    }
    unexplained = client.post(path, posted)
    assert unexplained.context["form"].errors["reason"]
    saved = client.post(path, {**posted, "reason": REASON})
    assert saved.status_code == 302, saved.context["form"].errors
    assert ClinicalSpecimen.objects.get(pk=part.pk).specimen_type_id == urine.pk
    record = CaseCorrection.objects.get()
    assert set(record.fields) == {"specimen_type", "site_text"}
    assert (record.before["specimen_type"], record.after["specimen_type"]) == (serum.pk, urine.pk)
    history = client.get(saved.url).context["history"][-1]
    assert ("Specimen type", "Serum", "Urine") in history["changes"]
    # The same page again was drawn before this correction: nothing more is saved.
    stale = client.post(path, {**posted, "specimen_type": serum.pk, "reason": REASON})
    assert stale.status_code == 200
    assert "changed after you opened this page" in str(stale.context["form"].errors)
    assert CaseCorrection.objects.count() == 1


def test_a_specimen_correction_checks_what_it_is_given(
    supervisor, accessioner, billing, case, serum, urine, punch
):
    part = Part.objects.select_related("case", "clinical_specimen").get(case=case, designator="A")

    def correct(actor, *, label=None, **details):
        return corrections.correct_part(
            actor=actor,
            case_id=case.pk,
            part_id=part.pk,
            shown=evidence(actor, part, label=label),
            reason=REASON,
            **details,
        )

    with pytest.raises(PermissionDenied):
        correct(billing, specimen_type=urine)
    with pytest.raises(PermissionDenied):
        correct(accessioner, container_label="Another invented label")
    for change in ({"procedure": punch}, {"specimen_type": None}, {"specimen_type": serum}):
        with pytest.raises(ValidationError):
            correct(accessioner, **change)
    SpecimenType.objects.filter(pk=urine.pk).update(is_active=False)
    with pytest.raises(ValidationError) as refused:
        correct(accessioner, specimen_type=urine)
    assert refused.value.message_dict == {"specimen_type": [SPECIMEN_TYPE_NOT_OFFERED]}
    # A retired type the part already has stays with its other details corrected.
    SpecimenType.objects.filter(pk=serum.pk).update(is_active=False)
    correct(accessioner, containers=3)
    part.refresh_from_db()
    assert part.containers == 3 and part.revision == 2
    assert part.clinical_specimen.specimen_type_id == serum.pk


def test_the_dates_of_a_clinical_case_are_corrected(client, accessioner, case):
    client.force_login(accessioner)
    path = reverse("cases:correct", args=[case.pk])
    collected = case.collected_on - timedelta(days=1)
    saved = client.post(path, details(case, by=accessioner, collected_on=collected.isoformat()))
    assert saved.status_code == 302, saved.context["form"].errors
    case.refresh_from_db()
    assert case.collected_on == collected
