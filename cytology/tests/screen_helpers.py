"""Synthetic material through the same services and reviewed evidence as the pages."""

import pytest

from catalog.selectors import current_revision
from cytology.parts import part_records, record_part
from cytology.screening import preparations, record_screening
from histology.cytology import preparation_options, record_cell_block, record_direct
from histology.tests.test_staining_services import done


def details(user, part, value="Synthetic observation.", reason=""):
    row = next(p for p in part_records(user, part.case_id) if p.part_id == part.pk)
    return record_part(
        actor=user,
        case_id=part.case_id,
        part_id=part.pk,
        adequacy=value,
        reason=reason,
        evidence=row.evidence,
    )


def direct(user, part, stain, kind="cytospin"):
    choice = preparation_options(user, part.case_id)[part.pk]
    return record_direct(
        actor=user,
        case_id=part.case_id,
        part_id=part.pk,
        kind=kind,
        stain_revision_id=current_revision(stain).pk,
        evidence=choice.direct_evidence,
    )


def block(user, part):
    choice = preparation_options(user, part.case_id)[part.pk]
    return record_cell_block(
        actor=user,
        case_id=part.case_id,
        part_id=part.pk,
        content_note="Synthetic block.",
        evidence=choice.block_evidence,
    )


@pytest.fixture
def checked_direct(cyto_case, cyto_parts, screener, histotechnologist, he):
    details(screener, cyto_parts[0])
    slide = direct(screener, cyto_parts[0], he)
    done(histotechnologist, cyto_case, slide)
    slide.refresh_from_db()
    return slide


def rows(user, case):
    return {row.code: row for row in preparations(user, case.pk)}


def form(user, case, code="A-1", action="screen", **values):
    row = rows(user, case)[code]
    token = {"screen": row.evidence, "correct": row.correction_evidence, "void": row.void_evidence}[
        action
    ]
    assert token
    return dict(
        actor=user,
        case_id=case.pk,
        slide_id=row.slide_id,
        block_id=row.block_id,
        evidence=token,
        action=action,
        **values,
    )


def screen(user, case, code="A-1", action="screen", **values):
    return record_screening(**form(user, case, code, action, **values))
