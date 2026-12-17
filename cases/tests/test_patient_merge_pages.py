"""The pages of duplicate patients and merging (patients.views): the possible duplicates list for
holders of Can view patient information only, the merge page for the Laboratory supervisor role,
the list of merges and the patient's own page. Numbers only in the pages; each identity through its
own Reveal; each patient listed or opened an access record. Synthetic data only."""

from datetime import date

import pytest
from django.urls import reverse

from cases.models import Case
from cases.services import accession_case
from core.models import AccessKind, AccessRecord
from patients import merging
from patients.models import Patient, PatientIdentifier, PatientMerge
from patients.services import create_patient

REASON = "The same invented person was registered twice at two receptions."
NAMES = (b"Zzcasefamily", b"Qqcasegiven", b"Zzduplicate", b"Qqduplicate", b"1970-03-15")


@pytest.fixture
def duplicate(supervisor, female):
    return Patient.objects.get(
        pk=create_patient(
            actor=supervisor,
            sex=female,
            family_name="Zzcasefamily",
            given_names="Qqcasegiven",
            birth_date=date(1970, 3, 15),
        ).pk
    )


@pytest.fixture
def holder(make_user):
    return make_user("holder", "histotechnologist", grant=True)


def no_names(content):
    return not any(name in content for name in NAMES)


def reads(user, kind=None):
    rows = AccessRecord.objects.filter(account_id=user.pk)
    if kind:
        rows = rows.filter(kind=kind)
    return set(rows.values_list("object_id", flat=True))


@pytest.mark.parametrize("route", ["patients:duplicates", "patients:merges"])
def test_unexpected_filter_redirects_to_the_clean_list(client, holder, route):
    client.force_login(holder)
    url = reverse(route)
    response = client.get(url, {"page": 2, "q": "unexpected"})
    assert response.status_code == 302
    assert response["Location"] == url


def test_possible_duplicates_for_a_holder_by_name_and_by_identifier(
    client, holder, supervisor, patient, duplicate, mrn
):
    PatientIdentifier.objects.create(patient=patient, scheme=mrn, value="MRN-PAIR-1")
    PatientIdentifier.objects.create(patient=duplicate, scheme=mrn, value="mrn pair 1")
    client.force_login(holder)
    page = client.get(reverse("patients:duplicates"))
    assert page.status_code == 200
    content = page.content
    # This list has a match filter, even though it has no search box.
    assert b'type="submit">Apply</button>' in content
    assert no_names(content) and b"MRN-PAIR-1" not in content
    assert (
        b"Same name and date of birth" in content
        and f"Same identifier: {mrn.name}".encode() in content
    )
    assert patient.number.encode() in content and duplicate.number.encode() in content
    pair = {str(patient.pk), str(duplicate.pk)}
    assert reads(holder, AccessKind.FOUND) == pair  # by the identifier
    assert reads(holder, AccessKind.REVEALED) == pair  # by name and date of birth
    # Help describes the supervisor action to every reader. Only its holders get a link.
    assert not page.context["can_merge"]
    assert f'href="{reverse("patients:merge")}'.encode() not in content
    client.force_login(supervisor)
    content = client.get(reverse("patients:duplicates")).content
    assert reverse(
        "patients:merge", query={"keep": patient.pk, "merge": duplicate.pk}
    ).encode() in (content.replace(b"&amp;", b"&"))


def test_possible_duplicates_without_the_permission_lists_nothing(
    client, accessioner, patient, duplicate
):
    client.force_login(accessioner)
    page = client.get(reverse("patients:duplicates"))
    assert page.status_code == 403
    assert patient.number.encode() not in page.content
    assert not AccessRecord.objects.filter(account_id=accessioner.pk).exists()


def test_a_merged_record_is_not_a_possible_duplicate(
    client, holder, supervisor, patient, duplicate
):
    merging.merge_patients(
        actor=supervisor,
        kept_id=patient.pk,
        merged_id=duplicate.pk,
        reason=REASON,
        evidence=merging.merge_evidence(supervisor, patient.pk, duplicate.pk),
    )
    client.force_login(holder)
    assert duplicate.number.encode() not in client.get(reverse("patients:duplicates")).content


