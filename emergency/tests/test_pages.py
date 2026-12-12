"""Emergency access through its pages: who may open each address, what a use opens and what it never
does, the case page, the list, one use's page, the settings, the Security settings panel and the
administrator's figure. Synthetic data only."""

import re
from datetime import timedelta
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import pytest
from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import resolve_url
from django.test import RequestFactory
from django.urls import Resolver404, resolve, reverse

from accounts.roles import ROLES
from attachments.inspection import inspect_bytes
from attachments.models import Attachment
from attachments.services import readable_attachment, withdraw_attachment
from cases.models import Case, Part
from cases.services import accession_case
from core.models import AccessKind, AccessRecord
from emergency import selectors, services
from emergency.models import EmergencyReview, EmergencySettings, EmergencyUse
from patients.services import add_identifier

from .conftest import REASONS, name_reveal, shown
from .test_services import PATIENT_TEXT

PASSWORD = "test-password-729!"
EXPLANATION = "The ward called about an urgent finding; the usual holder is away."
SCAN = b"Invented scanned requisition."
NAME = "Qqcasegiven"


def no_store(response):
    return "no-store" in response["Cache-Control"]


def start_data(**changes):
    data = {
        "reason": REASONS[0],
        "explanation": EXPLANATION,
        "settings_revision": "1",
        "confirm_password": PASSWORD,
    }
    data.update(changes)
    return data


def reveal_urls(case):
    """The reveals of a case's page, as (name, method, address)."""
    part = Part.objects.filter(case_id=case.pk).first()
    return [
        ("patient-name", "post", name_reveal(case)),
        ("collection-age", "post", reverse("cases:collection-age", args=[case.pk])),
        ("container-label", "post", reverse("cases:container-label", args=[case.pk, part.pk])),
    ]


def file_url(case):
    return reverse("attachments:download", args=[Attachment.objects.get(owner_id=case.pk).pk])


def call(client, method, url):
    return getattr(client, method)(url)


@pytest.fixture
def case_with_file(accessioner, accession_args):
    """A case with one requisition file."""
    return accession_case(
        actor=accessioner, files=[inspect_bytes("req.txt", SCAN)], **accession_args()
    )


@pytest.fixture
def other_case_with_file(accessioner, accession_args):
    return accession_case(
        actor=accessioner,
        files=[inspect_bytes("req-two.txt", b"Another invented scan.")],
        **accession_args(),
    )


# Who may open each address ----------------------------------------------------------------------


def account(kind, make_user, grant_emergency, clinic):
    """An account of each audience: a role, the holder of the capability, the portal account..."""
    if kind == "portal":
        return make_user("portal", client=clinic)
    if kind == "no-role":
        return make_user("norole")
    if kind == "viewer":
        return make_user("viewer", "histotechnologist", grant=True)
    if kind == "eligible":
        return grant_emergency(make_user("night-histo", "histotechnologist"))
    return make_user(f"user-{kind}", kind)


STAFF_WITHOUT_CAPABILITY = ["no-role", *ROLES]
NOT_ADMINISTRATORS = ["portal", *[kind for kind in STAFF_WITHOUT_CAPABILITY if kind != "admin"]]
ADMIN_ONLY_PAGES = ["emergency:list", "emergency:settings"]


def test_anonymous_goes_to_sign_in_everywhere(client, lab_settings, a_case, make_use, reviewer):
    use = make_use(reviewer, a_case)
    addresses = [
        reverse("emergency:start", args=[a_case.pk]),
        reverse("emergency:list"),
        reverse("emergency:use", args=[use.pk]),
        reverse("emergency:settings"),
    ]
    for address in addresses:
        response = client.get(address)
        assert response.status_code == 302
        assert response["Location"].startswith(resolve_url(settings.LOGIN_URL)), address
    response = client.post(reverse("emergency:end", args=[use.pk]))
    assert response.status_code == 302
    assert response["Location"].startswith(resolve_url(settings.LOGIN_URL))
    assert not EmergencyUse.objects.filter(end__isnull=False).exists()


