"""Contract tests for the Python surface, presentation inputs and ordinary validation.

Stage beside tests.support. All records, including the marker strings, are synthetic.
"""

import ast
import inspect
import re
import sys
from collections import Counter
from contextlib import contextmanager
from dataclasses import fields
from datetime import date, timedelta
from html.parser import HTMLParser
from pathlib import Path

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import Client, override_settings
from django.urls import reverse
from django.views.debug import get_exception_reporter_filter

from core.models import AccessRecord, RevealConfirmationRule
from patients import ages, history, seed, selectors, services
from patients.models import IDENTIFIER_MAX, PatientCorrection

from .support import FAMILY, IDENTIFIER, MARKED_TEXT, record_patient
from .test_patient_data_carriers_are_detected import carrier_issues

pytestmark = pytest.mark.django_db
# Round 3 (the lead): the names added to the lists below are classified here, as the gate asks;
# their success and refusal adapters are in test_new_patient_names_reach_their_documented_result.py.
SURFACE = {
    services: set(
        "hold_identifiers read_confirmation create_patient update_patient "
        "set_patient_status add_identifier set_identifier_status correct_identifier "
        "hold_identifier_holders hold_case_patient hold_patients_for_move record_case_move "
        # test_identifier_systems.py: the refusal alone, which names no value.
        "held_already".split()
    ),
    selectors: set(
        "offered_schemes patient_schemes offered_patients offered_patient number_from "
        "facts_rows patient_by_number find_patients find_by_name facts recorded_details "
        "recorded identifier_rows case_facts possible_duplicates".split()
    ),
    history: {"correction_details", "earlier_lines", "patient_history"},
    ages: {
        "lab_today",
        "years_before",
        "age_on",
        "age_of",
        "range_upper_years",
        "age_range",
        "age_text",
    },
    seed: {"seed_setup", "seed_records"},
}
WRITES = (
    "create_patient",
    "update_patient",
    "set_patient_status",
    "add_identifier",
    "set_identifier_status",
    "correct_identifier",
)


def test_public_names_require_a_behavioral_adapter():
    for module, covered in SURFACE.items():
        public = {
            name
            for name, member in inspect.getmembers(module, inspect.isfunction)
            if member.__module__ == module.__name__ and not name.startswith("_")
        }
        # Removing/internalizing a formerly public data reader is an acceptable repair.
        assert not public - covered, f"Add a success and refusal contract for {public - covered}"


def test_new_patient_reexports_require_an_adapter():
    """Track same-package imports separately from functions implemented in these modules."""
    dependencies = {
        services: (
            "lab_today years_before key_digest Patient PatientCorrection PatientIdentifier "
            "PatientNumberCounter format_number require_patient_corrector "
            "require_patient_keeper IdentifierFacts facts_rows range_upper_years CasePatient"
        ),
        selectors: "age_text lab_today Patient PatientIdentifier require_viewer",
        history: "Patient PatientCorrection PatientIdentifier PatientMerge require_viewer",
        ages: "",
        seed: (
            "lab_today years_before Patient PatientIdentifier DuplicateIdentifier "
            "correct_identifier hold_identifiers set_patient_status load_starter_schemes"
        ),
    }
    for module, names in dependencies.items():
        current = {
            key
            for key, value in vars(module).items()
            if not key.startswith("_")
            and callable(value)
            and getattr(value, "__module__", "").startswith("patients.")
            and value.__module__ != module.__name__
        }
        assert not current - set(names.split()), (
            f"Classify new patient bindings in {module.__name__}"
        )
        assert "__getattr__" not in vars(module), "Classify the new dynamic export API"
        if "__all__" in vars(module):
            unknown = set(module.__all__) - SURFACE[module] - set(names.split())
            assert not unknown, f"Classify new explicit exports: {sorted(unknown)}"


