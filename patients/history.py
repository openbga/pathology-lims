"""A patient's change history as its page shows it, and the identifying details a correction
replaced, revealed one at a time.

The history says what changed, never a marked value: a correction names its fields, an
identifier its scheme. Labels are those the history recorded when the change was made (a sex
value's and a scheme's names as they read then), so renaming one later does not rewrite an earlier
entry. The history reads no identifier value or matching key, and names who made each change by
their name only (Attribution), never their account. For a reader who may see patient information
(core.patient_information.may_view, decided here on the reader given), a correction offers one
Reveal for each identifying detail it changed (CORRECTION_DETAILS), each a separate read that the
reveal page decides and notes (patients.views.correction_reveal, through _earlier_detail, this
app's own).
"""

from dataclasses import dataclass

from django.contrib.auth import get_user_model
from django.db.models import Q
from django.utils.formats import date_format
from django.views.decorators.debug import sensitive_variables

from accounts.roles import require_staff
from core.models import AuditEvent
from core.patient_information import may_view

from .models import ADDRESS_FIELDS, Patient, PatientCorrection, PatientIdentifier, PatientMerge
from .permissions import require_viewer

FIELD_LABELS = {
    "family_name": "Family name",
    "given_names": "Given names",
    "other_names": "Other names",
    "birth_date": "Date of birth",
    "birth_date_estimated": "Date of birth estimated",
    "sex": "Sex",
    "address_line1": "Street address",
    "address_line2": "Apartment, building or PO box",
    "city": "City or town",
    "region": "State, province or region",
    "postal_code": "Postal code",
    "country": "Country",
    "phone": "Phone",
}
# The identifying details a correction can have replaced, each revealed on its own, as the
# patient page reveals the current ones: (label, the fields it is made of).
CORRECTION_DETAILS = {
    "name": ("Name", ("family_name", "given_names")),
    "other-names": ("Other names", ("other_names",)),
    "birth-date": ("Date of birth", ("birth_date",)),
    "address": ("Address", ADDRESS_FIELDS),
    "phone": ("Phone", ("phone",)),
}
TITLES = {
    "patient.created": "Patient recorded",
    "patient.updated": "Details corrected",
    "patient.deactivated": "Patient deactivated",
    "patient.reactivated": "Patient reactivated",
    "patient.case_moved_away": "Case moved to another patient",
    "patient.case_moved_here": "Case moved from another patient",
    "patient.merged_into": "Merged into another record",
    "patient.merged_here": "Another record merged into this one",
}
IDENTIFIER_TITLES = {
    "patient_identifier.added": "Identifier added",
    "patient_identifier.deactivated": "Identifier deactivated",
    "patient_identifier.reactivated": "Identifier reactivated",
    "patient_identifier.corrected": "Identifier corrected",
    "patient_identifier.moved_by_merge": "Identifier moved by a merge",
    "patient_identifier.retired_by_merge": "Duplicate identifier deactivated by a merge",
}


@sensitive_variables()
def _sex_label(state, names):
    if state.get("sex_name"):
        return state["sex_name"]
    return names.get(state.get("sex"), "—")


@sensitive_variables()
def _changes(event, names):
    """What a correction changed, by field: a marked field as "Changed", never its value; the sex
    by the names the history recorded."""
    before, after = event.before or {}, event.after or {}
    changes = []
    for field in after.get("changed", ()):
        label = FIELD_LABELS.get(field, field)
        if field == "sex":
            changes.append((label, _sex_label(before, names), _sex_label(after, names)))
        elif field == "birth_date_estimated":
            changes.append(
                (
                    label,
                    "Yes" if before.get(field) else "No",
                    "Yes" if after.get(field) else "No",
                )
            )
        else:
            had, has = bool(before.get(field)), bool(after.get(field))
            new = "Removed" if not has else ("Changed" if had else "Given")
            changes.append((label, "Recorded" if had else "Not recorded", new))
    return changes


@sensitive_variables()
def correction_details(changed):
    """The details of CORRECTION_DETAILS a correction that changed `changed` (field names)
    replaced, in their order: (slug, label)."""
    changed = set(changed)
    return [
        (slug, label)
        for slug, (label, fields) in CORRECTION_DETAILS.items()
        if changed.intersection(fields)
    ]


