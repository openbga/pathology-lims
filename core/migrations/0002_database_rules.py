"""The database rules the frame relies on, beside the tables of 0001.

History tables refuse UPDATE and DELETE whatever code path asks: the change history (audit
events), uploaded logos, access records and sign-offs share one trigger function, which feature
apps attach their own history tables to. reset_demo empties them with TRUNCATE, which row
triggers do not see.

The shared cache table (CACHES in config/settings.py), where the sign-in limits count failed
attempts for every server process: the same table Django's createcachetable makes, created here
so that `migrate` alone prepares a deployment. It holds no model: nothing reads it but the cache,
and reset_demo leaves it alone (its counts expire within minutes).
"""

from django.db import migrations

CACHE_TABLE = "pathology_lims_cache"

HISTORY = """
CREATE FUNCTION prevent_record_mutation() RETURNS trigger AS $$
BEGIN
  RAISE EXCEPTION 'Historical records cannot be updated or deleted';
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER audit_immutable BEFORE UPDATE OR DELETE ON core_auditevent
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
CREATE TRIGGER lab_logo_immutable BEFORE UPDATE OR DELETE ON core_lablogo
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
CREATE TRIGGER access_record_immutable BEFORE UPDATE OR DELETE ON core_accessrecord
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
CREATE TRIGGER sign_off_immutable BEFORE UPDATE OR DELETE ON core_signoff
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
"""
HISTORY_REVERSE = """
DROP TRIGGER sign_off_immutable ON core_signoff;
DROP TRIGGER access_record_immutable ON core_accessrecord;
DROP TRIGGER lab_logo_immutable ON core_lablogo;
DROP TRIGGER audit_immutable ON core_auditevent;
DROP FUNCTION prevent_record_mutation();
"""


class Migration(migrations.Migration):
    dependencies = [("core", "0001_initial")]

    operations = [
        migrations.RunSQL(HISTORY, HISTORY_REVERSE),
        migrations.RunSQL(
            sql=[
                f'CREATE TABLE IF NOT EXISTS "{CACHE_TABLE}" ('
                '"cache_key" varchar(255) NOT NULL PRIMARY KEY, '
                '"value" text NOT NULL, '
                '"expires" timestamp with time zone NOT NULL)',
                f'CREATE INDEX IF NOT EXISTS "{CACHE_TABLE}_expires" ON "{CACHE_TABLE}" ("expires")',
            ],
            reverse_sql=[f'DROP TABLE IF EXISTS "{CACHE_TABLE}"'],
        ),
    ]
