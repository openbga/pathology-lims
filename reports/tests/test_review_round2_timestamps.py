"""An issued report's stored signing time must remain readable on the version page (review round
2, the reviewer's module adopted; SO15: the database accepts only the one form of an instant the
application writes and reads)."""

import re
from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from core.signoffs import name_of
from reports.content import build, laboratory_display, local_instant, signed
from reports.render import render_pdf
from reports.tests.conftest import *  # noqa: F403 - the sign-out fixtures
from reports.tests.test_database import (  # noqa: F401 - rolled_back: an autouse fixture
    at_commit,
    document_of,
    insert_file,
    insert_version,
    rolled_back,
)


@pytest.mark.django_db
def test_an_issued_timestamp_with_a_space_separator_is_readable(client, drafted, signer, renderer):
    instant = timezone.now()
    document = signed(
        build(drafted.pk), signer_id=signer.pk, signer_name=name_of(signer), signed_at=instant
    )
    pdf = render_pdf(document)
    checksum = sha256(pdf).hexdigest()
    original = document["signature"]["signed_at"]
    document["signature"]["signed_at"] = datetime.fromisoformat(original).isoformat(sep=" ")
    try:
        with transaction.atomic():
            version_pk, _ = insert_version(
                drafted, signer, at=instant, document=document, facts={"pdf_sha256": checksum}
            )
            insert_file(version_pk, pdf=pdf, sha=checksum)
            at_commit()
    except IntegrityError as exc:
        assert exc.__cause__.diag.constraint_name == "reports_reportversion_ties_its_release"
        return
    client.force_login(signer)
    page = client.get(reverse("reports:version", args=[f"{drafted.number}-R1"]))
    assert page.status_code == 200 and laboratory_display(original) in page.content.decode()


# --- Neighbours: the one form, on both instants and on the writer's side -------------------------

FORM = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}[+-]\d{2}:\d{2}$")
VARIANTS = {
    "space": lambda text: text.replace("T", " "),
    "lower-case t": lambda text: text.replace("T", "t"),
    "Z": lambda text: text[:-6] + "Z" if text.endswith("+00:00") else None,
    "no offset": lambda text: text[:-6],
    "offset without colon": lambda text: text[:-3] + text[-2:],
    "milliseconds": lambda text: text[:23] + text[26:],
    "no fraction": lambda text: text[:19] + text[26:],
    "nanoseconds": lambda text: text[:26] + "000" + text[26:],
}


def written(case, signer, at, *, signed_at=None, received_at=None):
    document = document_of(case, signer, number=f"{case.number}-R1", at=at)
    if signed_at is not None:
        document["signature"]["signed_at"] = signed_at
    if received_at is not None:
        document["case"]["received_at"] = received_at
    return document


@pytest.mark.django_db
@pytest.mark.parametrize("instant", ["signed_at", "received_at"])
@pytest.mark.parametrize("variant", sorted(VARIANTS))
def test_the_database_refuses_every_other_form_of_an_instant(
    another_case, signer, instant, variant
):
    at = (timezone.now() - timedelta(seconds=5)).replace(tzinfo=UTC)
    canonical = (at if instant == "signed_at" else another_case.received_at).isoformat(
        timespec="microseconds"
    )
    other = VARIANTS[variant](canonical)
    if other is None:
        pytest.skip("this variant needs a UTC instant")
    assert not FORM.match(other)
    with pytest.raises(IntegrityError) as refused, transaction.atomic():
        insert_version(
            another_case,
            signer,
            at=at,
            document=written(another_case, signer, at, **{instant: other}),
        )
    assert refused.value.__cause__.diag.constraint_name == "reports_reportversion_ties_its_release"


@pytest.mark.django_db
@pytest.mark.parametrize("instant", ["signed_at", "received_at"])
def test_the_database_refuses_another_instant_in_the_one_form(another_case, signer, instant):
    at = timezone.now() - timedelta(seconds=5)
    other = (at - timedelta(minutes=1)).isoformat(timespec="microseconds")
    with pytest.raises(IntegrityError), transaction.atomic():
        insert_version(
            another_case,
            signer,
            at=at,
            document=written(another_case, signer, at, **{instant: other}),
        )


@pytest.mark.django_db
@pytest.mark.parametrize("zone", ["UTC", "America/New_York", "Asia/Kathmandu", "Pacific/Chatham"])
def test_the_one_form_in_any_offset_is_accepted(another_case, signer, settings, zone):
    settings.TIME_ZONE = zone
    at = (timezone.now() - timedelta(seconds=5)).replace(microsecond=0)
    document = written(
        another_case,
        signer,
        at,
        signed_at=local_instant(at),
        received_at=local_instant(another_case.received_at),
    )
    assert FORM.match(document["signature"]["signed_at"])
    assert FORM.match(document["case"]["received_at"])
    version_pk, _ = insert_version(another_case, signer, at=at, document=document)
    insert_file(version_pk)
    at_commit()


def test_the_writer_writes_only_the_one_form(settings):
    for zone in ("UTC", "America/New_York", "Asia/Kathmandu", "Pacific/Chatham"):
        settings.TIME_ZONE = zone
        for moment in (
            datetime(2026, 1, 1, tzinfo=UTC),
            datetime(2026, 11, 1, 5, 30, 0, 1, tzinfo=UTC),
            datetime(2026, 7, 15, 23, 59, 59, 999999, tzinfo=UTC),
        ):
            assert FORM.match(local_instant(moment)), (zone, moment)
