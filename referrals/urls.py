from django.urls import path

from . import directory_views as directory
from . import dispatch_views as send_outs
from . import source_selectors as sources
from . import source_views as originals
from . import waiting_list

app_name = "referrals"

urlpatterns = [
    path("laboratories/", directory.laboratory_list, name="laboratory-list"),
    path("laboratories/new/", directory.laboratory_form, name="laboratory-create"),
    path("laboratories/<int:pk>/", directory.laboratory_detail, name="laboratory-detail"),
    path("laboratories/<int:pk>/edit/", directory.laboratory_form, name="laboratory-edit"),
]

urlpatterns += [path("send-outs/", waiting_list.send_out_list, name="dispatch-list")]

SEND_OUTS = "cases/<int:case_id>/send-outs/"
RECORD = SEND_OUTS + "<int:dispatch_id>/"
urlpatterns += [
    path(SEND_OUTS + "new/", send_outs.create, name="dispatch-create"),
    path(RECORD, send_outs.detail, name="dispatch-detail"),
    path(RECORD + "correct/", send_outs.change, {"operation": "correct"}, name="dispatch-correct"),
    path(RECORD + "cancel/", send_outs.change, {"operation": "cancel"}, name="dispatch-cancel"),
    path(RECORD + "void/", send_outs.change, {"operation": "void"}, name="dispatch-void"),
    path(RECORD + "stop-waiting/", send_outs.change, {"operation": "stop"}, name="dispatch-stop"),
    path(RECORD + "items/<int:line_id>/return/", send_outs.return_item, name="dispatch-return"),
]

ORIGINALS = RECORD + "originals/"
ORIGINAL = ORIGINALS + "<int:source_id>/"
urlpatterns += [
    path(ORIGINALS, originals.history, name="source-history"),
    path(
        ORIGINALS + "receive/", originals.edit, {"operation": sources.UPLOAD}, name="source-upload"
    ),
    path(ORIGINAL + "review/", originals.edit, {"operation": sources.REVIEW}, name="source-review"),
    path(
        ORIGINAL + "withdraw/",
        originals.edit,
        {"operation": sources.WITHDRAW},
        name="source-withdraw",
    ),
    path(ORIGINAL + "reveal/", originals.reveal, name="source-reveal"),
]