@pytest.mark.parametrize("kind", ["portal", *STAFF_WITHOUT_CAPABILITY, "viewer"])
def test_the_start_page_is_for_the_holder_of_the_capability_only(
    client, make_user, grant_emergency, clinic, lab_settings, a_case, kind
):
    person = account(kind, make_user, grant_emergency, clinic)
    client.force_login(person)
    address = reverse("emergency:start", args=[a_case.pk])
    assert client.get(address).status_code == 403
    assert client.post(address, start_data()).status_code == 403
    assert not EmergencyUse.objects.exists()


def test_the_start_page_of_a_missing_case(client, user_with_emergency, lab_settings):
    client.force_login(user_with_emergency)
    address = reverse("emergency:start", args=[987654])
    assert client.get(address).status_code == 404
    assert client.post(address, start_data()).status_code == 404
    assert not EmergencyUse.objects.exists()


def test_the_holder_sees_the_form_and_starts(client, user_with_emergency, lab_settings, a_case):
    client.force_login(user_with_emergency)
    address = reverse("emergency:start", args=[a_case.pk])
    page = client.get(address)
    assert page.status_code == 200 and no_store(page)
    assert "30 minutes" in page.content.decode()
    assert client.post(address, start_data()).status_code == 302
    assert EmergencyUse.objects.get().user_id == user_with_emergency.pk


def test_the_start_page_of_a_person_who_holds_the_capability_for_patient_information(
    client, make_user, grant_emergency, lab_settings, a_case
):
    # An account holding both capabilities is eligible for the page (it holds the capability) but is
    # told it needs none; a post starts nothing and checks no password.
    both = grant_emergency(make_user("both", "histotechnologist", grant=True))
    client.force_login(both)
    address = reverse("emergency:start", args=[a_case.pk])
    assert client.get(address).status_code == 200
    response = client.post(address, start_data(confirm_password="wrong"))
    assert response.status_code == 200 and not EmergencyUse.objects.exists()


@pytest.mark.parametrize("name", ADMIN_ONLY_PAGES)
@pytest.mark.parametrize("kind", [*NOT_ADMINISTRATORS, "admin", "eligible", "viewer"])
def test_the_admin_pages_are_for_the_administrator_role_only(
    client, make_user, grant_emergency, clinic, lab_settings, name, kind
):
    client.force_login(account(kind, make_user, grant_emergency, clinic))
    response = client.get(reverse(name))
    assert response.status_code == (200 if kind == "admin" else 403)
    assert no_store(response)


@pytest.mark.parametrize("kind", [*NOT_ADMINISTRATORS, "eligible", "viewer"])
def test_a_use_page_is_for_the_administrator_role_only(
    client, make_user, grant_emergency, clinic, lab_settings, a_case, make_use, reviewer, kind
):
    use = make_use(reviewer, a_case, over=True)
    person = account(kind, make_user, grant_emergency, clinic)
    client.force_login(person)
    address = reverse("emergency:use", args=[use.pk])
    assert client.get(address).status_code == 403
    assert client.post(address, {"outcome": "appropriate", "note": "Seen."}).status_code == 403
    assert not EmergencyReview.objects.exists()


def test_the_administrator_reaches_the_pages_and_a_missing_use_is_404(
    client, reviewer, lab_settings, a_case, make_use
):
    use = make_use(reviewer, a_case)
    client.force_login(reviewer)
    assert client.get(reverse("emergency:list")).status_code == 200
    assert client.get(reverse("emergency:settings")).status_code == 200
    assert client.get(reverse("emergency:use", args=[use.pk])).status_code == 200
    assert client.get(reverse("emergency:use", args=[987654])).status_code == 404
    assert (
        client.post(
            reverse("emergency:use", args=[987654]), {"outcome": "appropriate", "note": "Seen."}
        ).status_code
        == 404
    )