@dataclass(frozen=True)
class Attribution:
    """Who made a change, as a history entry names them: their name (else their user name), and
    nothing else of their account. Answers the two questions templates/includes/history_item.html
    asks of an actor."""

    name: str

    @sensitive_variables()
    def get_full_name(self):
        return self.name

    @sensitive_variables()
    def get_username(self):
        return self.name

    @sensitive_variables()
    def __str__(self):
        return self.name


@dataclass(frozen=True, repr=False)
class _EarlierDetail:
    """One identifying detail as it stood before a correction (_earlier_detail): the correction's
    and its patient's ids, the detail's label and its lines. Its repr names the ids only."""

    correction: int
    patient: int
    label: str
    lines: tuple

    @sensitive_variables()
    def __repr__(self):
        return f"_EarlierDetail(correction={self.correction}, patient={self.patient})"


@sensitive_variables()
def _earlier_detail(user, pk, detail):
    """What correction `pk` of a patient replaced of one `detail` (a CORRECTION_DETAILS slug), as
    it stood (_EarlierDetail), or None when there is no such correction or it did not change that
    detail. Only for a reader who may see patient information: showing it is a reveal, which the
    caller decides (core.reveal_confirmation.may_reveal) and notes (core.access, "revealed",
    against the correction) in its transaction."""
    require_viewer(user)
    if detail not in CORRECTION_DETAILS:
        return None
    correction = PatientCorrection.objects.filter(pk=pk).first()
    label, fields = CORRECTION_DETAILS[detail]
    if correction is None or not set(correction.changed).intersection(fields):
        return None
    return _EarlierDetail(
        correction=correction.pk,
        patient=correction.patient_id,
        label=label,
        lines=tuple(_earlier_lines(correction, detail)),
    )


@sensitive_variables()
def _earlier_lines(correction, detail):
    """What `correction` replaced of one `detail` (a CORRECTION_DETAILS slug), as it stood."""
    if detail == "name":
        return [" ".join(part for part in (correction.given_names, correction.family_name) if part)]
    if detail == "other-names":
        return [correction.other_names]
    if detail == "birth-date":
        if correction.birth_date is None:
            return []
        text = date_format(correction.birth_date, "DATE_FORMAT")
        return [f"{text} (estimated)" if correction.birth_date_estimated else text]
    if detail == "address":
        return correction.address_lines()
    return [correction.phone]


@sensitive_variables()
def _marked_number(number, demonstration):
    return f"{number} (demonstration)" if demonstration else number


