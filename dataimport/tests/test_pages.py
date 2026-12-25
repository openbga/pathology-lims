"""The import and export pages: who opens them, what they show and what a post saves. Synthetic."""

import re

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from catalog.models import CaseType, Fixative
from dataimport import csvfile, importing
from dataimport.kinds import KINDS

from .support import events

pytestmark = pytest.mark.django_db
INDEX = reverse("dataimport:index")


def url(slug="fixatives", page="upload"):
    return reverse(f"dataimport:{page}", args=[slug])


def choose(client, text, slug="fixatives", name="list.csv"):
    body = text if isinstance(text, bytes) else text.encode()
    return client.post(url(slug), {"file": SimpleUploadedFile(name, body, "text/csv")})


def main(response):
    return response.content.decode().split("<main ", 1)[1].split("</main>", 1)[0]


def token(response):
    return re.search(r'name="upload" value="([^"]+)"', main(response))[1]


@pytest.fixture
def signed_in(client, keeper):
    client.force_login(keeper)
    return client


def test_a_file_is_reviewed_and_then_imported(signed_in):
    Fixative.objects.create(code="FORM", name="Example formalin")
    response = choose(signed_in, "code,name\nFORM,Renamed <b>\nNEW,New one\n")
    text = main(response)
    assert '<del class="vr-prior">Example formalin</del>' in text and "Renamed &lt;b&gt;" in text
    assert "The file adds 1, changes 1 and leaves 0 as they are." in text
    assert Fixative.objects.count() == 1
    upload = token(response)
    response = signed_in.post(url(), {"upload": upload, "reason": ""})
    assert "Reason for change" in main(response) and 'aria-invalid="true"' in main(response)
    assert Fixative.objects.count() == 1
    response = signed_in.post(url(), {"upload": upload, "reason": "New list"}, follow=True)
    assert response.redirect_chain == [(reverse("catalog:fixative-list"), 302)]
    assert "Fixatives imported: 1 added, 1 changed and 0 already the same." in (
        response.content.decode()
    )
    assert Fixative.objects.count() == 2


def test_only_additions_ask_for_no_reason_and_the_file_name_is_not_kept(signed_in):
    response = choose(signed_in, "code,name\nNEW,New one\n", name="Jane Doe.csv")
    assert "Reason for change" not in main(response) and "Jane Doe" not in main(response)
    signed_in.post(url(), {"upload": token(response)})
    (event,) = events()
    assert event.action == "fixative.created" and "Jane Doe" not in event.reason


def test_errors_come_first_and_offer_no_import(signed_in):
    response = choose(signed_in, "code,name\nNEW,New one\nBAD CODE,Other\n")
    text = main(response)
    assert "1 of 2 rows cannot be imported" in text and 'name="upload"' not in text
    assert text.index("BAD CODE") < text.index("New one")
    assert "Choose another file" in text


def test_a_file_that_changes_nothing_offers_no_import(signed_in):
    Fixative.objects.create(code="FORM", name="Example formalin")
    text = main(choose(signed_in, "code,name\nFORM,Example formalin\n"))
    assert "Nothing to import" in text and 'name="upload"' not in text


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (b"", "The submitted file is empty."),
        (b"code,name\n\xff\xfe,x\n", "Save the file as CSV in UTF-8"),
        (b"colour\nblue\n", "Unknown columns: colour"),
        (b"code\n" + b"x" * csvfile.MAX_BYTES, "larger than 1024 KB"),
    ],
)
def test_an_unreadable_file_is_refused_on_the_field(signed_in, body, message):
    text = main(choose(signed_in, body))
    assert message in text and 'type="file"' in text


