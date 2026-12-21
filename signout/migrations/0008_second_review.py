"""Second review before sign-out: requests, the parts and draft revisions they name, replies and
closures.

Every row is kept as written: an update or a delete is refused whatever path makes it
(prevent_record_mutation, core 0002). A request names parts and draft revisions of its own case; its
reviewer replies, not before the request and not once it is closed; and a request is resolved only
after its reply, here as in signout.second_review. Unapplying this migration
while any request is recorded is refused.
"""

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

TABLES = (
    "signout_secondreview",
    "signout_secondreviewpart",
    "signout_secondreviewrevision",
    "signout_secondreviewreply",
    "signout_secondreviewclosure",
)

CREATE = (
    "".join(
        f"""
CREATE TRIGGER {table}_kept BEFORE UPDATE OR DELETE ON {table}
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();"""
        for table in TABLES
    )
    + """
CREATE FUNCTION signout_second_review_own_case() RETURNS trigger AS $$
DECLARE
    named bigint;
BEGIN
    IF TG_TABLE_NAME = 'signout_secondreviewpart' THEN
        named := (SELECT case_id FROM cases_part WHERE id = NEW.part_id);
    ELSE
        named := (SELECT case_id FROM signout_diagnosisrevision WHERE id = NEW.revision_id);
    END IF;
    IF named IS DISTINCT FROM (SELECT case_id FROM signout_secondreview WHERE id = NEW.review_id)
    THEN
        RAISE EXCEPTION 'A second review names parts and draft revisions of its own case.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER signout_second_review_part_own_case BEFORE INSERT ON signout_secondreviewpart
FOR EACH ROW EXECUTE FUNCTION signout_second_review_own_case();
CREATE TRIGGER signout_second_review_revision_own_case
BEFORE INSERT ON signout_secondreviewrevision
FOR EACH ROW EXECUTE FUNCTION signout_second_review_own_case();

CREATE FUNCTION signout_second_review_reply_open() RETURNS trigger AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM signout_secondreview
        WHERE id = NEW.review_id AND reviewer_id = NEW.replied_by_id
            AND requested_at <= NEW.replied_at
    ) THEN
        RAISE EXCEPTION 'The reviewer asked replies, not before the request.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF EXISTS (SELECT 1 FROM signout_secondreviewclosure WHERE review_id = NEW.review_id) THEN
        RAISE EXCEPTION 'A closed second review takes no reply.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER signout_second_review_reply_open BEFORE INSERT ON signout_secondreviewreply
FOR EACH ROW EXECUTE FUNCTION signout_second_review_reply_open();

CREATE FUNCTION signout_second_review_resolved_after_reply() RETURNS trigger AS $$
BEGIN
    IF NEW.outcome = 'resolved'
        AND NOT EXISTS (SELECT 1 FROM signout_secondreviewreply WHERE review_id = NEW.review_id)
    THEN
        RAISE EXCEPTION 'A second review is resolved only after its reply.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER signout_second_review_resolved_after_reply
BEFORE INSERT ON signout_secondreviewclosure
FOR EACH ROW EXECUTE FUNCTION signout_second_review_resolved_after_reply();
"""
)

DROP = (
    "".join(f"DROP TRIGGER {table}_kept ON {table};" for table in TABLES)
    + """
DROP TRIGGER signout_second_review_part_own_case ON signout_secondreviewpart;
DROP TRIGGER signout_second_review_revision_own_case ON signout_secondreviewrevision;
DROP FUNCTION signout_second_review_own_case();
DROP TRIGGER signout_second_review_reply_open ON signout_secondreviewreply;
DROP FUNCTION signout_second_review_reply_open();
DROP TRIGGER signout_second_review_resolved_after_reply ON signout_secondreviewclosure;
DROP FUNCTION signout_second_review_resolved_after_reply();
"""
)

