"""The clinician a portal account may submit orders for, and the rule that a move of the account to
another organization takes that right away with the rest of its access (0002)."""

import django.db.models.deletion
from django.db import migrations, models

FUNCTION = """
CREATE OR REPLACE FUNCTION clients_account_kind_is_permanent() RETURNS trigger AS $$
BEGIN
    IF (OLD.client_id IS NULL) <> (NEW.client_id IS NULL) THEN
        RAISE EXCEPTION 'An account stays a laboratory account or a client portal account for life.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF OLD.client_id IS DISTINCT FROM NEW.client_id THEN
        DELETE FROM clients_portalaccess_sites
            WHERE portalaccess_id IN (SELECT id FROM clients_portalaccess WHERE user_id = NEW.id);
        UPDATE clients_portalaccess
            SET contact_id = NULL,
                whole_organization = FALSE,
                ends_at = NULL,%s
                client_id = NEW.client_id,
                revision = revision + 1
            WHERE user_id = NEW.id;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""
CREATE = (
    FUNCTION
    % """
                ordering_clinician_id = NULL,"""
)
RESTORE = FUNCTION % ""


class Migration(migrations.Migration):
    dependencies = [("clients", "0006_report_notices")]

    operations = [
        migrations.AddField(
            model_name="portalaccess",
            name="ordering_clinician",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="clients.clinician",
                verbose_name="orders for",
            ),
        ),
        migrations.RunSQL(CREATE, RESTORE),
    ]
