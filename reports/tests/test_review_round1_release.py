"""Neighbours of review round 1's SO03 (reports 0004): every raw writer of a release must write a
version whose content is its case's and its sign-off's, and whose sign-off is intact; the SQL check
of a sign-off never passes one core.signoffs.intact() rejects. Synthetic data only."""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from datetime import timezone as fixed

import pytest
from django.db import DatabaseError, connection, transaction
from django.utils import timezone

from core import signoffs
from core.models import SignOff
from reports.models import ReportVersion
from reports.tests.conftest import *  # noqa: F403
from reports.tests.test_database import (  # noqa: F401 - rolled_back: an autouse fixture
    at_commit,
    insert_file,
    insert_version,
    rolled_back,
)

pytestmark = pytest.mark.django_db

RULE = "reports_reportversion_ties_its_release"
SIGNED_AT = datetime(2026, 12, 10, 14, 5, 6, 789012, tzinfo=UTC)


def refused(match, *args, **kwargs):
    with pytest.raises(DatabaseError, match=match) as caught, transaction.atomic():
        insert_version(*args, **kwargs)
    assert not ReportVersion.objects.exists()
    return caught.value


@pytest.mark.parametrize(
    "document",
    [
        {"format": "pl.report/2"},
        {"version": {"number": "X", "sequence": 1, "kind": "original"}},
        {"version": {"number": None, "sequence": 1}},
        {"case": {"number": "S26-999999"}},
        {"case": {}},
        {"patient": {"number": "PT-999999"}},
        {"patient": None},
        {"signature": None},
    ],
    ids=[
        "format",
        "version",
        "version-keys",
        "case",
        "no-case",
        "patient",
        "no-patient",
        "unsigned",
    ],
)
def test_the_content_names_its_own_version_case_and_patient(another_case, signer, document):
    error = refused("content is its own", another_case, signer, document=document)
    assert error.__cause__.diag.constraint_name == RULE


def signature_of(signer, at, **changes):
    signature = {
        "meaning": "Signed out",
        "signer": {"id": signer.pk, "name": signoffs.name_of(signer)},
        "signed_at": at.isoformat(timespec="microseconds"),
    }
    for key, value in changes.items():
        if key in ("id", "name"):
            signature["signer"] = {**signature["signer"], key: value}
        else:
            signature[key] = value
    return signature


@pytest.mark.parametrize(
    "changes",
    [
        {"id": 999999},
        {"id": "{pk}"},
        {"name": "Another Name"},
        {"meaning": "Approved"},
        {"signed_at": "2001-01-01T00:00:00+00:00"},
        {"signed_at": "not a time"},
    ],
    ids=["signer", "signer-as-text", "name", "meaning", "time", "not-a-time"],
)
def test_the_signature_is_the_sign_offs(another_case, signer, changes):
    at = timezone.now() - timedelta(seconds=5)
    changes = {
        key: value.format(pk=signer.pk) if isinstance(value, str) else value
        for key, value in changes.items()
    }
    refused(
        "content is its own",
        another_case,
        signer,
        at=at,
        document={"signature": signature_of(signer, at, **changes)},
    )


def test_the_same_signing_time_in_another_offset_is_the_same_time(another_case, signer):
    at = timezone.now() - timedelta(seconds=5)
    shown = at.astimezone(fixed(timedelta(hours=5, minutes=45)))
    version_id, _ = insert_version(
        another_case,
        signer,
        at=at,
        document={"signature": {**signature_of(signer, at), "signed_at": shown.isoformat()}},
    )
    insert_file(version_id)
    at_commit()
    assert ReportVersion.objects.get().pk == version_id


# --- core.signoffs.intact() in SQL --------------------------------------------------------------


def stored(signer, content, **columns):
    """A sign-off row with exactly `content` (and its checksum unless `columns` give one)."""
    values = {
        "record_type": "reports.reportversion",
        "record_id": 18,
        "meaning": "signed_out",
        "signed_by_id": signer.pk,
        "signer_name": signoffs.name_of(signer),
        "signer_username": signer.username,
        "signer_roles": signoffs.roles_label(signer),
        "signed_at": SIGNED_AT,
        "content": content,
        "checksum": hashlib.sha256(content.encode()).hexdigest(),
        **columns,
    }
    return SignOff.objects.create(**values)


