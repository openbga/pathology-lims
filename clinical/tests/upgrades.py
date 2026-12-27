"""Run today's code on a schema from before clinical tests had orders and results."""

from contextlib import contextmanager
from dataclasses import replace
from unittest.mock import patch

from django.db import connection
from django.db.models import Q

from cases import status as case_status
from clinical import status
from clinical.models import ClinicalOrder
from histology import status as histology_status
from reports import clinical_release


@contextmanager
def before_clinical_results():
    """Case statuses and sign-out read the tables of orders and results, which this schema may
    lack. No case has any yet, so none is ready by its results and no report gives one."""
    table = ClinicalOrder._meta.db_table
    assert table not in connection.introspection.table_names() or not ClinicalOrder.objects.exists()
    ready = histology_status.READY_FOR_REVIEW
    with (
        patch.object(status, "ready_for_review", return_value=Q(pk__in=[])),
        patch.multiple(
            clinical_release,
            specimen_types=lambda case_id: [],
            work=lambda case_id: 0,
            recorded_at=lambda case_id: None,
        ),
    ):
        # The stages keep the conditions they were registered with.
        stages = [
            replace(stage, reached=histology_status.ready_for_review())
            if stage.code == ready
            else stage
            for stage in case_status.STAGES
        ]
        with patch.object(case_status, "STAGES", stages):
            yield
