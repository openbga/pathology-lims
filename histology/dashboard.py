"""The histology bench's figures on the dashboards (core.dashboards; docs/roadmap.md, "Dashboards by
role, starting with the histology bench").

Each figure counts one histology queue's records (histology.selectors grossing_cases,
microtomy_blocks, staining_cases) through that queue's own filters (histology.queues) with the
parameters of the link it opens, so the figure and the queue it opens count the same records. The
oldest time each one gives is a correlated subquery on the queue's rows, never a join, so the
count stays a count of the rows the queue lists.

The Pathologists' assistant and the Pathologist see the grossing figures (the Pathologist until
"Pathologist's dashboard" gives them their own); the Histotechnologist sees microtomy, staining
and checking. Counts, case numbers and times only: no patient.
"""

from django.db.models import F, OuterRef, Subquery
from django.db.models.functions import Coalesce

from core.dashboards import AT_RISK, PERFORMANCE, RATE, WORK, Figure, register
from stain_runs.selectors import to_repeat

from .forms import CHECKING, CUTTING_AGAIN, FIRST_SLIDES, OVER_LIMIT, SENT_BACK, STAINING
from .rejections import SLIDES_REJECTED_DEFINITION, slides_rejected

GROSSING_ROLES = ("pathologists_assistant", "pathologist")
BENCH_ROLES = ("histotechnologist",)


def _limit(reading):
    return getattr(reading.lab, "fixative_limit_hours", None)


def _limit_text(reading):
    from core.lab_profile_views import limit_text

    return limit_text(reading.lab)


def _grossing_rows(params):
    def rows(reading):
        from core.lists import filtered_rows

        from .queues import grossing_filters
        from .selectors import grossing_cases

        filters = grossing_filters(
            fixative_limit=_limit(reading), now=reading.now, limit_text=_limit_text(reading)
        )
        return filtered_rows(grossing_cases(reading.reader), params, **filters)

    return rows


def _microtomy_rows(params):
    def rows(reading):
        from core.lists import filtered_rows

        from .queues import MICROTOMY_FILTERS
        from .selectors import microtomy_blocks

        return filtered_rows(microtomy_blocks(reading.reader), params, **MICROTOMY_FILTERS)

    return rows


def _staining_rows(params):
    def rows(reading):
        from core.lists import filtered_rows

        from .queues import STAINING_FILTERS
        from .selectors import staining_cases

        return filtered_rows(staining_cases(reading.reader), params, **STAINING_FILTERS)

    return rows


def _earliest(queryset, column):
    """The earliest `column` of `queryset` (rows of the outer case), as a scalar subquery."""
    return Subquery(
        queryset.order_by(F(column).asc()).values(column)[:1],
    )


def _oldest_fixed():
    from .status import not_grossed_parts

    return _earliest(
        not_grossed_parts().filter(fixed_at__isnull=False),
        "fixed_at",
    )


def _oldest_slide(condition, column):
    def oldest():
        from .models import Slide

        return _earliest(
            Slide.objects.filter(part__case_id=OuterRef("pk")).filter(condition()), column
        )

    return oldest


def _oldest_send_back():
    from .status import open_send_backs

    return _earliest(open_send_backs(), "sent_at")


def _oldest_to_stain():
    from .models import Slide
    from .status import waiting_for_staining

    waiting = Slide.objects.filter(waiting_for_staining(), part__case_id=OuterRef("pk"))
    return _earliest(
        waiting.annotate(waiting_since=Coalesce("cut_at", "part__case__received_at")),
        "waiting_since",
    )


def _waiting_for_check():
    from .status import waiting_for_check

    return waiting_for_check()


def _waiting_to_be_cut_again():
    from .status import waiting_to_be_cut_again

    return waiting_to_be_cut_again()


FIXATIVE_SETTING = "Longest time in fixative before grossing"