def test_ending_is_the_persons_own(
    client,
    make_user,
    grant_emergency,
    user_with_emergency,
    reviewer,
    lab_settings,
    a_case,
    make_use,
):
    use = make_use(user_with_emergency, a_case)
    address = reverse("emergency:end", args=[use.pk])
    other = grant_emergency(make_user("night-cyto", "cytotechnologist"))
    for person in (other, reviewer, make_user("norole")):
        client.force_login(person)
        assert client.post(address).status_code == 403
    client.force_login(user_with_emergency)
    assert client.get(address).status_code == 405
    assert client.post(reverse("emergency:end", args=[987654])).status_code == 404
    assert not EmergencyUse.objects.filter(end__isnull=False).exists()
    assert client.post(address).status_code == 302
    assert EmergencyUse.objects.filter(pk=use.pk, end__isnull=False).exists()


def test_ending_needs_a_sign_in_and_a_portal_account_cannot(
    client, make_user, clinic, user_with_emergency, lab_settings, a_case, make_use
):
    use = make_use(user_with_emergency, a_case)
    address = reverse("emergency:end", args=[use.pk])
    client.force_login(make_user("portal", client=clinic))
    assert client.post(address).status_code == 403
    assert not EmergencyUse.objects.filter(end__isnull=False).exists()


# What a use opens -------------------------------------------------------------------------------


def test_the_reveals_are_refused_without_a_grant(
    client, user_with_emergency, lab_settings, case_with_file
):
    client.force_login(user_with_emergency)
    for name, method, url in reveal_urls(case_with_file):
        assert call(client, method, url).status_code == 403, name
    assert client.get(file_url(case_with_file)).status_code == 404
    assert not AccessRecord.objects.filter(account=user_with_emergency).exists()


def test_the_reveals_during_a_use_are_marked_with_it(
    client, user_with_emergency, lab_settings, case_with_file, make_use
):
    use = make_use(user_with_emergency, case_with_file)
    client.force_login(user_with_emergency)
    for name, method, url in reveal_urls(case_with_file):
        response = call(client, method, url)
        assert response.status_code == 200 and no_store(response), name
    assert client.get(file_url(case_with_file)).content == SCAN
    records = AccessRecord.objects.filter(account=user_with_emergency)
    assert records.count() == 4
    assert set(records.values_list("emergency_use_id", flat=True)) == {use.pk}
    assert {(row.kind, row.object_type, row.capacity) for row in records} == {
        (AccessKind.REVEALED, "patients.patient", "laboratory"),
        (AccessKind.REVEALED, "cases.part", "laboratory"),
        (AccessKind.FILE, "attachments.attachment", "laboratory"),
    }


def test_the_reveals_are_refused_after_the_use_ended(
    client, user_with_emergency, lab_settings, case_with_file, make_use
):
    use = make_use(user_with_emergency, case_with_file)
    client.force_login(user_with_emergency)
    assert client.post(reveal_urls(case_with_file)[0][2]).status_code == 200
    services.end(actor=user_with_emergency, use_id=use.pk)
    for name, method, url in reveal_urls(case_with_file):
        assert call(client, method, url).status_code == 403, name
    assert client.get(file_url(case_with_file)).status_code == 404
    assert AccessRecord.objects.filter(account=user_with_emergency).count() == 1


def test_the_reveals_are_refused_after_the_time_limit(
    client, user_with_emergency, lab_settings, case_with_file, make_use
):
    make_use(user_with_emergency, case_with_file, over=True)
    client.force_login(user_with_emergency)
    for name, method, url in reveal_urls(case_with_file):
        assert call(client, method, url).status_code == 403, name
    assert client.get(file_url(case_with_file)).status_code == 404


def test_a_holder_of_the_capability_reveals_without_a_use_marked(
    client, make_user, lab_settings, case_with_file
):
    holder = make_user("holder", "histotechnologist", grant=True)
    client.force_login(holder)
    for name, method, url in reveal_urls(case_with_file):
        assert call(client, method, url).status_code == 200, name
    assert client.get(file_url(case_with_file)).content == SCAN
    records = AccessRecord.objects.filter(account=holder)
    assert records.count() == 4
    assert set(records.values_list("emergency_use_id", flat=True)) == {None}
    assert not EmergencyUse.objects.exists()