def test_new_public_helpers_and_methods_are_classified():
    """Django hooks and internal implementations are distinct from the consumer API."""
    known = {
        "apps": "PatientsConfig.ready",
        "forms": (
            "private offer_confirmation sex_choices SchemeChoiceField.label_from_instance "
            "SexChoiceField.label_from_instance PatientDetailsForm.clean "
            "PatientDetailsForm.details PatientForm.clean PatientForm.identifiers "
            "PatientFilter.clean_q messages_only MessagesOnly.full_clean MessagesOnly.add_error"
        ),
        "history": "Attribution.get_full_name Attribution.get_username",
        "masking": "mask key_digest",
        # The merge service, its page's signed evidence and the hook other apps register
        # (cases/tests/test_patient_merges.py; test_new_patient_names_reach_their_documented_
        # result.py covers the duplicates list).
        "merging": (
            "may_merge merge_evidence merge_patients when_patients_merged linked_patient_ids "
            "_Comparison.moved _Comparison.linked _Comparison.retired _Comparison.moving"
        ),
        "models": (
            "format_number Patient.address_lines PatientIdentifierQuerySet.bulk_create "
            "PatientIdentifierQuerySet.same_number "
            "PatientIdentifier.masked PatientIdentifier.save PatientCorrection.address_lines"
        ),
        "permissions": (
            "can_keep_patients require_patient_keeper reading_may_see require_viewer "
            "can_correct_patients require_patient_corrector"
        ),
        "selectors": "FoundPatients.patients PatientFacts.age_text IdentifierRow.cell",
        "setup": "pending load_starter_schemes load_for_setup",
        "views": (
            "patient_view patient_list patient_find patient_detail patient_reveal "
            "identifier_reveal correction_reveal patient_create patient_edit "
            "patient_status identifier_add "
            "identifier_status identifier_correct "
            "patient_duplicates patient_merge patient_merges"
        ),
    }
    consumer_modules = {mod.__name__.split(".")[-1] for mod in SURFACE}
    for path in Path(__file__).resolve().parents[1].glob("*.py"):
        names = set()
        for node in ast.parse(path.read_text()).body:
            if isinstance(node, ast.ClassDef):
                names.update(
                    f"{node.name}.{part.name}"
                    for part in node.body
                    if isinstance(part, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and not part.name.startswith("_")
                )
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and (
                not node.name.startswith("_") and path.stem not in consumer_modules
            ):
                names.add(node.name)
        extra = names - set(known.get(path.stem, "").split())
        assert not extra, f"Classify new {path.name} data consumers/producers: {sorted(extra)}"


# Related lookups need no import of Patient. Only the documented case display and sort
# fields may traverse that relation. Any other consumer needs its own receiving-side test.
PATIENT_LOOKUPS = {
    "cases/selectors.py": {"patient__number", "patient__is_demonstration"},
    # cases/tests/test_correction_pages.py
    # test_a_page_drawn_again_after_a_move_names_the_new_patient_by_number_only (a correction page
    # drawn again after the case moved names the new patient's number and demonstration mark).
    "cases/views.py": {
        "patient__number",
        "patient__is_demonstration",
        "case__patient__number",
        "case__patient__is_demonstration",
    },
    # signout/tests/test_pages.py (worklist and unassigned rows show the number and the
    # demonstration mark; the name only through the per-row reveal).
    "signout/selectors.py": {"patient__number", "patient__is_demonstration"},
    # In clients/tests/test_portal_patient_interface.py,
    # test_portal_projects_only_current_patient_name_and_demonstration_mark covers the projection.
    # test_portal_queues_search_and_sort_only_displayed_patient_names covers the lookups and
    # their report__case__ equivalents.
    "clients/portal_cases.py": {
        "patient__family_name",
        "patient__given_names",
        "patient__is_demonstration",
        "patient__family_name__icontains",
        "patient__given_names__icontains",
    },
    # test_portal_queues_search_and_sort_only_displayed_patient_names exercises the two sort
    # keys and their report__case__ equivalents, and refuses other patient sorts.
    "clients/portal_case_views.py": {"patient__family_name", "patient__given_names"},
    # labels/tests/test_patient_interface.py: test_patient_revision_only_changes_named_issuance
    # binds a named selection to the patient revision without displaying it, and
    # test_label_marks_demonstration_case_or_patient uses the demonstration flag only for DEMO.
    "labels/selectors.py": {"patient__revision", "patient__is_demonstration"},
    "labels/services.py": {"patient__is_demonstration"},
    # assistants/tests/test_case_work.py: test_find_cases_returns_declared_fields_newest_received_
    # first (a case list names each patient by number only).
    "assistants/case_lookups.py": {"patient__number"},
    # assistants/tests/test_age_and_labels.py:
    # test_the_clinical_age_at_collection_is_revealed_and_recorded and
    # test_a_container_label_is_revealed_and_recorded_against_its_part (the number, beside the one
    # detail revealed).
    "assistants/patient_lookups.py": {"patient__number"},
    # billing/tests/test_charge_pages.py: test_an_export_reads_only_the_patient_columns_it_writes,
    # and test_an_export_file_holds_patient_and_coverage_details_and_is_a_reveal (only for billing
    # staff who may see patient information, each case recorded as a reveal).
    "billing/selectors.py": {
        "case__patient__number",
        "case__patient__family_name",
        "case__patient__given_names",
        "case__patient__birth_date",
        "case__patient__birth_date_estimated",
        "case__patient__address_line1",
        "case__patient__address_line2",
        "case__patient__city",
        "case__patient__region",
        "case__patient__postal_code",
        "case__patient__country",
    },
    # reports/tests/test_delivery.py::test_patient_correction_invalidates_private_copy_evidence
    # binds the revision to an opaque token and checks that reviews disclose no patient details.
    "reports/delivery_selectors.py": {"patient__revision"},
    # referrals/tests/test_dispatch.py::test_patient_revision_and_move checks that
    # only an opaque review token uses this revision, and that a later change invalidates it.
    "referrals/dispatch_selectors.py": {"patient__revision"},
    # In consultations/tests/test_return_pages.py,
    # test_patient_revision_invalidates_opaque_return_evidence checks that only the review
    # digest uses this revision and that a change invalidates it.
    "consultations/return_selectors.py": {"patient__revision"},
}


def related_patient_paths(node):
    if isinstance(node, ast.keyword) and node.arg:
        value = node.arg
    elif isinstance(node, ast.Constant) and isinstance(node.value, str):
        value = node.value
    else:
        return set()
    return set(re.findall(r"\b(?:\w+__)*patient__\w+", value))


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ('F("patient__number")', {"patient__number"}),
        ('order_by("-patient__birth_date")', {"patient__birth_date"}),
        ("filter(case__patient__family_name__exact=value)", {"case__patient__family_name__exact"}),
        ('select("patient_id")', set()),
    ],
)
def test_patient_relation_inventory_reads_literals_and_keywords(expression, expected):
    paths = set().union(*(related_patient_paths(n) for n in ast.walk(ast.parse(expression))))
    assert paths == expected


