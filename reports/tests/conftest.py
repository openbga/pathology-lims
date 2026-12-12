"""Fixtures of the report tests: the sign-out fixtures (accounts by role, a patient with an
identifier, a two-part case ready for review), the laboratory's profile, a pathologist who may
sign out cases, the case assigned to them with a diagnosis for each part, and the request a
signature is made in. Synthetic data only."""

from contextlib import contextmanager

import pytest
from allauth.core import context
from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.test import RequestFactory

from accounts.roles import SIGN_OUT_CAPABILITY
from cases.tests.conftest import PASSWORD
from core.models import Lab
from reports.selectors import preview_content
from reports.services import sign_out
from signout.diagnosis import save_diagnosis
from signout.services import assign_case
from signout.tests.conftest import *  # noqa: F403 - the case, histology and accession fixtures

IDENTIFIER_VALUE = "ZZ-ID-90417"


@pytest.fixture
def fresh_limits(db):
    """The failed sign-in limit counts in the shared cache: start and end each test afresh."""
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def renderer():
    """WeasyPrint's system libraries (Pango, HarfBuzz): skip where they are missing, unless
    REQUIRE_WEASYPRINT=1 (continuous integration, the container), where it fails instead
    (tests/test_pdf.py)."""
    import os

    from core import pdf

    # The application imported the renderer at its start (core.apps): only its outcome is read.
    error = pdf.renderer_error()
    if error is not None:
        if os.environ.get("REQUIRE_WEASYPRINT") == "1":
            raise error
        pytest.skip(f"WeasyPrint system libraries unavailable: {str(error)[:80]}")


def poppler_program(name):
    """The path of a Poppler program (pdftotext, pdffonts, pdftoppm) that reads a finished PDF.
    Where it is missing the test skips, unless REQUIRE_WEASYPRINT=1 (continuous integration, which
    installs poppler-utils), where it fails: a skipped proof there is no proof."""
    import os
    import shutil

    path = shutil.which(name)
    if path is None:
        message = f"Poppler's {name} is needed to read the finished PDF."
        if os.environ.get("REQUIRE_WEASYPRINT") == "1":
            pytest.fail(message)
        pytest.skip(message)
    return path


@pytest.fixture
def lab(db):
    return Lab.objects.update_or_create(
        pk=1,
        defaults={
            "name": "Example Pathology Laboratory",
            "address_line1": "1 Example Way",
            "city": "Exampleton",
            "region": "Example Region",
            "postal_code": "EX1 2PL",
            "country": "Exampleland",
        },
    )[0]


def grant_sign_out(user):
    user.user_permissions.add(
        Permission.objects.get(codename=SIGN_OUT_CAPABILITY, content_type__app_label="accounts")
    )
    return user


@pytest.fixture
def signer(make_user, fresh_limits):  # noqa: F405
    """A pathologist who may sign out cases, without Can view patient information."""
    return grant_sign_out(make_user("signer", "pathologist"))


@pytest.fixture
def viewer_signer(make_user):  # noqa: F405
    """A pathologist who may sign out cases and view patient information."""
    return grant_sign_out(make_user("signer-viewer", "pathologist", grant=True))


@pytest.fixture
def identified(patient, mrn, supervisor):  # noqa: F405
    """`patient` with an identifier (an invented value)."""
    from patients.services import add_identifier

    add_identifier(
        actor=supervisor,
        patient_id=patient.pk,
        scheme=mrn.pk,
        issuer="Example General Hospital",
        value=IDENTIFIER_VALUE,
    )
    return patient


@pytest.fixture
def assigned(supervisor, ready_case, signer, lab):  # noqa: F405
    """`ready_case` (parts A and B, both grossed with no block), assigned to `signer`."""
    assign_case(actor=supervisor, case_id=ready_case.pk, pathologist=signer.pk, seen=None)
    return ready_case


def part_ids(case):
    return list(case.parts.order_by("sequence").values_list("pk", flat=True))


@pytest.fixture
def drafted(assigned, signer):
    """`assigned`, with a diagnosis covering part A and one covering part B."""
    first, second = part_ids(assigned)
    save_diagnosis(
        actor=signer,
        case_id=assigned.pk,
        parts=[first],
        text="Compound melanocytic nevus.",
        microscopic="Nests of bland melanocytes.",
        comment="Margins clear.",
    )
    save_diagnosis(actor=signer, case_id=assigned.pk, parts=[second], text="Seborrheic keratosis.")
    return assigned


def request_of(user):
    request = RequestFactory().post("/reports/sign/", REMOTE_ADDR="192.0.2.10")
    request.user = user
    request.session = {}
    return request


@contextmanager
def signed_in(user):
    """The request a signature is made in: `user` signed in on it (allauth's request context)."""
    request = request_of(user)
    with context.request_context(request):
        yield request


def seen_by(user, case):
    return preview_content(user, case.pk).seen


def sign(user, case, *, password=PASSWORD, otp=None, seen=None, request_user=None):
    """Sign out `case` as `user` with what they typed, the checksum previewed by default."""
    seen = seen_by(user, case) if seen is None else seen
    with signed_in(request_user or user):
        return sign_out(actor=user, case_id=case.pk, password=password, otp=otp, seen=seen)


def nothing_signed():
    """No report, version, file, sign-off or sign-out event was written."""
    from core.models import AuditEvent, SignOff
    from reports.models import Report, ReportFile, ReportVersion

    assert not Report.objects.exists()
    assert not ReportVersion.objects.exists()
    assert not ReportFile.objects.exists()
    assert not SignOff.objects.exists()
    assert not AuditEvent.objects.filter(object_type__startswith="reports.").exists()
    return True


@pytest.fixture
def slide_case(
    accessioner,  # noqa: F405
    accession_args,  # noqa: F405
    punch,  # noqa: F405
    formalin,  # noqa: F405
    assistant,  # noqa: F405
    histotechnologist,  # noqa: F405
    supervisor,  # noqa: F405
    he,  # noqa: F405
    signer,
    lab,
):
    """A one-part case with a block and one slide, stained and checked (Ready for review),
    assigned to `signer` with a diagnosis of its part. Returns (case, slide)."""
    from histology.checking import record_checked, record_stained
    from histology.microtomy import Cut, cut_slides
    from histology.models import Block
    from histology.services import gross_part
    from histology.tests.helpers import accession_case

    case = accession_case(
        actor=accessioner,
        **accession_args(
            parts=[{"site_text": "Skin, back", "procedure": punch, "fixative": formalin}]
        ),
    )
    part = case.parts.get()
    gross_part(
        actor=assistant,
        case_id=case.pk,
        part_id=part.pk,
        description="Received in formalin, an ellipse 12 mm.",
        submission="entire",
        tissue_kept=False,
        blocks=["Bisected"],
    )
    block = Block.objects.get(part=part)
    (slide,) = cut_slides(
        actor=histotechnologist,
        case_id=case.pk,
        cuts=[Cut(block.pk, 1, 1)],
        kind="initial",
        stain=he.pk,
    )
    record_stained(actor=histotechnologist, case_id=case.pk, slides=[slide.pk])
    record_checked(actor=histotechnologist, case_id=case.pk, slides=[slide.pk])
    assign_case(actor=supervisor, case_id=case.pk, pathologist=signer.pk, seen=None)
    save_diagnosis(actor=signer, case_id=case.pk, parts=[part.pk], text="Dermatofibroma.")
    slide.refresh_from_db()
    return case, slide