def test_a_use_on_one_case_does_not_open_another(
    client,
    user_with_emergency,
    lab_settings,
    case_with_file,
    other_case_with_file,
    make_use,
):
    make_use(user_with_emergency, case_with_file)
    client.force_login(user_with_emergency)
    for name, method, url in reveal_urls(other_case_with_file):
        assert call(client, method, url).status_code == 403, name
    assert client.get(file_url(other_case_with_file)).status_code == 404
    # A file of the case the use is on is still reachable.
    assert client.get(file_url(case_with_file)).status_code == 200
    assert AccessRecord.objects.filter(account=user_with_emergency).count() == 1


def test_a_use_by_another_person_opens_nothing_for_this_one(
    client, make_user, grant_emergency, user_with_emergency, lab_settings, case_with_file, make_use
):
    other = grant_emergency(make_user("night-cyto", "cytotechnologist"))
    make_use(other, case_with_file)
    client.force_login(user_with_emergency)
    for name, method, url in reveal_urls(case_with_file):
        assert call(client, method, url).status_code == 403, name
    assert client.get(file_url(case_with_file)).status_code == 404


def test_the_patients_own_page_stays_closed(
    client, user_with_emergency, supervisor, mrn, lab_settings, a_case, patient, make_use
):
    identifier = add_identifier(
        actor=supervisor, patient_id=patient.pk, scheme=mrn, value="MRN-00000"
    )
    make_use(user_with_emergency, a_case)
    client.force_login(user_with_emergency)
    patient_id = Case.objects.get(pk=a_case.pk).patient_id
    for detail in ("name", "other-names", "birth-date", "address", "phone"):
        response = client.post(reverse("patients:reveal", args=[patient_id, detail]))
        assert response.status_code == 403, detail
    assert (
        client.post(reverse("patients:identifier-reveal", args=[identifier.pk])).status_code == 403
    )
    page = client.get(reverse("patients:detail", args=[patient_id]))
    for fragment in (*PATIENT_TEXT, "MRN-00000"):
        assert fragment not in page.content.decode()
    assert not AccessRecord.objects.filter(
        account=user_with_emergency, kind=AccessKind.REVEALED
    ).exists()
    assert not AccessRecord.objects.filter(emergency_use_id__isnull=False).exists()


# Withdrawing a file is not given by emergency access --------------------------------------------


def test_a_supervisor_without_the_capability_cannot_withdraw_during_a_use(
    make_user, grant_emergency, lab_settings, case_with_file, make_use, supervisor
):
    person = grant_emergency(make_user("night-super", "supervisor"))
    make_use(person, case_with_file)
    attachment = Attachment.objects.get(owner_id=case_with_file.pk)
    # The control: a supervisor who holds Can view patient information reaches the file.
    assert readable_attachment(supervisor, attachment.pk).pk == attachment.pk
    with pytest.raises(Attachment.DoesNotExist):
        readable_attachment(person, attachment.pk)
    with pytest.raises((Attachment.DoesNotExist, PermissionDenied)):
        withdraw_attachment(actor=person, attachment_id=attachment.pk, reason="Wrong file.")
    attachment.refresh_from_db()
    assert attachment.withdrawn_at is None
    from attachments.views import withdraw

    request = RequestFactory().get("/withdraw/")
    request.user = person
    with pytest.raises((Http404, PermissionDenied)):
        withdraw(request, attachment.pk)


# The case page ----------------------------------------------------------------------------------


END_BUTTON = re.compile(r"<button\b[^>]*>\s*End emergency access\s*</button>")


class EmergencyEndControls(HTMLParser):
    """Find rendered controls by Django route, ignoring the dialog patterns in script text."""

    def __init__(self, response):
        super().__init__()
        assert response.status_code == 200
        self.page_path = response.wsgi_request.path
        self.targets = []
        self.feed(response.content.decode())

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        for attribute in ("action", "formaction", "href", "hx-get", "hx-post"):
            target = attrs.get(attribute)
            if not target:
                continue
            path = urlsplit(urljoin(self.page_path, target)).path
            try:
                route = resolve(path)
            except Resolver404:
                continue
            if route.view_name == "emergency:end":
                self.targets.append((tag, attribute, attrs.get("method"), target))


