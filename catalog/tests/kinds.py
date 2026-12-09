"""The six reference list kinds, described once so the same tests run over each."""

from dataclasses import dataclass, field

from catalog import services
from catalog.models import CaseType, Fixative, Priority, Procedure, SexValue, Stain


@dataclass(frozen=True)
class K:
    key: str  # fixture key and test id
    model: type
    create: object
    update: object
    id_kw: str
    route: str  # URL name prefix
    extra: dict = field(default_factory=dict)  # the create arguments besides code and name

    @property
    def object_type(self):
        return self.model._meta.label_lower

    @property
    def action(self):
        return self.model._meta.model_name

    def make(self, actor, code="NEWONE", name="New record", reason="Added", **extra):
        args = {**self.extra, **extra}
        return self.create(actor=actor, code=code, name=name, reason=reason, **args)

    def change(self, actor, obj, reason="Corrected", revision=None, **data):
        return self.update(
            actor=actor,
            **{self.id_kw: obj.pk},
            expected_revision=obj.revision if revision is None else revision,
            reason=reason,
            **data,
        )


CASE_TYPE = K(
    "case_type",
    CaseType,
    services.create_case_type,
    services.update_case_type,
    "case_type_id",
    "catalog:case-type",
    {"kind": "surgical", "prefix": "Q"},
)
PROCEDURE = K(
    "procedure",
    Procedure,
    services.create_procedure,
    services.update_procedure,
    "procedure_id",
    "catalog:procedure",
)
FIXATIVE = K(
    "fixative",
    Fixative,
    services.create_fixative,
    services.update_fixative,
    "fixative_id",
    "catalog:fixative",
)
PRIORITY = K(
    "priority",
    Priority,
    services.create_priority,
    services.update_priority,
    "priority_id",
    "catalog:priority",
)
SEX_VALUE = K(
    "sex_value",
    SexValue,
    services.create_sex_value,
    services.update_sex_value,
    "sex_value_id",
    "catalog:sex-value",
)
STAIN = K(
    "stain",
    Stain,
    services.create_stain,
    services.update_stain,
    "stain_id",
    "catalog:stain",
    {"kind": "special"},
)
ALL = (CASE_TYPE, PROCEDURE, FIXATIVE, PRIORITY, SEX_VALUE, STAIN)
IDS = [kind.key for kind in ALL]
