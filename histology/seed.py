"""Synthetic histology for the demonstration: grossing, blocks, slides and part preparations
across the seeded cases so the grossing, microtomy, slides and staining pages show a realistic
spread of stages, stains and slide kinds.

Case DEMO-REQ-001 keeps two grossed skin parts with two initial H&E slides on A1, both stained and
the first checked, and blocks B1-B2 waiting at microtomy; DEMO-REQ-002 and DEMO-REQ-004 through
DEMO-REQ-007 wait in the grossing queue (DEMO-REQ-008 is cancelled by cases.seed); DEMO-REQ-003
(one skin part) is grossed, its slide rejected for a folded section and cut again, and every slide
checked, so it is ready for review;
DEMO-REQ-009 through DEMO-REQ-011 are partially grossed (At grossing); and DEMO-REQ-012 through
DEMO-REQ-020 are in histology with routine, level, deeper, recut, unstained, special, IHC, ISH and
cytology touch/smear slides. DEMO-REQ-015 has one stained slide awaiting a repeat after an
unacceptable control. DEMO-REQ-016 has acceptable controls and all slides checked, and is
ready for review and unassigned. These control records are made with the case's new histology.
DEMO-REQ-019 has stained slides, with its deeper section rejected to be cut again. Each step
runs in a savepoint through the audited services and is skipped if the setup refuses it or an
earlier seed already recorded it.

The examples are found by their own identity (cases.seed.demo_cases), never by a reference a
visitor may have corrected. Running seed_demo again continues only the examples it finds and adds
nothing a run already added. A demonstration whose cases an earlier release seeded has no example
this seed can find, so it adds no histology to it until the daily reset seeds the demonstration
again (docs/operations.md)."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from accounts.models import User
from cases.seed import DEMO_LATE_SEND_OUT, DEMO_NONGYN_CASE, DEMO_NONGYN_SOURCE, demo_cases
from cytology.workflow import has_workflow

from .models import Grossing
from .services import gross_part

# Grossing examples keyed by submitter_reference -> tuple of per-part dicts in letter order.
# Cases with fewer dicts than parts stay partially grossed (At grossing).
DEMO_GROSSING = {
    "DEMO-REQ-001": (
        {
            "description": "Demonstration description. Received in formalin, one tan skin punch, "
            "4 mm in diameter and 3 mm deep. Bisected and submitted entirely.",
            "submission": "entire",
            "tissue_kept": False,
            "inking": "Deep margin inked black.",
            "blocks": ["Bisected punch, both halves"],
        },
        {
            "description": "Demonstration description. Received in formalin, two tan skin punches, "
            "each 3 mm in diameter. Each bisected and submitted entirely.",
            "submission": "entire",
            "tissue_kept": False,
            "inking": "",
            "blocks": ["First punch, bisected", "Second punch, bisected"],
        },
    ),
    "DEMO-REQ-009": (
        {
            "description": "Demonstration description. Received in formalin, an opened gallbladder "
            "measuring 7.5 by 3.2 cm with velvety green mucosa and multiple faceted yellow stones. "
            "Representative sections submitted.",
            "submission": "representative",
            "tissue_kept": True,
            "inking": "",
            "blocks": ["Fundus and body mucosa", "Neck and thickened wall"],
        },
    ),
    "DEMO-REQ-010": (
        {
            "description": "Demonstration description. Received in formalin, four tan mucosal "
            "biopsy fragments measuring 2 to 4 mm. Submitted entirely in one cassette.",
            "submission": "entire",
            "tissue_kept": False,
            "inking": "",
            "blocks": ["Four mucosal fragments"],
        },
        {
            "description": "Demonstration description. Received in formalin, three pink-tan "
            "gastric mucosal fragments measuring 3 mm each. Submitted entirely.",
            "submission": "entire",
            "tissue_kept": False,
            "inking": "",
            "blocks": ["Three gastric fragments"],
        },
    ),
    "DEMO-REQ-011": (
        {
            "description": "Demonstration description. Received in formalin, an oriented skin "
            "ellipse measuring 1.4 by 0.8 by 0.4 cm with a central crusted papule. Bread-loafed "
            "and submitted entirely.",
            "submission": "entire",
            "tissue_kept": False,
            "inking": "Superior margin inked green, inferior black.",
            "blocks": ["Tips and central sections", "Remaining central sections"],
        },
    ),
    "DEMO-REQ-012": (
        {
            "description": "Demonstration description. Received in formalin, a tan shave biopsy "
            "measuring 0.7 by 0.5 by 0.2 cm with a central pearly papule. Trisected and submitted "
            "entirely.",
            "submission": "entire",
            "tissue_kept": False,
            "inking": "Deep base inked black.",
            "blocks": ["Trisected shave biopsy"],
        },
    ),
    "DEMO-REQ-013": (
        {
            "description": "Demonstration description. Received in formalin, two pale tan mucosal "
            "fragments measuring 3 mm each. Submitted entirely.",
            "submission": "entire",
            "tissue_kept": False,
            "inking": "",
            "blocks": ["Two cecal mucosal fragments"],
        },
        {
            "description": "Demonstration description. Received in formalin, one sessile tan "
            "polypoid fragment measuring 0.5 cm. Bisected and submitted entirely.",
            "submission": "entire",
            "tissue_kept": False,
            "inking": "",
            "blocks": ["Bisected rectal polyp"],
        },
    ),
    "DEMO-REQ-014": (
        {
            "description": "Demonstration description. Received in formalin, abundant pink-tan "
            "endometrial curettings aggregating 2.5 by 2.0 by 0.6 cm. Submitted entirely in two "
            "cassettes.",
            "submission": "entire",
            "tissue_kept": False,
            "inking": "",
            "blocks": ["Endometrial curettings, cassette 1", "Endometrial curettings, cassette 2"],
        },
    ),
    "DEMO-REQ-015": (
        {
            "description": "Demonstration description. Received fresh, three tan needle cores "
            "measuring 1.0 to 1.4 cm in length. Touch imprint made prior to formalin fixation; "
            "submitted entirely.",
            "submission": "entire",
            "tissue_kept": False,
            "inking": "",
            "blocks": ["Three axillary node cores"],
        },
    ),
    "DEMO-REQ-016": (
        {
            "description": "Demonstration description. Received in formalin, two brown-tan liver "
            "needle cores measuring 1.6 and 1.2 cm in length. Submitted entirely.",
            "submission": "entire",
            "tissue_kept": False,
            "inking": "",
            "blocks": ["Two liver cores"],
        },
    ),
    "DEMO-REQ-017": (
        {
            "description": "Demonstration description. Received in formalin, four tan cylindrical "
            "needle cores measuring 0.8 to 1.3 cm. Submitted entirely in two cassettes.",
            "submission": "entire",
            "tissue_kept": False,
            "inking": "",
            "blocks": ["Two longer lung cores", "Two shorter lung cores"],
        },
    ),
    DEMO_NONGYN_CASE: (
        {
            "description": "Demonstration description. Received in liquid preservative, 45 mL of "
            "straw-colored fluid with small fibrin pellet. Smear made and pellet submitted as one "
            "cell block.",
            "submission": "representative",
            "tissue_kept": True,
            "inking": "",
            "blocks": ["Cell block pellet"],
        },
    ),
    "DEMO-REQ-019": (
        {
            "description": "Demonstration description. Received in formalin, a red-tan trephine "
            "bone core measuring 1.5 by 0.3 cm. Decalcified and submitted entirely in two "
            "cassettes.",
            "submission": "entire",
            "tissue_kept": False,
            "inking": "",
            "decalcification": "Demonstration note: 10% formic acid for 4 hours.",
            "blocks": ["Proximal bone core", "Distal bone core"],
        },
    ),
    "DEMO-REQ-020": (
        {
            "description": "Demonstration description. Received in formalin, an oriented skin "
            "excision measuring 2.8 by 1.6 by 0.8 cm with a central firm scar. Representative "
            "sections of margins and center submitted.",
            "submission": "representative",
            "tissue_kept": True,
            "inking": "Deep margin inked black, lateral margins blue.",
            "blocks": ["Central scar and deep margin", "Lateral and polar margins"],
        },
        {
            "description": "Demonstration description. Received in formalin, one tan ovoid lymph "
            "node measuring 1.1 cm. Serially sectioned and submitted entirely.",
            "submission": "entire",
            "tissue_kept": False,
            "inking": "",
            "blocks": ["Sentinel node, serially sectioned"],
        },
    ),
    DEMO_LATE_SEND_OUT: (
        {
            "description": "Demonstration description. Received in formalin, three firm tan needle "
            "cores measuring 0.9 to 1.5 cm in length. Submitted entirely.",
            "submission": "entire",
            "tissue_kept": False,
            "inking": "",
            "blocks": ["Three soft-tissue cores"],
        },
    ),
}

# Backwards-compatible alias for the first case's grossing examples.
EXAMPLES = DEMO_GROSSING["DEMO-REQ-001"]

# Slides cut per case: submitter_reference -> {
#   "blocks": { (part_sequence, block_number): ((kind, stain_code_or_None, count), ...), ... },
#   "preparations": { part_sequence: ((kind, stain_code, count), ...), ... },
# }
# A stain_code of "DEFAULT" uses the laboratory's default stain; None is used for unstained slides.
DEMO_SLIDES = {
    "DEMO-REQ-001": {
        "blocks": {
            (1, 1): (("initial", "DEFAULT", 2),),
        },
    },
    "DEMO-REQ-010": {
        "blocks": {
            (2, 1): (("initial", "DEFAULT", 1), ("initial", "PAS", 1)),
        },
    },
    "DEMO-REQ-011": {
        "blocks": {
            (1, 1): (("initial", "DEFAULT", 2),),
        },
    },
    "DEMO-REQ-012": {
        "blocks": {
            (1, 1): (
                ("initial", "DEFAULT", 1),
                ("level", "DEFAULT", 2),
                ("initial", "PAS", 1),
            ),
        },
    },
    "DEMO-REQ-013": {
        "blocks": {
            (1, 1): (("initial", "DEFAULT", 1), ("initial", "PASD", 1)),
            (2, 1): (("initial", "DEFAULT", 1), ("initial", "IRON", 1)),
        },
    },
    "DEMO-REQ-014": {
        "blocks": {
            (1, 1): (
                ("initial", "DEFAULT", 1),
                ("initial", "P16", 1),
                ("initial", "KI67", 1),
            ),
        },
    },
    "DEMO-REQ-015": {
        "preparations": {
            1: (("touch", "DEFAULT", 1),),
        },
        "blocks": {
            (1, 1): (
                ("initial", "DEFAULT", 1),
                ("initial", "KI67", 1),
                ("initial", "KAPPA-ISH", 1),
                ("unstained", None, 1),
            ),
        },
    },
    "DEMO-REQ-016": {
        "blocks": {
            (1, 1): (
                ("initial", "DEFAULT", 1),
                ("initial", "TRI", 1),
                ("initial", "RETIC", 1),
                ("initial", "IRON", 1),
            ),
        },
    },
    "DEMO-REQ-017": {
        "blocks": {
            (1, 1): (
                ("initial", "DEFAULT", 1),
                ("initial", "CK7", 1),
                ("initial", "CK20", 1),
                ("initial", "GMS", 1),
                ("initial", "AFB", 1),
            ),
        },
    },
    DEMO_NONGYN_CASE: {
        "preparations": {
            1: (("smear", "DEFAULT", 1),),
        },
        "blocks": {
            (1, 1): (("initial", "DEFAULT", 1), ("initial", "CK7", 1)),
        },
    },
    "DEMO-REQ-019": {
        "blocks": {
            (1, 1): (("initial", "DEFAULT", 1), ("deeper", "DEFAULT", 1)),
        },
    },
    "DEMO-REQ-020": {
        "blocks": {
            (1, 1): (("initial", "DEFAULT", 1), ("recut", "DEFAULT", 1)),
        },
    },
}


def seed_setup(ctx):
    pass


def seed_records(ctx):
    actor = User.objects.filter(username="demo_pathologists_assistant", is_active=True).first()
    if actor is None:
        return
    # By each example's own identity, never by a reference a visitor may have corrected.
    cases = demo_cases(DEMO_GROSSING)
    if not cases:
        return
    new_cytology = False
    cytology = cases.get(DEMO_NONGYN_CASE)
    if cytology is not None and has_workflow(cytology.pk):
        new_cytology = _fresh_cytology_example(ctx, cytology)
        if not new_cytology:
            cases.pop(DEMO_NONGYN_CASE)
    # Take stock before creating anything. These examples need histology made by this seed.
    untouched = {
        ref
        for ref in (SECOND_READY_CASE, CONTROL_REPEAT_CASE)
        if _without_histology(cases.get(ref))
    }
    skipped = 0
    grossed_now = set()  # cases whose every planned part this run grossed itself
    for ref, part_examples in DEMO_GROSSING.items():
        case = cases.get(ref)
        if case is None:
            continue
        made = 0
        for part, example in zip(case.parts.order_by("sequence"), part_examples, strict=False):
            if Grossing.objects.filter(part=part).exists():
                continue  # grossed by an earlier run, or by someone since: nothing to add
            try:
                with transaction.atomic():
                    gross_part(
                        actor=actor,
                        case_id=case.pk,
                        part_id=part.pk,
                        description=example["description"],
                        submission=example["submission"],
                        tissue_kept=example["tissue_kept"],
                        inking=example.get("inking", ""),
                        decalcification=example.get("decalcification", ""),
                        blocks=example["blocks"],
                    )
                made += 1
            except PermissionDenied, ValidationError:
                skipped += 1
        if made == len(part_examples):
            grossed_now.add(ref)
    if skipped and ctx.stdout:
        ctx.stdout.write(
            f"Skipped {skipped} demonstration grossing records: the setup refused them."
        )
    cut_now = _seed_slides(ctx, cases)
    if new_cytology and DEMO_NONGYN_CASE in grossed_now and DEMO_NONGYN_CASE in cut_now:
        ctx.created["cytology_slides"] = tuple(cut_now[DEMO_NONGYN_CASE])
    if (to_cut_again := cases.get("DEMO-REQ-019")) is not None:
        _seed_slide_to_cut_again(ctx, to_cut_again)
    fresh_histology = untouched & grossed_now & cut_now.keys()
    if SECOND_READY_CASE in fresh_histology:
        _seed_second_ready_case(ctx, cases[SECOND_READY_CASE], cut_now[SECOND_READY_CASE])
    if CONTROL_REPEAT_CASE in fresh_histology:
        case = cases[CONTROL_REPEAT_CASE]
        if any(client.pk == case.client_id for client in ctx.created.get("clients", {}).values()):
            _seed_repeat_control(ctx, case, cut_now[CONTROL_REPEAT_CASE])
    first = cases.get("DEMO-REQ-001")
    if first is not None:
        _seed_staining(ctx, first)
    _seed_ready_case(ctx)


def _fresh_cytology_example(ctx, case):
    new = ctx.created.get("cases", {}).get(DEMO_NONGYN_CASE)
    if new is None or new.pk != case.pk or case.revision != 1 or not _without_histology(case):
        return False
    return list(case.parts.values_list("sequence", "site_text", "revision")) == [
        (1, DEMO_NONGYN_SOURCE, 1)
    ]


def _without_histology(case):
    """Whether `case` (or None) has no histology record at all: no grossing record of a part, no
    block, no slide of any kind (a preparation from the part included) and no send-back."""
    from .models import Block, SendBack, Slide

    if case is None:
        return False
    return not (
        Grossing.objects.filter(part__case=case).exists()
        or Block.objects.filter(part__case=case).exists()
        or Slide.objects.filter(part__case=case).exists()
        or SendBack.objects.filter(case=case).exists()
    )


def _seed_slides(ctx, cases):
    """Cut demonstration slides and part preparations across the grossed cases; leave the other
    blocks uncut so the microtomy queue has blocks waiting."""
    from catalog.models import Stain
    from catalog.selectors import default_stain

    from .microtomy import Cut, cut_slides, prepare_from_part
    from .models import Block, Slide

    cutter = User.objects.filter(username="demo_histotechnologist", is_active=True).first()
    routine = default_stain()
    if cutter is None or routine is None:
        if ctx.stdout:
            missing = "no active demo_histotechnologist" if cutter is None else "no default stain"
            ctx.stdout.write(f"Skipped the demonstration slides: {missing}.")
        return {}  # nothing cut: the caller carries on
    stains = {stain.code: stain.pk for stain in Stain.objects.filter(is_active=True)}
    skipped = 0
    made_whole = {}  # ref: the ids of every slide of its plan, when this run made all of them
    for ref, plan in DEMO_SLIDES.items():
        case = cases.get(ref)
        if case is None:
            continue
        made, whole = [], True
        parts = {part.sequence: part for part in case.parts.order_by("sequence")}
        for seq, orders in plan.get("preparations", {}).items():
            part = parts.get(seq)
            if part is None or Slide.objects.filter(part=part, block__isnull=True).exists():
                whole = False
                continue
            first = 1
            for kind, stain_code, count in orders:
                stain_id = routine.pk if stain_code == "DEFAULT" else stains.get(stain_code)
                if stain_id is None:
                    skipped += 1
                    whole = False
                    continue
                try:
                    with transaction.atomic():
                        prepared = prepare_from_part(
                            actor=cutter,
                            case_id=case.pk,
                            part_id=part.pk,
                            first=first,
                            count=count,
                            kind=kind,
                            stain=stain_id,
                        )
                    made.extend(slide.pk for slide in prepared)
                    first += count
                except PermissionDenied, ValidationError:
                    skipped += 1
                    whole = False
        blocks = {
            (block.part.sequence, block.number): block
            for block in Block.objects.filter(
                part__case_id=case.pk, withdrawn_at__isnull=True
            ).select_related("part")
        }
        for key, orders in plan.get("blocks", {}).items():
            block = blocks.get(key)
            if block is None or block.slides.exists():
                whole = False
                continue
            first = 1
            for kind, stain_code, count in orders:
                if stain_code is None:
                    stain_id = None
                elif stain_code == "DEFAULT":
                    stain_id = routine.pk
                else:
                    stain_id = stains.get(stain_code)
                    if stain_id is None:
                        skipped += 1
                        whole = False
                        continue
                try:
                    with transaction.atomic():
                        cut = cut_slides(
                            actor=cutter,
                            case_id=case.pk,
                            cuts=[Cut(block.pk, first, count)],
                            kind=kind,
                            stain=stain_id,
                        )
                    made.extend(slide.pk for slide in cut)
                    first += count
                except PermissionDenied, ValidationError:
                    skipped += 1
                    whole = False
        if whole and made:
            made_whole[ref] = made
    if skipped and ctx.stdout:
        ctx.stdout.write(f"Skipped {skipped} demonstration slide orders: the setup refused them.")
    return made_whole


def _cutter_and_stain(ctx, what):
    from catalog.selectors import default_stain

    cutter = User.objects.filter(username="demo_histotechnologist", is_active=True).first()
    stain = default_stain()
    if cutter is None or stain is None:
        if ctx.stdout:
            missing = "no active demo_histotechnologist" if cutter is None else "no default stain"
            ctx.stdout.write(f"Skipped {what}: {missing}.")
        return None, None
    return cutter, stain


def _step(ctx, what, step):
    """One seeded step in its own savepoint; False when the setup refused it."""
    try:
        with transaction.atomic():
            step()
    except PermissionDenied, ValidationError:
        if ctx.stdout:
            ctx.stdout.write(f"Skipped {what}: the setup refused it.")
        return False
    return True


def _seed_staining(ctx, case):
    """The first case's slides stained, and the first of them checked: one left to check."""
    from .checking import record_checked, record_stained
    from .models import Slide

    slides = list(
        Slide.objects.filter(part__case_id=case.pk, block__isnull=False).order_by(
            "part__sequence", "block__number", "number"
        )[:2]
    )
    if len(slides) < 2 or any(slide.stained_at or slide.rejected_at for slide in slides):
        return  # nothing cut to stain, or stained or rejected by an earlier run or since
    cutter = User.objects.filter(username="demo_histotechnologist", is_active=True).first()
    if cutter is None:
        if ctx.stdout:
            ctx.stdout.write(
                "Skipped the demonstration staining: no active demo_histotechnologist."
            )
        return
    if _step(
        ctx,
        "the demonstration staining",
        lambda: record_stained(actor=cutter, case_id=case.pk, slides=[s.pk for s in slides]),
    ):
        _step(
            ctx,
            "the demonstration check",
            lambda: record_checked(actor=cutter, case_id=case.pk, slides=[slides[0].pk]),
        )


