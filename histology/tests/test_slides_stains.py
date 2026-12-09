"""Slides and their stains: the catalog revision kept, the default filled in, the lock order with
a change of the stain, retired stains refused."""

import threading

import pytest
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.urls import reverse

from catalog.models import StainRevision
from catalog.services import update_stain
from histology.microtomy import Cut, cut_slides, prepare_from_part
from histology.models import Block, Slide


@pytest.fixture
def blocks(grossed, parts):
    return list(Block.objects.filter(part=parts[0]).order_by("number"))


def test_a_slide_keeps_the_revision_its_stain_had(histotechnologist, supervisor, case, blocks, he):
    first = cut_slides(
        actor=histotechnologist,
        case_id=case.pk,
        cuts=[Cut(blocks[0].pk, 1, 1)],
        kind="initial",
        stain=he.pk,
    )[0]
    assert first.stain_revision == StainRevision.objects.get(stain=he, sequence=1)
    update_stain(
        actor=supervisor,
        stain_id=he.pk,
        expected_revision=he.revision,
        reason="Renamed",
        name="H&E routine",
        kind="routine",
        needs_control=False,
        note="",
        is_default=True,
        is_active=True,
    )
    second = cut_slides(
        actor=histotechnologist,
        case_id=case.pk,
        cuts=[Cut(blocks[0].pk, 2, 1)],
        kind="level",
        stain=he,
    )[0]
    first.refresh_from_db()
    assert first.stain_revision.sequence == 1
    assert second.stain_revision.sequence == 2


def test_stain_rules(histotechnologist, supervisor, case, parts, blocks, he, pas):
    with pytest.raises(ValidationError, match="Choose the stain"):
        cut_slides(
            actor=histotechnologist, case_id=case.pk, cuts=[Cut(blocks[0].pk, 1, 1)], kind="initial"
        )
    with pytest.raises(ValidationError, match="unstained slide has no stain"):
        cut_slides(
            actor=histotechnologist,
            case_id=case.pk,
            cuts=[Cut(blocks[0].pk, 1, 1)],
            kind="unstained",
            stain=he.pk,
        )
    update_stain(
        actor=supervisor,
        stain_id=pas.pk,
        expected_revision=pas.revision,
        reason="Not used",
        name=pas.name,
        kind=pas.kind,
        needs_control=False,
        note="",
        is_default=False,
        is_active=False,
    )
    with pytest.raises(ValidationError, match="active stain"):
        cut_slides(
            actor=histotechnologist,
            case_id=case.pk,
            cuts=[Cut(blocks[0].pk, 1, 1)],
            kind="initial",
            stain=pas.pk,
        )
    with pytest.raises(ValidationError, match="active stain"):
        cut_slides(
            actor=histotechnologist,
            case_id=case.pk,
            cuts=[Cut(blocks[0].pk, 1, 1)],
            kind="initial",
            stain=999999,
        )
    made = prepare_from_part(
        actor=histotechnologist,
        case_id=case.pk,
        part_id=parts[1].pk,
        first=1,
        count=2,
        kind="touch",
        stain=he.pk,
    )
    assert [slide.number for slide in made] == [1, 2] and made[0].block is None
    with pytest.raises(ValidationError, match="A-1, not B-1|B-3, not B-1"):
        prepare_from_part(
            actor=histotechnologist,
            case_id=case.pk,
            part_id=parts[1].pk,
            first=1,
            count=1,
            kind="smear",
            stain=he.pk,
        )
    assert Slide.objects.count() == 2


def test_the_forms_fill_in_the_default_stain_and_show_it(
    client, histotechnologist, case, blocks, he, pas
):
    client.force_login(histotechnologist)
    url = reverse("histology:cut", args=[case.pk, blocks[0].pk])
    page = client.get(url)
    assert page.context["form"]["stain"].value() == f"{he.pk}.1"  # the stain and its revision
    answer = client.post(
        url, {"first": "1", "count": "1", "kind": "deeper", "stain": f"{pas.pk}.1"}
    )
    assert answer.status_code == 302
    # An unstained slide drops the stain left filled in.
    answer = client.post(
        url, {"first": "2", "count": "1", "kind": "unstained", "stain": f"{he.pk}.1"}
    )
    assert answer.status_code == 302
    assert list(
        Slide.objects.order_by("number").values_list("stain_revision__stain__code", flat=True)
    ) == ["PAS", None]
    page = client.get(reverse("histology:slides", args=[case.pk])).content.decode()
    assert "Periodic acid-Schiff (PAS)" in page


@pytest.mark.django_db(transaction=True)
def test_a_cut_and_a_change_of_its_stain_never_deadlock(
    histotechnologist, supervisor, case, blocks, he, pas
):
    """The cut holds the stain FOR SHARE before the case; moving the default locks the stains
    FOR UPDATE in ascending id and never a case. One waits for the other."""
    barrier = threading.Barrier(2)
    errors = []

    def cut():
        try:
            barrier.wait()
            cut_slides(
                actor=histotechnologist,
                case_id=case.pk,
                cuts=[Cut(blocks[0].pk, 1, 1)],
                kind="initial",
                stain=pas.pk,
            )
        except Exception as exc:  # noqa: BLE001 - collected for the assertion
            errors.append(exc)
        finally:
            connection.close()

    def move():
        try:
            barrier.wait()
            with transaction.atomic():
                current = type(pas).objects.get(pk=pas.pk)
                update_stain(
                    actor=supervisor,
                    stain_id=pas.pk,
                    expected_revision=current.revision,
                    reason="Default now",
                    name=pas.name,
                    kind=pas.kind,
                    needs_control=False,
                    note="",
                    is_default=True,
                    is_active=True,
                )
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            connection.close()

    threads = [threading.Thread(target=cut), threading.Thread(target=move)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert not errors, errors
    assert Slide.objects.get().stain_revision.stain_id == pas.pk


def test_the_database_keeps_a_slides_stain(histotechnologist, case, parts, blocks, he):
    from django.db import DatabaseError

    slide = cut_slides(
        actor=histotechnologist,
        case_id=case.pk,
        cuts=[Cut(blocks[0].pk, 1, 1)],
        kind="initial",
        stain=he.pk,
    )[0]
    with connection.cursor() as cursor:
        with pytest.raises(DatabaseError, match="kind and stain"), transaction.atomic():
            cursor.execute(
                "UPDATE histology_slide SET stain_revision_id = NULL WHERE id = %s", [slide.pk]
            )
        with pytest.raises(DatabaseError, match="slide_stained_unless_unstained"):
            with transaction.atomic():
                cursor.execute(
                    "INSERT INTO histology_slide (part_id, block_id, number, kind, cut_at, "
                    "cut_by_id, revision) VALUES (%s, %s, 2, 'level', now(), %s, 1)",
                    [parts[0].pk, blocks[0].pk, histotechnologist.pk],
                )
