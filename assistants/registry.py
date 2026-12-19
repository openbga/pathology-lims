"""What an approved connection may ask: whom the assistant acts for, the laboratory's set-up and,
where the laboratory and the person allowed it, case work.

Only assistants.authorization.authorize_call supplies a connection here. It holds the account, the
policy and the connection until the answer and its history are ready together. Every look-up is a
declaration (assistants.schema): its wording, its input and the class of every field it returns.
A connection keeps the tools it was approved for and never gains another.

Case work (assistants.case_lookups) is patient information. It is offered only for a registered
assistant whose registration has case work on (Client.allows_case_work), approved separately by the
person, and used only while that registration still allows it: each call checks it again. Clinical
text, one case's narrative, is a further step on the same terms (Client.allows_clinical_text): it is
offered only with case work and used only by a connection approved for both. Patient identity
(assistants.patient_lookups, Client.allows_patient_identity) is another such step, offered and used
only for an account that may see patient information. Signed text (assistants.report_lookups),
one signed report version's narrative, which names the patient, needs both: it is offered only
where clinical text and patient identity are, and used only by a connection approved for both.
"""

import json
import logging
from dataclasses import dataclass

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.views.decorators.debug import sensitive_variables

from accounts.roles import ROLE_LABELS, ROLES
from jobs.outbox import lab_name

from . import case_lookups, patient_lookups, report_lookups, setup_lookups
from .models import Activity, Client, Disclosure
from .schema import Context, Field, InvalidArguments, Refusal, Result, Tool

WHOAMI = "whoami"
logger = logging.getLogger(__name__)


class UnknownTool(Exception):
    """An unknown tool and one this connection may not use have the same protocol answer."""


@dataclass(frozen=True)
class Offer:
    """What the approval page offers: the tools, and the sentence describing each; the case-work
    tools the person may also approve, with theirs; and the clinical-text and patient-identity
    tools they may approve on top of case work, with theirs (none unless the assistant allows
    each); and the signed-text tools that come with approving both, with theirs."""

    tools: tuple[str, ...]
    descriptions: tuple[str, ...]
    case_tools: tuple[str, ...] = ()
    case_descriptions: tuple[str, ...] = ()
    text_tools: tuple[str, ...] = ()
    text_descriptions: tuple[str, ...] = ()
    patient_tools: tuple[str, ...] = ()
    patient_descriptions: tuple[str, ...] = ()
    signed_tools: tuple[str, ...] = ()
    signed_descriptions: tuple[str, ...] = ()

    def approved(self, case_work=False, clinical_text=False, patient_identity=False):
        """The tools a connection approved with these choices gets, in the offer's order: signed
        text only with both clinical text and patient identity."""
        return (
            self.tools
            + (self.case_tools if case_work else ())
            + (self.text_tools if clinical_text else ())
            + (self.patient_tools if patient_identity else ())
            + (self.signed_tools if clinical_text and patient_identity else ())
        )


@dataclass(frozen=True)
class Invocation:
    result: dict
    outcome: str
    row_count: int | None = None
    classes: tuple[str, ...] = ()


def _whoami(context, arguments):
    user = context.user
    groups = set(user.groups.values_list("name", flat=True))
    return Result(
        {
            "name": user.get_full_name() or user.get_username(),
            # Roles the account holds itself, as the policy decides who may connect.
            "roles": [ROLE_LABELS[role] for role in ROLES if role in groups],
            "laboratory": lab_name(),
            "lookups": [name for name in context.tools if name != WHOAMI],
        }
    )


IDENTITY = Tool(
    WHOAMI,
    "See whose account this is",
    "Read the account holder's name and roles, the laboratory's name and the look-ups this "
    "connection may use.",
    {},
    {
        "name": Field("Account holder", Disclosure.ACCOUNT),
        "roles": Field("Roles", Disclosure.ACCOUNT, many=True),
        "laboratory": Field("Laboratory", Disclosure.ACCOUNT),
        "lookups": Field("Look-ups this connection may use", Disclosure.ACCOUNT, many=True),
    },
    _whoami,
)
TOOLS = {
    tool.name: tool
    for tool in (
        IDENTITY,
        *setup_lookups.TOOLS,
        *case_lookups.TOOLS,
        *patient_lookups.TOOLS,
        *report_lookups.TOOLS,
    )
}
# Offered to every eligible account; case work, and clinical text and patient identity on top of
# it, only where the assistant allows each; signed text only with both.
BASE_TOOLS = tuple(name for name, tool in TOOLS.items() if not tool.case_work)
CASE_TOOLS = tuple(
    name
    for name, tool in TOOLS.items()
    if tool.case_work and not tool.clinical_text and not tool.patient_identity
)
TEXT_TOOLS = tuple(
    name for name, tool in TOOLS.items() if tool.clinical_text and not tool.patient_identity
)
PATIENT_TOOLS = tuple(
    name for name, tool in TOOLS.items() if tool.patient_identity and not tool.clinical_text
)
SIGNED_TOOLS = tuple(
    name for name, tool in TOOLS.items() if tool.clinical_text and tool.patient_identity
)


