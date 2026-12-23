from django.urls import path, re_path

from portal_orders import portal_views as portal_order_views
from reports.urls import VERSION

from . import portal, portal_case_views

app_name = "portal"
urlpatterns = [
    path("", portal.home, name="home"),
    path("report-notices/", portal.report_notices, name="report-notices"),
    path("cases/", portal_case_views.cases, name="cases"),
    path("cases/<int:pk>/", portal_case_views.case, name="case"),
    path("orders/", portal_order_views.orders, name="orders"),
    path("orders/new/", portal_order_views.order_new, name="order-new"),
    path("orders/<str:number>/", portal_order_views.order, name="order"),
    path(
        "orders/<str:number>/requisition/",
        portal_order_views.requisition,
        name="order-requisition",
    ),
    re_path(rf"^reports/{VERSION}/pdf/$", portal_case_views.download, name="download"),
]