def test_new_patient_consumers_and_modules_require_review():
    """Static complement to dynamic response tests. Discover project-side imports and SQL too."""
    root = Path(__file__).resolve().parents[2]
    reviewed = set(
        "ages apps forms history masking merging models permissions seed selectors services "
        "setup urls views __init__".split()
    )
    additions = {
        p.relative_to(root / "patients").with_suffix("").as_posix()
        for p in (root / "patients").rglob("*.py")
        if not {"tests", "migrations"}.intersection(p.relative_to(root).parts)
    } - reviewed
    assert not additions, f"Classify new production modules: {sorted(additions)}"
    # Each entry is a binding at one consumer, exercised by its receiving app's tests.
    approved = {
        # access_review/tests/test_patient_consumers.py and test_pages.py
        # test_grant_is_explicit_and_for_staff_only covers all activity reads.
        # test_number_lookup_and_filter_select_one_patient checks both the picker and the form.
        ("access_review/apps.py", "patients.models"): {"Patient"},
        ("access_review/forms.py", "patients.models"): {"Patient"},
        # test_report_keeps_legacy_reads_on_the_original_number checks historical keys and
        # transfer times without reading the identifying details they refer to.
        ("access_review/activity.py", "patients.models"): {
            "PatientCorrection",
            "PatientIdentifier",
            "PatientMerge",
        },
        # Only numbers and demonstration marks, with separate links to related reports.
        # access_review/tests/test_merges.py
        # test_specific_patient_reports_link_the_whole_chain_without_combining_histories and
        # test_a_duplicate_retired_in_place_never_moves_with_the_kept_copy.
        ("access_review/selectors.py", "patients.models"): {"Patient"},
        ("access_review/selectors.py", "patients.merging"): {
            "IDENTIFIER_RETIRED",
            "linked_patient_ids",
        },
        # test_signing_holds_only_the_patients_on_the_transfer: lock the displayed subjects by key.
        ("access_review/services.py", "patients.models"): {"Patient"},
        # test_report_keeps_legacy_reads_on_the_original_number checks the report.
        # test_reveal_reads_only_the_requested_name and
        # test_name_requires_both_grants_confirmation_and_a_successful_read check the reveal.
        ("access_review/views.py", "patients.models"): {"Patient"},
        # test_portal_case_filter_delivers_only_validation_messages in
        # clients/tests/test_portal_patient_interface.py checks that errors retain their rules and
        # codes and discard refused values.
        ("clients/portal_case_views.py", "patients.forms"): {"MessagesOnly"},
        # portal_orders/tests/test_pages.py
        # (test_search_never_travels_in_the_address_and_records_each_name_shown): the same rule for
        # the search of a client's own orders, which name no patient record.
        # test_browsers_keep_no_patient_details_typed_here: `private` marks the order's own fields.
        ("portal_orders/forms.py", "patients.forms"): {"MessagesOnly", "private"},
        # portal_orders/tests/test_linking.py
        # (test_a_case_changed_after_it_was_shown_is_shown_again): the lock on the case's
        # patient and its revision, no detail.
        ("portal_orders/linking.py", "patients.models"): {"Patient"},
        # test_services.py, test_what_the_order_must_say: a limit on a date, no patient.
        ("portal_orders/services.py", "patients.ages"): {"OLDEST_YEARS", "years_before"},
        # test_portal_projects_only_current_patient_name_and_demonstration_mark and
        # test_portal_queues_search_and_sort_only_displayed_patient_names check that each
        # delivered name leaves a client-capacity access record targeting the corresponding patient.
        ("clients/portal_case_views.py", "patients.models"): {"Patient"},
        # test_accession_offers_only_patient_identifier_schemes: reference choices, no patients.
        ("cases/forms.py", "patients.selectors"): {"offered_schemes"},
        # cases/tests/test_patient_merges.py (test_the_cases_hook_is_registered_once,
        # test_a_merge_moves_cases_and_identifiers_and_keeps_the_merged_record): `cases`
        # registers what a merge moves, its cases by id and number, moved under the merge's locks.
        ("cases/apps.py", "patients.merging"): {"when_patients_merged"},
        # The case history follows immutable links to the survivor. Both callbacks gate the role.
        ("cases/selectors.py", "patients.merging"): {"linked_patient_ids"},
        ("cases/corrections.py", "patients.merging"): {"may_merge"},
        # test_age_precision_by_capability: pure rendering of the authorized collection facts.
        ("cases/selectors.py", "patients.ages"): {"age_range"},
        # test_collection_age_reveal: formatting the confirmed, recorded collection-age reveal.
        ("cases/views.py", "patients.ages"): {"Age"},
        # signout/tests/test_pages.py: the worklist rows show the collection-year range.
        ("signout/selectors.py", "patients.ages"): {"age_range"},
        # signout/tests/test_pages.py: the name's reveal button only for holders of the
        # capability, from the page's reading.
        ("signout/views.py", "patients.permissions"): {"reading_may_see"},
        # signout/tests/test_review_diagnosis_round1_access.py
        # (test_first_name_reveal_requires_confirmation_and_records_only_the_answer): the
        # preview's reveal button only for holders of the capability, from the page's reading.
        ("signout/diagnosis_views.py", "patients.permissions"): {"reading_may_see"},
        # signout/tests/test_previous_cases.py exercises the diagnosis panel, the held
        # link update, and the response-bound attribution after a patient merge or move.
        ("signout/previous_cases.py", "patients.merging"): {"linked_patient_ids"},
        ("signout/case_relations.py", "patients.merging"): {"linked_patient_ids"},
        ("signout/case_relations.py", "patients.models"): {"Patient"},
        # reports/tests/test_pages.py, test_the_sign_page_shows_the_report_to_sign_and_asks_for_
        # the_password and test_a_holder_reveals_the_name_through_the_existing_reveal: the sign
        # page's Reveal buttons only for holders, from the page's reading; the page itself shows
        # the patient's names, identifier value and age to no reader.
        ("reports/views.py", "patients.permissions"): {"reading_may_see"},
        # test_age_precision_by_capability: the audit event always takes the range.
        ("cases/services.py", "patients.ages"): {"age_range"},
        # test_wrong_site_clinician_and_stale_patient: type of the supplied patient id only.
        ("cases/services.py", "patients.models"): {"Patient"},
        # cytology/tests/test_parts.py: test_part_history_uses_the_recording_key_across_moves
        # and test_a_waiting_entry_rechecks_the_patient_after_a_move. Hold only the key before
        # the case lock, then recheck the link without exposing patient details.
        ("cytology/parts.py", "patients.models"): {"Patient"},
        # cytology/tests/test_gynecology_history.py
        # test_history_stays_with_recording_patient_when_case_moves and
        # test_waiting_correction_rechecks_the_committed_record cover the authorized
        # case's patient key lock, the link recheck and each entry's original attribution.
        ("cytology/gynecology.py", "patients.models"): {"Patient"},
        # cytology/tests/test_rescreen.py
        # test_rescreen_and_decision_hold_only_the_current_patient_key_after_a_move
        # checks each grant, the key held for each entry and refusal of stale evidence.
        ("cytology/rescreen.py", "patients.models"): {"Patient"},
        # cytology/tests/test_correlation_sources.py
        # test_transitive_merges_expand_work_without_moving_completed_history checks the
        # shared identifier lock and the keys of the survivor and both signed cases.
        ("cytology/correlation.py", "patients.models"): {"Patient"},
        ("cytology/correlation.py", "patients.services"): {"IDENTIFIERS_LOCK"},
        # The same test checks that merge links stay private and invalidate old evidence.
        # cytology/tests/test_correlation.py
        # test_authority_and_evidence_are_current_for_both_cases checks both case scopes.
        ("cytology/correlation_selectors.py", "patients.merging"): {"linked_patient_ids"},
        # test_receipt_rechecks_the_revision_in_patient_facts, and
        # test_requisition_lookup_distinguishes_number_and_number_shaped_identifier:
        # a posted selection's immutable id/revision and current number or identifier match.
        ("cases/services.py", "patients.selectors"): {
            "PatientFacts",
            "number_from",
            "patient_by_number",
            "find_patients",
        },
        # test_existing_or_new_patient_atomic_and_retry, test_age_precision_by_capability,
        # test_duplicate_holder_is_locked_before_the_case_counter: a keeper records a patient,
        # holds the matching rows, and receives only the collection-year display facts.
        ("cases/services.py", "patients.services"): {
            "create_patient",
            "hold_case_patient",
            "hold_identifier_holders",
            "hold_identifiers",
        },
        # cases.corrections.correct_case and move_case work out the range of a corrected day and
        # of the new patient. cases/tests/test_correction_services.py:
        # test_a_corrected_collection_day_copies_the_patients_sex_and_age_again and
        # test_a_move_names_the_new_patient_and_records_itself_in_three_histories.
        ("cases/corrections.py", "patients.ages"): {"age_range"},
        # A keeper holds the case's patient for a new collection day (hold_case_patient:
        # test_a_corrected_collection_day_copies_the_patients_sex_and_age_again); the supervisor
        # holds both patients to move a case (hold_patients_for_move: test_move_case_refuses_
        # everyone_else, test_a_case_is_not_moved_to_its_own_patient) and records the move in both
        # histories by number only (record_case_move: test_a_move_names_the_new_patient_and_
        # records_itself_in_three_histories), all in cases/tests/test_correction_services.py.
        ("cases/corrections.py", "patients.services"): {
            "MOVE_DEMONSTRATION",
            "hold_case_patient",
            "hold_patients_for_move",
            "record_case_move",
        },
        # test_accession_find_add_and_save, test_collection_age_reveal: access record targets.
        ("cases/views.py", "patients.models"): {"Patient"},
        # test_private_labels_files_and_direct_access: menu visibility, and the refusal's message
        # of a reveal decided by emergency.access.locked_grant (emergency/tests/test_pages.py,
        # test_the_reveals_are_refused_without_a_grant).
        ("cases/views.py", "patients.permissions"): {"NEEDS_PERMISSION", "reading_may_see"},
        # emergency/tests/test_pages.py, test_the_start_page_of_a_person_who_holds_the_capability_
        # for_patient_information: whether the reader needs emergency access at all.
        ("emergency/views.py", "patients.permissions"): {"reading_may_see"},
        # test_finder_has_the_same_age_boundary: the picker's facts for this reader.
        # The move page (cases/tests/test_correction_pages.py: test_move_to_another_patient,
        # test_a_stale_move_is_refused_with_the_reason_kept) reads the patient the case names
        # (patient_by_number) and the patient chosen (offered_patient), as this reader's facts.
        ("cases/views.py", "patients.selectors"): {
            "find_patients",
            "offered_patient",
            "patient_by_number",
        },
        # test_duplicate_patient_confirmation_is_bound_to_the_received_identifier:
        # holder numbers and the confirmation of this exact duplicate.
        ("cases/views.py", "patients.services"): {"DuplicateIdentifier", "read_confirmation"},
        # external_systems/tests/test_seed.py: the demonstration seed gives one of its own
        # invented patients an identifier from its own external system, and reads no value back.
        ("external_systems/seed.py", "patients.models"): {"PatientIdentifier"},
        ("external_systems/seed.py", "patients.services"): {
            "DuplicateIdentifier",
            "add_identifier",
        },
        # reports/tests/test_call_history.py, test_call_holds_only_the_case_patient_key:
        # before locking the case, the recorder holds its patient by key against moves.
        ("reports/calls.py", "patients.models"): {"Patient"},
        # referrals/tests/test_dispatch.py::test_patient_revision_and_move and
        # test_read_scope_and_roles keep the patient lock limited to the authorized case key.
        ("referrals/dispatch.py", "patients.models"): {"Patient"},
        # In consultations/tests/test_return_pages.py,
        # test_patient_revision_invalidates_opaque_return_evidence checks the lock takes only
        # the authorized case's patient key.
        ("consultations/returns.py", "patients.models"): {"Patient"},
        # referrals/tests/test_source_private_inputs.py checks that receipt errors keep
        # the rule and code without the refused number, both in forms and over HTTP.
        ("referrals/source_forms.py", "patients.forms"): {"MessagesOnly"},
        # referrals/tests/test_sources.py::test_patient_revision_and_move and
        # test_upload_authority hold only the authorized case patient key.
        ("referrals/sources.py", "patients.models"): {"Patient"},
        # A signed report version freezes the patient's names and first active identifier, read
        # under the sign-out's locks (reports.content.build, hold_sources). They leave the
        # reports app only to staff with a role who hold the capability, and never in a payload:
        # reports/tests/test_readers.py, test_staff_without_the_capability_read_neither_content_
        # nor_pdf, test_a_holder_downloads_it_and_the_download_is_recorded (an access record),
        # test_the_preview_withholds_the_patient_and_checksums_everything,
        # test_revealing_needs_the_capability and test_every_staff_role_sees_that_the_version_
        # exists (the facts every role gets hold no content); reports/tests/test_services.py,
        # test_the_audit_event_and_the_sign_off_carry_no_patient_value.
        ("reports/content.py", "patients.models"): {"Patient", "PatientIdentifier"},
        # The identifier lock's key, which a sign-out takes in shared mode so that the patient's
        # identifiers it reads cannot change until it commits (review round 1, SO02): a lock key,
        # no reader of patient data. reports/tests/test_review_round1_sources.py,
        # test_changed_first_identifier_requires_a_new_preview and its neighbours.
        ("reports/content.py", "patients.services"): {"IDENTIFIERS_LOCK"},
        # reports/tests/test_render.py, test_the_report_names_what_the_content_holds: the
        # clinical age the case copied, formatted into the PDF that only those staff download.
        ("reports/render.py", "patients.ages"): {"Age"},
        # catalog/tests/test_reference_intervals.py, test_an_interval_reads_in_words: the ages the
        # laboratory's limits apply to, in words. No patient is read.
        ("catalog/clinical_models.py", "patients.ages"): {"Age"},
        # labels/tests/test_services.py: test_either_bench_prints_without_a_patient_read,
        # test_patient_move_or_name_change_refuses_old_selection and
        # test_authority_checked_on_the_held_account cover implicit disclosure, stale choices
        # and current capability. labels/tests/test_pages.py:
        # test_named_pdf_checks_the_capability_then_confirms_then_records_the_read covers
        # confirmation and the target-specific access record. The PDF holds only the names
        # the layout permits (test_patient_revision_only_changes_named_issuance).
        ("labels/services.py", "patients.models"): {"Patient"},
        ("labels/services.py", "patients.permissions"): {"require_viewer"},
        # billing/tests/test_services.py,
        # test_without_the_capability_patient_information_is_neither_given_nor_changed: the
        # refusal's message.
        ("billing/services.py", "patients.permissions"): {"NEEDS_PERMISSION"},
        # assistants/tests/test_case_work.py,
        # test_find_cases_returns_declared_fields_newest_received_first: pure rendering of the age
        # range the case froze.
        ("assistants/case_lookups.py", "patients.ages"): {"age_range"},
        # assistants/tests/test_age_and_labels.py,
        # test_the_clinical_age_at_collection_is_revealed_and_recorded: the age the case froze, for
        # an approved connection of an account that may see patient information.
        ("assistants/patient_lookups.py", "patients.ages"): {"Age"},
        # assistants/tests/test_find_patient.py
        # (test_a_patient_number_finds_the_patient_and_is_recorded_as_a_read,
        # test_an_identifier_value_finds_its_holder_and_is_recorded_as_found and
        # test_only_a_connection_approved_for_patient_identity_with_the_capability_finds_one):
        # one patient's facts, never the identifier's value. assistants/tests/
        # test_patient_identity.py (test_read_case_patient_reveals_one_detail_and_records_it,
        # test_each_identifier_revealed_is_recorded_against_it and
        # test_patient_identity_stops_once_the_person_no_longer_holds_the_capability): one detail
        # to a call, with the columns the patient's page reads for it.
        ("assistants/patient_lookups.py", "patients.models"): {
            "IDENTIFIER_MAX",
            "Patient",
            "PatientIdentifier",
        },
        ("assistants/patient_lookups.py", "patients.selectors"): {"find_patients"},
        ("assistants/patient_lookups.py", "patients.views"): {"DETAILS", "DETAIL_COLUMNS"},
    }
    # The inventory also flags literal references to patient SQL or Python modules.
    # These references name a contract in a docstring; executable strings have no exception.
    documented = {
        "cases/services.py": {
            "patients.services",
            "patients.services.create_patient",
            "patients.services.hold_identifiers",
            "patients.services.DuplicateIdentifier",
        },
        "cases/views.py": {"patients.selectors", "patients.selectors.find_patients"},
        "assistants/patient_lookups.py": {"patients.selectors", "patients.selectors.PatientFacts"},
        # AgeUnit names the function whose units it shares.
        "catalog/clinical_models.py": {"patients.ages", "patients.ages.age_on"},
        # The module's lock order names the two holds it takes (see the approved bindings above).
        "cases/corrections.py": {
            "patients.services",
            "patients.services.hold_case_patient",
            "patients.services.hold_patients_for_move",
        },
    }
    patient_reference = re.compile(
        r"patients_patient\w*|patients\.(?:models|selectors|services|history|ages)\w*(?:\.\w+)*",
        re.IGNORECASE,
    )
    consumers = {}
    for pkg in root.iterdir():
        if not (pkg / "__init__.py").exists() or pkg.name in {"patients", "tests", "e2e"}:
            continue
        for path in pkg.rglob("*.py"):
            relative = path.relative_to(root)
            if {"tests", "migrations"}.intersection(relative.parts):
                continue
            source = path.read_text()
            if "patient" not in source.lower():
                continue
            tree = ast.parse(source)
            # Documentation can name the function whose contract it describes. All executable
            # string references still need an adapter, including SQL and dynamic imports.
            docstrings = {
                node.body[0].value
                for node in ast.walk(tree)
                if isinstance(
                    node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
                )
                and ast.get_docstring(node) is not None
            }
            for node in ast.walk(tree):
                if node not in docstrings:
                    paths = related_patient_paths(node)
                    unexpected = paths - PATIENT_LOOKUPS.get(relative.as_posix(), set())
                    assert not unexpected, f"Classify patient lookup in {relative}: {unexpected}"
                    if relative.parts[0] == "cases" and isinstance(node, ast.Attribute):
                        assert node.attr != "patient", (
                            f"Classify patient object access in {relative}:{node.lineno}"
                        )
                    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                        if node.func.attr in {"select_related", "prefetch_related"}:
                            assert not any(
                                isinstance(arg, ast.Constant)
                                and isinstance(arg.value, str)
                                and arg.value.split("__")[-1] == "patient"
                                for arg in node.args
                            ), f"Classify whole patient join in {relative}:{node.lineno}"
                if (
                    isinstance(node, ast.ImportFrom)
                    and (node.module or "").split(".")[0] == "patients"
                ):
                    bindings = consumers.setdefault((relative.as_posix(), node.module), set())
                    bindings.update(name.name for name in node.names)
                elif isinstance(node, ast.Import):
                    assert not any(name.name.split(".")[0] == "patients" for name in node.names), (
                        f"Classify the module import in {relative}"
                    )
                elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                    names = set(patient_reference.findall(node.value))
                    allowed = documented.get(relative.as_posix(), ()) if node in docstrings else ()
                    assert not names.difference(allowed), (
                        f"Classify the patient reference in {relative}:{node.lineno}"
                    )
    assert consumers == approved, (
        "Classify each new patient import and exercise its receiving surface."
    )


