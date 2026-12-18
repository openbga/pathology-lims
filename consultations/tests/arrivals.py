"""Shared synthetic receipt arguments, suitable for the normal accession service."""

from uuid import uuid4

import pytest

from consultations.selectors import source_party

DIAGNOSIS = "  Example outside wording, résumé.\r\n  第二行.  "
MARKING = "  Example  007  "
REFERENCE = "00-OC  α/17"


def item(key="a", kind="slide", group=1, **values):
    return {
        "key": key,
        "kind": kind,
        "part_sequence": group,
        "marking": "" if values.get("unmarked") else MARKING,
        **values,
    }


@pytest.fixture
def consultation_args(
    accessioner,
    accession_args,
    consultation_type,
    receiving_location,
    referring_lab,
    referring_pathologist,
    referring_site,
):
    def build(*, items=None, **overrides):
        party = source_party(
            accessioner, referring_lab.pk, referring_site.pk, referring_pathologist.pk
        )
        args = accession_args(
            client=referring_lab,
            site=referring_site,
            ordering_clinician=referring_pathologist,
            submitter_reference=REFERENCE,
            case_type=consultation_type,
            submission_id=uuid4(),
            parts=[{}],
            consultation={
                "diagnosis": DIAGNOSIS,
                "location_revision": receiving_location.revisions.get().pk,
                "party": party,
                "items": [item()] if items is None else items,
            },
        )
        return args | overrides

    return build