READY_CASE_GROSSING = {
    "description": "Demonstration description. Received in formalin, one tan skin shave, "
    "6 by 5 by 1 mm. Trisected and submitted entirely.",
    "submission": "entire",
    "tissue_kept": False,
    "inking": "Deep surface inked blue.",
    "blocks": ["Shave, trisected"],
}
READY_CASE_REJECTION = "Demonstration reason: folded section across the epidermis."
CUT_AGAIN_REJECTION = "Demonstration reason: chatter across the deeper section."


def _seed_ready_case(ctx):
    """The third demonstration case taken to ready for review: grossed with one block, its first
    slide rejected and cut again, and every slide stained and checked."""
    from cases.seed import demo_cases

    from .checking import record_checked, record_stained, reject_slide
    from .microtomy import Cut, cut_again, cut_slides
    from .models import Block, Slide

    case = demo_cases(["DEMO-REQ-003"]).get("DEMO-REQ-003")
    grosser = User.objects.filter(username="demo_pathologists_assistant", is_active=True).first()
    if case is None or grosser is None:
        return
    part = case.parts.order_by("sequence").first()
    if part is None:
        return
    if not Grossing.objects.filter(part=part).exists():
        example = READY_CASE_GROSSING
        if not _step(
            ctx,
            "the demonstration grossing of the case ready for review",
            lambda: gross_part(
                actor=grosser,
                case_id=case.pk,
                part_id=part.pk,
                description=example["description"],
                submission=example["submission"],
                tissue_kept=example["tissue_kept"],
                inking=example["inking"],
                blocks=example["blocks"],
            ),
        ):
            return
    block = Block.objects.filter(part=part, withdrawn_at__isnull=True).order_by("number").first()
    if block is None or block.slides.exists():
        return  # nothing to cut, or cut by an earlier run or by someone since
    cutter, stain = _cutter_and_stain(ctx, "the demonstration slides of the case ready for review")
    if cutter is None:
        return
    what = "the demonstration slides of the case ready for review"

    def steps():
        cut = [Cut(block.pk, 1, 1)]
        first = cut_slides(actor=cutter, case_id=case.pk, cuts=cut, kind="initial", stain=stain.pk)[
            0
        ]
        record_stained(actor=cutter, case_id=case.pk, slides=[first.pk])
        first = Slide.objects.get(pk=first.pk)
        reject_slide(
            actor=cutter,
            case_id=case.pk,
            slide_id=first.pk,
            expected_revision=first.revision,
            reason=READY_CASE_REJECTION,
            to_cut_again=True,
        )
        again = cut_again(actor=cutter, case_id=case.pk, slide_id=first.pk, first=2, stain=stain.pk)
        record_stained(actor=cutter, case_id=case.pk, slides=[again.pk])
        record_checked(actor=cutter, case_id=case.pk, slides=[again.pk])

    _step(ctx, what, steps)


