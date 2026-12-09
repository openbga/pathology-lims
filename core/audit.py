import json

from django.core.serializers.json import DjangoJSONEncoder
from django.db import connection
from django.forms.models import model_to_dict
from django.views.decorators.debug import sensitive_variables

from .models import AuditEvent
from .patient_information import withhold


@sensitive_variables()
def record_event(*, actor, action, obj, before=None, after=None, reason=""):
    """Record one change of `obj` in the change transaction. The values of `obj`'s fields that hold
    patient information are never recorded (core.patient_information.withhold): the details say
    that they changed, not what they held."""
    if not connection.in_atomic_block:
        raise RuntimeError("Audit events must share the domain transaction.")
    return AuditEvent.objects.create(
        actor=actor,
        action=action,
        object_type=obj._meta.label_lower,
        object_id=str(obj.pk),
        before=withhold(obj, before or {}),
        after=withhold(obj, after or {}),
        reason=reason,
    )


@sensitive_variables()
def snapshot(obj):
    """Serializable field snapshot, patient-information values withheld; never call this on
    credentials/account models."""
    return withhold(obj, json.loads(json.dumps(model_to_dict(obj), cls=DjangoJSONEncoder)))
