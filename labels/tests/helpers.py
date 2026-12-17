from decimal import Decimal

from django.test import RequestFactory

from labels.models import Barcode, LabelKind
from labels.selectors import label_options
from labels.services import save_layout


def configure(actor, kind=LabelKind.CONTAINER, **changes):
    settings = dict(
        expected_revision=0,
        width_mm=Decimal("57.25"),
        height_mm=Decimal("32.50"),
        barcode=Barcode.QR,
        include_name=False,
        reason="New stock received.",
    )
    return save_layout(actor=actor, kind=kind, **(settings | changes))


def request_of(user):
    request = RequestFactory().post("/")
    request.user = user
    request.session = {}
    return request


def selected(user, case, kind=LabelKind.CONTAINER, *, all_items=False):
    options = label_options(user, case.pk, kind)
    rows = options.items if all_items else options.items[:1]
    return dict(
        request=request_of(user),
        case_id=case.pk,
        kind=kind,
        expected_revision=options.layout.revision,
        tokens=[row.token for row in rows],
    )