def safe(value, path):
    errors = carrier_issues(value, markers=MARKED_TEXT, path=path)
    assert not errors, "; ".join(errors)


@pytest.fixture
def sample(keeper, female, mrn):
    return record_patient(keeper, female, [(mrn, "Example source", IDENTIFIER)])


@pytest.mark.parametrize("who", ["billing", "keeper_without_grant", "portal"])
def test_selector_readers_receive_only_their_documented_result(request, who, sample):
    actor = request.getfixturevalue(who)
    ordinary = {
        "offered_patients": lambda: selectors.offered_patients(actor),
        "offered_patient": lambda: selectors.offered_patient(actor, sample.pk),
        "patient_by_number": lambda: selectors.patient_by_number(actor, sample.number),
        "find_patients": lambda: selectors.find_patients(actor, IDENTIFIER),
        "patient_history": lambda: history.patient_history(actor, sample.pk),
    }
    for name, call in ordinary.items():
        if who == "portal":
            with pytest.raises(PermissionDenied) as refused:
                call()
            safe(refused.value, name)
        else:
            answer = call()
            assert answer, name
            if name == "find_patients":
                assert [p.pk for p in answer.by_identifier] == [sample.pk]
            safe(answer, name)
    for name, args in (
        ("identifier_rows", (sample.pk,)),
        ("recorded_details", (sample.pk,)),
        ("find_by_name", (FAMILY,)),
    ):
        function = getattr(selectors, name, None)
        if function:
            with pytest.raises(PermissionDenied) as refused:
                function(actor, *args)
            safe(refused.value, name)