def assert_no_emergency_end(page):
    assert EmergencyEndControls(page).targets == []
    assert not END_BUTTON.search(page.content.decode())


def test_the_case_page_offers_emergency_access_only_to_those_eligible(
    client, make_user, grant_emergency, user_with_emergency, lab_settings, a_case, supervisor
):
    detail = reverse("cases:detail", args=[a_case.pk])
    offer = f'href="{reverse("emergency:start", args=[a_case.pk])}"'
    client.force_login(user_with_emergency)
    page = client.get(detail)
    assert offer in page.content.decode()
    assert_no_emergency_end(page)
    # An account without the capability, one that holds Can view patient information and a
    # holder of both are offered nothing.
    both = grant_emergency(make_user("both", "histotechnologist", grant=True))
    for other in (make_user("plain", "histotechnologist"), supervisor, both):
        client.force_login(other)
        page = client.get(detail)
        assert offer not in page.content.decode(), other.username
        assert_no_emergency_end(page)


def test_the_case_page_during_and_after_a_use(
    client, user_with_emergency, lab_settings, a_case, make_use
):
    detail = reverse("cases:detail", args=[a_case.pk])
    use = make_use(user_with_emergency, a_case)
    client.force_login(user_with_emergency)
    page = client.get(detail)
    start = f'href="{reverse("emergency:start", args=[a_case.pk])}"'
    end = reverse("emergency:end", args=[use.pk])
    assert EmergencyEndControls(page).targets == [("form", "action", "post", end)]
    assert start not in page.content.decode()
    assert END_BUTTON.search(page.content.decode())
    assert "in force until" in page.content.decode()

    page = client.post(end, follow=True)
    assert page.redirect_chain == [(detail, 302)]
    assert EmergencyUse.objects.filter(pk=use.pk, end__isnull=False).exists()
    assert end not in page.content.decode() and start in page.content.decode()
    assert_no_emergency_end(page)


def test_the_case_page_never_holds_the_patient_before_a_reveal(
    client, user_with_emergency, lab_settings, a_case, make_use
):
    detail = reverse("cases:detail", args=[a_case.pk])
    client.force_login(user_with_emergency)
    for state in ("before", "during"):
        if state == "during":
            make_use(user_with_emergency, a_case)
        page = client.get(detail)
        text = page.content.decode()
        assert page.status_code == 200 and no_store(page)
        for fragment in PATIENT_TEXT:
            assert fragment not in text, (state, fragment)
    revealed = client.post(name_reveal(a_case), HTTP_HX_REQUEST="true")
    assert NAME in revealed.content.decode() and no_store(revealed)


def test_every_signed_in_answer_is_never_stored(
    client, user_with_emergency, reviewer, lab_settings, a_case, make_use
):
    use = make_use(user_with_emergency, a_case, over=True)
    client.force_login(user_with_emergency)
    answers = [
        client.get(reverse("cases:detail", args=[a_case.pk])),
        client.get(reverse("emergency:start", args=[a_case.pk])),
        client.post(reverse("emergency:start", args=[a_case.pk]), start_data(explanation="")),
        client.post(reverse("emergency:end", args=[use.pk])),
        client.get(reverse("emergency:list")),  # 403
        client.get(reverse("emergency:use", args=[use.pk])),  # 403
        client.get(reverse("emergency:settings")),  # 403
    ]
    client.force_login(reviewer)
    answers += [
        client.get(reverse("emergency:list")),
        client.get(reverse("emergency:use", args=[use.pk])),
        client.post(reverse("emergency:use", args=[use.pk]), {"outcome": "appropriate"}),
        client.get(reverse("emergency:settings")),
        client.get(reverse("security-settings")),
    ]
    for response in answers:
        assert no_store(response), response.status_code


