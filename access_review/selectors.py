"""Bounded projections shared by the workspace, reports and the signing check."""

from datetime import datetime

from django.conf import settings
from django.db.models import Count
from django.utils import timezone

from accounts.models import User
from cases.days import laboratory_zone
from core import signoffs
from core.models import AccessCapacity, AccessKind, AccessRecord, AuditEvent, SignOffMeaning
from emergency.models import EmergencyOutcome, EmergencyUse, EndCause
from emergency.selectors import uses
from patients.merging import IDENTIFIER_RETIRED, linked_patient_ids
from patients.models import Patient

from . import activity
from .activity import SOURCES, record_label
from .models import Finding
from .permissions import require_reviewer


def record_types(reader):
    require_reviewer(reader)
    reads = AccessRecord.objects.order_by().values_list("object_type", flat=True)
    changes = AuditEvent.objects.order_by().values_list("object_type", flat=True)
    return set(reads.union(changes)) | {"emergency.emergencyuse"}


def related_reports(reader, patient):
    """Links only, separate from the signed selection and the exact patient filter."""
    require_reviewer(reader)
    ids = linked_patient_ids(reader, patient.pk)
    if len(ids) < 2:
        return []
    numbers = Patient.objects.only("number", "is_demonstration").in_bulk(ids)
    return [{"patient": numbers[pk], "kept": pk == ids[0]} for pk in ids if pk != patient.pk]


def instant(when):
    """Keep the original local offset even across a repeated hour or later zone change."""
    return timezone.localtime(when, laboratory_zone()).isoformat(timespec="microseconds")


def _uses(ids, at):
    if not ids:
        return {}
    counts = {
        (use, account): total
        for use, account, total in AccessRecord.objects.filter(emergency_use_id__in=ids)
        .values_list("emergency_use_id", "account_id")
        .annotate(total=Count("pk"))
    }
    details = {}
    for use in (
        uses(at=at)
        .filter(pk__in=ids)
        .values(
            "pk",
            "user_id",
            "user_username",
            "in_force",
            "authority_lost",
            "ended_at",
            "end__cause",
            "review__outcome",
            "review__reviewed_at",
            "review__reviewer_username",
            "is_demonstration",
        )
    ):
        end = use["end__cause"]
        if use["in_force"]:
            status = "In force until"
        elif end:
            status = EndCause(end).label
        elif use["authority_lost"]:
            status = "Authority lost, time limit"
        else:
            status = "Time limit reached"
        outcome = use["review__outcome"]
        details[use["pk"]] = {
            "status": status,
            "end": instant(use["ended_at"]),
            "outcome": EmergencyOutcome(outcome).label if outcome else "Awaiting review",
            "reviewer": use["review__reviewer_username"],
            "reviewed": instant(use["review__reviewed_at"]) if outcome else None,
            "reads": counts.get((use["pk"], use["user_id"]), 0),
            "username": use["user_username"],
            "demo": use["is_demonstration"],
        }
    return details


def _assistants(rows):
    """The assistant each marked read was made through, by connection: its name as approved."""
    from assistants.models import Connection

    ids = {row["marked_assistant"] for row in rows if row["marked_assistant"]}
    return dict(Connection.objects.filter(pk__in=ids).values_list("pk", "client_name"))


def _action(kind, object_type):
    """What a change did, in words. An action that starts with the model's own name, such as
    chargeline.added, reads as that record's name: Charge line added."""
    name, _, verb = kind.partition(".")
    if verb and name == object_type.rpartition(".")[2]:
        kind = f"{activity.record_label(object_type)} {verb}"
        return kind.replace("_", " ")
    return kind.replace("_", " ").replace(".", " ").capitalize()