def sql_intact(row):
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT reports_signoff_is_intact(s) FROM core_signoff AS s WHERE id = %s", [row.pk]
        )
        return cursor.fetchone()[0]


def written(account, **changes):
    """The content sign() writes for a sign-off of version 18, with `changes` to its keys."""
    document = {
        "meaning": "signed_out",
        "record": {
            "case": "S26-000123",
            "content_sha256": "a" * 64,
            "pdf_sha256": "b" * 64,
            "version": "S26-000123-R1",
        },
        "record_id": 18,
        "record_type": "reports.reportversion",
        "signed_at": "2026-12-10T14:05:06.789012+00:00",
        "signer": {
            "id": account.pk,
            "name": signoffs.name_of(account),
            "roles": signoffs.roles_label(account),
            "username": account.username,
        },
    }
    for key, value in changes.items():
        if key.startswith("signer."):
            document["signer"] = {**document["signer"], key[7:]: value}
        elif value is None:
            document.pop(key)
        else:
            document[key] = value
    return json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def variants(signer):
    base = written(signer)
    pk = signer.pk
    return {
        "as written": base,
        "spaced": json.dumps(json.loads(base), indent=2),
        "id as decimal": base.replace('"record_id":18', '"record_id":18.0'),
        "id as exponent": base.replace('"record_id":18', '"record_id":1.8e1'),
        "id as text": base.replace('"record_id":18', '"record_id":"18"'),
        "id as true": base.replace('"record_id":18', '"record_id":true'),
        "signer as decimal": base.replace(f'"id":{pk}', f'"id":{pk}.0'),
        "duplicate id, last right": base.replace('"record_id":18', '"record_id":7,"record_id":18'),
        "duplicate id, last wrong": base.replace('"record_id":18', '"record_id":18,"record_id":7'),
        "time in Z": base.replace("+00:00", "Z"),
        "time without microseconds": base.replace(".789012", ""),
        "other meaning": written(signer, meaning="approved"),
        "other name": written(signer, **{"signer.name": "Someone Else"}),
        "name as list": written(signer, **{"signer.name": ["x"]}),
        "no signer": written(signer, signer=None),
        "signer as text": written(signer, signer="nobody"),
        "extra key": written(signer, extra="x"),
        "missing record": written(signer, record=None),
        "deep facts": written(signer, record={"case": [[[[["S26"]]]]]}),
        "NaN in facts": base.replace('"case":"S26-000123"', '"case":NaN'),
        "lone surrogate": base.replace('"case":"S26-000123"', '"case":"\\ud800"'),
        "escaped key": base.replace('"record_id"', '"record\\u005fid"'),
        "not json": "{not json",
        "array": "[]",
    }


def test_the_sql_check_never_passes_a_sign_off_intact_refuses(signer):
    results = {}
    for label, content in variants(signer).items():
        row = stored(signer, content)
        results[label] = (sql_intact(row), signoffs.intact(SignOff.objects.get(pk=row.pk)))
    passed_in_sql_only = [label for label, (sql, python) in results.items() if sql and not python]
    assert not passed_in_sql_only, passed_in_sql_only
    assert results["as written"] == (True, True)
    assert results["spaced"] == (True, True)
    assert results["duplicate id, last right"] == (True, True)
    for label in ("id as decimal", "id as exponent", "id as text", "id as true", "time in Z"):
        assert results[label] == (False, False), label
    assert results["deep facts"][0] is False


def test_a_stale_checksum_or_another_column_is_not_intact(signer):
    content = written(signer)
    for columns in (
        {"checksum": "0" * 64},
        {"signer_name": "Someone Else"},
        {"signer_username": "someone"},
        {"signer_roles": "Supervisor"},
        {"record_id": 19},
        {"meaning": "approved"},
        {"signed_at": SIGNED_AT.replace(microsecond=0)},
    ):
        row = stored(signer, content, **columns)
        assert (sql_intact(row), signoffs.intact(SignOff.objects.get(pk=row.pk))) == (
            False,
            False,
        ), columns