# The list ---------------------------------------------------------------------------------------


@pytest.fixture
def four_uses(
    make_user, grant_emergency, user_with_emergency, reviewer, lab_settings, a_case, make_use
):
    """One of each status: in force, ended early (awaiting), past its time limit (awaiting),
    reviewed."""
    other = grant_emergency(make_user("night-cyto", "cytotechnologist"))
    third = grant_emergency(make_user("night-patho", "pathologist"))
    in_force = make_use(user_with_emergency, a_case)
    early = make_use(other, a_case)
    services.end(actor=other, use_id=early.pk)
    over = make_use(third, a_case, over=True, started_ago=timedelta(hours=3))
    reviewed = make_use(other, a_case, over=True, started_ago=timedelta(hours=4))
    services.record_review(
        actor=reviewer,
        use_id=reviewed.pk,
        outcome="not_appropriate",
        note="Asked; it did not hold.",
        shown=shown(reviewed, reviewer),
    )
    return {"in_force": in_force, "early": early, "over": over, "reviewed": reviewed}


def listed(client, status=None):
    address = reverse("emergency:list") + (f"?status={status}" if status is not None else "")
    text = client.get(address).content.decode()
    return text


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("", {"in_force", "early", "over", "reviewed"}),
        ("in_force", {"in_force"}),
        ("awaiting", {"in_force", "early", "over"}),
        ("reviewed", {"reviewed"}),
        ("nonsense", set()),
        ("In_Force", set()),
    ],
)
def test_the_status_filter(client, reviewer, four_uses, status, expected):
    client.force_login(reviewer)
    text = listed(client, status)
    for name, use in four_uses.items():
        assert (use.number in text) is (name in expected), (status, name)


def test_the_list_rows_by_case_number_and_username(client, reviewer, four_uses, a_case):
    client.force_login(reviewer)
    number = Case.objects.get(pk=a_case.pk).number
    text = client.get(reverse("emergency:list") + f"?q={number}").content.decode()
    assert all(use.number in text for use in four_uses.values())
    text = client.get(reverse("emergency:list") + "?q=night-patho").content.decode()
    assert four_uses["over"].number in text and four_uses["in_force"].number not in text


def test_the_list_never_holds_the_patient(client, reviewer, four_uses):
    client.force_login(reviewer)
    text = listed(client)
    for fragment in PATIENT_TEXT:
        assert fragment not in text


def test_the_list_query_count_is_bounded(
    client,
    django_assert_max_num_queries,
    make_user,
    grant_emergency,
    reviewer,
    lab_settings,
    a_case,
    make_use,
    django_assert_num_queries,
):
    person = grant_emergency(make_user("night-histo", "histotechnologist"))
    for _ in range(3):
        make_use(person, a_case, over=True)
    client.force_login(reviewer)
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    with CaptureQueriesContext(connection) as few:
        assert client.get(reverse("emergency:list")).status_code == 200
    for number in range(30):
        use = make_use(person, a_case, over=True, started_ago=timedelta(hours=3, minutes=number))
        if number % 3 == 0:
            services.record_review(
                actor=reviewer,
                use_id=use.pk,
                outcome="appropriate",
                note="Asked; it held.",
                shown=shown(use, reviewer),
            )
    with django_assert_max_num_queries(len(few) + 2):
        response = client.get(reverse("emergency:list"))
    assert response.status_code == 200
    with django_assert_max_num_queries(len(few) + 2):
        client.get(reverse("emergency:list") + "?status=reviewed")
    with django_assert_max_num_queries(len(few) + 2):
        client.get(reverse("emergency:list") + "?status=awaiting&page=2")


# One use's page ---------------------------------------------------------------------------------


