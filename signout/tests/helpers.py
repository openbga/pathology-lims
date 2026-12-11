"""Helpers of the sign-out tests: more cases at a stage, and what a page shows."""

from datetime import timedelta

from django.utils import timezone

from histology.tests.helpers import accession_case
from signout.tests.conftest import gross_all


def more_cases(count, *, accessioner, accession_args, punch, formalin, hours=2, **changes):
    """`count` more one-part cases (Accessioned), received `hours` ago and earlier."""
    made = []
    for index in range(count):
        received = timezone.now() - timedelta(hours=hours, minutes=index)
        made.append(
            accession_case(
                actor=accessioner,
                **accession_args(
                    received_at=received,
                    collected_on=timezone.localdate(received),
                    parts=[{"site_text": "Skin, back", "procedure": punch, "fixative": formalin}],
                    **changes,
                ),
            )
        )
    return made


def ready_cases(count, *, grosser, **kwargs):
    """`count` more cases that are Ready for review."""
    made = more_cases(count, **kwargs)
    for case in made:
        gross_all(grosser, case)
    return made


def page_cases(response):
    """The case ids of the rows on a list page, in the order shown."""
    return [row["case_pk"] for row in response.context["page_obj"]]
