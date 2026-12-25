"""The queue and the lists in the browser's terms: who opens which page, that the dashboard figure
counts the list it opens, and that no page names the patient or shows the report."""

import pytest
from django.urls import reverse

from cases.days import laboratory_date
from core.models import AccessRecord
from reportable import services
from reportable.models import QueuedReport, ReportableList, ReportableRule, RuleKind, Status
from reports.models import ReportVersion
from reports.tests.amendments import amendment
from tests.test_admin_dashboard import figures

from .conftest import REGISTRY, TEXT

pytestmark = pytest.mark.django_db


def queue_urls(entry):
    return [
        reverse("reportable:queue"),
        *(
            reverse(f"reportable:{name}", args=[entry.pk])
            for name in ("entry", "reported", "not-reportable")
        ),
    ]


def list_urls(entry):
    rule = ReportableRule.objects.get()
    return [
        reverse("reportable:lists"),
        reverse("reportable:list-create"),
        *(
            reverse(f"reportable:{name}", args=[entry.list_id])
            for name in ("list", "list-edit", "rules-add")
        ),
        reverse("reportable:rule-retire", args=[rule.pk]),
    ]


def test_each_page_opens_for_its_roles_only(client, entry, make_user, clinic):
    queue, lists = queue_urls(entry), list_urls(entry)
    for url in queue + lists:
        assert client.get(url).status_code == 302  # to sign in
    refused = [
        make_user("bench", "histotechnologist"),
        make_user("desk", "client_services"),
        make_user("biller", "billing"),
        make_user("clinic_portal", client=clinic),
    ]
    for user in refused:
        client.force_login(user)
        for url in queue + lists:
            assert client.get(url).status_code in (403, 404), (user.username, url)
            assert client.post(url, {}).status_code in (403, 404, 405), (user.username, url)
    client.force_login(make_user("pa-worker", "pathologists_assistant"))
    assert {client.get(url).status_code for url in queue} == {200}
    assert not {client.get(url).status_code for url in lists} & {200, 302}
    for role in ("supervisor", "admin"):
        client.force_login(make_user(f"keeper-{role}", role))
        assert {client.get(url).status_code for url in queue + lists} == {200}


def test_the_figure_counts_the_cases_still_to_report(client, entry, supervisor, worker):
    def figure():
        page = client.get(reverse("dashboard"), {"role": "supervisor"})
        return figures(page)["reportable_cases_waiting"]

    client.force_login(supervisor)
    shown = figure()
    assert (shown["count"], shown["oldest_at"]) == (1, entry.waiting_since)
    listed = client.get(shown["url"])
    assert [row.pk for row in listed.context["page_obj"]] == [entry.pk]
    services.record_not_reportable(actor=worker, entry_id=entry.pk, reason="Benign")
    assert figure()["count"] == 0
    assert not client.get(shown["url"]).context["page_obj"]
    listed = client.get(reverse("reportable:queue"), {"status": "not_reportable"})
    assert [row.pk for row in listed.context["page_obj"]] == [entry.pk]


def test_the_pages_show_no_patient_and_never_read_the_report(client, entry, worker, identified):
    client.force_login(worker)
    listed = client.get(reverse("reportable:queue"), {"list": entry.list_id})
    shown = client.get(reverse("reportable:entry", args=[entry.pk]))
    form = client.get(reverse("reportable:reported", args=[entry.pk]))
    for page in (listed, shown, form):
        text = page.content.decode()
        assert entry.case.number in text
        assert identified.family_name not in text
        assert "Compound melanocytic nevus" not in text
    for row in (listed.context["page_obj"][0], shown.context["entry"]):
        assert {"content", "content_sha256"} <= row.version.get_deferred_fields()


def test_opening_an_entry_leaves_an_access_record(client, entry, worker):
    client.force_login(worker)
    before = AccessRecord.objects.count()
    client.get(reverse("reportable:queue"))
    assert AccessRecord.objects.count() == before
    client.get(reverse("reportable:entry", args=[entry.pk]))
    record = AccessRecord.objects.latest("pk")
    assert AccessRecord.objects.count() == before + 1
    assert record.account == worker and record.object_id == str(entry.case_id)


