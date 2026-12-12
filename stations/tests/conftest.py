"""Synthetic bench fixtures, including a direct slide and a set-aside slide."""

from types import SimpleNamespace

import pytest

from histology.microtomy import Cut, cut_slides, prepare_from_part
from reports.tests.conftest import *  # noqa: F403


@pytest.fixture
def material(case, parts, grossed, he, histotechnologist):  # noqa: F405
    first, second = parts[0].blocks.order_by("number")
    actor = dict(actor=histotechnologist, case_id=case.pk)
    [slide] = cut_slides(**actor, cuts=[Cut(first.pk, 1, 1)], kind="initial", stain=he.pk)
    [aside] = cut_slides(**actor, cuts=[Cut(first.pk, 2, 1)], kind="unstained")
    [direct] = prepare_from_part(
        **actor,
        part_id=parts[0].pk,
        first=1,
        count=1,
        kind="touch",
        stain=he.pk,
    )
    return SimpleNamespace(
        part=parts[0],
        block=first,
        uncut=second,
        slide=slide,
        direct=direct,
        aside=aside,
    )
