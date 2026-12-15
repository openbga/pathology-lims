"""Staff access, attributed rescreening actions and policy from their normal entry points."""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.roles import RESCREEN_CYTOLOGY_CAPABILITY, SUPERVISE_CYTOLOGY_CAPABILITY
from cytology.models import RescreenDecision, RescreenMark, RescreenPolicy, RescreenResult
from histology.tests.conftest import he as he

from .primary_helpers import choices, screen
from .rescreen_helpers import authorize, configure, draw
from .test_primary_pages import access_for, grant_capabilities, select
from .test_primary_pages import ready as ready
from .workload_helpers import assess, policy

pytestmark = pytest.mark.django_db


def detail(case):
    return reverse("cytology:rescreen", args=[case.pk])


def action(case, name):
    return reverse("cytology:rescreen-action", args=[case.pk, name])


def input_from(response):
    return {
        field.html_name: field.value() if field.value() is not None else ""
        for field in response.context["form"]
    }


def post_form(client, url, **values):
    return client.post(url, input_from(client.get(url)) | values)


def test_initial_mark_and_policy_setup_from_primary_screen(
    client, ready, screener, supervisor, make_user
):
    first, adequacy = choices(supervisor)
    primary = reverse("cytology:gynecology", args=[ready.pk])
    record = reverse("cytology:gynecology-action", args=[ready.pk, "screen"])
    policy_url = reverse("cytology:rescreen-policy")
    client.force_login(screener)
    assert b"Rescreening policy required for release" in client.get(record).content
    assert (
        post_form(client, record, **select(ready, first, adequacy), higher_risk="on").url == primary
    )
    mark = RescreenMark.objects.get()
    assert mark.recorded_by == screener and mark.patient_id == ready.patient_id
    held = client.get(primary)
    assert b"Rescreening policy required" in held.content
    assert detail(ready).encode() in held.content
    assert reverse("reports:gynecology-sign", args=[ready.pk]).encode() not in held.content
    assert action(ready, "mark").encode() not in client.get(detail(ready)).content
    assert client.get(policy_url).status_code == 403

    admin = make_user("selection-admin", "admin")
    client.force_login(admin)
    setup = client.get(policy_url)
    assert b"No rescreening policy set" in setup.content
    original = input_from(setup)
    rejected = client.post(policy_url, original | {"percent": "9", "reason": "Example policy."})
    assert rejected.status_code == 200 and rejected.context["form"].errors["percent"]
    assert rejected.context["form"]["reason"].value() == "Example policy."
    assert client.post(
        policy_url, original | {"percent": "10", "reason": "First example policy."}
    ).url == reverse("lab-profile")
    stale = client.post(policy_url, original | {"percent": "20", "reason": "Old example."})
    assert stale.status_code == 409 and b"Old example." not in stale.content
    assert b"First example policy." in stale.content
    assert RescreenPolicy.objects.count() == 1
    assert b"Awaiting independent rescreen" in client.get(detail(ready)).content


def test_late_mark_is_available_to_current_primary_author_on_replacement(
    client, ready, screener, supervisor, make_user
):
    configure(make_user("selection-admin", "admin"))
    first, adequacy = choices(supervisor)
    positive, _ = choices(supervisor, suffix="positive", is_negative=False, allow_release=False)
    screen(screener, ready, first, adequacy)
    primary = screen(
        screener, ready, positive, adequacy, action="correct", reason="Example correction."
    )
    mark_url = action(ready, "mark")
    reader = make_user("other-primary-reader", "cytotechnologist")
    client.force_login(reader)
    assert mark_url.encode() not in client.get(detail(ready)).content
    blocked = client.get(mark_url)
    assert blocked.context["form"] is None
    client.force_login(screener)
    primary_correction = reverse("cytology:gynecology-action", args=[ready.pk, "correct"])
    assert "higher_risk" in input_from(client.get(primary_correction))
    assert mark_url.encode() in client.get(detail(ready)).content
    assert post_form(client, mark_url, reason="Example late mark.").url == detail(ready)
    mark = RescreenMark.objects.get()
    assert mark.primary_id == primary.pk and mark.recorded_by == screener
    assert b"Example late mark." in client.get(detail(ready)).content
    assert "higher_risk" not in input_from(client.get(primary_correction))


