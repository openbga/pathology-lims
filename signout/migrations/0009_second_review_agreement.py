"""Whether the reviewer agreed with the draft, kept with the reply to a second review.

The column is added empty and stays empty on every reply given before this migration: replies are
never changed (signout.0008). The database accepts a reply without an answer, so the earlier
release can still save one during an upgrade, and refuses any value but the four. Unapplying is
refused once an answer is recorded.
"""

from django.db import migrations, models

REVERSE_GUARD = """
DO $$
BEGIN
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying signout.0009 requires READ COMMITTED.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    LOCK TABLE signout_secondreviewreply IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM signout_secondreviewreply WHERE agreement IS NOT NULL) THEN
        RAISE EXCEPTION 'Refusing to unapply signout.0009: second review answers are recorded.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("signout", "0008_second_review"),
    ]

    operations = [
        migrations.AddField(
            model_name="secondreviewreply",
            name="agreement",
            field=models.CharField(
                choices=[
                    ("agreement", "Agreement"),
                    ("minor", "Minor discrepancy"),
                    ("major", "Major discrepancy"),
                    ("opinion_only", "Opinion only"),
                ],
                editable=False,
                max_length=12,
                null=True,
                verbose_name="agreement with the draft",
            ),
        ),
        migrations.AddConstraint(
            model_name="secondreviewreply",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("agreement__isnull", True),
                    ("agreement__in", ["agreement", "minor", "major", "opinion_only"]),
                    _connector="OR",
                ),
                name="second_review_agreement",
            ),
        ),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