def test_an_outcome_is_recorded_and_taken_back(client, entry, worker):
    client.force_login(worker)
    page = reverse("reportable:entry", args=[entry.pk])
    report = reverse("reportable:reported", args=[entry.pk])
    back = reverse("reportable:return", args=[entry.pk])
    text = client.get(page).content.decode()
    assert report in text and back not in text
    assert client.get(back)["Location"] == page  # nothing to take back

    refused = client.post(report, {"reported_on": "", "method": "Registry website"})
    assert refused.status_code == 200
    assert refused.context["form"]["method"].value() == "Registry website"
    today = laboratory_date(entry.version.signed_at).isoformat()
    data = {"reported_on": today, "method": "Registry website, receipt 0000"}
    assert client.post(report, data)["Location"] == page
    entry.refresh_from_db()
    assert (entry.status, entry.method) == (Status.REPORTED, data["method"])
    text = client.get(page).content.decode()
    assert data["method"] in text and report not in text and back in text
    assert client.get(report)["Location"] == page  # no longer waiting
    stale = client.post(report, data)
    assert services.NOT_WAITING in stale.context["form"].non_field_errors()

    assert client.post(back, {"reason": "Wrong case"})["Location"] == page
    entry.refresh_from_db()
    assert entry.status == Status.WAITING
    text = client.get(page).content.decode()
    assert "Wrong case" in text and data["method"] in text  # the history keeps both


def test_an_earlier_report_leads_to_the_later_one(client, entry, worker, signer, drafted):
    amendment(
        signer, drafted, ReportVersion.objects.get(), values=(("diagnosis:A", "Dermatofibroma."),)
    )
    latest = QueuedReport.objects.latest("pk")
    client.force_login(worker)
    listed = client.get(reverse("reportable:queue"))
    assert [row.pk for row in listed.context["page_obj"]] == [latest.pk]
    assert "Queued before" in listed.content.decode()
    page = client.get(reverse("reportable:entry", args=[entry.pk]))
    text = page.content.decode()
    assert f"By {latest.version.number}" in text
    assert reverse("reportable:entry", args=[latest.pk]) in text
    assert reverse("reportable:return", args=[entry.pk]) not in text
    refused = client.post(reverse("reportable:return", args=[entry.pk]), {"reason": "Mistake"})
    assert services.LATER_REPORT in refused.context["form"].non_field_errors()
    shown = client.get(reverse("reportable:entry", args=[latest.pk])).content.decode()
    assert "queued for this registry before" in shown


def test_a_list_is_added_changed_and_given_rules(client, supervisor, codes_loaded):
    client.force_login(supervisor)
    create = reverse("reportable:list-create")
    assert client.post(create, {"registry": REGISTRY, "source": ""}).status_code == 200
    made = client.post(create, {"registry": REGISTRY, "source": "List of 2026"})
    found = ReportableList.objects.get()
    page = reverse("reportable:list", args=[found.pk])
    assert made["Location"] == page
    assert "No rules yet" in client.get(page).content.decode()

    add = reverse("reportable:rules-add", args=[found.pk])
    codes = {"kind": RuleKind.CODE, "system": codes_loaded.pk, "values": "X-1\nunknown"}
    refused = client.post(add, codes)
    assert "unknown" in str(refused.context["form"].errors["values"])
    assert client.post(add, {**codes, "values": "X-1"})["Location"] == page
    text = {"kind": RuleKind.TEXT, "system": "", "values": f"{TEXT}\ncarcinoma"}
    assert client.post(add, text)["Location"] == page
    rows = client.get(page, {"kind": RuleKind.TEXT}).context["page_obj"]
    assert [row.value for row in rows] == ["carcinoma", TEXT]

    rule = ReportableRule.objects.get(value="carcinoma")
    retire = reverse("reportable:rule-retire", args=[rule.pk])
    assert client.post(retire, {"reason": "Not on the list"})["Location"] == page
    assert client.get(retire)["Location"] == page
    history = client.get(page).content.decode()
    assert "Not on the list" in history

    edit = reverse("reportable:list-edit", args=[found.pk])
    data = {
        "registry": REGISTRY,
        "source": "List of 2027",
        "expected_revision": 1,
        "reason": "New edition",
    }
    assert client.post(edit, data)["Location"] == page  # Active left clear: retired
    stale = client.post(edit, {**data, "source": "Another"})
    assert services.CHANGED in stale.context["form"].non_field_errors()
    assert stale.context["form"]["source"].value() == "Another"
    assert client.get(add)["Location"] == page  # a retired list takes no rule
    assert "Reports are not matched with this list" in client.get(page).content.decode()


def test_the_pages_keep_a_query_budget(
    client, entry, supervisor, add_rules, signer, drafted, django_assert_max_num_queries
):
    for number in range(28):
        found = services.create_list(
            actor=supervisor, registry=f"Registry {number}", source="Invented"
        )
        add_rules(f"{TEXT}\ncompound", found=found)
    amendment(signer, drafted, ReportVersion.objects.get())
    client.force_login(supervisor)
    for name, rows in (("queue", 25), ("lists", 25)):
        with django_assert_max_num_queries(30):
            page = client.get(reverse(f"reportable:{name}"))
        assert len(page.context["page_obj"]) == rows
    with django_assert_max_num_queries(40):
        page = client.get(reverse("reportable:entry", args=[QueuedReport.objects.latest("pk").pk]))
    assert len(page.context["related"]) == 29