def _seed_slide_to_cut_again(ctx, case):
    """DEMO-REQ-019's slides stained and its deeper section rejected to be cut again, not yet cut
    again: one slide left to check and one to cut again (the dashboard's At risk figure)."""
    from .checking import record_stained, reject_slide
    from .models import Slide, SlideKind

    slides = list(Slide.objects.filter(part__case=case).order_by("pk"))
    if len(slides) < 2 or any(slide.stained_at or slide.rejected_at for slide in slides):
        return  # nothing cut to stain, or stained or rejected by an earlier run or since
    deeper = next((slide for slide in slides if slide.kind == SlideKind.DEEPER), None)
    if deeper is None:
        return
    cutter, _stain = _cutter_and_stain(ctx, "the demonstration slide to cut again")
    if cutter is None:
        return

    def steps():
        record_stained(actor=cutter, case_id=case.pk, slides=[slide.pk for slide in slides])
        current = Slide.objects.get(pk=deeper.pk)
        reject_slide(
            actor=cutter,
            case_id=case.pk,
            slide_id=current.pk,
            expected_revision=current.revision,
            reason=CUT_AGAIN_REJECTION,
            to_cut_again=True,
        )

    _step(ctx, "the demonstration slide to cut again", steps)


# A second case taken to Ready for review by histology alone, and left unassigned: the signout
# seed assigns DEMO-REQ-003 (ready) and DEMO-REQ-013 and DEMO-REQ-014 (in histology), so without
# it no demonstration case is both ready for review and unassigned (the dashboards' Unassigned
# cases ready for review).
SECOND_READY_CASE = "DEMO-REQ-016"
CONTROL_REPEAT_CASE = "DEMO-REQ-015"


