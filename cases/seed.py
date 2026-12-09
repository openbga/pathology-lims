"""Synthetic accession examples for organizations created by this demonstration run."""

from datetime import timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.utils import timezone

from accounts.models import User
from catalog.models import CaseType, Fixative, Priority, Procedure
from clients.models import ClinicianAffiliation
from patients.models import Patient

from .days import laboratory_date
from .services import accession_case


def seed_setup(ctx):
    pass


def seed_records(ctx):
    actor = User.objects.filter(username="demo_client_services", is_active=True).first()
    if actor is None:
        return
    organizations = ctx.created.get("clients", {})
    patients = list(
        Patient.objects.filter(is_demonstration=True, is_active=True, created_by=actor)
        .order_by("pk")
        .values_list("pk", flat=True)[:2]
    )
    examples = (
        ("EXDERM", "ROUTINE", ("Skin, left forearm", "Skin, right shoulder")),
        ("EXGI", "RUSH", ("Gastric antrum",)),
    )
    for index, (patient, (account, priority, sites)) in enumerate(
        zip(patients, examples, strict=False), start=1
    ):
        client = organizations.get(account)
        if client is None:
            continue
        link = (
            ClinicianAffiliation.objects.filter(
                client=client, is_active=True, clinician__is_active=True
            )
            .order_by("pk")
            .first()
        )
        try:
            procedure = Procedure.objects.get(
                code="PUNCH" if account == "EXDERM" else "EXC", is_active=True
            )
            fixative = Fixative.objects.get(code="NBF", is_active=True)
            received = timezone.now() - timedelta(hours=index)
            accession_case(
                actor=actor,
                patient=patient,
                client=client,
                site=link.site_id if link else None,
                ordering_clinician=link.clinician_id if link else None,
                case_type=CaseType.objects.get(code="SURG", is_active=True),
                priority=Priority.objects.get(code=priority, is_active=True),
                submitter_reference=f"DEMO-REQ-{index:03d}",
                clinical_history="Demonstration requisition.",
                collected_on=laboratory_date(received),
                received_at=received,
                received_via="courier",
                demonstration=True,
                parts=[
                    {
                        "site_text": site,
                        "procedure": procedure,
                        "fixative": fixative,
                        "container_label": f"Demo container {number}",
                        "containers": 1,
                    }
                    for number, site in enumerate(sites, start=1)
                ],
            )
        except (
            CaseType.DoesNotExist,
            Fixative.DoesNotExist,
            Priority.DoesNotExist,
            Procedure.DoesNotExist,
            PermissionDenied,
            ValidationError,
        ):
            if ctx.stdout:
                ctx.stdout.write(
                    f"Skipped demonstration case {index}: an accession choice is unavailable."
                )