def test_the_use_page_shows_the_reveals_and_never_the_patient(
    client, user_with_emergency, reviewer, lab_settings, case_with_file, make_use
):
    use = make_use(user_with_emergency, case_with_file)
    client.force_login(user_with_emergency)
    for _name, method, url in reveal_urls(case_with_file):
        assert call(client, method, url).status_code == 200
    assert client.get(file_url(case_with_file)).status_code == 200
    services.end(actor=user_with_emergency, use_id=use.pk)
    client.force_login(reviewer)
    page = client.get(reverse("emergency:use", args=[use.pk]))
    text = page.content.decode()
    assert page.status_code == 200
    assert "A container label" in text and "A requisition file" in text
    assert "The patient&#x27;s name or age at collection" in text or "The patient's name" in text
    assert use.number in text and use.user_username in text
    for fragment in PATIENT_TEXT:
        assert fragment not in text
    assert "Invented Label" not in text and "req.txt" not in text


def test_the_explanation_is_escaped(
    client, user_with_emergency, reviewer, lab_settings, a_case, make_use
):
    use = make_use(
        user_with_emergency, a_case, over=True, explanation="Called <b>x</b> <script>y()</script>"
    )
    client.force_login(reviewer)
    text = client.get(reverse("emergency:use", args=[use.pk])).content.decode()
    assert "&lt;b&gt;x&lt;/b&gt;" in text
    assert "<b>x</b>" not in text and "<script>y()" not in text


def test_the_explanation_is_escaped_when_the_form_is_drawn_again(
    client, user_with_emergency, lab_settings, a_case
):
    client.force_login(user_with_emergency)
    response = client.post(
        reverse("emergency:start", args=[a_case.pk]),
        start_data(explanation="</textarea><b>x</b>", reason="not on the list"),
    )
    text = response.content.decode()
    assert response.status_code == 200 and "<b>x</b>" not in text


def test_a_review_is_recorded_from_the_page_and_shown(
    client, reviewer, lab_settings, a_case, make_use, user_with_emergency
):
    use = make_use(user_with_emergency, a_case, over=True)
    client.force_login(reviewer)
    address = reverse("emergency:use", args=[use.pk])
    assert 'name="outcome"' in client.get(address).content.decode()
    response = client.post(
        address,
        {"outcome": "appropriate", "note": "Asked <i>the ward</i>.", "shown": shown(use, reviewer)},
    )
    assert response.status_code == 302
    text = client.get(address).content.decode()
    assert "Reviewed" in text and "<i>the ward</i>" not in text and "&lt;i&gt;" in text
    assert 'name="outcome"' not in text
    # A second review is refused and shows the first.
    response = client.post(
        address, {"outcome": "not_appropriate", "note": "Again.", "shown": shown(use, reviewer)}
    )
    assert response.status_code == 200 and EmergencyReview.objects.get().outcome == "appropriate"


def test_the_administrator_cannot_review_their_own_use_from_the_page(
    client, make_user, grant_emergency, lab_settings, a_case, make_use
):
    person = grant_emergency(make_user("night-admin", "admin"))
    use = make_use(person, a_case, over=True)
    client.force_login(person)
    address = reverse("emergency:use", args=[use.pk])
    assert 'name="outcome"' not in client.get(address).content.decode()
    client.post(address, {"outcome": "appropriate", "note": "Fine.", "shown": shown(use, person)})
    assert not EmergencyReview.objects.exists()


# The settings page ------------------------------------------------------------------------------


def settings_data(**changes):
    data = {
        "minutes": "45",
        "notify_roles": ["admin", "supervisor"],
        "reasons": "First reason\n\n  Second reason  \n",
        "reason": "Longer shifts at night.",
        "expected_revision": "1",
    }
    data.update(changes)
    return data


def test_the_administrator_saves_the_settings(client, reviewer, lab_settings):
    client.force_login(reviewer)
    page = client.get(reverse("emergency:settings"))
    assert page.status_code == 200 and no_store(page)
    response = client.post(reverse("emergency:settings"), settings_data())
    assert response.status_code == 302
    assert response["Location"] == reverse("security-settings") + "#emergency-access-heading"
    row = EmergencySettings.objects.get()
    assert row.minutes == 45 and row.revision == 2
    assert row.notify_roles == ["admin", "supervisor"]
    assert row.reasons == ["First reason", "Second reason"]