def _seed_second_ready_case(ctx, case, made):
    """Finish the slides this seed cut, using an acceptable run for each required revision."""
    from .models import Slide

    slides = list(
        Slide.objects.filter(part__case=case, pk__in=made)
        .select_related("stain_revision")
        .order_by("pk")
    )
    if len(slides) != len(made) or any(slide.stained_at or slide.rejected_at for slide in slides):
        return
    cutter, _stain = _cutter_and_stain(ctx, "the demonstration case made ready for review")
    if cutter is None:
        return
    _step(
        ctx,
        "the demonstration case made ready for review",
        lambda: finish_demo_slides(cutter, case.pk, slides),
    )


def finish_demo_slides(actor, case_id, slides):
    """Record staining and checking for new synthetic slides inside the caller's savepoint."""
    from collections import defaultdict

    from catalog.revisions import frozen
    from stain_runs.models import Reaction

    from .checking import record_checked, record_stained
    from .models import SlideKind

    to_stain = [slide for slide in slides if slide.kind != SlideKind.UNSTAINED]
    if not to_stain:
        return
    ordinary = []
    controls = defaultdict(list)
    for slide in to_stain:
        if frozen(slide.stain_revision).needs_control:
            controls[slide.stain_revision_id].append(slide.pk)
        else:
            ordinary.append(slide.pk)

    if ordinary:
        record_stained(actor=actor, case_id=case_id, slides=ordinary)
    for keys in controls.values():
        _seed_control_run(actor, "Demo stainer A", keys, Reaction.ACCEPTABLE)
    record_checked(actor=actor, case_id=case_id, slides=[slide.pk for slide in to_stain])


