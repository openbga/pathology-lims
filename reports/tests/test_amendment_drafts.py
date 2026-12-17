"""The editor selects exact printed fields and keeps every accepted proposal."""

from datetime import date, timedelta

import pytest
from django.core.exceptions import ValidationError

from core.models import AuditEvent
from reports import amendment_fields, amendments, services
from reports.models import (
    AMENDMENT_REASON_MAX,
    AmendmentCategory,
    AmendmentCategoryRevision,
    AmendmentDraft,
    AmendmentRevision,
    ReportVersion,
)
from reports.selectors import version_content
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment, category_for_test, saved
from reports.tests.conftest import PASSWORD, part_ids, sign, signed_in
from reports.tests.test_amendment_release import opening, review
from reports.tests.test_render import content
from signout.diagnosis import save_diagnosis


def test_collection_changes_must_be_real_laboratory_dates_and_times_by_the_frozen_receipt(settings):
    settings.TIME_ZONE = "America/New_York"
    source = content()
    # Receipt 2026-03-08 at 10:05 in the laboratory. The clock skips 02:00 through 02:59.
    for day, at in (
        ("2026-02-29", "10:00"),
        ("20260308", "10:00"),
        ("2026-03-09", ""),
        ("2026-03-08", "24:00"),
        ("2026-03-08", "8:00"),
        ("2026-03-08", "09:10:20"),
        ("2026-03-08", "02:30"),
        ("2026-03-08", "10:06"),
    ):
        with pytest.raises(ValidationError) as refusal:
            amendment_fields.correction(source, {"collected_on": day, "collected_time": at})
        assert set(refusal.value.message_dict) <= {"collected_on", "collected_time"}
    corrected, _, _ = amendment_fields.correction(
        source, {"collected_on": "2026-03-08", "collected_time": "10:05"}
    )
    assert corrected["case"]["collected_time"] == "10:05:00"
    assert source["case"]["collected_time"] == "09:15:00"
    # The laboratory uses the first occurrence. A 01:40 collection can precede the
    # second occurrence of 01:10 even though the printed local time appears later.
    source["case"]["received_at"] = "2026-11-01T01:10:00.000000-05:00"
    corrected, _, _ = amendment_fields.correction(
        source, {"collected_on": "2026-11-01", "collected_time": "01:40"}
    )
    assert corrected["case"]["collected_time"] == "01:40:00"


def test_fields_reject_bad_types_unmatched_selectors_and_invalid_identification():
    source = content()
    for pairs in (
        None,
        {},
        "site:A",
        [("site:A",)],
        [(True, "Site")],
        [("site:A", "One"), ("site:A", "Two")],
    ):
        with pytest.raises(ValidationError):
            amendment_fields.submitted(pairs)
    for key, value in (
        ("clinical_history", 1),
        ("comment:A", "x" * 4001),
        ("site:A", "x" * 201),
        ("diagnosis:A", " \t "),
        ("diagnosis:A", []),
        ("diagnosis:A", "A\0B"),
        ("identifier_value", "------"),
        ("family_name", "x" * 81),
        ("given_names", "x" * 121),
        ("family_name", "Private\nname"),
        ("identifier_scheme", ""),
        ("identifier_value", ""),
        ("identifier_issuer", "x" * 121),
        ("identifier_value", "x" * 61),
        ("collected_on", "\ud800"),
    ):
        with pytest.raises(ValidationError) as refusal:
            amendment_fields.correction(source, {key: value})
        assert set(refusal.value.message_dict) == {key}
        assert "Private" not in str(refusal.value)
    clear = {"identifier_scheme": "", "identifier_value": "", "identifier_issuer": ""}
    with pytest.raises(ValidationError) as unnamed:
        amendment_fields.correction(source, clear | {"family_name": ""})
    assert "family_name" in unnamed.value.message_dict
    body, _, _ = amendment_fields.correction(source, clear)
    assert body["patient"]["identifier"] is None
    new, _, _ = amendment_fields.correction(
        body, {"identifier_scheme": "Example", "identifier_value": "X-1"}
    )
    assert new["patient"]["identifier"] == {"scheme": "Example", "issuer": "", "value": "X-1"}


