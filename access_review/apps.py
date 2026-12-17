from django.apps import AppConfig


class AccessReviewConfig(AppConfig):
    name = "access_review"
    verbose_name = "Access review"

    def ready(self):
        from core.lookups import Lookup, register

        register(Lookup("review-person", _people, ("username",), ("username", "pk")))
        register(Lookup("review-patient", _patients, ("number",), ("number", "pk")))


def _people(request):
    from accounts.models import User

    from .permissions import require_reviewer

    require_reviewer(request.user)
    return User.objects.only("username")


def _patients(request):
    from patients.models import Patient

    from .permissions import require_reviewer

    require_reviewer(request.user)
    return Patient.objects.only("number")
