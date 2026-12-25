"""Builders for the import tests. Synthetic data only."""

import csv
import hashlib
import io

from core.models import AuditEvent
from dataimport import importing
from dataimport.kinds import BY_SLUG


def as_file(*rows, delimiter=","):
    """A File of these rows; the first holds the column names."""
    out = io.StringIO()
    csv.writer(out, delimiter=delimiter).writerows(rows)
    return written(out.getvalue())


def written(text):
    return importing.File(text, hashlib.sha256(text.encode()).hexdigest())


def preview(slug, actor, *rows):
    return importing.preview(BY_SLUG[slug], actor=actor, file=as_file(*rows))


def run(slug, actor, *rows, reason="Corrected list"):
    """Preview and import; the imported plan."""
    file = as_file(*rows)
    seen = importing.preview(BY_SLUG[slug], actor=actor, file=file)
    assert not seen.failed, [(row.line, row.errors) for row in seen.failed]
    return importing.import_file(
        BY_SLUG[slug], actor=actor, file=file, outcome=seen.outcome, reason=reason
    )


def errors(plan):
    return {row.line: row.errors for row in plan.failed}


def exported(slug):
    """The exported file's rows as dicts, as a spreadsheet would read them."""
    text = importing.export_file(BY_SLUG[slug]).decode("utf-8-sig")
    return list(csv.DictReader(io.StringIO(text)))


def events(action=None):
    found = AuditEvent.objects.order_by("occurred_at")
    return list(found.filter(action=action) if action else found)