def test_a_changed_record_or_an_altered_upload_is_not_imported(signed_in):
    record = Fixative.objects.create(code="FORM", name="Example formalin")
    upload = token(choose(signed_in, "code,name\nFORM,Renamed\n"))
    text = main(signed_in.post(url(), {"upload": upload + "x", "reason": "New list"}))
    assert "could not be verified" in text and 'type="file"' in text
    Fixative.objects.filter(pk=record.pk).update(name="Meanwhile", revision=2)
    response = signed_in.post(url(), {"upload": upload, "reason": "New <list>"})
    text = main(response)
    assert "changed after the preview" in text and "Meanwhile" in text
    assert "New &lt;list&gt;" in text  # what was typed is kept
    record.refresh_from_db()
    assert record.name == "Meanwhile"
    signed_in.post(url(), {"upload": token(response), "reason": "New list"})
    record.refresh_from_db()
    assert record.name == "Renamed"


def test_a_missing_reason_after_another_change_shows_the_new_review(signed_in):
    record = Fixative.objects.create(code="FORM", name="Example formalin")
    upload = token(choose(signed_in, "code,name\nFORM,Renamed\n"))
    Fixative.objects.filter(pk=record.pk).update(name="Renamed", revision=2)
    text = main(signed_in.post(url(), {"upload": upload, "reason": ""}))
    assert "changed after the preview" in text and "Nothing to import" in text


def test_the_index_lists_counts_and_what_is_left_out(client, make_user, clinic):
    from clients.models import Client

    Client.objects.create(name="No code")
    client.force_login(make_user("desk", "client_services"))
    text = main(client.get(INDEX))
    assert "Not in the file: 1 without an account code" in text
    assert url("clinicians") in text and url("fixatives") not in text


def test_downloads_are_csv_files_of_the_kind(signed_in):
    CaseType.objects.create(code="QX", name="=Example", kind="surgical", prefix="QX")
    response = signed_in.get(url("case-types", "export"))
    assert response["Content-Type"] == "text/csv; charset=utf-8"
    assert re.fullmatch(
        r'attachment; filename="case-types-\d{8}\.csv"', response["Content-Disposition"]
    )
    assert "no-store" in response["Cache-Control"]
    assert '"QX","Text =Example","surgical","QX","yes"' in response.content.decode("utf-8-sig")
    response = signed_in.get(url("case-types", "example"))
    assert "Example case type" in response.content.decode("utf-8-sig")


@pytest.mark.parametrize("page", ["upload", "export", "example"])
def test_each_kind_opens_only_for_the_staff_who_keep_it(client, make_user, clinic, page):
    client.force_login(make_user("desk", "client_services"))
    allowed = {kind.slug: client.get(url(kind.slug, page)).status_code for kind in KINDS}
    assert allowed == {
        kind.slug: 200 if kind.slug in ("organizations", "clinicians") else 403 for kind in KINDS
    }
    assert client.get(url("patients", page)).status_code == 404
    for user in (make_user("path", "pathologist"), make_user("portal", client=clinic)):
        client.force_login(user)
        for target in (INDEX, url("organizations", page), url("patients", page)):
            assert client.get(target).status_code == 403
    client.logout()
    assert client.get(url("organizations", page)).status_code == 302


def test_a_post_from_a_role_that_may_not_import_saves_nothing(client, make_user, keeper):
    client.force_login(keeper)
    upload = token(choose(client, "code,name\nNEW,New one\n"))
    client.force_login(make_user("desk", "client_services"))
    assert choose(client, "code,name\nNEW,New one\n").status_code == 403
    assert client.post(url(), {"upload": upload}).status_code == 403
    assert not Fixative.objects.exists()


def test_a_database_conflict_is_explained(signed_in, monkeypatch):
    from django.db import OperationalError
    from psycopg.errors import DeadlockDetected

    upload = token(choose(signed_in, "code,name\nNEW,New one\n"))

    def deadlock(*args):
        raise OperationalError("deadlock detected") from DeadlockDetected()

    monkeypatch.setattr(importing, "_rows", deadlock)
    text = main(signed_in.post(url(), {"upload": upload}))
    assert "Another change was saved at the same moment" in text and 'type="file"' in text
    assert "Another change was saved" in main(choose(signed_in, "code,name\nNEW,New one\n"))