def merge_page(client, kept, merged):
    return client.get(reverse("patients:merge", query={"keep": kept.pk, "merge": merged.pk}))


def sent(page, **changes):
    form = page.context["form"]
    data = {field.name: field.value() for field in form.hidden_fields()}
    data.update(reason=REASON, confirm="on")
    data.update(changes)
    return data


def test_the_merge_page_shows_numbers_and_merges(
    client, supervisor, accessioner, accession_args, patient, duplicate, mrn
):
    case = accession_case(actor=accessioner, **accession_args(patient=duplicate))
    PatientIdentifier.objects.create(patient=duplicate, scheme=mrn, value="MRN-MOVES-2")
    client.force_login(supervisor)
    page = merge_page(client, patient, duplicate)
    assert page.status_code == 200
    content = page.content
    number = Case.objects.get(pk=case.pk).number
    assert number.encode() in content and no_names(content) and b"MRN-MOVES-2" not in content
    assert page.context["identifiers_moving"] == 1
    assert reads(supervisor, AccessKind.RECORD) >= {str(patient.pk), str(duplicate.pk)}
    # Reason and confirmation are required, and what was typed is kept.
    missing = client.post(reverse("patients:merge"), sent(page, confirm=""))
    assert missing.status_code == 200 and missing.context["form"].errors["confirm"]
    assert REASON.encode() in missing.content
    done = client.post(reverse("patients:merge"), sent(page))
    assert done.status_code == 302 and done.url == reverse("patients:detail", args=[patient.pk])
    record = PatientMerge.objects.get()
    assert record.case_numbers == [number] and record.identifiers_moved == 1
    assert Case.objects.get(pk=case.pk).patient_id == patient.pk


def test_a_stale_merge_page_merges_nothing_and_keeps_the_reason(
    client, supervisor, patient, duplicate, mrn
):
    client.force_login(supervisor)
    page = merge_page(client, patient, duplicate)
    PatientIdentifier.objects.create(patient=duplicate, scheme=mrn, value="MRN-LATE-3")
    answer = client.post(reverse("patients:merge"), sent(page))
    assert answer.status_code == 200 and not PatientMerge.objects.exists()
    assert REASON.encode() in answer.content
    assert merging.CHANGED.encode() in answer.content.replace(b"&#x27;", b"'")
    assert answer.context["identifiers_moving"] == 1  # the page as it is now
    again = client.post(reverse("patients:merge"), sent(answer))
    assert again.status_code == 302 and PatientMerge.objects.exists()


def test_the_merge_page_refuses_other_roles_and_a_merged_record(
    client, supervisor, accessioner, holder, patient, duplicate
):
    for user in (accessioner, holder):
        client.force_login(user)
        assert merge_page(client, patient, duplicate).status_code == 403
        assert client.get(reverse("patients:merge")).status_code == 403
    client.force_login(supervisor)
    merging.merge_patients(
        actor=supervisor,
        kept_id=patient.pk,
        merged_id=duplicate.pk,
        reason=REASON,
        evidence=merging.merge_evidence(supervisor, patient.pk, duplicate.pk),
    )
    page = merge_page(client, duplicate, patient)
    assert page.status_code == 200 and page.context["form"] is None
    assert duplicate.number.encode() in page.content and b"already merged" in page.content


def test_choosing_two_records_by_number(client, supervisor, patient, duplicate):
    client.force_login(supervisor)
    chooser = client.get(reverse("patients:merge"))
    assert chooser.status_code == 200 and b"Record to keep" in chooser.content
    found = client.post(
        reverse("patients:merge"), {"keep_number": patient.number, "merge_number": duplicate.number}
    )
    assert found.status_code == 302
    assert found.url == reverse("patients:merge", query={"keep": patient.pk, "merge": duplicate.pk})
    unknown = client.post(
        reverse("patients:merge"), {"keep_number": patient.number, "merge_number": "PT-999999"}
    )
    assert unknown.status_code == 200 and b"No patient record has that number" in unknown.content
    # From the kept record's page, by the other record's number.
    detail = client.get(reverse("patients:detail", args=[patient.pk]))
    assert b"Merge another record into this one" in detail.content
    typed = client.get(reverse("patients:merge"), {"keep": patient.pk})
    assert (
        typed.status_code == 200 and typed.context["form"]["keep_number"].value() == patient.number
    )
    assert b'method="post"' in typed.content
    assert patient.number not in found.url and duplicate.number not in found.url