REVERSE_GUARD = """
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM signout_secondreview) THEN
        RAISE EXCEPTION 'Refusing to unapply signout.0008: second reviews are recorded.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("cases", "0006_consultation_parts"),
        ("signout", "0007_marker_results"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="SecondReview",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("sequence", models.PositiveIntegerField(editable=False)),
                ("requested_at", models.DateTimeField(editable=False)),
                (
                    "question",
                    models.TextField(
                        help_text="Kept as written and shown in the draft's history. Do not repeat the patient's name or identifiers here.",
                        max_length=4000,
                    ),
                ),
                (
                    "case",
                    models.ForeignKey(
                        editable=False,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="second_reviews",
                        to="cases.case",
                    ),
                ),
                (
                    "requested_by",
                    models.ForeignKey(
                        editable=False,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "reviewer",
                    models.ForeignKey(
                        editable=False,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "ordering": ["case", "sequence"],
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="SecondReviewClosure",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                (
                    "outcome",
                    models.CharField(
                        choices=[("resolved", "Resolved"), ("withdrawn", "Withdrawn")],
                        max_length=10,
                    ),
                ),
                (
                    "note",
                    models.TextField(
                        help_text="Kept as written and shown in the draft's history. Do not repeat the patient's name or identifiers here.",
                        max_length=2000,
                    ),
                ),
                ("closed_at", models.DateTimeField(editable=False)),
                (
                    "closed_by",
                    models.ForeignKey(
                        editable=False,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "review",
                    models.OneToOneField(
                        editable=False,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="closure",
                        to="signout.secondreview",
                    ),
                ),
            ],
            options={
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="SecondReviewPart",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                (
                    "part",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cases.part",
                    ),
                ),
                (
                    "review",
                    models.ForeignKey(
                        editable=False,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="parts",
                        to="signout.secondreview",
                    ),
                ),
            ],
            options={
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="SecondReviewReply",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("replied_at", models.DateTimeField(editable=False)),
                (
                    "text",
                    models.TextField(
                        help_text="Kept as written and shown in the draft's history. Do not repeat the patient's name or identifiers here.",
                        max_length=4000,
                    ),
                ),
                (
                    "replied_by",
                    models.ForeignKey(
                        editable=False,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "review",
                    models.OneToOneField(
                        editable=False,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="reply",
                        to="signout.secondreview",
                    ),
                ),
            ],
            options={
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="SecondReviewRevision",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                (
                    "stage",
                    models.CharField(
                        choices=[("asked", "Asked about"), ("replied", "Replied on")], max_length=8
                    ),
                ),
                (
                    "review",
                    models.ForeignKey(
                        editable=False,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="revisions",
                        to="signout.secondreview",
                    ),
                ),
                (
                    "revision",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="signout.diagnosisrevision",
                    ),
                ),
            ],
            options={
                "default_permissions": (),
            },
        ),
        migrations.AddIndex(
            model_name="secondreview",
            index=models.Index(fields=["reviewer", "case"], name="second_review_by_reviewer"),
        ),
        migrations.AddConstraint(
            model_name="secondreview",
            constraint=models.UniqueConstraint(
                fields=("case", "sequence"), name="second_review_sequence"
            ),
        ),
        migrations.AddConstraint(
            model_name="secondreview",
            constraint=models.CheckConstraint(
                condition=models.Q(("sequence__gte", 1)), name="second_review_sequence_1"
            ),
        ),
        migrations.AddConstraint(
            model_name="secondreview",
            constraint=models.CheckConstraint(
                condition=models.Q(("question__regex", "\\S")), name="second_review_asks"
            ),
        ),
        migrations.AddConstraint(
            model_name="secondreview",
            constraint=models.CheckConstraint(
                condition=models.Q(("reviewer", models.F("requested_by")), _negated=True),
                name="second_review_another_person",
            ),
        ),
        migrations.AddConstraint(
            model_name="secondreviewclosure",
            constraint=models.CheckConstraint(
                condition=models.Q(("outcome__in", ["resolved", "withdrawn"])),
                name="second_review_outcome",
            ),
        ),
        migrations.AddConstraint(
            model_name="secondreviewclosure",
            constraint=models.CheckConstraint(
                condition=models.Q(("note__regex", "\\S")), name="second_review_closes"
            ),
        ),
        migrations.AddConstraint(
            model_name="secondreviewpart",
            constraint=models.UniqueConstraint(
                fields=("review", "part"), name="second_review_part_once"
            ),
        ),
        migrations.AddConstraint(
            model_name="secondreviewreply",
            constraint=models.CheckConstraint(
                condition=models.Q(("text__regex", "\\S")), name="second_review_replies"
            ),
        ),
        migrations.AddConstraint(
            model_name="secondreviewrevision",
            constraint=models.UniqueConstraint(
                fields=("review", "stage", "revision"), name="second_review_revision_once"
            ),
        ),
        migrations.AddConstraint(
            model_name="secondreviewrevision",
            constraint=models.CheckConstraint(
                condition=models.Q(("stage__in", ["asked", "replied"])),
                name="second_review_revision_stage",
            ),
        ),
        migrations.RunSQL(CREATE, DROP),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