@pytest.mark.django_db
@pytest.mark.usefixtures("synthetic_pdf")
class TestDrafts:
    def test_opening_requires_a_reason_and_current_category_and_keeps_duplicate_openings(
        self, drafted, signer, viewer_signer
    ):
        first = sign(signer, drafted)
        options = opening(signer, drafted, first)
        for reason in (None, "\u00a0", False, "x" * (AMENDMENT_REASON_MAX + 1), "A\x00"):
            with pytest.raises(ValidationError) as refusal:
                amendments.open_amendment(**(options | {"reason": reason}))
            assert set(refusal.value.message_dict) == {"reason"}
        for bad in (True, 0, -1, None, "1", 2**64):
            for key in ("target_id", "case_id", "category_id", "category_revision"):
                with pytest.raises(ValidationError):
                    amendments.open_amendment(**(options | {key: bad}))
        assert not AmendmentDraft.objects.exists()
        draft = amendments.open_amendment(**options)
        assert amendments.open_amendment(**(options | {"reason": "Different"})) == draft
        assert draft.revisions.get().reason == options["reason"]
        assert draft.revisions.get().saved_at == draft.opened_at
        assert AuditEvent.objects.filter(action=amendments.OPENED).count() == 1
        with pytest.raises(ValidationError) as empty:
            review(signer, drafted, first, 1)
        assert empty.value.code == "no_changes"
        other = amendments.open_amendment(**(options | {"actor": viewer_signer}))
        assert other != draft and other.target_id == draft.target_id
        amendment(signer, drafted, first)
        assert not AmendmentDraft.objects.filter(target__replaced_by__isnull=True).exists()
        assert other.revisions.count() == 1 and draft.revisions.count() == 2
        with pytest.raises(ValidationError) as replaced:
            amendments.open_amendment(**options)
        assert replaced.value.code == "changed"

    def test_grouped_selectors_and_clears_preserve_every_other_value_including_age(
        self, assigned, signer, supervisor
    ):
        save_diagnosis(
            actor=signer,
            case_id=assigned.pk,
            parts=part_ids(assigned),
            text="Original text.",
            comment="Original comment.",
            microscopic="Original description.",
        )
        first = sign(signer, assigned)
        before = version_content(supervisor, first.number)
        assert before["patient"]["age"] is not None
        options = opening(signer, assigned, first)
        amendments.open_amendment(**options)
        edit = amendments.amendment_editor(signer, assigned.pk, first.pk)
        selectors = [field.key for field in edit.fields]
        assert selectors == [
            "diagnosis:A,B",
            "comment:A,B",
            "site:A",
            "site:B",
            "collected_on",
            "collected_time",
            "clinical_history",
        ]
        saving = options | {"source_id": first.pk, "expected_revision": 1}
        for key in (
            "diagnosis:A",
            "diagnosis:B,A",
            "comment:B",
            "site:C",
            "site:A,B",
            "microscopic:A,B",
            "gross:A",
            "received_at",
            "age",
            "patient",
            "number",
            "clinician",
            "unknown",
        ):
            with pytest.raises(ValidationError) as changed:
                amendments.save_amendment(**saving, values=[(key, "Invalid replacement")])
            assert set(changed.value.message_dict) == {"values"}
        for values in ([], [("site:B", before["parts"][1]["site"])], [("collected_time", "")]):
            with pytest.raises(ValidationError) as same:
                amendments.save_amendment(**saving, values=values)
            assert same.value.code == "no_changes"
        previous_date = (
            date.fromisoformat(before["case"]["collected_on"]) - timedelta(days=400)
        ).isoformat()
        # A printed date correction never reads the current date of birth or recomputes a
        # separately reported clinical age, even across more than one birthday.
        replacements = [
            ("collected_time", "08:45"),
            ("clinical_history", ""),
            ("site:B", "Example site"),
            ("comment:A,B", " "),
            ("collected_on", previous_date),
            ("diagnosis:A,B", "  Example\r\nreplacement.  "),
        ]
        head = amendments.save_amendment(**saving, values=replacements)
        assert head.changes == [
            "Diagnosis (A, B)",
            "Comment (A, B)",
            "Site (B)",
            "Collection date",
            "Collection time",
            "Clinical history",
        ]
        assert head.amendment_values["diagnosis:A,B"] == "Example\nreplacement."
        shown = review(signer, assigned, first)
        assert list(shown.changes) == head.changes
        following = amendment(signer, assigned, first, seen=shown.seen)
        after = version_content(supervisor, following.number)
        assert after["patient"] == before["patient"]
        assert after["diagnoses"] == [
            {
                "parts": ["A", "B"],
                "diagnosis": "Example\nreplacement.",
                "comment": "",
                "microscopic": "Original description.",
            }
        ]
        assert after["case"] == before["case"] | {
            "collected_on": previous_date,
            "collected_time": "08:45:00",
            "clinical_history": "",
        }
        assert after["parts"][1] == before["parts"][1] | {"site": "Example site"}
        assert version_content(supervisor, first.number) == before
        last = amendment(signer, assigned, following, values=[("collected_time", "")])
        assert version_content(supervisor, last.number)["case"]["collected_time"] is None

    def test_a_new_shared_source_requires_explicit_reapplication_never_automatic_retargeting(
        self, drafted, signer, viewer_signer, supervisor
    ):
        first = sign(signer, drafted)
        second = addendum(signer, drafted, first)
        head = saved(signer, drafted, second, values=[("comment:A", "New note")])
        assert head.source_id == first.pk
        review_before = review(signer, drafted, second)
        third = amendment(viewer_signer, drafted, first)
        edit = amendments.amendment_editor(signer, drafted.pk, second.pk)
        assert edit.source_changed and edit.saved_source_number == first.number
        assert edit.source_id == third.pk and edit.target_id == second.pk
        assert edit.values == {"comment:A": "New note"}
        options = opening(signer, drafted, second) | {
            "expected_revision": 2,
            "values": list(edit.values.items()),
        }
        for operation in (
            lambda: amendments.save_amendment(**options, source_id=first.pk),
            lambda: review(signer, drafted, second),
            lambda: amendment(signer, drafted, second, seen=review_before.seen),
        ):
            with pytest.raises(ValidationError) as refusal:
                operation()
            assert refusal.value.code == "changed"
        new = amendments.save_amendment(**options, source_id=edit.source_id)
        assert new.revision == 3 and new.source_id == third.pk
        shown = review(signer, drafted, second, 3)
        assert shown.target_number == second.number and shown.source_number == third.number
        fourth = amendment(signer, drafted, second, seen=shown.seen)
        corrected = version_content(supervisor, fourth.number)
        assert corrected["parts"][0]["site"] == "Updated site"
        assert corrected["diagnoses"][0]["comment"] == "New note"

    def test_a_renamed_or_retired_category_keeps_prior_revisions_but_needs_an_explicit_choice(
        self, drafted, signer, supervisor
    ):
        first = sign(signer, drafted)
        category = category_for_test()
        head = saved(signer, drafted, first, category=category)
        shown = review(signer, drafted, first)
        kwargs = opening(signer, drafted, first) | {
            "source_id": first.pk,
            "expected_revision": 2,
            "values": list(shown.values.items()),
            "reason": head.reason,
        }
        category.name, category.revision = "Revised wording", 2
        category.save()
        edit = amendments.amendment_editor(signer, drafted.pk, first.pk)
        assert edit.category_changed and edit.category_name == shown.category_name != category.name
        assert edit.values == shown.values
        with pytest.raises(ValidationError):
            amendments.save_amendment(**kwargs)
        with pytest.raises(ValidationError):
            review(signer, drafted, first)
        with pytest.raises(ValidationError):
            amendment(signer, drafted, first, seen=shown.seen)
        head = amendments.save_amendment(**(kwargs | {"category_revision": 2}))
        assert head.category_name == category.name and head.revision == 3
        updated = review(signer, drafted, first, 3)
        category.is_active, category.revision = False, 3
        category.save()
        assert list(AmendmentCategoryRevision.objects.values_list("is_active", flat=True)) == [
            True,
            True,
            False,
        ]
        with pytest.raises(ValidationError):
            amendment(signer, drafted, first, seen=updated.seen)
        with pytest.raises(ValidationError):
            amendments.save_amendment(**(kwargs | {"category_revision": 3, "expected_revision": 3}))
        replacement = AmendmentCategory.objects.create(code="NEW", name="Different category")
        final = amendments.save_amendment(
            **(kwargs | {"category_id": replacement.pk, "expected_revision": 3})
        )
        issued = amendment(signer, drafted, first, seen=review(signer, drafted, first, 4).seen)
        replacement.name, replacement.revision = "Later wording", 2
        replacement.save()
        assert (
            version_content(supervisor, issued.number)["amendment"]["category"]["name"]
            == final.category_name
        )
        assert list(AmendmentRevision.objects.values_list("category_revision", flat=True)) == [
            1,
            1,
            2,
            1,
        ]

    def test_stale_save_review_confirmation_and_replay_are_all_refused(
        self, drafted, signer, viewer_signer, settings
    ):
        first = sign(signer, drafted)
        head = saved(signer, drafted, first)
        before = review(signer, drafted, first)
        options = opening(signer, drafted, first) | {
            "expected_revision": 2,
            "source_id": first.pk,
            "reason": head.reason,
        }
        with pytest.raises(ValidationError) as same:
            amendments.save_amendment(**options, values=list(before.values.items()))
        assert same.value.code == "no_changes"
        current = amendments.save_amendment(**options, values=[("site:A", "Later site")])
        assert current.revision == 3
        with pytest.raises(ValidationError):
            amendments.save_amendment(**options, values=[("site:A", "Lost update")])
        with pytest.raises(ValidationError):
            review(signer, drafted, first)
        with pytest.raises(ValidationError):
            amendment(signer, drafted, first, seen=before.seen)
        shown = review(signer, drafted, first, 3)
        key = settings.SECRET_KEY
        settings.SECRET_KEY += "-example"
        assert review(signer, drafted, first, 3).seen != shown.seen
        settings.SECRET_KEY = key
        for invalid in ("", "x" * 64, "é" * 64, None):
            with signed_in(signer), pytest.raises(ValidationError) as refusal:
                amendments.sign_amendment(
                    actor=signer,
                    case_id=drafted.pk,
                    target_id=first.pk,
                    expected_revision=3,
                    seen=invalid,
                    password=PASSWORD,
                )
            assert refusal.value.code == "changed"
        other = saved(viewer_signer, drafted, first, values=[("site:A", "Later site")])
        assert other.draft_id != current.draft_id
        with pytest.raises(ValidationError):
            amendment(viewer_signer, drafted, first, seen=shown.seen)
        addendum(signer, drafted, first)
        with pytest.raises(ValidationError):
            amendment(signer, drafted, first, seen=shown.seen)
        refreshed = review(signer, drafted, first, 3)
        assert refreshed.number.endswith("-R3") and refreshed.seen != shown.seen
        assert refreshed.values == {"site:A": "Later site"}
        issued = amendment(signer, drafted, first, seen=refreshed.seen)
        with pytest.raises(ValidationError):
            amendment(signer, drafted, first, seen=refreshed.seen)
        assert ReportVersion.objects.filter(kind="amendment").get().pk == issued.pk

    def test_open_and_save_are_atomic_with_their_audit_event(self, drafted, signer, monkeypatch):
        first = sign(signer, drafted)
        options = opening(signer, drafted, first)

        def fail(**kwargs):
            assert AmendmentDraft.objects.exists() and AmendmentRevision.objects.exists()
            raise RuntimeError("Synthetic audit error.")

        with monkeypatch.context() as patch:
            patch.setattr(amendments, "record_event", fail)
            with pytest.raises(RuntimeError):
                amendments.open_amendment(**options)
        assert not AmendmentDraft.objects.exists() and not AmendmentRevision.objects.exists()
        draft = amendments.open_amendment(**options)
        monkeypatch.setattr(amendments, "record_event", fail)
        with pytest.raises(RuntimeError):
            amendments.save_amendment(
                **options, source_id=first.pk, expected_revision=1, values=[("site:A", "New site")]
            )
        assert draft.revisions.get().revision == 1
        assert not AuditEvent.objects.filter(action=amendments.SAVED).exists()
        assert not AuditEvent.objects.filter(action=services.AMENDMENT_ACTION).exists()