def test_the_first_save_from_the_page(client, reviewer, db):
    client.force_login(reviewer)
    response = client.post(reverse("emergency:settings"), settings_data(expected_revision="0"))
    assert response.status_code == 302 and EmergencySettings.objects.get().revision == 1


def test_a_stale_revision_keeps_the_input(client, reviewer, lab_settings):
    client.force_login(reviewer)
    response = client.post(
        reverse("emergency:settings"),
        settings_data(expected_revision="0", reason="My typed reason", minutes="90"),
    )
    text = response.content.decode()
    assert response.status_code == 200
    assert "My typed reason" in text and 'value="90"' in text and "First reason" in text
    assert "changed after you opened this form" in text
    assert EmergencySettings.objects.get().minutes == 30


def test_a_settings_error_keeps_the_input(client, reviewer, lab_settings):
    client.force_login(reviewer)
    response = client.post(reverse("emergency:settings"), settings_data(minutes="4"))
    assert (
        response.status_code == 200 and "Choose from 5 to 480 minutes" in response.content.decode()
    )
    assert EmergencySettings.objects.get().minutes == 30


@pytest.mark.parametrize("kind", [*NOT_ADMINISTRATORS, "eligible", "viewer"])
def test_a_non_administrator_cannot_save_the_settings(
    client, make_user, grant_emergency, clinic, lab_settings, kind
):
    client.force_login(account(kind, make_user, grant_emergency, clinic))
    assert client.post(reverse("emergency:settings"), settings_data()).status_code == 403
    assert EmergencySettings.objects.get().minutes == 30


# The Security settings page ---------------------------------------------------------------------


def test_security_settings_without_emergency_settings(client, reviewer, db):
    client.force_login(reviewer)
    page = client.get(reverse("security-settings"))
    text = page.content.decode()
    assert page.status_code == 200
    assert "Emergency access" in text and "Can use emergency access" in text
    assert "Cannot be started" in text
    assert "No time limit is set, so nobody can start" in text


def test_security_settings_with_emergency_settings(client, reviewer, lab_settings):
    client.force_login(reviewer)
    text = client.get(reverse("security-settings")).content.decode()
    assert "Can use emergency access" in text and "30 minutes" in text
    assert "No time limit is set, so nobody can start" not in text
    assert reverse("emergency:settings") in text
    for reason in REASONS:
        assert reason in text


def test_the_security_settings_edit_link_is_the_administrators(client, reviewer, lab_settings):
    client.force_login(reviewer)
    assert (
        reverse("emergency:settings") in client.get(reverse("security-settings")).content.decode()
    )


# The administrator's figure ---------------------------------------------------------------------


def test_nothing_awaits_review_for_anyone_but_the_administrator(
    make_user, grant_emergency, four_uses, supervisor, user_with_emergency, clinic
):
    people = [supervisor, user_with_emergency, make_user("portal", client=clinic), make_user("x")]
    for person in people:
        assert not selectors.awaiting_review(person).exists()
        assert selectors.awaiting_review_figure(person) == (0, None)


def test_the_figure_is_what_the_list_awaiting_shows(client, reviewer, four_uses):
    waiting = list(selectors.awaiting_review(reviewer))
    assert {use.pk for use in waiting} == {
        four_uses[name].pk for name in ("in_force", "early", "over")
    }
    count, oldest = selectors.awaiting_review_figure(reviewer)
    assert count == 3 == len(waiting)
    assert oldest == min(use.started_at for use in waiting) == four_uses["over"].started_at
    assert waiting[0].pk == four_uses["over"].pk  # oldest start first
    client.force_login(reviewer)
    text = listed(client, "awaiting")
    assert all((use.number in text) is (use in waiting) for use in four_uses.values())
    assert four_uses["reviewed"].number not in text


def test_the_figure_with_nothing_waiting(reviewer, lab_settings):
    assert selectors.awaiting_review_figure(reviewer) == (0, None)