def test_empty_merges_list_has_no_table_controls(client, supervisor):
    client.force_login(supervisor)
    page = client.get(reverse("patients:merges"))
    assert page.status_code == 200
    assert b"When a supervisor merges two patient records" in page.content
    assert b'data-vr-filter-grid="patients.merges"' not in page.content
    assert b'data-vr-columns-for="patients.merges"' not in page.content
    assert b'type="submit">Apply</button>' not in page.content
    assert f'href="{reverse("patients:merge")}"'.encode() in page.content


def test_the_merges_list_and_both_patients_pages(client, supervisor, billing, patient, duplicate):
    merging.merge_patients(
        actor=supervisor,
        kept_id=patient.pk,
        merged_id=duplicate.pk,
        reason=REASON,
        evidence=merging.merge_evidence(supervisor, patient.pk, duplicate.pk),
    )
    client.force_login(billing)
    listing = client.get(reverse("patients:merges"))
    assert listing.status_code == 200 and no_names(listing.content)
    assert duplicate.number.encode() in listing.content and REASON.encode() in listing.content
    assert b'data-vr-columns-for="patients.merges"' in listing.content
    assert b"data-vr-sort-slot" in listing.content
    assert b'type="submit">Apply</button>' not in listing.content
    assert not listing.context["can_merge"]
    assert f'href="{reverse("patients:merge")}'.encode() not in listing.content
    merged_page = client.get(reverse("patients:detail", args=[duplicate.pk]))
    assert b"This record was merged into" in merged_page.content
    assert reverse("patients:detail", args=[patient.pk]).encode() in merged_page.content
    titles = [entry["title"] for entry in merged_page.context["history"]]
    assert "Merged into another record" in titles
    kept_page = client.get(reverse("patients:detail", args=[patient.pk]))
    assert duplicate.number.encode() in kept_page.content
    assert "Another record merged into this one" in [
        e["title"] for e in kept_page.context["history"]
    ]
    assert no_names(merged_page.content) and no_names(kept_page.content)
    client.force_login(supervisor)
    assert (
        f'href="{reverse("patients:merge")}"'.encode()
        in client.get(reverse("patients:merges")).content
    )


@pytest.mark.parametrize("role", ["admin", "supervisor"])
def test_role_alone_never_opens_or_posts_a_comparison(
    client, supervisor, patient, duplicate, make_user, role
):
    user = make_user("no-grant", role)
    client.force_login(supervisor)
    data = sent(merge_page(client, patient, duplicate))
    client.force_login(user)
    for page in (
        client.get(reverse("patients:duplicates")),
        client.get(reverse("patients:merge")),
        merge_page(client, patient, duplicate),
        client.post(reverse("patients:merge"), data),
    ):
        assert page.status_code == 403
        assert patient.number.encode() not in page.content
    assert not reads(user)
    assert not PatientMerge.objects.exists()