@sensitive_variables()
def patient_history(user, pk):
    """The change history of patient `pk`, oldest first, for any staff role: its own events and
    its identifiers', each a dict (title, at, actor: an Attribution, reason, changes, detail,
    reveals). `reveals` lists, for a reader who may see patient information (may_view of `user`),
    the details a correction replaced, each with its own Reveal (_earlier_detail)."""
    require_staff(user)
    viewer = may_view(user)
    schemes = dict(
        PatientIdentifier.objects.filter(patient_id=pk).values_list("pk", "scheme__name")
    )
    # A transfer changes today's holder, not which record an earlier correction belonged to.
    # Each old event names its patient at the time. Both ends see the transfer itself, even
    # after another merge. Keep the indexed path for patients with no transfers.
    merges = list(
        PatientMerge.objects.filter(Q(merged_id=pk) | Q(kept_id=pk)).values_list("pk", flat=True)
    )
    identifiers = Q(object_type="patients.patientidentifier")
    if merges:
        identifiers &= Q(after__patient=pk) | Q(after__merge__in=merges)
    else:
        identifiers &= Q(object_id__in=[str(i) for i in schemes])
    events = list(
        AuditEvent.objects.filter(
            Q(object_type="patients.patient", object_id=str(pk)) | identifiers
        ).order_by("occurred_at", "pk")
    )
    names = {
        pk: Attribution(" ".join(part for part in (first, last) if part) or username)
        for pk, first, last, username in get_user_model()
        .objects.filter(pk__in={event.actor_id for event in events})
        .values_list("pk", "first_name", "last_name", "username")
    }
    from catalog.models import SexValue

    sex_ids, confirmed = set(), set()
    for event in events:
        for state in (event.before or {}, event.after or {}):
            if state.get("sex") is not None and not state.get("sex_name"):
                sex_ids.add(state["sex"])
        confirmed.update((event.after or {}).get("confirmed_duplicate_of", ()))
    sexes = dict(SexValue.objects.filter(pk__in=sex_ids).values_list("pk", "name"))
    corrections = (
        dict(PatientCorrection.objects.filter(patient_id=pk).values_list("revision", "pk"))
        if viewer
        else {}
    )
    shown = dict(
        (row[0], row[1:])
        for row in Patient.objects.filter(pk__in=confirmed).values_list(
            "pk", "number", "is_demonstration"
        )
    )
    entries = []
    for event in events:
        after = event.after or {}
        changes, reveals, details = [], [], []
        if event.object_type == "patients.patientidentifier":
            scheme = after.get("scheme_name") or schemes.get(int(event.object_id), "identifier")
            title = f"{IDENTIFIER_TITLES.get(event.action, event.action)}: {scheme}"
            if event.action in (
                "patient_identifier.moved_by_merge",
                "patient_identifier.retired_by_merge",
            ):
                title = IDENTIFIER_TITLES[event.action]
                left = _marked_number(after["from_patient"], after.get("demonstration"))
                joined = _marked_number(after["to_patient"], after.get("demonstration"))
                if event.action == "patient_identifier.moved_by_merge":
                    details.append(f"Moved from {left} to {joined}.")
                else:
                    details.append(f"Deactivated on {left} because {joined} already held it.")
            elif after.get("replaced_by"):
                details.append("Replaced by the corrected identifier added with it.")
            elif after.get("corrects"):
                details.append("Added as the correction of an earlier identifier.")
        else:
            title = TITLES.get(event.action, event.action)
            if event.action == "patient.updated":
                changes = _changes(event, sexes)
                correction = corrections.get(after.get("revision"))
                if correction:
                    reveals = [
                        {
                            "correction": correction,
                            "detail": slug,
                            "label": label,
                            "cell": f"correction-{correction}-{slug}",
                        }
                        for slug, label in correction_details(after.get("changed", ()))
                    ]
        if event.action in ("patient.case_moved_away", "patient.case_moved_here"):
            case = after.get("case", "")
            if after.get("case_demonstration"):
                case = f"{case} (demonstration)"
            left, joined = after.get("from_patient", ""), after.get("to_patient", "")
            if after.get("from_demonstration"):
                left = f"{left} (demonstration)"
            if after.get("to_demonstration"):
                joined = f"{joined} (demonstration)"
            details.append(f"Case {case} moved from {left} to {joined}.")
        if event.action in ("patient.merged_into", "patient.merged_here"):
            merged = _marked_number(after["merged"], after.get("demonstration"))
            kept = _marked_number(after["kept"], after.get("demonstration"))
            details.append(f"{merged} merged into {kept}.")
            demo_cases = set(after.get("demonstration_cases", ()))
            if cases := after["cases"]:
                moved = ", ".join(_marked_number(n, n in demo_cases) for n in cases)
                details.append(f"Open cases moved to {kept}: {moved}.")
            if linked := after["linked_cases"]:
                closed = ", ".join(_marked_number(n, n in demo_cases) for n in linked)
                details.append(
                    f"Closed cases linked with the original patient unchanged: {closed}."
                )
            if after.get("confirmed_different_numbers"):
                details.append("Other active holders were confirmed as different patients.")
            details.append(f"Identifiers moved: {after['identifiers_moved']}.")
            if after["identifiers_left"]:
                details.append(f"Duplicate identifiers deactivated: {after['identifiers_left']}.")
        if after.get("confirmed_duplicate_of"):
            others = ", ".join(
                (f"{shown[pk][0]} (demonstration)" if shown[pk][1] else shown[pk][0])
                if pk in shown
                else f"patient {pk}"
                for pk in after["confirmed_duplicate_of"]
            )
            details.append(
                f"Confirmed as a different patient from {others}, who holds the same identifier."
            )
        entries.append(
            {
                "title": title,
                "at": event.occurred_at,
                "actor": names[event.actor_id],
                "reason": event.reason,
                "changes": changes,
                "detail": " ".join(details) or None,
                "reveals": reveals,
            }
        )
    return entries
