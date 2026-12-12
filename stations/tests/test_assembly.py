"""An assembly count belongs to a particular list of slides and a particular start."""

import pytest
from django.core.exceptions import ValidationError
from django.db import connection
from django.test.utils import CaptureQueriesContext

from cases.tests import issued
from core.models import AuditEvent
from histology.checking import record_checked, record_stained, reject_slide
from histology.microtomy import Cut, cut_again, cut_slides
from histology.models import Slide
from stations.models import Inventory, Scan
from stations.selectors import workspace
from stations.services import SCANNED, STARTED, start_inventory, verify
from stations.tests.helpers import scan, scan_args, start, target

pytestmark = pytest.mark.django_db


def test_no_current_slides_means_no_inventory(case, grossed, parts, histotechnologist):
    user = histotechnologist
    scope = target(case, "assembly")
    page = workspace(user, **scope)
    assert not page.expected and page.assembly.uncut == 2
    cut_slides(
        actor=user, case_id=case.pk, cuts=[Cut(parts[0].blocks.first().pk, 1, 1)], kind="unstained"
    )
    page = workspace(user, **scope)
    assert not page.token and not page.assembly.start_token
    assert not page.assembly.rows and page.assembly.uncut == 1
    with pytest.raises(ValidationError):
        start(user, case)
    assert not Inventory.objects.exists() and not Scan.objects.exists()


def test_assembly_counts_once_and_attributes_the_first_match(
    case,
    material,
    supervisor,
    histotechnologist,
):
    scope = target(case, "assembly")
    user = histotechnologist
    first = workspace(user, **scope)
    assert not first.token and first.assembly.start_token
    assert first.assembly.inventory_id is None and not first.assembly.changed
    assert first.assembly.uncut == 1 and first.assembly.recuts == 0
    assert {item.pk for item in first.expected} == {material.slide.pk, material.direct.pk}
    assert first.assembly.missing == 2 and first.assembly.scanned == 0
    with pytest.raises(ValidationError):
        scan(user, scope, f"{case.number}-A1-1")
    args = dict(actor=user, case_id=case.pk, token=first.assembly.start_token)
    pk = start_inventory(**args)
    assert start_inventory(**args) == pk
    assert Inventory.objects.count() == 1 and AuditEvent.objects.filter(action=STARTED).count() == 1
    inventory = Inventory.objects.get(pk=pk)
    assert inventory.slide_ids == [row.pk for row in first.expected]
    assert scan(user, scope, f"{case.number}-A1-2").outcome == "mismatch"
    assert scan(user, scope, case.number).outcome == "mismatch"
    assert scan(user, scope, "A-1").outcome == "unknown"
    request = scan_args(user, scope, f"{case.number}-A1-1")
    result = verify(**request)
    assert result.outcome == "matched" and verify(**request) == result
    with pytest.raises(ValidationError):
        verify(**(request | {"identifier": f"{case.number}-A-1"}))
    assert scan(supervisor, scope, f"{case.number}-A1-1").outcome == "already"
    page = workspace(supervisor, **scope)
    progress = page.assembly
    assert progress.inventory_id == inventory.pk and progress.started_by == user.username
    assert progress.started_at == inventory.started_at
    assert progress.missing == progress.scanned == 1
    accepted = Scan.objects.get(outcome="matched")
    scanned = [row for row in progress.rows if row.scanned_at]
    assert len(scanned) == 1 and scanned[0].item.pk == material.slide.pk
    assert scanned[0].scanned_at == accepted.scanned_at and scanned[0].scanned_by == user.username
    assert scan(supervisor, scope, f"{case.number}-A-1").outcome == "matched"
    final = workspace(user, **scope).assembly
    assert (final.scanned, final.missing) == (2, 0)
    assert {row.scanned_by for row in final.rows} == {user.username, supervisor.username}
    assert Scan.objects.filter(inventory=inventory).count() == 6
    assert AuditEvent.objects.filter(action=SCANNED, after__inventory=pk).count() == 6
    assert not Slide.objects.filter(checked_at__isnull=False).exists()


def test_explicit_new_count_does_not_reuse_old_forms_or_passes(case, material, supervisor):
    scope = target(case, "assembly")
    original = start(supervisor, case)
    args = scan_args(supervisor, scope, f"{case.number}-A-1")
    pending = scan_args(supervisor, scope, f"{case.number}-A1-1")
    assert verify(**args).outcome == "matched"
    stale_start = workspace(supervisor, **scope).assembly.start_token
    current = start(supervisor, case)
    assert current != original
    with pytest.raises(ValidationError, match="inventory changed"):
        start_inventory(actor=supervisor, case_id=case.pk, token=stale_start)
    assert verify(**args).outcome == "stale"
    assert Scan.objects.count() == 1 and Scan.objects.get().outcome == "matched"
    assert verify(**pending).outcome == "stale"
    assert Scan.objects.get(outcome="stale").inventory_id == original
    inventory = workspace(supervisor, **scope).assembly
    assert inventory.inventory_id == current and inventory.scanned == 0
    assert inventory.missing == 2 and not inventory.changed
    assert scan(supervisor, scope, args["identifier"]).outcome == "matched"
    assert Scan.objects.filter(outcome="matched").count() == 2