def test_scoped_worklist_reentry_review_and_supervisory_history(
    client, ready, screener, supervisor, make_user, billing, cyto_case
):
    configure(make_user("selection-admin", "admin"))
    primary, adequacy = choices(supervisor)
    replacement, _ = choices(supervisor, suffix="two")
    screen(screener, ready, primary, adequacy)
    reviewer = authorize(billing)
    client.force_login(reviewer)
    assert client.get(detail(cyto_case)).status_code == 404
    assert client.get(reverse("cytology:gynecology", args=[ready.pk])).status_code == 403
    assert client.get(reverse("signout:preview", args=[cyto_case.pk])).status_code == 403
    pending = client.get(detail(ready))
    assert b"Awaiting selection" in pending.content and "no-store" in pending["Cache-Control"]
    assert access_for(pending).get().patient_at_read_id == ready.patient_id
    assert ready.patient.number.encode() not in pending.content
    assert primary.wording.encode() not in pending.content
    draw_url = action(ready, "draw")
    draw_form = client.get(draw_url)
    assert b"Closes the whole group" in draw_form.content
    assert b"scheduled job runs after" in draw_form.content
    assert not RescreenResult.objects.exists()
    assert client.post(draw_url, input_from(draw_form)).url == detail(ready)

    wait = reverse("cytology:rescreening", query={"queue": "waiting"})
    rescreen_url = action(ready, "rescreen")
    client.force_login(authorize(screener))
    primary_page = client.get(detail(ready))
    assert b"Your account recorded one of those entries." in primary_page.content
    assert rescreen_url.encode() not in primary_page.content
    assert detail(ready).encode() not in client.get(wait).content
    assert client.get(rescreen_url).context["form"] is None
    client.force_login(reviewer)
    assert detail(ready).encode() in client.get(wait).content
    assert post_form(client, rescreen_url, interpretation=replacement.pk).url == detail(ready)
    assert b"No cases waiting for you to rescreen" in client.get(wait).content
    result = RescreenResult.objects.get()
    assert result.recorded_by == reviewer
    case_url = reverse("cases:detail", args=[ready.pk])
    assert detail(ready).encode() in client.get(case_url).content
    record = client.get(detail(ready))
    assert b"Awaiting supervisory decision" in record.content
    correction_url = action(ready, "correct")
    before_decision = input_from(client.get(correction_url))
    assert correction_url.encode() in record.content
    assert action(ready, "decide").encode() not in record.content
    assert client.get(action(ready, "decide")).status_code == 403

    grant_capabilities(supervisor, SUPERVISE_CYTOLOGY_CAPABILITY)
    client.force_login(supervisor)
    changed = reverse("cytology:rescreening", query={"queue": "changed"})
    assert detail(ready).encode() in client.get(changed).content
    decide_url = action(ready, "decide")
    assert b"Record decision" in client.get(decide_url).content
    assert post_form(
        client, decide_url, interpretation=primary.pk, reason="Example first decision."
    ).url == detail(ready)
    assert b"Correct decision" in client.get(detail(ready)).content
    assert b"No rescreens awaiting a decision" in client.get(changed).content
    assert detail(ready).encode() in client.get(case_url).content
    assert post_form(
        client, decide_url, interpretation=replacement.pk, reason="Example amended decision."
    ).url == detail(ready)
    with CaptureQueriesContext(connection) as queries:
        history = client.get(detail(ready))
    assert b"Example first decision." in history.content
    assert b"Example amended decision." in history.content
    assert b"Release requires confirmation" in history.content
    assert len(access_for(history)) == 1
    assert not [
        row
        for row in queries
        if 'FROM "cytology_rescreenresult"' in row["sql"]
        and 'WHERE "cytology_rescreenresult"."id"' in row["sql"]
    ]
    assert RescreenDecision.objects.count() == 2

    client.force_login(reviewer)
    stale = client.post(
        correction_url,
        before_decision | {"interpretation": primary.pk, "reason": "Unsaved old evidence."},
        HTTP_X_VR_FORM="1",
    )
    assert stale.status_code == 409 and b"Unsaved old evidence." not in stale.content
    assert access_for(stale).get().patient_at_read_id == ready.patient_id
    assert post_form(
        client, correction_url, interpretation=primary.pk, reason="Example corrected review."
    ).url == detail(ready)
    assert post_form(client, action(ready, "void"), reason="Example voided review.").url == detail(
        ready
    )
    page = client.get(detail(ready))
    assert (
        b"Example corrected review." in page.content and b"Example voided review." in page.content
    )
    assert b"Awaiting independent rescreen" in page.content
    assert "reason" in input_from(client.get(rescreen_url))

    grant = reviewer.user_permissions.get(codename=RESCREEN_CYTOLOGY_CAPABILITY)
    reviewer.user_permissions.remove(grant)
    assert client.get(detail(ready)).status_code == 403
    assert detail(ready).encode() not in client.get(case_url).content