def _allowed(registration_id, client_id):
    """What the registered assistant allows now: (case work, clinical text, patient identity),
    from Client.allows_case_work, Client.allows_clinical_text and Client.allows_patient_identity."""
    if registration_id is None:
        return False, False, False
    row = (
        Client.objects.filter(
            pk=registration_id, client_id=client_id, is_active=True, case_work=True
        )
        .exclude(agreement="")
        .values_list("clinical_text", "patient_identity")
        .first()
    )
    if row is None:
        return False, False, False
    return True, row[0], row[1]


def offer(user, policy, client):
    """The tools the approval page offers an eligible staff account: whoami and the set-up
    look-ups, which carry no patient information; through a registered assistant with case work
    on, the case-work look-ups to approve separately; where it allows clinical text or patient
    identity too, those look-ups to approve on top of case work; and where it allows both, the
    signed-text look-ups that come with approving both. A look-up the account may not use
    (Tool.allowed: patient identity and signed text only for an account that may see patient
    information) is not offered, so the connection never gains it."""
    case_work, clinical_text, identity = _allowed(client.registration_id, client.client_id)

    def usable(names, allowed=True):
        return [TOOLS[name] for name in names if allowed and TOOLS[name].usable_by(user)]

    tools, cases = usable(BASE_TOOLS), usable(CASE_TOOLS, case_work)
    texts = usable(TEXT_TOOLS, clinical_text)
    patients = usable(PATIENT_TOOLS, case_work and identity)
    signed = usable(SIGNED_TOOLS, case_work and clinical_text and identity)
    return Offer(
        tuple(tool.name for tool in tools),
        tuple(tool.title for tool in tools),
        tuple(tool.name for tool in cases),
        tuple(tool.title for tool in cases),
        tuple(tool.name for tool in texts),
        tuple(tool.title for tool in texts),
        tuple(tool.name for tool in patients),
        tuple(tool.title for tool in patients),
        tuple(tool.name for tool in signed),
        tuple(tool.title for tool in signed),
    )


def catalog():
    """Every look-up with the fields it returns, for the Assistant access page, from the same
    declarations that build the answers."""
    return [
        {
            "name": tool.name,
            "title": tool.title,
            "description": tool.description,
            "fields": tool.fields_listed(),
            "case_work": tool.case_work,
            "clinical_text": tool.clinical_text,
            "patient_identity": tool.patient_identity,
            "signed_text": tool.clinical_text and tool.patient_identity,
        }
        for tool in TOOLS.values()
    ]


def _effective(connection):
    if connection.ended_at:
        return {}
    # Approved, and usable by the account as it stands now (Tool.allowed: the rule of the page).
    approved = {
        name: tool
        for name, tool in TOOLS.items()
        if name in connection.tools and tool.usable_by(connection.user)
    }
    case_work, clinical_text, identity = _allowed(connection.registration_id, connection.client_id)
    if not (connection.case_work and case_work):
        return {name: tool for name, tool in approved.items() if not tool.case_work}
    return {
        name: tool
        for name, tool in approved.items()
        if (connection.clinical_text and clinical_text or not tool.clinical_text)
        and (connection.patient_identity and identity or not tool.patient_identity)
    }


def list_tools(connection, policy):
    return [tool.describe() for tool in _effective(connection).values()]


def _error(outcome, message):
    return Invocation({"isError": True, "content": [{"type": "text", "text": message}]}, outcome)


@sensitive_variables()
def invoke(connection, policy, name, arguments):
    tools = _effective(connection)
    if not isinstance(name, str) or name not in tools:
        raise UnknownTool()
    tool = tools[name]
    try:
        args = tool.parse(arguments)
    except InvalidArguments:
        return _error(Activity.Outcome.INVALID, "Check the look-up arguments.")
    context = Context(connection.user, tuple(tools), connection.pk)
    try:
        # A savepoint: a refused or failed look-up leaves the call's own record to commit, and
        # rolls back any access record its handler wrote.
        with transaction.atomic():
            data, sent = tool.project(tool.handler(context, args))
    except PermissionDenied:
        return _error(Activity.Outcome.DENIED, "Your account may not use this look-up.")
    except Refusal as refusal:
        return _error(Activity.Outcome.INVALID, str(refusal))
    except ValueError:
        # An answer that does not match its declaration is never sent. Refuse it, with the call's
        # record, and log only the look-up's name: the error can describe the answer.
        logger.error("assistant look-up answer refused: %s does not match its declaration", name)
        return _error(
            Activity.Outcome.DENIED, "This look-up could not answer. Tell your administrator."
        )
    return Invocation(
        {
            "content": [
                {"type": "text", "text": json.dumps(data, ensure_ascii=False, allow_nan=False)}
            ],
            "structuredContent": data,
            "isError": False,
        },
        Activity.Outcome.ALLOWED,
        row_count=len(data["items"]) if tool.many else None,
        classes=sent,
    )
