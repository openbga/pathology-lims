"""Sign a supplement through the same preview and request as the pathologist."""

import pytest

from reports import services
from reports.tests.conftest import PASSWORD, signed_in


@pytest.fixture
def synthetic_pdf(monkeypatch):
    """Use a small, distinct payload for release tests that do not exercise printing."""

    def render(document):
        return b"%PDF-1.7\n% synthetic " + document["version"]["number"].encode() + b"\n%%EOF\n"

    monkeypatch.setattr(services, "render_pdf", render)


def addendum(
    user,
    case,
    target,
    *,
    text="Additional findings.",
    results="",
    completion_id=None,
    password=PASSWORD,
    otp=None,
    seen=None,
    request_user=None,
):
    if seen is None:
        seen = services.preview_addendum(
            user, case.pk, target.pk, text=text, results=results, completion_id=completion_id
        ).seen
    with signed_in(request_user or user):
        return services.sign_addendum(
            actor=user,
            case_id=case.pk,
            target_id=target.pk,
            text=text,
            results=results,
            completion_id=completion_id,
            password=password,
            otp=otp,
            seen=seen,
        )
