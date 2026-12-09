"""SQL the clinician migrations share to refuse unapplying them over recorded clinicians.

The check first locks the clinician, identifier, organization link and scheme tables ACCESS
EXCLUSIVE, so a transaction that writes to them has committed before the count is taken, and none
can write until the migration's transaction ends: what the check counted is what the migration
acts on. Waiting for those locks, a reverse migration can be chosen by PostgreSQL as a deadlock
victim; that abort is an accepted result: it rolls back having dropped nothing, and running the
migration again counts what is there and refuses.
"""

TABLES = (
    "clients_clinician",
    "clients_clinicianidentifier",
    "clients_clinicianaffiliation",
    "clients_identifierscheme",
)
OBJECT_TYPES = (
    "clients.clinician",
    "clients.clinicianidentifier",
    "clients.clinicianaffiliation",
    "clients.identifierscheme",
)


def keep_recorded_clinicians(migration):
    """A migration's last operation's reverse (so it runs first when the migration is unapplied):
    refuse while any clinician, identifier, organization link, scheme or audit event of one
    exists. Unapplying would drop a table or the rules that guard it, and the events would attach
    to the records saved under the same ids once it is applied again. Empty tables pass."""
    counts = " + ".join(f"(SELECT count(*) FROM {table})" for table in TABLES)
    types = ", ".join(f"'{name}'" for name in OBJECT_TYPES)
    return f"""
DO $$
DECLARE
    records bigint;
    events bigint;
BEGIN
    LOCK TABLE {", ".join(TABLES)} IN ACCESS EXCLUSIVE MODE;
    records := {counts};
    events := (SELECT count(*) FROM core_auditevent WHERE object_type IN ({types}));
    IF records + events > 0 THEN
        RAISE EXCEPTION
            'Refusing to unapply clients.{migration}: % clinicians, identifiers, organization '
            'links or identifier schemes and % audit events of them are recorded. Run '
            'manage.py migrate to keep them.', records, events
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""
