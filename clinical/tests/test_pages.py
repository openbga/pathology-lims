"""The Clinical tests panel of a case's page and its two forms. Synthetic data only."""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from cases.services import accession_case
from cases.tests import issued
from catalog.clinical_models import ClinicalTest
from clinical.models import ClinicalOrder
from clinical.tests.test_orders import WHY, cancel, place
from core.models import AccessRecord
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, raised

pytestmark = pytest.mark.django_db


@pytest.fixture
def page(client, accessioner, case):
    client.force_login(accessioner)
    return reverse("cases:detail", args=[case.pk])


def order_url(part):
    return reverse("clinical:order", args=[part.case_id, part.pk])


def main(response):
    text = response.content.decode()
    return text[text.index("<main") : text.index("</main>")]


def test_tests_are_ordered_from_the_case_and_shown_on_it(
    client, page, specimen, glucose, protein, make_test, urine
):
    make_test("CULT", "Culture", urine)
    before = main(client.get(page))
    assert before.count("No tests ordered.") == 2 and order_url(specimen) in before
    form = client.get(order_url(specimen))
    assert list(form.context["form"].fields["tests"].queryset) == [glucose, protein]
    assert "Glucose (GLU), Chemistry" in main(form) and "Culture" not in main(form)
    assert client.post(order_url(specimen), {}).context["form"].errors["tests"]
    saved = client.post(order_url(specimen), {"tests": [glucose.pk, protein.pk]}, follow=True)
    assert saved.redirect_chain == [(page, 302)]
    shown = main(saved)
    assert "2 tests ordered." in saved.content.decode()
    for text in ("Glucose", "Protein", "Chemistry", "Ordered"):
        assert text in shown
    assert "No test to order" in main(client.get(order_url(specimen)))


def test_a_refused_choice_keeps_the_form(client, page, specimen, glucose, protein):
    ClinicalTest.objects.filter(pk=protein.pk).update(is_active=False)
    answer = client.post(order_url(specimen), {"tests": [glucose.pk, protein.pk]})
    assert answer.status_code == 200
    assert "no longer offered" in str(answer.context["form"].errors["tests"])
    # The last test was ordered by a colleague while the form was open: the refusal is shown.
    place(specimen.case.created_by, specimen, glucose)
    twice = client.post(order_url(specimen), {"tests": [glucose.pk]})
    assert "no longer offered" in str(twice.context["form"].errors["tests"])
    assert "no longer offered" in main(twice)
    assert ClinicalOrder.objects.count() == 1


def test_an_order_is_cancelled_with_a_reason(client, page, accessioner, specimen, glucose):
    (order,) = place(accessioner, specimen, glucose)
    url = reverse("clinical:cancel", args=[order.part.case_id, order.pk])
    assert url in main(client.get(page))
    assert client.post(url, {"reason": " "}).context["form"].errors["reason"]
    shown = client.post(url, {"reason": WHY, "result": 0}, follow=True)
    assert WHY in main(shown) and "Cancelled" in main(shown) and url not in main(shown)
    # The form again, asked for or posted, says so and changes nothing.
    for again in (
        client.get(url, follow=True),
        client.post(url, {"reason": WHY, "result": 0}, follow=True),
    ):
        assert again.redirect_chain == [(page, 302)]
        assert "cancelled already" in again.content.decode()


def test_who_sees_and_who_changes(client, make_user, clinic, specimen, accessioner, glucose):
    (order,) = place(accessioner, specimen, glucose)
    page = reverse("cases:detail", args=[specimen.case_id])
    forms = (order_url(specimen), reverse("clinical:cancel", args=[specimen.case_id, order.pk]))
    client.force_login(make_user("reader", "pathologist"))
    shown = main(client.get(page))
    assert "Glucose" in shown and not any(url in shown for url in forms)
    portal = make_user("portal-person", client=clinic)
    for person in (None, portal):
        client.force_login(person) if person else None
        for url in forms:
            assert client.get(url).status_code in (302, 403, 404)
            assert client.post(url, {"tests": [glucose.pk], "reason": WHY}).status_code in (
                302,
                403,
                404,
            )
    assert ClinicalOrder.objects.filter(cancelled_at=None).count() == 1


def test_the_forms_belong_to_a_clinical_case_and_note_its_reading(
    client, page, accessioner, accession_args, clinical_args, case, specimen, glucose
):
    (order,) = place(accessioner, specimen, glucose)
    other = accession_case(actor=accessioner, **clinical_args())
    tissue = accession_case(actor=accessioner, **accession_args())
    for number in (other.pk, tissue.pk):
        for name, pk in (("order", specimen.pk), ("cancel", order.pk)):
            assert client.get(reverse(f"clinical:{name}", args=[number, pk])).status_code == 404
    assert "Clinical tests" not in main(client.get(reverse("cases:detail", args=[tissue.pk])))
    before = AccessRecord.objects.count()
    client.get(order_url(specimen))
    client.get(reverse("clinical:cancel", args=[case.pk, order.pk]))
    assert AccessRecord.objects.count() == before + 2


def test_a_rejected_specimen_and_a_cancelled_case_offer_no_order(
    client, page, accessioner, supervisor, case, specimen, glucose, reason
):
    (order,) = place(accessioner, specimen, glucose)
    decided(accessioner, raised(accessioner, case, reason, specimen), "reject")
    shown = main(client.get(page))
    assert order_url(specimen) not in shown and "Rejected" in shown and "Glucose" in shown
    sent = client.get(order_url(specimen), follow=True)
    assert "was rejected" in sent.content.decode()
    issued.cancel_case(actor=supervisor, case_id=case.pk, reason=WHY)
    shown = main(client.get(page))
    assert "Glucose" in shown and "/clinical/" not in shown
    url = reverse("clinical:cancel", args=[case.pk, order.pk])
    for form in (url, order_url(case.parts.get(designator="B"))):
        assert client.get(form).status_code == 404
        assert client.post(form, {"reason": WHY}).status_code == 404
    assert ClinicalOrder.objects.get().cancelled_at is None


def test_the_panel_reads_the_same_number_of_queries_whatever_was_ordered(
    client, page, accessioner, specimen, glucose, protein
):
    client.get(page)
    with CaptureQueriesContext(
        connection,
    ) as none:
        client.get(page)
    first, _second = place(accessioner, specimen, glucose, protein)
    cancel(accessioner, first)
    place(accessioner, specimen, glucose)
    with CaptureQueriesContext(connection) as three:
        client.get(page)
    assert len(three) == len(none)
