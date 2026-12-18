"""What an approved connection may ask. In this part: one thing, whom the assistant acts for.

Only assistants.authorization.authorize_call supplies a connection here. It holds the account, the
policy and the connection until the answer and its history are ready together. Later parts add
case look-ups, each a setting the laboratory switches on and a choice the person approves; a
connection keeps the tools it was approved for and never gains another.
"""

import json
from dataclasses import dataclass

from django.views.decorators.debug import sensitive_variables

from accounts.roles import ROLE_LABELS, ROLES
from jobs.outbox import lab_name

from .models import Activity

WHOAMI = "whoami"
WHOAMI_TITLE = "See whose account this is"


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


IDENTITY = {
    "name": WHOAMI,
    "title": WHOAMI_TITLE,
    "description": "Read the account holder's name and roles, the laboratory's name and the "
    "kinds of look-up this connection may use.",
    "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    "outputSchema": {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "roles": {"type": "array", "items": {"type": "string"}},
            "laboratory": {"type": "string"},
            "lookups": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["name", "roles", "laboratory", "lookups"],
        "additionalProperties": False,
    },
    "annotations": {"readOnlyHint": True, "idempotentHint": True, "openWorldHint": False},
}
TOOLS = {WHOAMI: IDENTITY}


def offer(user, policy, client):
    """The tools the approval page offers this eligible account. Every connection gets whoami."""
    return Offer((WHOAMI,), (WHOAMI_TITLE,))


def _effective(connection):
    if connection.ended_at:
        return {}
    return {name: tool for name, tool in TOOLS.items() if name in connection.tools}


def list_tools(connection, policy):
    return list(_effective(connection).values())


def _whoami(connection):
    user = connection.user
    groups = set(user.groups.values_list("name", flat=True))
    return {
        "name": user.get_full_name() or user.get_username(),
        # Roles the account holds itself, as the policy decides who may connect.
        "roles": [ROLE_LABELS[role] for role in ROLES if role in groups],
        "laboratory": lab_name(),
        # Case look-ups arrive in a later part; none is offered yet.
        "lookups": [],
    }


@sensitive_variables()
def invoke(connection, policy, name, arguments):
    tools = _effective(connection)
    if not isinstance(name, str) or name not in tools:
        raise UnknownTool()
    if arguments not in ({}, None):
        return Invocation(
            {"isError": True, "content": [{"type": "text", "text": "Send no arguments."}]},
            Activity.Outcome.INVALID,
        )
    data = _whoami(connection)
    return Invocation(
        {
            "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}],
            "structuredContent": data,
            "isError": False,
        },
        Activity.Outcome.ALLOWED,
    )