def test_supervisor_can_acknowledge_a_corrected_agreement(
    client, ready, screener, supervisor, billing, make_user
):
    configure(make_user("selection-admin", "admin"))
    primary, adequacy = choices(supervisor)
    other, _ = choices(supervisor, suffix="two")
    screen(screener, ready, primary, adequacy)
    reviewer = authorize(billing)
    draw(reviewer, ready)
    client.force_login(reviewer)
    assert post_form(client, action(ready, "rescreen"), interpretation=other.pk).url == detail(
        ready
    )
    assert post_form(
        client, action(ready, "correct"), interpretation=primary.pk, reason="Example correction."
    ).url == detail(ready)

    grant_capabilities(supervisor, SUPERVISE_CYTOLOGY_CAPABILITY)
    client.force_login(supervisor)
    url = action(ready, "decide")
    form = client.get(url)
    assert b"Earlier change still needs a decision" in form.content
    assert [value for value, _ in form.context["form"].fields["interpretation"].choices] == [
        "",
        primary.pk,
    ]
    assert post_form(
        client, url, interpretation=primary.pk, reason="Example acknowledgment."
    ).url == detail(ready)
    detail_page = client.get(detail(ready))
    assert b"Example acknowledgment." in detail_page.content
    assert b"Correct decision" not in detail_page.content
    assert client.get(url).context["form"] is None


def test_rescreen_workload_holds_and_own_hours_without_primary_grant(
    client, ready, screener, supervisor, billing, make_user
):
    admin = make_user("selection-admin", "admin")
    configure(admin)
    first, adequacy = choices(supervisor)
    screen(screener, ready, first, adequacy)
    reviewer = authorize(billing)
    draw(reviewer, ready)
    policy(admin)
    grant_capabilities(supervisor, SUPERVISE_CYTOLOGY_CAPABILITY)
    assess(supervisor, reviewer)
    client.force_login(reviewer)

    rescreen_url = action(ready, "rescreen")
    assert b"Enter today" in client.get(rescreen_url).content
    missing = post_form(client, rescreen_url, interpretation=first.pk)
    assert missing.status_code == 200
    assert b"before screening" in missing.content
    assert not RescreenResult.objects.exists()
    hours = reverse("cytology:workload-declaration")
    assert post_form(client, hours, hours="0").url.startswith(reverse("cytology:workload"))
    assert b"No slides remaining" in client.get(rescreen_url).content
    unfit = post_form(client, rescreen_url, interpretation=first.pk)
    assert b"would exceed" in unfit.content
    assert post_form(client, hours, hours="8", reason="Example hours.").url.startswith(
        reverse("cytology:workload")
    )
    assert post_form(client, rescreen_url, interpretation=first.pk).url == detail(ready)
    assert ready.number.encode() in client.get(reverse("cytology:workload")).content
    assert client.get(reverse("cytology:screening")).status_code == 403
    assert client.get(reverse("cytology:workload-person", args=[screener.pk])).status_code == 403
