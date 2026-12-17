"""Exercise real amendment steps on synthetic reports."""

from reports import amendments
from reports.models import AmendmentCategory, AmendmentRevision
from reports.tests.conftest import PASSWORD, signed_in


def category_for_test():
    return AmendmentCategory.objects.get_or_create(
        code="EXAMPLE", defaults={"name": "Example report detail"}
    )[0]


def saved(
    user,
    case,
    target,
    *,
    category=None,
    reason="Correct the printed site.",
    values=(("site:A", "Updated site"),),
):
    category = category or category_for_test()
    chosen = dict(
        actor=user,
        case_id=case.pk,
        target_id=target.pk,
        category_id=category.pk,
        category_revision=category.revision,
        reason=reason,
    )
    with signed_in(user):
        amendments.open_amendment(**chosen)
        edit = amendments.amendment_editor(user, case.pk, target.pk)
        return amendments.save_amendment(
            **chosen, expected_revision=edit.revision, source_id=edit.source_id, values=values
        )


def amendment(
    user,
    case,
    target,
    *,
    category=None,
    reason="Correct the printed site.",
    values=(("site:A", "Updated site"),),
    password=PASSWORD,
    otp=None,
    seen=None,
    request_user=None,
):
    if seen is None:
        revision = saved(user, case, target, category=category, reason=reason, values=values)
    else:
        revision = (
            AmendmentRevision.objects.filter(draft__target_id=target.pk, draft__opened_by=user)
            .order_by("-revision")
            .first()
        )
    with signed_in(request_user or user):
        if seen is None:
            seen = amendments.preview_amendment(
                user, case.pk, target.pk, expected_revision=revision.revision
            ).seen
        return amendments.sign_amendment(
            actor=user,
            case_id=case.pk,
            target_id=target.pk,
            expected_revision=revision.revision,
            password=password,
            otp=otp,
            seen=seen,
        )
