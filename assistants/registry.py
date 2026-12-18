"""What an approved connection may ask: whom the assistant acts for, and the laboratory's set-up.

Only assistants.authorization.authorize_call supplies a connection here. It holds the account, the
policy and the connection until the answer and its history are ready together. Every look-up is a
declaration (assistants.schema): its wording, its input and the class of every field it returns.
A connection keeps the tools it was approved for and never gains another. Case work arrives in a
later part, as a setting the laboratory switches on for one assistant at a time.
"""

import json
import logging
from dataclasses import dataclass

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.views.decorators.debug import sensitive_variables

from accounts.roles import ROLE_LABELS, ROLES
from jobs.outbox import lab_name

from . import setup_lookups
from .models import Activity, Disclosure
from .schema import Context, Field, InvalidArguments, Result, Tool

WHOAMI = "whoami"
logger = logging.getLogger(__name__)


class UnknownTool(Exception):
    """An unknown tool and one this connection may not use have the same protocol answer."""


@dataclass(frozen=True)
class Offer:
    """What the approval page offers: the tools, and the sentence describing each."""

    tools: tuple[str, ...]
    descriptions: tuple[str, ...]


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
TOOLS = {tool.name: tool for tool in (IDENTITY, *setup_lookups.TOOLS)}


def offer(user, policy, client):
    """The tools the approval page offers an eligible staff account: whoami and the set-up
    look-ups, which carry no patient information."""
    tools = tuple(TOOLS.values())
    return Offer(tuple(tool.name for tool in tools), tuple(tool.title for tool in tools))


def catalog():
    """Every look-up with the fields it returns, for the Assistant access page, from the same
    declarations that build the answers."""
    return [
        {
            "name": tool.name,
            "title": tool.title,
            "description": tool.description,
            "fields": tool.fields_listed(),
        }
        for tool in TOOLS.values()
    ]


def _effective(connection):
    if connection.ended_at:
        return {}
    return {name: tool for name, tool in TOOLS.items() if name in connection.tools}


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
    context = Context(connection.user, tuple(tools))
    try:
        # A savepoint: a refused or failed look-up leaves the call's own record to commit.
        with transaction.atomic():
            data, sent = tool.project(tool.handler(context, args))
    except PermissionDenied:
        return _error(Activity.Outcome.DENIED, "Your account may not use this look-up.")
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
