"""The requisition of an order as a PDF, to print and send with the specimens.

Drawn from the order as submitted, printed through core.pdf (vendored fonts, nothing fetched). The
laboratory's name and address are its current ones: they say where to send the specimens.
"""

import unicodedata

from django.template.loader import render_to_string
from django.views.decorators.debug import sensitive_variables

from cases.days import laboratory_zone
from core.dashboards import laboratory_time
from core.models import Lab
from core.pdf import render_document

TEMPLATE = "portal_orders/requisition.html"


@sensitive_variables()
def render_html(order):
    lab = Lab.objects.filter(pk=1).first()
    html = render_to_string(
        TEMPLATE,
        {
            "order": order,
            "lab": lab,
            "submitted": laboratory_time(order.submitted_at),
            "zone": laboratory_zone().key,
        },
    )
    return unicodedata.normalize("NFC", html)


@sensitive_variables()
def render_pdf(order):
    return render_document(render_html(order))
