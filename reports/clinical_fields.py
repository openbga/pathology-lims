"""Correct a result of a signed clinical case in an amendment.

The people who record results correct one on the case, with a reason, and a second person reviews it
(clinical.results, clinical.reviews): that goes on after the report is signed. The report keeps the
result as signed until a pathologist amends it. An amendment offers each test whose latest result is
reviewed and says something other than the report being corrected. Its author chooses the result,
never types one: the saved value is the result's id. The amended report gives the new lines, and
adds to the test's `corrections` those they replace, with the version that corrected them. Earlier
corrections of the test stay in that list.

A result corrected again leaves the choice unavailable until that correction is reviewed, and it has
to be chosen anew. Every such change takes the case row first, as saving and signing an amendment
do. Migration 0029 rebuilds the same test from the same rows and refuses any other.
"""

from dataclasses import dataclass

from django.core.exceptions import ValidationError
from django.db.models import (
    BooleanField,
    Count,
    Exists,
    F,
    Func,
    JSONField,
    Max,
    OuterRef,
    Subquery,
    Value,
)
from django.db.models.fields.json import KeyTransform
from django.db.models.functions import Cast, JSONObject
from django.views.decorators.debug import sensitive_variables

from cases.models import Case
from clinical.models import ClinicalResult, ClinicalResultReview

from . import clinical_release
from .models import ReportVersion, VersionKind

PREFIX = "clinical:"
# The latest of these gives a case's results as last signed. An addendum repeats them.
CORRECTED = (VersionKind.ORIGINAL, VersionKind.AMENDMENT)
RESULT_CHANGED = (
    "Choose the corrected result shown, or select Leave unchanged. A result corrected again needs "
    "a review first."
)


def chosen(values):
    return {key: value for key, value in values.items() if key.startswith(PREFIX)}


@dataclass(frozen=True, repr=False)
class Correction:
    """A test whose latest result is not the one in the report. `result` is None, and there are no
    `fields`, while that result waits for its review."""

    key: str
    label: str
    result: ClinicalResult | None
    fields: list
    # The lines of the report being corrected.
    signed: list

    @property
    def choices(self):
        if self.result is None:
            return ()
        return ((str(self.result.pk), f"Use the corrected result (result {self.result.sequence})"),)


@sensitive_variables()
def _tests(section):
    for specimen in section["specimens"]:
        letter = specimen["designator"]
        for test in specimen["tests"]:
            yield (
                f"{PREFIX}{letter}:{test['code']}",
                f"Result of {test['name']} (specimen {letter})",
                (letter, test["code"]),
                test,
            )


@sensitive_variables()
def _changed(case_id, section):
    """(key, label, order id, latest lines, signed lines) of each test whose latest result is not
    the one in this signed section. The latest lines are None until that result is reviewed."""
    latest = clinical_release.latest_results(case_id)
    return [
        (key, label, *latest[test_key], test["fields"])
        for key, label, test_key, test in _tests(section)
        if test_key in latest and latest[test_key][1] != test["fields"]
    ]


@sensitive_variables()
def corrections(source):
    """The Correction of each test of this signed document whose latest result differs, in the
    document's order. Empty for the report of any other case."""
    if "clinical" not in source:
        return ()
    case_id = Case.objects.values_list("pk", flat=True).get(number=source["case"]["number"])
    changed = _changed(case_id, source["clinical"])
    results = {
        result.order_id: result
        for result in ClinicalResult.objects.filter(
            order__in=[order for _key, _label, order, fields, _signed in changed if fields]
        )
        .select_related("recorded_by", "review__reviewed_by")
        .order_by("sequence")
    }
    return tuple(
        Correction(key, label, results.get(order), fields or [], signed)
        for key, label, order, fields, signed in changed
    )


def reviewed_at(values):
    """When the latest of the results these saved values choose was reviewed, or None."""
    results = [int(value) for value in chosen(values).values()]
    return ClinicalResultReview.objects.filter(result__in=results).aggregate(at=Max("reviewed_at"))[
        "at"
    ]


