from django.conf import settings
from django.contrib import admin
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect, resolve_url
from django.urls import include, path
from django.views.decorators.cache import never_cache

from accounts import compromised, enrolment, session_views, single_sign_on_views
from core import (
    announcement_views,
    lab_profile_views,
    lookups,
    preferences,
    quality_views,
    reveal_confirmation_views,
    security_settings_views,
    views,
)


@never_cache
def admin_login(request, extra_context=None):
    """Send admin sign-in to the application's sign-in page.

    Django's own admin login accepts a password alone, so it would skip the sign-in rate limits
    and an enrolled second factor. It is never called: anonymous visitors go to the normal
    sign-in, and a signed-in account either may use the admin or is refused.
    """
    if not request.user.is_authenticated:
        target = request.GET.get("next") or resolve_url("admin:index")
        return redirect_to_login(target, resolve_url(settings.LOGIN_URL))
    if request.user.is_active and request.user.is_staff:
        return redirect("admin:index")
    raise PermissionDenied


admin.site.login = admin_login

urlpatterns = [
    # The assistant protocol, OAuth and discovery addresses, and the assistant access pages.
    path("", include("assistants.urls")),
    path("", views.dashboard, name="dashboard"),
    path("quality-indicators/", quality_views.indicators, name="quality-indicators"),
    path(
        "quality-indicators/<str:month>/turnaround/",
        quality_views.turnaround,
        name="quality-turnaround",
    ),
    path(
        "quality-indicators/<str:month>/<str:metric>/<str:cohort>/",
        quality_views.records,
        name="quality-records",
    ),
    path("cases/delayed/<str:stage>/", quality_views.delayed_cases, name="cases-delayed"),
    path("health/", views.health, name="health"),
    path("whats-new/", views.whats_new, name="whats-new"),
    path("account/session/", session_views.session_status, name="account-session"),
    path(
        "account/session/continue/",
        session_views.session_continue,
        name="account-session-continue",
    ),
    path("account/session/keep/", session_views.keep_typing, name="account-session-keep"),
    path("account/second-factor/", enrolment.enrolment_page, name="account-second-factor"),
    path("account/new-password/", compromised.new_password_page, name="account-new-password"),
    path("account/sessions/", session_views.sessions_page, name="account-sessions"),
    path("account/sign-ins/", session_views.sign_in_history_page, name="account-sign-ins"),
    # Single sign-on (accounts.single_sign_on): routes matched only while it is configured.
    single_sign_on_views.configured_path(
        "account/single-sign-on/",
        single_sign_on_views.single_sign_on_page,
        name="account-single-sign-on",
    ),
    single_sign_on_views.configured_path(
        "accounts/single-sign-on/",
        single_sign_on_views.sign_in_start,
        name="account-sso-start",
    ),
    single_sign_on_views.configured_path(
        "accounts/single-sign-on/callback/",
        single_sign_on_views.callback,
        name="account-sso-callback",
    ),
    path(
        "account/confirm-reveal/",
        reveal_confirmation_views.confirm_before_reveal,
        name="account-confirm-reveal",
    ),
    path(
        "account/sessions/others/sign-out/",
        session_views.sign_out_other_sessions,
        name="account-sessions-sign-out-others",
    ),
    path(
        "account/sessions/<uuid:session_id>/sign-out/",
        session_views.sign_out_session,
        name="account-session-sign-out",
    ),
    path("lab/record-retention/", views.record_retention, name="record-retention"),
    path("lab/announcements/", announcement_views.announcement_list, name="announcement-list"),
    path(
        "lab/announcements/new/",
        announcement_views.announcement_edit,
        name="announcement-create",
    ),
    path(
        "lab/announcements/<int:pk>/",
        announcement_views.announcement_edit,
        name="announcement-edit",
    ),
    path(
        "lab/announcements/<int:pk>/withdraw/",
        announcement_views.announcement_withdraw,
        name="announcement-withdraw",
    ),
    path("lab/scheduled-jobs/", include("jobs.urls")),
    path("lab/profile/", lab_profile_views.lab_profile, name="lab-profile"),
    path("lab/profile/edit/", lab_profile_views.lab_profile_edit, name="lab-profile-edit"),
    path("lab/profile/logo/", lab_profile_views.lab_logo_edit, name="lab-logo-edit"),
    path("lab/profile/logo/remove/", lab_profile_views.lab_logo_remove, name="lab-logo-remove"),
    path(
        "lab/profile/fixative-limit/",
        lab_profile_views.lab_fixative_limit_edit,
        name="lab-fixative-limit-edit",
    ),
    path(
        "lab/profile/oral-authorization-limit/",
        lab_profile_views.lab_oral_limit_edit,
        name="lab-oral-limit-edit",
    ),
    path(
        "lab/profile/case-delay/",
        lab_profile_views.lab_case_delay_edit,
        name="lab-case-delay-edit",
    ),
    path(
        "lab/profile/intraoperative-report-limit/",
        lab_profile_views.lab_intraoperative_limit_edit,
        name="lab-intraoperative-limit-edit",
    ),
    path(
        "lab/profile/portal-order-limit/",
        lab_profile_views.lab_portal_order_limit_edit,
        name="lab-portal-order-limit-edit",
    ),
    path(
        "lab/profile/unopened-report-limit/",
        lab_profile_views.lab_unopened_report_limit_edit,
        name="lab-unopened-report-limit-edit",
    ),
    path(
        "lab/profile/send-out-report-limit/",
        lab_profile_views.lab_send_out_report_limit_edit,
        name="lab-send-out-report-limit-edit",
    ),
    path("lab/profile/call-log/", lab_profile_views.lab_call_log_edit, name="lab-call-log-edit"),
    path(
        "lab/profile/logo/<str:sha256>/",
        lab_profile_views.lab_logo_image,
        name="lab-logo-image",
    ),
    path(
        "lab/profile/certificates/new/",
        lab_profile_views.lab_certificate_edit,
        name="lab-certificate-create",
    ),
    path(
        "lab/profile/certificates/<int:pk>/",
        lab_profile_views.lab_certificate_edit,
        name="lab-certificate-edit",
    ),
    path(
        "lab/profile/certificates/<int:pk>/remove/",
        lab_profile_views.lab_certificate_remove,
        name="lab-certificate-remove",
    ),
    path(
        "lab/contacts/<slug:kind>/",
        lab_profile_views.lab_contact_edit,
        name="lab-contact-edit",
    ),
    path(
        "lab/security/",
        security_settings_views.security_settings_page,
        name="security-settings",
    ),
    path(
        "lab/security/second-factor/",
        security_settings_views.second_factor_edit,
        name="second-factor-edit",
    ),
    path(
        "lab/security/reveal-confirmation/",
        security_settings_views.reveal_confirmation_edit,
        name="reveal-confirmation-edit",
    ),
    path(
        "lab/security/sessions/<slug:audience>/",
        security_settings_views.session_limits_edit,
        name="session-limits-edit",
    ),
    path("ready/", views.ready, name="ready"),
    path("lookups/<slug:name>/", lookups.lookup, name="lookup"),
    path("preferences/", preferences.preference, name="preference"),
    # allauth's pages that change the person's sign-in factors, at its paths and names, with the
    # audit event and the email notice in the change's transaction (accounts.mfa_views).
    path("accounts/2fa/", include("accounts.mfa_urls")),
    path("accounts/", include("allauth.urls")),
    path("admin/", admin.site.urls),
    path("clients/", include("clients.urls")),
    path("clinicians/", include("clients.clinician_urls")),
    path("patients/", include("patients.urls")),
    path("cases/", include("requisitions.urls")),
    path("cases/<int:pk>/outside-material-returns/", include("consultations.return_urls")),
    path("cases/<int:pk>/intraoperative/", include("intraoperative.urls")),
    path("cases/", include("cases.urls")),
    path("histology/", include("histology.urls")),
    path("cytology/", include("cytology.urls")),
    path("processing/", include("processing.urls")),
    path("stain-runs/", include("stain_runs.urls")),
    path("scan/", include("stations.urls")),
    path("custody/", include("custody.urls")),
    path("retention/", include("retention.urls")),
    path("billing/", include("billing.urls")),
    path("portal-orders/", include("portal_orders.urls")),
    path("outages/", include("outages.urls")),
    path("external-systems/", include("external_systems.urls")),
    path("outbound/", include("outbound.urls")),
    path("reportable/", include("reportable.urls")),
    path("import-export/", include("dataimport.urls")),
    path("clinical/", include("clinical.urls")),
    path("archive/", include("archive.urls")),
    path("referrals/", include("referrals.urls")),
    path("labels/", include("labels.urls")),
    path("review/", include("signout.urls")),
    path("further-work/", include("further_work.urls")),
    path("emergency-access/", include("emergency.urls")),
    path("access-review/", include("access_review.urls")),
    path("reports/", include("reports.urls")),
    path("portal/", include("clients.portal_urls")),
    path("attachments/", include("attachments.urls")),
    path("reference-data/", include("catalog.urls")),
    path("text-snippets/", include("snippets.urls")),
    path("code-systems/", include("codes.urls")),
    path("coding/", include("codes.coding_urls")),
]