def test_duplicate_exception_contains_only_safe_facts(keeper_without_grant, sample, mrn, female):
    with pytest.raises(services.DuplicateIdentifier) as refusal:
        services.create_patient(
            actor=keeper_without_grant,
            sex=female,
            identifiers=[(mrn, "Example second", IDENTIFIER)],
        )
    assert any(row.pk == sample.pk for rows in refusal.value.holders.values() for row in rows)
    safe(refusal.value, "duplicate")


def mutation(name, actor, patient, female, scheme):
    target = {"actor": actor, "patient_id": patient.pk}
    identifier = patient.identifiers.get()
    row = {
        "actor": actor,
        "identifier_id": identifier.pk,
        "expected_revision": 1,
        "reason": "Example correction",
    }
    cases = {
        "create_patient": {"actor": actor, "sex": female, "family_name": "Example-Second"},
        "update_patient": {
            **target,
            "expected_revision": 1,
            "reason": "Example spelling",
            "family_name": "Example-Updated",
        },
        "set_patient_status": {
            **target,
            "expected_revision": 1,
            "is_active": False,
            "reason": "Example retirement",
        },
        "add_identifier": {**target, "scheme": scheme, "issuer": "", "value": "Example-Separate"},
        "set_identifier_status": {**row, "is_active": False},
        "correct_identifier": {**row, "issuer": "Example source", "value": "Example-Replaced"},
    }
    return getattr(services, name)(**cases[name])