@pytest.mark.confirmation
def test_first_reveal_confirmation_precedes_comparison_and_save(
    client, supervisor, patient, duplicate
):
    from core.models import RevealConfirmationRule

    client.force_login(supervisor)
    data = sent(merge_page(client, patient, duplicate))
    RevealConfirmationRule.objects.update_or_create(pk=1, defaults={"first_reveal": True})
    for response in (
        client.get(reverse("patients:duplicates")),
        merge_page(client, patient, duplicate),
        client.post(reverse("patients:merge"), data),
    ):
        assert response.status_code == 302 and response.url.startswith(
            reverse("account-confirm-reveal")
        )
        assert not AccessRecord.objects.filter(request_ref=response["X-Request-ID"]).exists()
        assert "no-store" in response["Cache-Control"]
    assert not PatientMerge.objects.exists()

    from accounts.confirmation import PASSWORD_FIELD
    from cases.tests.conftest import PASSWORD

    confirmed = client.post(
        reverse("account-confirm-reveal"),
        {PASSWORD_FIELD: PASSWORD, "next": reverse("patients:duplicates")},
    )
    assert confirmed.status_code == 302 and confirmed.url == reverse("patients:duplicates")
    for url in (
        confirmed.url,
        reverse("patients:merge", query={"keep": patient.pk, "merge": duplicate.pk}),
    ):
        head = client.head(url)
        assert head.status_code == 200
        assert not AccessRecord.objects.filter(request_ref=head["X-Request-ID"]).exists()
        page = client.get(url)
        assert page.status_code == 200 and "no-store" in page["Cache-Control"]
        assert AccessRecord.objects.filter(request_ref=page["X-Request-ID"]).count() == 2
    assert not PatientMerge.objects.exists()


def test_portal_is_refused_even_by_direct_patient_addresses(
    client, make_user, clinic, patient, duplicate, supervisor
):
    client.force_login(supervisor)
    data = sent(merge_page(client, patient, duplicate))
    portal = make_user("clinic-portal", client=clinic)
    client.force_login(portal)
    for response in (
        client.get(reverse("patients:duplicates")),
        client.get(reverse("patients:merges")),
        merge_page(client, patient, duplicate),
        client.post(reverse("patients:merge"), data),
    ):
        assert response.status_code == 403
        assert patient.number.encode() not in response.content
    assert not reads(portal) and not PatientMerge.objects.exists()


def test_more_than_one_hundred_groups_can_be_reached_with_only_visible_reads(
    client, holder, female, django_assert_max_num_queries
):
    from patients.models import format_number

    Patient.objects.bulk_create(
        Patient(
            number=format_number(i + 1),
            family_name=f"Zztwin{i // 2}",
            sex=female,
            birth_date=date(1980, 3, 17),
            created_by=holder,
        )
        for i in range(202)
    )
    client.force_login(holder)
    url = reverse("patients:duplicates")
    first = client.get(url, {"basis": "name"})
    assert first.status_code == 200
    assert len(first.context["page_obj"]) == 25
    assert first.context["page_obj"].paginator.count == 101
    assert AccessRecord.objects.filter(request_ref=first["X-Request-ID"]).count() == 50
    with django_assert_max_num_queries(68):
        last = client.get(url, {"per_page": 100, "page": 2})
    assert last.status_code == 200
    assert [row["facts"].number for row in last.context["page_obj"][0]["rows"]] == [
        format_number(201),
        format_number(202),
    ]
    assert AccessRecord.objects.filter(request_ref=last["X-Request-ID"]).count() == 2
    assert b"Zztwin" not in last.content
    with django_assert_max_num_queries(68):
        descending = client.get(url, {"sort": "-first", "per_page": 100})
    assert [row["facts"].number for row in descending.context["page_obj"][0]["rows"]] == [
        format_number(201),
        format_number(202),
    ]
    assert AccessRecord.objects.filter(request_ref=descending["X-Request-ID"]).count() == 200


def test_matching_is_by_whole_identifier_scheme_and_issuer_or_exact_name_and_date(
    client, holder, patient, duplicate, mrn
):
    from clients.models import IdentifierScheme

    second = IdentifierScheme.objects.create(kind="patient", code="OTHER", name="Other number")
    PatientIdentifier.objects.create(
        patient=patient, scheme=mrn, value="EX-43210", issuer="House A"
    )
    other = PatientIdentifier.objects.create(
        patient=duplicate, scheme=mrn, value="EX-43210", issuer="House B"
    )
    PatientIdentifier.objects.create(
        patient=duplicate, scheme=second, value="EX-43210", issuer="House A"
    )
    PatientIdentifier.objects.create(
        patient=duplicate, scheme=mrn, value="EX-4321", issuer="House A"
    )
    client.force_login(holder)
    url = reverse("patients:duplicates")
    assert not client.get(url, {"basis": "identifier"}).context["page_obj"]
    assert len(client.get(url, {"basis": "name"}).context["page_obj"]) == 1
    Patient.objects.filter(pk=duplicate.pk).update(given_names="Different")
    assert not client.get(url).context["page_obj"]
    redundant = PatientIdentifier.objects.create(
        patient=duplicate, scheme=mrn, value="ex 43-210", issuer="house-A"
    )
    assert len(client.get(url, {"basis": "identifier"}).context["page_obj"]) == 1
    PatientIdentifier.objects.filter(pk__in=[other.pk, redundant.pk]).update(is_active=False)
    assert not client.get(url).context["page_obj"]