def test_material_changes_require_an_explicit_refresh(
    case, material, histotechnologist, supervisor, he
):
    user = histotechnologist
    scope = target(case, "assembly")
    first = start(user, case)
    original = scan_args(user, scope, f"{case.number}-A-1")
    assert verify(**original).outcome == "matched"
    submitted = scan_args(user, scope, f"{case.number}-A1-1")
    stale_start = workspace(user, **scope).assembly.start_token
    reject_slide(
        actor=supervisor,
        case_id=case.pk,
        slide_id=material.slide.pk,
        expected_revision=1,
        reason="Synthetic rejection.",
        to_cut_again=True,
    )
    assert verify(**original).outcome == "stale" and Scan.objects.count() == 1
    assert verify(**submitted).outcome == "stale"
    with pytest.raises(ValidationError, match="inventory changed"):
        start_inventory(actor=user, case_id=case.pk, token=stale_start)
    page = workspace(user, **scope)
    assert page.assembly.changed and not page.token and page.assembly.start_token
    assert [item.pk for item in page.expected] == [material.direct.pk]
    assert page.assembly.recuts == 1 and page.assembly.scanned == 0
    second = start(user, case)
    assert second != first
    assert scan(user, scope, f"{case.number}-A1-1").outcome == "mismatch"
    cut_again(actor=supervisor, case_id=case.pk, slide_id=material.slide.pk, first=3, stain=he.pk)
    page = workspace(user, **scope)
    assert page.assembly.changed and not page.token and page.assembly.recuts == 0
    assert {item.identifier for item in page.expected} == {
        f"{case.number}-A-1",
        f"{case.number}-A1-3",
    }
    assert start(user, case) != second
    assert scan(user, scope, f"{case.number}-A1-3").outcome == "matched"
    assert Scan.objects.filter(inventory_id=first, outcome="matched").count() == 1


def test_an_inventory_must_see_an_addition_even_if_later_rejected(case, material, supervisor, he):
    scope = target(case, "assembly")
    start(supervisor, case)
    before = workspace(supervisor, **scope)
    [added] = cut_slides(
        actor=supervisor,
        case_id=case.pk,
        cuts=[Cut(material.uncut.pk, 1, 1)],
        kind="initial",
        stain=he.pk,
    )
    reject_slide(
        actor=supervisor,
        case_id=case.pk,
        slide_id=added.pk,
        expected_revision=1,
        reason="Synthetic rejection.",
        to_cut_again=False,
    )
    after = workspace(supervisor, **scope)
    assert after.expected == before.expected
    assert after.assembly.changed and not after.token


def test_staining_and_checking_do_not_replace_a_physical_inventory(case, material, supervisor):
    scope = target(case, "assembly")
    pk = start(supervisor, case)
    args = scan_args(supervisor, scope, f"{case.number}-A1-1")
    work = dict(actor=supervisor, case_id=case.pk, slides=[material.slide.pk])
    record_stained(**work)
    record_checked(**work)
    assert verify(**args).outcome == "matched"
    after = workspace(supervisor, **scope)
    assert after.assembly.inventory_id == pk and not after.assembly.changed


def test_reading_uses_current_patient_key_and_old_tokens_expire_on_move(
    case, material, supervisor, female
):
    from patients.services import create_patient

    scope = target(case, "assembly")
    start(supervisor, case)
    submitted = scan_args(supervisor, scope, f"{case.number}-A1-1")
    new_patient = create_patient(actor=supervisor, sex=female, family_name="Zzchanged")
    issued.move_case(
        actor=supervisor,
        case_id=case.pk,
        to_patient=new_patient.pk,
        reason="Corrected patient link.",
    )
    response = verify(**submitted)
    assert response.outcome == "stale" and response.item.patient_id == new_patient.pk
    page = workspace(supervisor, **scope)
    assert page.patient_id == new_patient.pk and page.assembly.changed


def test_assembly_queries_are_independent_of_the_number_of_slides(case, material, supervisor, he):
    scope = target(case, "assembly")

    def read():
        start(supervisor, case)
        scan(supervisor, scope, f"{case.number}-A-1")
        with CaptureQueriesContext(connection) as queries:
            page = workspace(supervisor, **scope)
            assert page.assembly.scanned == 1
        return len(queries)

    small = read()
    cut_slides(
        actor=supervisor,
        case_id=case.pk,
        cuts=[Cut(material.uncut.pk, 1, 40)],
        kind="initial",
        stain=he.pk,
    )
    assert read() == small <= 12


def test_a_superseded_start_cannot_appear_current(case, material, supervisor):
    scope = target(case, "assembly")
    submitted = workspace(supervisor, **scope).assembly.start_token
    args = dict(actor=supervisor, case_id=case.pk, token=submitted)
    original = start_inventory(**args)
    assert start_inventory(**args) == original
    current = start(supervisor, case)
    with pytest.raises(ValidationError, match="inventory changed"):
        start_inventory(**args)
    assert workspace(supervisor, **scope).assembly.inventory_id == current
    assert Inventory.objects.count() == 2