def _describe(row, people, patients, emergencies, assistants):
    source = row["source"]
    account = people.get(row["person_id"])
    kind = row["operation"]
    use_id = row["use_id"]
    emergency = emergencies.get(use_id) if source == "emergency" else None
    if emergency:
        action = "Started emergency access"
    elif source == "read":
        action = AccessKind(kind).label
    else:
        action = row["change_activity"] or _action(kind, row["object_type"])
    person = emergency["username"] if emergency else (account.username if account else "")
    capacity = row["capacity"]
    if not capacity and account:
        capacity = (
            AccessCapacity.CLIENT if account.client_id is not None else AccessCapacity.LABORATORY
        )
    patient = patients.get(row["patient_id"])
    other = patients.get(row["other_id"])
    related = row.get("prior_case_number")
    peer = row.get("peer_case_number")
    relation = (
        {
            "prior_case_number": related,
            "prior_case_demo": row["prior_demo_case"],
            "prior_case_patient": other,
        }
        if related
        else {}
    )
    if peer:
        relation.update(
            peer_case_number=peer,
            peer_case_demo=row["peer_demo_case"],
            # The same patient's other case names that patient once.
            peer_case_patient=other if row["other_id"] != row["patient_id"] else None,
        )
    if row.get("earlier_case_id"):
        relation.update(
            peer_case_id=row["earlier_case_id"],
            peer_case_unknown=other is None,
            peer_case_inferred=bool(other and row["earlier_inferred"]),
        )
    # A disposal or a charge export: this patient's cases, or how many it covers in all.
    if row.get("covered_ids"):
        relation["cases"] = [
            {"id": pk, "number": number, "demo": demo}
            for pk, number, demo in zip(
                row["covered_ids"], row["covered_numbers"], row["covered_demos"], strict=True
            )
        ]
    elif row.get("covered_total"):
        relation["case_count"] = row["covered_total"]
    consultation = (
        {
            "consultation_number": row["consultation_number"],
            "consultation_revision": row["consultation_revision"],
        }
        if row["consultation_number"] is not None
        else {}
    )
    return {
        "source": source,
        "id": row["entry_id"],
        "at": instant(row["at"]),
        "person_id": row["person_id"],
        "person": person,
        "capacity": AccessCapacity(capacity).label if capacity else "Unknown",
        "action": action,
        "type": row["object_type"],
        "record": record_label(row["object_type"]),
        "key": row["object_id"],
        "case_id": row["case_id"],
        "case_number": row["case_number"],
        "case_demo": row["demo_case"],
        "patient": patient,
        "previous": None if related or peer or kind == IDENTIFIER_RETIRED else other,
        "also_held": other if kind == IDENTIFIER_RETIRED else None,
        "inferred": row["inferred"],
        "use_id": use_id,
        "use": EmergencyUse(pk=use_id).number if use_id else "",
        "emergency": emergency,
        # A read an assistant made as this person (core.access.record_assistant_read).
        "assistant": assistants.get(row["marked_assistant"], ""),
        "request_ref": row["request_ref"],
        **relation,
        **consultation,
    }


def _summary(scope, people, patients):
    facts = [SOURCES.get(scope.get("source"), "All activity")]
    if "person" in scope:
        person = people.get(scope["person"])
        facts.append(f"Person {person.username if person else scope['person']}")
    if "patient" in scope:
        patient = patients.get(scope["patient"])
        if patient:
            mark = " (demonstration)" if patient["is_demonstration"] else ""
            facts.append(f"Patient {patient['number']}{mark}")
    if "kind" in scope:
        facts.append(AccessKind(scope["kind"]).label)
    if "record_type" in scope:
        facts.append(f"{record_label(scope['record_type'])} {scope.get('record', '')}".strip())
    if "date_from" in scope:
        facts.append(f"From {scope['date_from']}")
    if "date_to" in scope:
        facts.append(f"Through {scope['date_to']}")
    if "snapshot" in scope:
        opened = datetime.fromisoformat(scope["snapshot"]["started"])
        local = timezone.localtime(opened, laboratory_zone())
        facts.append(f"List opened {local:%Y-%m-%d %H:%M:%S %z}")
    facts.extend(
        [
            settings.TIME_ZONE,
            "Newest first" if scope["sort"] == "-time" else "Oldest first",
            f"Page {scope['page']} ({scope['per_page']} per page)",
        ]
    )
    return " · ".join(facts)


def selection(reader, scope, *, keys=None, at=None):
    """All the facts the reviewer can examine and sign. Later arrivals outside these exact
    keys cannot change an earlier selection, including the reviewer's own visit."""
    # rows checks the staff role and grant before this selection reads anything.
    rows = activity.rows(reader, scope, keys=keys)
    people = User.objects.only("username", "client_id").in_bulk(
        {row["person_id"] for row in rows} | {scope.get("person")}
    )
    ids = {row[k] for row in rows for k in ("patient_id", "other_id")} | {scope.get("patient")}
    patients = {
        patient["pk"]: patient
        for patient in Patient.objects.filter(pk__in=ids).values("pk", "number", "is_demonstration")
    }
    emergencies = _uses({row["use_id"] for row in rows if row["source"] == "emergency"}, at)
    assistants = _assistants(rows)
    return {
        "scope": scope,
        "summary": _summary(scope, people, patients),
        "rows": [_describe(row, people, patients, emergencies, assistants) for row in rows],
    }


def signed_facts(reader, finding):
    """Show the signed evidence only after checking both the signature and its binding."""
    require_reviewer(reader)
    signature = finding.signature
    if (
        signature.record_type != Finding._meta.label_lower
        or signature.record_id != finding.pk
        or signature.meaning != SignOffMeaning.REVIEWED
        or not signoffs.intact(signature)
    ):
        return None
    facts = signoffs.signed(signature).get("record")
    if (
        not isinstance(facts, dict)
        or facts.get("submission") != str(finding.submission)
        or not isinstance(facts.get("rows"), list)
        or len(facts["rows"]) != finding.rows
    ):
        return None
    return facts
