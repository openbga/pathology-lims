"""The route of an already scoped case, fixed when its number was issued."""

from django.core.exceptions import ValidationError

from .models import Workflow


def has_workflow(case_id):
    return Workflow.objects.filter(case_id=case_id).exists()


def require_workflow(case_id):
    if not has_workflow(case_id):
        raise ValidationError(
            "This case does not use the non-gynecologic cytology workflow.", code="workflow"
        )