def _seed_repeat_control(ctx, case, made):
    """Leave one new KI67 slide awaiting a repeat, with all other slide states intact."""
    from catalog.models import StainKind
    from catalog.revisions import frozen
    from stain_runs.models import Reaction

    from .models import Slide

    slide = (
        Slide.objects.filter(
            pk__in=made,
            part__case=case,
            part__sequence=1,
            block__number=1,
            number=2,
            stained_at=None,
            checked_at=None,
            rejected_at=None,
        )
        .select_related("stain_revision")
        .first()
    )
    if slide is None:
        return
    stain = frozen(slide.stain_revision)
    if stain.code != "KI67" or stain.kind != StainKind.IHC or not stain.needs_control:
        return
    cutter, _stain = _cutter_and_stain(ctx, "the demonstration control needing a repeat")
    if cutter is not None:
        _step(
            ctx,
            "the demonstration control needing a repeat",
            lambda: _seed_control_run(cutter, "Demo stainer B", [slide.pk], Reaction.UNACCEPTABLE),
        )


def _seed_lots(actor, run_id, stain):
    """Invented lots. Antibody runs share a detection kit, so one lot traces to several runs."""
    from datetime import timedelta

    from django.utils import timezone

    from cases.days import laboratory_date
    from catalog.models import StainKind
    from stain_runs.lot_services import record_lot

    materials = [(f"Demo {stain.name} reagent", f"DEMO-LOT-{stain.code}-01")]
    if stain.kind == StainKind.IHC:
        materials = [
            (f"Demo {stain.name} antibody", f"DEMO-LOT-{stain.code}-01"),
            ("Demo detection kit", "DEMO-LOT-DETECT-01"),
        ]
    for name, lot_number in materials:
        record_lot(
            actor=actor,
            run_id=run_id,
            name=name,
            manufacturer="Demo reagent supplier",
            lot_number=lot_number,
            expires_on=laboratory_date(timezone.now()) + timedelta(days=180),
        )


