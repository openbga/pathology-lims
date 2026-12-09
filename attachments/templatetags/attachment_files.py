"""{% load attachment_files %}: the files of a record as an audience may see them.

{% record_files owner "staff" user as shown %}   shown.files and shown.supervisor
{{ attachment.size|file_size }}                  "350 KB"
"""

from django import template

from attachments.limits import human_size

register = template.Library()


def _supervisor(user):
    if not hasattr(user, "_vr_attachment_supervisor"):
        from attachments.services import may_withdraw

        user._vr_attachment_supervisor = bool(user.is_authenticated) and may_withdraw(user)
    return user._vr_attachment_supervisor


@register.simple_tag
def record_files(owner, audience, user):
    """{"files": [...], "supervisor": bool} for `owner`, a record the page has already decided
    the reader may open. The portal never gets a withdrawn file, nor the supervisor flag."""
    from attachments.selectors import files_of

    files = list(files_of(owner))
    if audience == "portal":
        return {"files": [item for item in files if item.withdrawn_at is None], "supervisor": False}
    return {"files": files, "supervisor": _supervisor(user)}


@register.filter
def file_size(size):
    return human_size(int(size or 0))