@pytest.mark.parametrize("name", WRITES)
@pytest.mark.parametrize("who", ["billing", "keeper_without_grant", "keeper"])
def test_every_mutation_has_the_expected_outcome_and_safe_payload(
    request, who, name, sample, female, mrn
):
    reader = request.getfixturevalue(who)
    restricted = {"correct_identifier", "update_patient", "set_identifier_status"}
    if who == "billing" or (who == "keeper_without_grant" and name in restricted):
        with pytest.raises(PermissionDenied) as refusal:
            mutation(name, reader, sample, female, mrn)
        safe(refusal.value, "refusal")
    else:
        value = mutation(name, reader, sample, female, mrn)
        assert isinstance(value, (selectors.IdentifierFacts, selectors.PatientFacts))
        safe(value, "result")


@pytest.mark.parametrize("name", ["create_patient", "add_identifier", "correct_identifier"])
def test_identifier_validation_has_no_submitted_value_in_the_exception(
    name, keeper, keeper_without_grant, sample, mrn, female
):
    typed = "Example-Proof-" + "q" * IDENTIFIER_MAX
    kwargs = {
        "create_patient": dict(sex=female, identifiers=[(mrn, "", typed)]),
        "add_identifier": dict(patient_id=sample.pk, scheme=mrn, value=typed),
        "correct_identifier": dict(
            identifier_id=sample.identifiers.get().pk,
            expected_revision=1,
            issuer="",
            value=typed,
            reason="Example spelling",
        ),
    }
    with pytest.raises(ValidationError) as refusal:
        actor = keeper if name == "correct_identifier" else keeper_without_grant
        getattr(services, name)(actor=actor, **kwargs[name])
    problems = carrier_issues(refusal.value, markers=[typed], path="validation")
    assert not problems, "; ".join(problems)


