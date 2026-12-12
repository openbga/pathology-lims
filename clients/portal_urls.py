from django.urls import path, re_path

from reports.urls import VERSION

from . import portal, portal_case_views

app_name = "portal"
urlpatterns = [
    path("", portal.home, name="home"),
    path("report-notices/", portal.report_notices, name="report-notices"),
    path("cases/", portal_case_views.cases, name="cases"),
    path("cases/<int:pk>/", portal_case_views.case, name="case"),
    re_path(rf"^reports/{VERSION}/pdf/$", portal_case_views.download, name="download"),
]