def test_neither_choice_nor_confirmation_accepts_kept_typing():
    from accounts.kept import keepable
    from patients.forms import MergeChoiceForm, MergeForm

    for form in (MergeChoiceForm(), MergeForm()):
        assert keepable(form) == ([], [], [])


def test_inactive_source_cannot_introduce_an_unconfirmed_active_holder(
    client, supervisor, patient, duplicate, mrn, female
):
    from django.core import signing
    from django.core.exceptions import ValidationError

    from core.models import AuditEvent
    from patients.services import add_identifier, set_patient_status, update_patient

    # The third party was given the same identifier when the duplicate was inactive.
    value = "ZZ-TEST-00089"
    original = add_identifier(
        actor=supervisor, patient_id=duplicate.pk, scheme=mrn, value=value, issuer="Other issuer"
    )
    set_patient_status(
        actor=supervisor,
        patient_id=duplicate.pk,
        expected_revision=duplicate.revision,
        is_active=False,
        reason=REASON,
    )
    client.force_login(supervisor)
    stale = merge_page(client, patient, duplicate)
    assert "confirm_others" not in stale.context["form"].fields
    third = create_patient(actor=supervisor, sex=female, family_name="Zzoutside", phone="555-0000")
    holder = add_identifier(
        actor=supervisor,
        patient_id=third.pk,
        scheme=mrn,
        value="zz test 00089",
        issuer="Different issuer",
    )
    url = reverse("patients:merge")
    stale_response = client.post(url, sent(stale, confirm_others="on"))
    assert not PatientMerge.objects.exists()
    assert merging.CHANGED in stale_response.content.decode()

    def shown(response):
        assert response.status_code == 200
        assert third.number.encode() in response.content
        assert response.context["form"].fields["confirm_others"].required
        assert not response.context["form"]["confirm_others"].value()
        assert not response.context["form"]["confirm"].value()
        matches = AccessRecord.objects.filter(
            request_ref=response["X-Request-ID"], kind=AccessKind.FOUND
        )
        assert list(matches.values_list("object_id", flat=True)) == [str(third.pk)]
        evidence = sent(response)["evidence"]
        claim = signing.loads(evidence, salt=merging.EVIDENCE_SALT)
        assert set(claim) == {"actor", "kept", "merged", "shown"}
        assert len(claim["shown"]) == 64
        for private in (
            value,
            "zztest00089",
            "zz test 00089",
            "Other issuer",
            "Different issuer",
            "Zzoutside",
            "555-0000",
        ):
            assert private.lower() not in response.content.decode().lower()

    shown(stale_response)
    current = merge_page(client, patient, duplicate)
    shown(current)
    with pytest.raises(ValidationError, match="different people"):
        merging.merge_patients(
            actor=supervisor,
            kept_id=patient.pk,
            merged_id=duplicate.pk,
            reason=REASON,
            evidence=sent(current)["evidence"],
        )
    missing = client.post(url, sent(current))
    shown(missing)
    assert missing.context["form"].errors["confirm_others"]
    assert not PatientMerge.objects.exists()
    # Same patient id, changed evidence. The separate confirmation must be repeated.
    update_patient(
        actor=supervisor,
        patient_id=third.pk,
        expected_revision=third.revision,
        family_name="Zznewspelling",
        reason="Checked the spelling.",
    )
    changed = client.post(url, sent(missing, confirm_others="on"))
    shown(changed)
    assert merging.CHANGED in changed.content.decode() and not PatientMerge.objects.exists()
    PatientIdentifier.objects.filter(pk=holder.pk).update(revision=holder.revision + 1)
    again = client.post(url, sent(changed, confirm_others="on"))
    shown(again)
    assert merging.CHANGED in again.content.decode() and not PatientMerge.objects.exists()
    saved = client.post(url, sent(again, confirm_others="on"))
    assert saved.status_code == 302 and PatientMerge.objects.count() == 1
    assert PatientIdentifier.objects.get(pk=original.pk).patient_id == patient.pk
    event = AuditEvent.objects.get(action=merging.MERGED_HERE)
    assert event.after["confirmed_different_numbers"] == [third.number]
    assert value not in str(event.after) and "Zznewspelling" not in str(event.after)


