"""The email notice that emergency access was started (jobs.outbox, topic TOPIC).

Told. When a use starts, in its transaction, one notice for each active staff account with an
email address that belongs to a role the laboratory chose (EmergencySettings.notify_roles: the
role groups themselves, so choosing Laboratory supervisor does not tell the Administrator role
unless it is chosen too), the person who used it and the scheduled jobs' account excepted. Sent
wherever the deployment sends email, whatever the person chose for other notices: it is how the
laboratory learns at once that the usual grant was set aside.

Worded at each sending attempt (`prepare`) from this allow-list only: the case number (marked when
it is a demonstration record), when the use started and when its time limit ends (UTC), the
laboratory's name, and a link through sign-in to the use's page for a reviewer (the Administrator
role) or to the case's page for anyone else. Never the patient, an identifier, the clinician, the
person who used it, the reason or what they wrote. Checked again then, from rows held until the
notice is sent: the recipient still an active staff account with an address that holds a role the
laboratory tells now. A row someone is changing leaves the notice for a later attempt.
"""

from datetime import UTC

from django.urls import reverse

TOPIC = "emergency.started"  # jobs.registry.NOTICE_TOPICS
EVENT = "emergency_access_started"


def told(use, row):
    """The accounts told of `use` under the settings `row`, by id order."""
    from accounts.models import User
    from jobs.actor import system_account_id

    roles = [role for role in (row.notify_roles or [])]
    if not roles:
        return []
    excluded = {use.user_id, system_account_id()}
    return list(
        User.objects.filter(is_active=True, client_id__isnull=True, groups__name__in=roles)
        .exclude(email="")
        .exclude(pk__in=[pk for pk in excluded if pk is not None])
        .distinct()
        .order_by("pk")
    )


def record_notices(use, case_number, row):
    """Record the notices of `use` in the start's transaction; their first attempt follows the
    commit. `case_number` is the case's number; nothing else of the case goes into a notice."""
    from jobs import outbox

    notices = [
        outbox.record(
            recipient=account,
            topic=TOPIC,
            object_id=use.pk,
            reference=case_number,
            events=[EVENT],
            data={"use": use.pk},
        )
        for account in told(use, row)
    ]
    outbox.send_after_commit([notice.pk for notice in notices])
    return notices


def _when(moment):
    return f"{moment.astimezone(UTC):%Y-%m-%d %H:%M} UTC"


def _hold_recipient(recipient_id):
    """Hold, until the attempt's transaction ends, the rows the decision about the recipient rests
    on, without waiting: its account row, then its role memberships (read in the same statement
    that holds them). Returns (account, role group names), or (None, set())."""
    from accounts.models import User
    from jobs.locks import hold_group_names, share_lock

    share_lock(User, [recipient_id], nowait=True)
    account = (
        User.objects.filter(pk=recipient_id, is_active=True, client_id__isnull=True)
        .exclude(email="")
        .first()
    )
    if account is None:
        return None, set()
    return account, set(hold_group_names(account.pk, nowait=True, mode="key share"))


def prepare(notice):
    """At each sending attempt (jobs.outbox): None when the notice no longer applies, otherwise
    the notice worded from the allow-list above."""
    from accounts.roles import ROLES, expand_roles
    from accounts.sessions import sign_in_url
    from jobs.locks import share_lock
    from jobs.outbox import Prepared, base_url, lab_name

    from .models import EmergencySettings, EmergencyUse
    from .services import REVIEW_ROLES

    use = (
        EmergencyUse.objects.select_related("case")
        .only("pk", "user_id", "started_at", "ends_at", "case__number", "case__is_demonstration")
        .filter(pk=notice.object_id)
        .first()
    )
    if use is None or notice.recipient_id == use.user_id:
        return None
    share_lock(EmergencySettings, [1], nowait=True)
    row = EmergencySettings.objects.filter(pk=1).first()
    told_roles = set(row.notify_roles or []) if row is not None else set()
    recipient, groups = _hold_recipient(notice.recipient_id)
    if recipient is None or not groups.intersection(ROLES) or not groups.intersection(told_roles):
        return None
    if expand_roles(groups).intersection(REVIEW_ROLES):
        path = reverse("emergency:use", args=[use.pk])
    else:
        path = reverse("cases:detail", args=[use.case_id])
    number = use.case.number + (" (demonstration record)" if use.case.is_demonstration else "")
    laboratory = lab_name()
    subject = f"{laboratory}: emergency access was used on case {number}"
    body = (
        f"A member of staff started emergency access to the patient information on case {number} "
        f"at {_when(use.started_at)}. It ends by {_when(use.ends_at)} at the latest.\n\n"
        "Each use is recorded and waits for review by someone other than the person who used it. "
        "This notice names the case only.\n\n"
        f"Open it after signing in: {base_url()}{sign_in_url(path)}\n\n"
        f"{laboratory}\n"
    )
    return Prepared(to=recipient.email, subject=subject, body=body, event=EVENT)