def register_figures():
    register(
        Figure(
            key="cases_to_gross",
            label="Cases to gross",
            roles=GROSSING_ROLES,
            section=WORK,
            area="grossing",
            icon="scissors",
            unit="case",
            definition="Cases with a part still to gross. Neither cytology workflow requires "
            "grossing. The oldest is by when the case was received.",
            rows=_grossing_rows({}),
            url="histology:queue",
            oldest=lambda: F("received_at"),
            oldest_word="received",
            ahead="priority",
            demonstration="is_demonstration",
        )
    )
    register(
        Figure(
            key="fixative_too_long",
            label="Specimens in fixative too long",
            roles=GROSSING_ROLES,
            section=AT_RISK,
            area="grossing",
            icon="clock-history",
            unit="case",
            definition="Cases with a part still to gross that was placed in fixative longer ago "
            f"than the laboratory's {FIXATIVE_SETTING.lower()}. This excludes cases on either "
            "cytology workflow and parts without a recorded time placed in "
            "fixative. The oldest is by the earliest time placed in fixative.",
            rows=_grossing_rows({"fixative": OVER_LIMIT}),
            url="histology:queue",
            params={"fixative": OVER_LIMIT},
            oldest=_oldest_fixed,
            oldest_word="placed in fixative",
            ahead="priority",
            demonstration="is_demonstration",
            shown=lambda reading: _limit(reading) is not None,
            setting=_limit_text,
            absent=f"Shown once an administrator sets {FIXATIVE_SETTING} on the laboratory "
            "profile.",
            tone="warning",
        )
    )
    register(
        Figure(
            key="blocks_to_cut",
            label="Blocks to cut",
            roles=BENCH_ROLES,
            section=WORK,
            area="microtomy",
            icon="layers",
            unit="block",
            definition="Active blocks without slides and received blocks that still need a linked "
            "slide for review. Blocks with a requested recut due are counted under Cases with "
            "slides to cut again. The oldest uses creation time for local blocks and receipt "
            "time for received blocks.",
            rows=_microtomy_rows({"waiting": FIRST_SLIDES}),
            url="histology:microtomy",
            params={"waiting": FIRST_SLIDES},
            oldest=lambda: Coalesce("receipt_line__received_at", "created_at"),
            oldest_word="created or received",
            ahead="part__case__priority",
            demonstration="part__case__is_demonstration",
        )
    )
    register(
        Figure(
            key="slides_to_stain",
            label="Cases with slides to stain",
            roles=BENCH_ROLES,
            section=WORK,
            area="staining",
            icon="eyedropper",
            unit="case",
            definition="Cases with a slide awaiting a local stain. The oldest is by when "
            "the slide was cut here or received from the referring laboratory.",
            rows=_staining_rows({"waiting": STAINING}),
            url="histology:staining",
            params={"waiting": STAINING},
            oldest=_oldest_to_stain,
            oldest_word="cut or received",
            ahead="priority",
            demonstration="is_demonstration",
        )
    )
    register(
        Figure(
            key="slides_to_check",
            label="Cases with slides to check",
            roles=BENCH_ROLES,
            section=WORK,
            area="staining",
            icon="check2",
            unit="case",
            definition="Cases with a stained slide neither checked nor rejected, including slides "
            "waiting for a control. The oldest is by when that slide was stained.",
            rows=_staining_rows({"waiting": CHECKING}),
            url="histology:staining",
            params={"waiting": CHECKING},
            oldest=_oldest_slide(_waiting_for_check, "stained_at"),
            oldest_word="stained",
            ahead="priority",
            demonstration="is_demonstration",
        )
    )
    register(
        Figure(
            key="slides_to_cut_again",
            label="Cases with slides to cut again",
            roles=BENCH_ROLES,
            section=AT_RISK,
            area="staining",
            icon="arrow-counterclockwise",
            unit="case",
            definition="Cases with a slide rejected to be cut again and not cut again yet. The "
            "oldest is by when that slide was rejected.",
            rows=_staining_rows({"waiting": CUTTING_AGAIN}),
            url="histology:staining",
            params={"waiting": CUTTING_AGAIN},
            oldest=_oldest_slide(_waiting_to_be_cut_again, "rejected_at"),
            oldest_word="rejected",
            ahead="priority",
            demonstration="is_demonstration",
            tone="warning",
        )
    )
    register(
        Figure(
            key="slides_to_stain_again",
            label="Slides to stain again after a control",
            roles=BENCH_ROLES,
            section=AT_RISK,
            area="staining",
            icon="arrow-counterclockwise",
            unit="slide",
            definition="Slides whose latest counted run ended with an unacceptable or missing "
            "control and that still need to be counted on another run. The oldest is by the "
            "end of the run with that result.",
            rows=lambda reading: to_repeat(reading.reader),
            url="stain_runs:repeat",
            oldest=lambda: F("ended_at"),
            oldest_word="run ended",
            ahead="part__case__priority",
            demonstration="is_demonstration",
            tone="warning",
        )
    )
    register(
        Figure(
            key="sent_back",
            label="Cases sent back to histology",
            roles=(*BENCH_ROLES, "supervisor"),
            section=AT_RISK,
            area="staining",
            icon="reply",
            unit="case",
            definition="Cases sent back to histology and not marked ready again. The oldest is by "
            "when the case was sent back.",
            rows=_staining_rows({"waiting": SENT_BACK}),
            url="histology:staining",
            params={"waiting": SENT_BACK},
            oldest=_oldest_send_back,
            oldest_word="sent back",
            ahead="priority",
            demonstration="is_demonstration",
            tone="warning",
        )
    )
    register(
        Figure(
            key="slides_rejected",
            label="Slides rejected",
            roles=("supervisor",),
            section=PERFORMANCE,
            area="staining",
            icon="x-lg",
            unit="slide",
            definition=SLIDES_REJECTED_DEFINITION,
            rows=None,
            url="histology:rejected",
            kind=RATE,
            values=slides_rejected,
        )
    )