def test_confirm_only_other_active_holders_of_identifiers_that_move(
    client, supervisor, patient, duplicate, mrn, female
):
    from clients.models import IdentifierScheme

    another = IdentifierScheme.objects.create(kind="patient", code="EX", name="Example")
    yes = create_patient(actor=supervisor, sex=female, family_name="Zzyes")
    no = create_patient(actor=supervisor, sex=female, family_name="Zzno")
    off = create_patient(actor=supervisor, sex=female, family_name="Zzoff")
    Patient.objects.filter(pk=off.pk).update(is_active=False)
    for owner, scheme, value, active in (
        (duplicate, mrn, "PAIR-001", True),
        (patient, mrn, "PAIR-001", True),
        (no, mrn, "PAIR-001", True),  # identical copy already held on the record to keep
        (duplicate, mrn, "PAIR-002", False),
        (no, mrn, "PAIR-002", True),
        (duplicate, mrn, "PAIR-003", True),
        (no, mrn, "PAIR-003", False),
        (no, another, "PAIR-003", True),
        (no, mrn, "PAIR-0030", True),
        (off, mrn, "PAIR-003", True),
        (yes, mrn, "PAIR-003", True),
        (duplicate, mrn, "PAIR-004", True),
        (yes, mrn, "PAIR-004", True),
    ):
        PatientIdentifier.objects.create(
            patient_id=owner.pk, scheme=scheme, value=value, is_active=active
        )
    client.force_login(supervisor)
    page = merge_page(client, patient, duplicate)
    assert [row.pk for row in page.context["other_holders"]] == [yes.pk]
    assert reads(supervisor, AccessKind.FOUND) == {str(yes.pk)}
    assert no.number.encode() not in page.content and off.number.encode() not in page.content
    assert b"PAIR-" not in page.content


@pytest.mark.parametrize(
    "endpoint,service",
    [("identifier-correct", "correct_identifier"), ("identifier-status", "set_identifier_status")],
)
def test_an_identifier_page_reloads_the_owner_after_a_merge_during_the_save(
    client, supervisor, patient, duplicate, mrn, monkeypatch, endpoint, service
):
    from patients import views

    current = PatientIdentifier.objects.create(patient=duplicate, scheme=mrn, value="ZZ-EXAMPLE")
    original = getattr(views, service)

    def after_merge(**kwargs):
        merging.merge_patients(
            actor=supervisor,
            kept_id=patient.pk,
            merged_id=duplicate.pk,
            reason=REASON,
            evidence=merging.merge_evidence(supervisor, patient.pk, duplicate.pk),
        )
        return original(**kwargs)

    monkeypatch.setattr(views, service, after_merge)
    client.force_login(supervisor)
    response = client.post(
        reverse(f"patients:{endpoint}", args=[current.pk]),
        {
            "expected_revision": current.revision,
            "reason": "Recheck entry.",
            "value": "ZZ-EDITED",
        },
    )
    assert response.status_code == 200 and response.context["form"].errors
    assert response.context["patient"].pk == patient.pk
    assert response.context["cancel_url"] == reverse("patients:detail", args=[patient.pk])
    assert (
        patient.number.encode() in response.content
        and duplicate.number.encode() not in response.content
    )
    current.refresh_from_db()
    assert current.patient_id == patient.pk and current.is_active and current.revision == 2
