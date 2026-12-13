from decimal import Decimal
from io import StringIO
from secrets import token_hex

import pytest
from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.urls import reverse

from accounts.models import User
from accounts.setup import setup_lab
from cases.days import laboratory_date
from cases.seed import DEMO_NONGYN_CASE, DEMO_NONGYN_SOURCE, demo_cases, demo_submission
from cases.selectors import open_cases
from cases.services import accession_case
from cases.status import status_of
from cases.tests.test_correction_services import correct_part
from catalog.models import Stain
from catalog.services import update_stain
from core import demo
from core.management.commands.seed_demo import DEMO_LAB_NAME
from core.models import AuditEvent, Lab
from cytology import coverage
from cytology.models import PartRecord, Screening
from cytology.parts import part_records
from cytology.screening import preparations, record_screening
from cytology.workflow import has_workflow
from histology.checking import reject_slide
from histology.models import Block, Grossing, Slide
from histology.status import IN_HISTOLOGY, READY_FOR_REVIEW
from jobs.models import Notice
from reports.models import Report
from signout.models import Assignment

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def demo_env(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", token_hex(24))
    monkeypatch.setenv("DEMO_ADMIN_PASSWORD", token_hex(24))


def seed_demo():
    out = StringIO()
    call_command("seed_demo", verbosity=0, stdout=out, stderr=out)
    return out.getvalue()


def example():
    return demo_cases((DEMO_NONGYN_CASE,))[DEMO_NONGYN_CASE]


def pending_cases(actor):
    return list(open_cases(actor).filter(coverage.pending_screening()))


def test_demo_starts_with_one_case_to_screen_and_reseeding_preserves_visitor_work(client):
    seed_demo()
    case = example()
    actor = User.objects.get(username="demo_cytotechnologist")
    assert case.is_demonstration and pending_cases(actor) == [case.pk]
    assert status_of(actor, case.pk) == IN_HISTOLOGY
    (part,) = part_records(actor, case.pk)
    assert part.site_text == DEMO_NONGYN_SOURCE
    assert part.current.volume == "45.00" and part.current.volume_value == Decimal("45.00")
    assert part.current.adequacy == "Example adequacy entry for the demonstration."
    assert part.current.recorded_by_id == actor.pk
    assert PartRecord.objects.count() == 1
    assert Grossing.objects.filter(part__case=case).count() == 1
    assert Block.objects.filter(part__case=case).count() == 1
    assert Slide.objects.filter(part__case=case, checked_at__isnull=False).count() == 3

    smear, cell_block = preparations(actor, case.pk)
    assert smear.code == "A-1" and smear.current.recorded_by_id == actor.pk
    assert [slide.code for slide in smear.current.slides] == ["A-1"]
    assert smear.current.part_record_id == part.current.pk
    assert cell_block.code == "A1" and cell_block.pending and not cell_block.blocked
    assert [slide.code for slide in cell_block.slides] == ["A1-1", "A1-2"]
    assert Screening.objects.count() == 1
    assert not Assignment.objects.filter(case=case).exists()
    assert not Report.objects.filter(case=case).exists()
    assert not Notice.objects.filter(reference=case.number).exists()

    client.force_login(actor)
    assert client.get(reverse("cytology:case", args=[case.pk])).status_code == 200
    screen_url = reverse(
        "cytology:screening-action", args=[case.pk, "block", cell_block.block_id, "screen"]
    )
    assert client.get(screen_url).status_code == 200
    client.force_login(User.objects.get(username="demo_client_site"))
    assert client.get(screen_url).status_code == 403

    record_screening(
        actor=actor,
        case_id=case.pk,
        block_id=cell_block.block_id,
        evidence=cell_block.evidence,
        notes="Synthetic visitor screening entry.",
    )
    assert pending_cases(actor) == []
    assert status_of(actor, case.pk) == READY_FOR_REVIEW
    before = list(Screening.objects.order_by("pk").values())
    audit = list(AuditEvent.objects.filter(action__startswith="cytology.").values())
    seed_demo()
    assert list(Screening.objects.order_by("pk").values()) == before
    assert list(AuditEvent.objects.filter(action__startswith="cytology.").values()) == audit
    assert PartRecord.objects.count() == 1 and pending_cases(actor) == []


def test_the_seed_leaves_a_same_named_laboratory_and_account_outside_the_example():
    setup_lab(
        lab_name=DEMO_LAB_NAME,
        username="demo_cytotechnologist",
        email="fixture-owner@example.invalid",
        password=token_hex(24),
    )
    owner = User.objects.get(username="demo_cytotechnologist")
    before = owner.password
    seed_demo()
    owner.refresh_from_db()
    assert owner.password == before
    assert set(owner.groups.values_list("name", flat=True)) == {"admin"}
    assert not demo.is_sealed(Lab.objects.get())
    assert not PartRecord.objects.exists() and not Screening.objects.exists()


@pytest.mark.parametrize("unavailable", ["stain", "source", "slide"])
def test_the_seed_skips_unavailable_or_changed_facts(monkeypatch, unavailable):
    from histology import seed as histology_seed

    histology = histology_seed.seed_records

    def altered_demo(ctx):
        case = example()
        part = case.parts.get()
        if unavailable == "stain":
            stain = Stain.objects.get(code="CK7")
            update_stain(
                actor=User.objects.get(username="demo_supervisor"),
                stain_id=stain.pk,
                expected_revision=stain.revision,
                reason="Synthetic retirement before seeding the example.",
                is_active=False,
            )
        elif unavailable == "source":
            correct_part(
                User.objects.get(username="demo_client_services"),
                case,
                part,
                site_text="Synthetic corrected source",
            )
        histology(ctx)
        if unavailable == "slide":
            slide = Slide.objects.get(part=part, block=None)
            reject_slide(
                actor=User.objects.get(username="demo_histotechnologist"),
                case_id=case.pk,
                slide_id=slide.pk,
                expected_revision=slide.revision,
                reason="Synthetic rejection before screening was seeded.",
                to_cut_again=True,
            )

    with monkeypatch.context() as changed:
        changed.setattr(histology_seed, "seed_records", altered_demo)
        seed_demo()
    case = example()
    before = list(Slide.objects.filter(part__case=case).order_by("pk").values())
    assert not PartRecord.objects.exists() and not Screening.objects.exists()
    assert not any(slide["checked_at"] for slide in before)
    seed_demo()
    assert list(Slide.objects.filter(part__case=case).order_by("pk").values()) == before
    assert not PartRecord.objects.exists() and not Screening.objects.exists()


def test_a_case_with_the_same_reference_receives_no_demonstration_work():
    seed_demo()
    original = example()
    part = original.parts.get()
    receipt = accession_case(
        actor=User.objects.get(username="demo_client_services"),
        client=original.client_id,
        patient=original.patient_id,
        case_type=original.case_type_id,
        priority=original.priority_id,
        collected_on=original.collected_on,
        received_at=original.received_at,
        received_via=original.received_via,
        submitter_reference=DEMO_NONGYN_CASE,
        parts=[
            {
                "site_text": DEMO_NONGYN_SOURCE,
                "procedure": part.procedure_id,
                "fixative": part.fixative_id,
            }
        ],
    )
    assert not receipt.is_demonstration
    seed_demo()
    assert example().pk == original.pk
    actor = User.objects.get(username="demo_cytotechnologist")
    assert pending_cases(actor) == [original.pk]
    assert not preparations(actor, receipt.pk)
    assert part_records(actor, receipt.pk)[0].current is None


@pytest.mark.django_db(transaction=True)
def test_reseed_leaves_demonstration_material_on_the_legacy_route(
    accessioner, other_clinic, patient, nongyn, routine, punch, formalin, received
):
    executor = MigrationExecutor(connection)
    heads = executor.loader.graph.leaf_nodes()
    try:
        executor.migrate([("cytology", None)])
        old = accession_case(
            actor=accessioner,
            client=other_clinic,
            patient=patient,
            case_type=nongyn,
            priority=routine,
            collected_on=laboratory_date(received),
            received_at=received,
            received_via="courier",
            demonstration=True,
            submission_id=demo_submission(DEMO_NONGYN_CASE),
            submitter_reference=DEMO_NONGYN_CASE,
            parts=[{"site_text": DEMO_NONGYN_SOURCE, "procedure": punch, "fixative": formalin}],
        )
    finally:
        MigrationExecutor(connection).migrate(heads)

    seed_demo()
    case = example()
    assert case.pk == old.pk and not has_workflow(case.pk)
    slides = Slide.objects.filter(part__case=case).order_by("pk")
    before = list(slides.values())
    assert len(before) == 3 and not any(slide["checked_at"] for slide in before)
    seed_demo()
    assert list(slides.values()) == before and not has_workflow(case.pk)
    assert not PartRecord.objects.exists() and not Screening.objects.exists()
