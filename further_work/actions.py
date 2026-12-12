"""Page labels and fields for the order's deliberate, token-bound transitions."""

from dataclasses import dataclass

from stain_runs import evidence as controls

from . import services
from .forms import EndForm, ReasonForm, ReviewForm, ScanForm, StartForm


@dataclass(frozen=True)
class Action:
    title: str
    form_class: type[ReviewForm]
    save: object
    success: str
    destructive: bool = False


ACTIONS = {
    "produce": Action("Record output", ReviewForm, services.produce, "Output recorded."),
    "stain": Action("Record staining", ReviewForm, services.stain, "Staining recorded."),
    "check": Action("Complete order", ReviewForm, services.check, "Order completed."),
    "start": Action("Start stain run", StartForm, services.start, "Stain run started."),
    "scan": Action("Check output identifier", ScanForm, services.scan, "Identifier checked."),
    "end": Action("End stain run", EndForm, services.end, "Stain run ended."),
    "cancel": Action("Cancel order", ReasonForm, services.cancel, "Order cancelled.", True),
    "invalidate": Action(
        "Withdraw completion", ReasonForm, services.invalidate, "Completion withdrawn.", True
    ),
    "abandon": Action(
        "Abandon stain run", ReasonForm, services.abandon, "Stain run abandoned.", True
    ),
}


def field_names(action, page):
    if action == "start":
        return ["stainer", "fluorescent"] if controls.asks_fluorescent(page.stain) else ["stainer"]
    if action == "end":
        if not page.stain.needs_control:
            return []
        if controls.paired(page.stain, page.run.fluorescent):
            return ["control_reference", "positive", "negative"]
        return ["control_reference", "reaction"]
    return [name for name in ACTIONS[action].form_class.base_fields if name != "token"]
