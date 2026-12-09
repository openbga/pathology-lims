"""The database rules of client portal accounts.

An account stays a laboratory account or a client portal account for life: the database refuses
an update of accounts_user that sets or clears client_id (clients.signals refuses it earlier, on a
save). Moving a portal account to another organization (one non-null value to another) is allowed,
and empties its portal access in the database, whatever path makes the move (a save,
queryset.update, raw SQL): no linked contact, no listed sites, not the whole organization, no last
day, and the access now belongs to the new organization. A later move back therefore revives
nothing; staff decide the access again. The audited reset is still written by clients.signals on a
save, with the state captured before the update.
"""

from django.db import migrations

CREATE = """
CREATE FUNCTION clients_account_kind_is_permanent() RETURNS trigger AS $$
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
                ends_at = NULL,
                client_id = NEW.client_id,
                revision = revision + 1
            WHERE user_id = NEW.id;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER clients_account_kind_is_permanent
    BEFORE UPDATE OF client_id ON accounts_user
    FOR EACH ROW EXECUTE FUNCTION clients_account_kind_is_permanent();
"""
DROP = """
DROP TRIGGER IF EXISTS clients_account_kind_is_permanent ON accounts_user;
DROP FUNCTION IF EXISTS clients_account_kind_is_permanent();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0002_initial"),
        ("clients", "0001_initial"),
    ]

    operations = [migrations.RunSQL(CREATE, DROP)]
