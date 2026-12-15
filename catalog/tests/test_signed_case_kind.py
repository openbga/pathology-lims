"""A surgical or consultation type stays editable until its first signed report."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.urls import reverse

from catalog.models import CaseKind, CaseType
from catalog.services import SIGNED_KIND_FIXED
from core.models import AuditEvent, SignOff
from cytology.tests.test_rescreen_concurrency import competing
from reports import services
from reports.models import ReportFile, ReportVersion
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import *  # noqa: F403 - synthetic signing fixtures
from reports.tests.conftest import sign
from reports.tests.test_review_round1_handoffs import WAIT, backend_pid, submit, wait_for_block
from reports.tests.test_review_round1_storage import archive

from .kinds import CASE_TYPE

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("synthetic_pdf")]


@pytest.mark.parametrize("start", [CaseKind.SURGICAL, CaseKind.CONSULTATION])
def test_first_signature_while_editing_fixes_the_kind_only(
    client, supervisor, surgical, drafted, signer, start
):
    target = CaseKind.CONSULTATION if start == CaseKind.SURGICAL else CaseKind.SURGICAL
    case_type = surgical
    if start != surgical.kind:
        case_type = CASE_TYPE.change(supervisor, surgical, kind=start)
    client.force_login(supervisor)
    url = reverse("catalog:case-type-edit", args=[case_type.pk])
    edit = client.get(url).context["form"]
    assert "first signed report" in edit.fields["kind"].help_text
    sign(signer, drafted)
    signed = archive(ReportVersion, ReportFile, SignOff)
    before = archive(CaseType, AuditEvent)
    with pytest.raises(ValidationError) as refused:
        CASE_TYPE.change(supervisor, case_type, kind=target)
    assert refused.value.message_dict == {"kind": [SIGNED_KIND_FIXED]}
    with pytest.raises(IntegrityError, match="signed report"), transaction.atomic():
        CaseType.objects.filter(pk=case_type.pk).update(kind=target)
    response = client.post(
        url, {**edit.initial, "kind": target, "name": "New name", "reason": "Change the list."}
    )
    assert response.status_code == 200
    assert response.context["form"].errors == {"kind": [SIGNED_KIND_FIXED]}
    assert response.context["form"]["name"].value() == "New name"
    assert archive(*before) == before
    retired = CASE_TYPE.change(supervisor, case_type, name="New name", is_active=False)
    assert retired.kind == start and not retired.is_active
    assert archive(*signed) == signed


@pytest.mark.parametrize("sql", [False, True], ids=["catalog", "database"])
@pytest.mark.parametrize("commit", [True, False])
def test_kind_change_rechecks_after_first_issue(
    supervisor, surgical, signer, drafted, monkeypatch, sql, commit
):
    target = CaseKind.CONSULTATION
    change = (
        partial(CaseType.objects.filter(pk=surgical.pk).update, kind=target)
        if sql
        else partial(CASE_TYPE.change, supervisor, surgical, kind=target)
    )
    write = services._write
    pending = []
    with ThreadPoolExecutor(max_workers=1) as pool:

        def hold_issue(*args, **kwargs):
            result = write(*args, **kwargs)
            pid, waiting = submit(pool, change)
            wait_for_block(pid, backend_pid(), waiting)
            pending.append(waiting)
            if not commit:
                raise RuntimeError("Roll back issue")
            return result

        monkeypatch.setattr(services, "_write", hold_issue)
        if commit:
            sign(signer, drafted)
            with pytest.raises(IntegrityError if sql else ValidationError, match="signed report"):
                pending[0].result(timeout=WAIT)
        else:
            with pytest.raises(RuntimeError, match="Roll back issue"):
                sign(signer, drafted)
            pending[0].result(timeout=WAIT)
    surgical.refresh_from_db()
    assert surgical.kind == (CaseKind.SURGICAL if commit else target)
    assert ReportVersion.objects.exists() is commit


@pytest.mark.parametrize("commit", [True, False])
def test_first_issue_waits_for_the_kind_change(supervisor, surgical, signer, drafted, commit):
    competing(
        partial(CASE_TYPE.change, supervisor, surgical, kind=CaseKind.CONSULTATION),
        partial(sign, signer, drafted),
        rollback=not commit,
    )
    assert ReportVersion.objects.get().report.case_id == drafted.pk
    with connection.cursor() as cursor:
        cursor.execute("SELECT case_id, kind FROM cytology_correlation_sources")
        assert cursor.fetchall() == ([] if commit else [(drafted.pk, "histology")])


@pytest.mark.parametrize("level", ["REPEATABLE READ", "SERIALIZABLE"])
def test_kind_change_cannot_rely_on_an_old_snapshot(surgical, level):
    with pytest.raises(IntegrityError, match="READ COMMITTED"), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL " + level)
        CaseType.objects.filter(pk=surgical.pk).update(kind=CaseKind.CONSULTATION)