@sensitive_variables()
def apply(corrected, remaining, proposed, changes):
    """Put each chosen result in the corrected copy, with the lines it replaces."""
    selected = chosen(remaining)
    if not selected or "clinical" not in corrected:
        return
    offered = {correction.key: correction for correction in corrections(corrected)}
    for key, label, _test_key, test in _tests(corrected["clinical"]):
        if key not in selected:
            continue
        value = remaining.pop(key)
        correction = offered.get(key)
        if correction is None or value not in dict(correction.choices):
            raise ValidationError({key: RESULT_CHANGED})
        test["corrections"] = [*test.get("corrections", []), {"replaced": correction.signed}]
        test["fields"] = correction.fields
        proposed[key] = value
        changes.append(label)


@sensitive_variables()
def attribute(section, number):
    """Name the version being signed on each correction it makes. Earlier ones keep theirs."""

    def named(test):
        if "corrections" not in test:
            return test
        return {
            **test,
            "corrections": [{"corrected_in": number, **row} for row in test["corrections"]],
        }

    return {
        **section,
        "specimens": [
            {
                **specimen,
                "tests": [named(test) for test in specimen["tests"]],
            }
            for specimen in section["specimens"]
        ],
    }


@sensitive_variables()
def unreported(case_id):
    """The ids of the orders whose latest result is not the one in the case's latest corrected
    report: it waits for a review or for an amendment. Reads only the report's results."""
    section = (
        ReportVersion.objects.filter(report__case_id=case_id, kind__in=CORRECTED)
        .order_by("-sequence")
        .annotate(section=KeyTransform("clinical", Cast("content", JSONField())))
        .values_list("section", flat=True)
        .first()
    )
    if section is None:
        return set()
    return {order for _key, _label, order, _fields, _signed in _changed(case_id, section)}


def _differs():
    """On a review: the reviewed result does not say what the outer signed document gives for its
    test. Not true for a test the document does not give. The database compares the lines, built by
    the function that checks an amendment (0028), so no result is read into the application."""
    signed = Func(
        Cast(OuterRef("content"), JSONField()),
        Value(
            "$.clinical.specimens[*] ? (@.designator == $letter)"
            ".tests[*] ? (@.code == $code).fields"
        ),
        JSONObject(
            letter=F("result__order__part__designator"),
            code=F("result__order__test_version__data__test__code"),
        ),
        function="jsonb_path_query_first",
        output_field=JSONField(),
    )
    latest = Func(
        F("result__order_id"), function="reports_clinical_fields", output_field=JSONField()
    )
    return Func(
        signed,
        latest,
        template="(%(expressions)s)",
        arg_joiner=" <> ",
        output_field=BooleanField(),
    )


def awaiting_amendment(versions):
    """Those of these versions that are the latest original or amended report of their case and give
    a result since corrected and reviewed. `waiting` counts such tests, and `since` is the earliest
    review among them. A test corrected again counts once its latest result is reviewed."""
    corrected = ClinicalResult.objects.filter(sequence__gt=1, review__isnull=False)
    later_result = ClinicalResult.objects.filter(
        order=OuterRef("result__order"), sequence__gt=OuterRef("result__sequence")
    )
    waiting = (
        ClinicalResultReview.objects.filter(
            result__order__part__case_id=OuterRef("report__case_id"),
            result__order__cancelled_at__isnull=True,
            result__sequence__gt=1,
        )
        .exclude(Exists(later_result))
        .filter(_differs())
        .order_by("reviewed_at")
    )
    later_report = ReportVersion.objects.filter(
        report=OuterRef("report"), kind__in=CORRECTED, sequence__gt=OuterRef("sequence")
    )
    return (
        versions.filter(
            kind__in=CORRECTED, report__case_id__in=corrected.values("order__part__case_id")
        )
        .exclude(Exists(later_report))
        .annotate(
            since=Subquery(waiting.values("reviewed_at")[:1]),
            waiting=Subquery(
                waiting.order_by()
                .values("result__order__part__case_id")
                .annotate(tests=Count("pk"))
                .values("tests")
            ),
        )
        .filter(since__isnull=False)
    )
