"""Private input ends at intake, including refusals before the PDF can be inspected."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import QueryDict
from django.urls import reverse
from django.utils.datastructures import MultiValueDict

from attachments.models import Attachment, AttachmentBlob
from attachments.tests.conftest import PDF
from referrals import dispatch, source_files, sources
from referrals import source_selectors as read
from referrals.models import Source
from referrals.source_forms import ReceiveForm
from referrals.source_models import NUMBER_MAX
from stations.tests.conftest import *  # noqa: F403

from .test_dispatch import correction
from .test_dispatch import outside as outside
from .test_source_pages import CHANGE, payload, private_free, upload_file, url
from .test_sources import NAME, NUMBER, intake
from .test_sources import sent as sent

pytestmark = pytest.mark.django_db

EXTRA = "PrivateSyntheticExtra.pdf"
TEXT = "private-text-upload"
LONG = NUMBER * (NUMBER_MAX // len(NUMBER) + 1)


def no_inspection(*args, **kwargs):
    pytest.fail("An early refusal must not inspect the submitted bytes.")


def assert_forgotten(form):
    for field in ("report_number", "upload"):
        assert field not in form.data and field not in form.cleaned_data
    assert not form.files
    for errors in form.errors.as_data().values():
        assert all(error.params is None for error in errors)
    shown = repr((form.data, form.cleaned_data, form.errors.as_data())) + form.as_p()
    assert not any(value in shown for value in (NUMBER.strip(), NAME, TEXT, EXTRA, "%PDF"))


def assert_request_minimized(request):
    assert "report_number" not in request.POST and "upload" not in request.POST
    for _field, files in request.FILES.lists():
        for file in files:
            assert file.name in (source_files.FILENAME, "unaccepted")
            assert all(value not in repr(file) for value in (NAME, EXTRA, TEXT))
            assert file.content_type == "application/octet-stream"
            assert file.charset is file.content_type_extra is None
    for handler in request.upload_handlers:
        assert handler.file_name is handler.content_type is None
        assert handler.charset is handler.content_type_extra is None
    assert TEXT not in str(request.POST)


def test_receipt_errors_keep_the_rule_and_code_without_the_refused_number(sent, supervisor):
    page = read.history(supervisor, sent.case_id, sent.pk)
    data = QueryDict(mutable=True)
    data.update(
        token=page.token, report_number=LONG, laboratory_codes=sent.laboratory_revision.code
    )
    file = upload_file()
    form = ReceiveForm(data, MultiValueDict({"upload": [file]}), history=page)
    assert not form.is_valid()
    (error,) = form.errors.as_data()["report_number"]
    assert error.params is None
    form.forget_private()
    assert_forgotten(form)
    (error,) = form.errors.as_data()["report_number"]
    assert error.code == "max_length" and str(NUMBER_MAX) in error.messages[0]
    assert file.name == source_files.FILENAME
    assert form.data["laboratory_codes"] == sent.laboratory_revision.code
    assert form.data["token"] == page.token
    form.add_error(
        "upload", ValidationError("File %(value)s refused.", code="bad", params={"value": NAME})
    )
    (error,) = form.errors.as_data()["upload"]
    assert error.code == "bad" and NAME not in error.messages[0]
    assert_forgotten(form)


@pytest.mark.parametrize("failure", ["stale", "blank", "labs", "denied", "multiple"])
def test_service_discards_all_names_before_an_early_refusal(
    sent, supervisor, accessioner, failure, monkeypatch
):
    fields = intake(supervisor, sent)
    files = [fields["upload"]]
    if failure == "stale":
        dispatch.correct(**correction(supervisor, sent, test="Changed request"))
    elif failure == "blank":
        fields["report_number"] = "   "
    elif failure == "labs":
        fields["laboratory_revision_ids"] = []
    elif failure == "denied":
        fields["actor"] = accessioner
    else:
        files.append(upload_file(name=EXTRA))
        fields["upload"] = files
    monkeypatch.setattr(source_files, "inspect_upload", no_inspection)
    with pytest.raises(PermissionDenied if failure == "denied" else ValidationError) as refused:
        sources.upload(**fields)
    assert all(file.name == source_files.FILENAME for file in files)
    assert not any(value in str(refused.value) for value in (NUMBER.strip(), NAME, EXTRA))
    assert not Source.objects.exists() and not Attachment.objects.exists()


@pytest.mark.parametrize("name", [f"{NAME}.txt", f"{NAME}\n", "unaccepted"])
def test_a_discarded_invalid_name_cannot_become_an_accepted_retry(
    sent, supervisor, name, monkeypatch
):
    fields = intake(supervisor, sent, name=name)
    monkeypatch.setattr(source_files, "inspect_upload", no_inspection)
    with pytest.raises(ValidationError):
        sources.upload(**(fields | {"report_number": ""}))
    assert fields["upload"].name == "unaccepted"
    for _ in range(2):
        with pytest.raises(ValidationError) as refused:
            sources.upload(**fields)
        assert refused.value.message_dict == {"upload": [source_files.INVALID]}
    assert not Source.objects.exists() and not Attachment.objects.exists()


@pytest.mark.parametrize(
    "failure", ["number", "text", "mixed", "multiple", "extra", "labs", "stale", "extension"]
)
def test_invalid_http_receipt_leaves_no_private_fields_or_upload_names(
    client, sent, supervisor, failure, monkeypatch
):
    client.force_login(supervisor)
    receive = url("upload", sent)
    values = payload(sent, client.get(receive))
    if failure == "stale":
        dispatch.correct(**correction(supervisor, sent, test="Another example request"))
    else:
        changes = {
            "number": {"report_number": LONG},
            "text": {"upload": TEXT},
            "mixed": {"upload": [TEXT, upload_file()]},
            "multiple": {"upload": [upload_file(), upload_file(name=EXTRA)]},
            "extra": {"more": upload_file(name=EXTRA)},
            "labs": {"laboratory_codes": "UNKNOWN"},
            "extension": {"upload": upload_file(name=f"{NAME}.txt")},
        }
        values.update(changes[failure])
    monkeypatch.setattr(source_files, "inspect_upload", no_inspection)
    response = client.post(receive, values)
    assert response.status_code == 200
    private_free(response)
    form = response.context["form"]
    if failure == "stale":
        assert CHANGE in response.content
    elif failure == "number":
        (error,) = form.errors.as_data()["report_number"]
        assert error.code == "max_length" and str(NUMBER_MAX) in error.messages[0]
    else:
        assert form.errors
    assert form.data["token"] == values["token"]
    assert_forgotten(form)
    assert_request_minimized(response.wsgi_request)
    assert not Source.objects.exists() and not Attachment.objects.exists()


@pytest.mark.parametrize("actor", ["anonymous", "unprivileged", "missing"])
def test_names_discarded_even_when_no_form_is_shown(
    sent, supervisor, client, accessioner, actor, monkeypatch
):
    if actor != "anonymous":
        client.force_login(accessioner if actor == "unprivileged" else supervisor)
    receive = url("upload", sent)
    if actor == "missing":
        receive = reverse("referrals:source-upload", args=[sent.case_id, sent.pk + 1])
    monkeypatch.setattr(source_files, "inspect_upload", no_inspection)
    response = client.post(
        receive, {"upload": [upload_file(), upload_file(name=EXTRA)], "report_number": LONG}
    )
    assert response.status_code == {"anonymous": 302, "unprivileged": 403, "missing": 404}[actor]
    assert_request_minimized(response.wsgi_request)
    assert not Source.objects.exists()


@pytest.mark.parametrize("on_disk", [False, True])
def test_success_and_exact_retry_keep_only_the_original_bytes_and_number(
    sent, supervisor, client, settings, on_disk
):
    if on_disk:
        settings.FILE_UPLOAD_MAX_MEMORY_SIZE = 0
    client.force_login(supervisor)
    receive = url("upload", sent)
    form = client.get(receive)
    for name in (NAME, EXTRA):
        file = upload_file(name=name)
        file.content_type = f"application/x-{TEXT}; private={TEXT}"
        response = client.post(receive, payload(sent, form, upload=file))
        assert response.status_code == 302
        assert_request_minimized(response.wsgi_request)
    assert Attachment.objects.get().original_name == source_files.FILENAME
    assert bytes(AttachmentBlob.objects.get().data) == PDF
    assert Source.objects.with_number().get().report_number == NUMBER