@contextmanager
def project_receiver_inputs(markers=MARKED_TEXT):
    """Observe arguments at entry, before a presenter can discard its source queryset."""
    root = Path(__file__).resolve().parents[2]
    packages = {path.name for path in root.iterdir() if (path / "__init__.py").is_file()}
    # These consume data inside the patient write/read implementation. The audit and
    # access output, rather than their internal input, has a separate documented contract.
    trusted = {
        "core.audit.record_event",
        "core.audit.snapshot",
        "core.access.note",
        "clients.models.identifier_key",
        "jobs.locks.share_lock",
    }
    violations = set()
    calls = Counter()
    old = sys.getprofile()

    def observer(frame, event, arg):
        if event != "call" or frame.f_back is None:
            return
        module = frame.f_globals.get("__name__", "")
        parent = frame.f_back.f_globals.get("__name__", "")
        if not parent.startswith("patients.") or parent.startswith("patients.tests"):
            return
        if module.split(".")[0] not in packages - {"patients"}:
            return
        location = module + "." + frame.f_code.co_name
        if location in trusted:
            return
        calls[location] += 1
        for key, value in frame.f_locals.items():
            violations.update(carrier_issues(value, markers=markers, path=location + "." + key))

    sys.setprofile(observer)
    try:
        yield violations, calls
    finally:
        sys.setprofile(old)


@pytest.mark.parametrize("page", ["list", "detail", "find", "status", "identifier-add"])
def test_general_helpers_only_receive_the_projection_the_reader_can_use(
    client, keeper_without_grant, sample, page
):
    client.force_login(keeper_without_grant)
    url = reverse("patients:" + page, args=[] if page in {"list", "find"} else [sample.pk])
    with project_receiver_inputs() as (violations, calls):
        response = client.get(url)
    assert response.status_code == 200 and calls
    assert not violations, "; ".join(sorted(violations))


@pytest.mark.parametrize(
    "name,confirmation_required",
    [
        ("find_by_name", False),
        ("find_by_name", True),
        ("identifier_rows", False),
        ("earlier_lines", False),
        ("earlier_lines", True),
    ],
)
def test_public_sensitive_reader_requires_delivery_scope(
    name, confirmation_required, keeper, sample
):
    """A legacy unscoped call may be removed, refuse, or return no protected answer.

    A redesigned API taking a delivery context needs a corresponding successful
    adapter that asserts authorization and an access record for its delivered answer.
    """
    function = getattr(history if name == "earlier_lines" else selectors, name, None)
    if function is None:
        return
    services.update_patient(
        actor=keeper,
        patient_id=sample.pk,
        expected_revision=1,
        reason="Example spelling",
        family_name="Example-Updated",
    )
    correction = PatientCorrection.objects.only("pk").get(patient_id=sample.pk)
    args = {
        "find_by_name": (keeper, "Example-Updated"),
        "identifier_rows": (keeper, sample.pk),
        "earlier_lines": (correction, "name"),
    }[name]
    try:
        inspect.signature(function).bind(*args)
    except TypeError:
        # The old call cannot deliver an answer; classify the new interface before closure.
        pytest.fail("Delivery API changed: adapt and verify its affirmative/refusal contracts")
    before = AccessRecord.objects.filter(account=keeper).count()
    RevealConfirmationRule.objects.update_or_create(
        pk=1, defaults={"first_reveal": confirmation_required}
    )
    try:
        value = function(*args)
    except PermissionDenied:
        return
    if name == "identifier_rows":
        sensitive = bool(value and getattr(value[0], "masked", ""))
    else:
        sensitive = bool(carrier_issues(value, markers=(FAMILY, "Example-Updated")))
    if sensitive:
        assert not confirmation_required, "A full detail left without confirmed delivery"
        target = correction if name == "earlier_lines" else sample
        kind = "record" if name == "identifier_rows" else "revealed"
        receipts = AccessRecord.objects.filter(
            account=keeper,
            kind=kind,
            object_type=target._meta.label_lower,
            object_id=str(target.pk),
        )
        assert (
            receipts.count() == 1
            and AccessRecord.objects.filter(account=keeper).count() == before + 1
        ), "Public call delivered protected content without its target-specific access record"


