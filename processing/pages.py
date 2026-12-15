"""Presentation of processing facts on a case page and in the cassette picker."""

from cases.status import CANCELLED
from intraoperative.selectors import frozen_block_ids

from .permissions import can_process
from .selectors import case_blocks


def block_label(block):
    suffix = " (demonstration)" if block.is_demonstration else ""
    return f"{block.identifier}{suffix}"


def case_panel(user, facts):
    rows = tuple(case_blocks(user, facts.pk).values())
    if rows:
        return {
            "rows": rows,
            "frozen_blocks": frozen_block_ids(user, facts.pk) if facts.intraoperative_count else (),
            "run_links": can_process(user),
            "slides_links": facts.status != CANCELLED,
        }
    return None
