"""Only the staff workspace needs the registered dialog route patterns."""

from django.test import RequestFactory

from accounts.models import User
from core.context_processors import form_presentation
from core.form_surfaces import form_route_patterns


def test_client_account_receives_no_staff_dialog_route_patterns():
    request = RequestFactory().get("/portal/")
    request.user = User(client_id=1)

    assert not form_presentation(request)["form_route_patterns"]


def test_staff_account_keeps_all_registered_dialog_route_patterns():
    request = RequestFactory().get("/")
    request.user = User()

    patterns = form_route_patterns()
    assert patterns
    assert form_presentation(request)["form_route_patterns"] == patterns