def test_csrf_refusal_already_has_patient_diagnostic_protection(keeper):
    browser = Client(enforce_csrf_checks=True)
    browser.force_login(keeper)
    marker = "Example-Refused-Input"
    with override_settings(DEBUG=False):
        response = browser.post(reverse("patients:create"), {"family_name": marker})
        assert response.status_code == 403
        req = response.wsgi_request
        result = get_exception_reporter_filter(req).get_post_parameters(req)
        hidden = marker not in str(result)
        assert hidden, "Pre-view refusal retained submitted patient data in diagnostic POST"


@pytest.mark.parametrize(
    "who,search,field",
    [
        ("billing", "identifier", "find-text"),
        ("keeper", "name", "name-family_name"),
        ("keeper", "name", "name-given_names"),
    ],
)
def test_find_errors_carry_no_copy_of_the_discarded_search(client, request, who, search, field):
    client.force_login(request.getfixturevalue(who))
    typed = "Example-Discarded-" + "q" * 130
    payload = {"search": search, field: typed}
    if field == "name-given_names":
        payload["name-family_name"] = "Example"
    response = client.post(reverse("patients:find"), payload)
    assert response.status_code == 200 and typed not in response.content.decode()
    form = response.context["find_form" if search == "identifier" else "name_form"]
    assert form.errors and not form.is_bound
    problems = carrier_issues(form, markers=[typed], path="quiet_form")
    assert not problems, "; ".join(problems)


@pytest.mark.parametrize("route", ["create", "edit", "identifier-add", "identifier-correct"])
def test_write_form_errors_keep_the_rule_and_drop_the_submitted_value(
    client, keeper, keeper_without_grant, sample, route
):
    """A form may redisplay a person's own input. Exceptions handed to the template must be safe."""
    from core.patient_information import fields_of
    from patients.models import Patient

    client.force_login(keeper_without_grant if route in {"create", "identifier-add"} else keeper)
    args = {
        "create": [],
        "edit": [sample.pk],
        "identifier-add": [sample.pk],
        "identifier-correct": [sample.identifiers.get().pk],
    }[route]
    url = reverse("patients:" + route, args=args)
    opening = client.get(url)
    assert opening.status_code == 200
    fields = opening.context["form"].fields
    marked = fields_of(Patient) | {"value", "identifier_value"}
    values = {
        k: "Example-" + k + "-" + "q" * f.max_length
        for k, f in fields.items()
        if k in marked and getattr(f, "max_length", None)
    }
    assert values
    response = client.post(url, {**values, "expected_revision": "1", "reason": "Example reason"})
    assert response.status_code == 200
    errors = response.context["form"].errors.as_data()
    assert set(values) <= set(errors), "Every submitted over-length field must be rejected"
    retained = [
        field
        for field, typed in values.items()
        if carrier_issues(errors[field], markers=[typed], path=field)
    ]
    assert not retained, f"Submitted values in validation exception arguments: {sorted(retained)}"


@pytest.mark.parametrize("route,field", [("create", "family_name"), ("identifier-add", "value")])
def test_an_operator_sees_own_typing_only_in_the_intended_editable_field(
    client, keeper_without_grant, sample, route, field
):
    class Redisplay(HTMLParser):
        def __init__(self, marker, permitted_name):
            super().__init__()
            self.marker = marker
            self.permitted_name = permitted_name
            self.wrong = []

        def handle_starttag(self, tag, attrs):
            attrs = dict(attrs)
            for key, value in attrs.items():
                if self.marker in key or (value and self.marker in value):
                    if not (
                        tag == "input"
                        and attrs.get("name") == self.permitted_name
                        and attrs.get("type", "text") in {"text", "tel"}
                        and key == "value"
                    ):
                        self.wrong.append((tag, key))

        def handle_data(self, data):
            if self.marker in data:
                self.wrong.append(("text", "outside editable field"))

        handle_comment = handle_data

    marker = "ExampleOnlySubmittedField"
    client.force_login(keeper_without_grant)
    url = reverse("patients:" + route, args=[] if route == "create" else [sample.pk])
    response = client.post(url, {field: marker})
    assert response.status_code == 200 and response.context["form"].errors
    parser = Redisplay(marker, field)
    parser.feed(response.content.decode())
    parser.close()
    assert not parser.wrong, parser.wrong
    assert not carrier_issues(dict(response.headers), markers=[marker])


@pytest.mark.parametrize("period", ["consecutive infant days", "annual birthday"])
def test_ordinary_reader_gets_a_stable_range_and_no_clinical_age(
    keeper, billing, female, monkeypatch, period
):
    # The next round adds this rule. No particular band names are prescribed.
    if period == "consecutive infant days":
        day = ages.lab_today()
        born = day - timedelta(days=5)
    else:
        day, born = date(2025, 6, 14), date(2000, 6, 15)
    patient = record_patient(keeper, female, birth_date=born)
    answers = []
    clinical = []
    for observed in (day, day + timedelta(days=1)):
        monkeypatch.setattr(selectors, "lab_today", lambda when=observed: when, raising=False)
        monkeypatch.setattr(ages, "lab_today", lambda when=observed: when)
        facts = selectors.patient_by_number(billing, patient.number)
        assert facts and facts.age_text
        answers.append(str(facts.age_text))
        clinical.extend(
            f.name for f in fields(facts) if isinstance(getattr(facts, f.name), ages.Age)
        )
    assert answers[0] == answers[1], f"Ordinary facts distinguish {period}"
    assert not clinical, "Ordinary projection retains a clinical age"