def _seed_control_run(actor, stainer, slide_ids, reaction):
    """Record a synthetic control inside the example's savepoint using signed station evidence."""
    from stain_runs import selectors, services
    from stain_runs.models import Reaction
    from stations.models import Outcome

    review = selectors.review(actor, stainer=stainer, slide_ids=slide_ids)
    run_id = services.start(
        actor=actor,
        stainer=stainer,
        slide_ids=slide_ids,
        token=review.token,
        fluorescent=False if review.asks_fluorescent else None,
    )
    for key in slide_ids:
        page = selectors.workspace(actor, run_id=run_id)
        row = next(row for row in page.rows if row.item.pk == key)
        observation = services.scan(
            actor=actor,
            run_id=run_id,
            expected_id=row.expected_id,
            token=row.token,
            identifier=row.item.identifier,
        )
        if observation.outcome != Outcome.MATCHED or observation.already:
            raise ValidationError("A demonstration slide could not be counted.")
    _seed_lots(actor, run_id, review.stain)
    page = selectors.workspace(actor, run_id=run_id)
    statuses = (
        {"positive": reaction, "negative": Reaction.ACCEPTABLE}
        if page.paired
        else {"reaction": reaction}
    )
    services.end(
        actor=actor,
        run_id=run_id,
        token=page.end_token,
        control_reference=f"DEMO-CTRL-{review.stain.code}-01",
        **statuses,
    )
