"""The database rules of loans and the blocks and slides sent out on them.

A loan is never deleted. What was requested, by whom and when never changes; the loan's details
(borrower, written authorization, return date) and its cancellation are each written once. A loan
item is never deleted; what was sent, on which loan, by whom and when never change, and its return
is written once. archive.loans refuses these changes earlier; the database refuses them whatever
path makes the change. reset_demo and the test runner's flush empty the tables with TRUNCATE,
which fires no trigger.
"""

from django.db import migrations

CREATE = """
CREATE TRIGGER archive_loan_is_kept
    BEFORE DELETE ON archive_loan
    FOR EACH ROW EXECUTE FUNCTION archive_record_is_kept('loan');
CREATE TRIGGER archive_loanitem_is_kept
    BEFORE DELETE ON archive_loanitem
    FOR EACH ROW EXECUTE FUNCTION archive_record_is_kept('loan item');

CREATE FUNCTION archive_loan_is_fixed() RETURNS trigger AS $$
BEGIN
    IF NEW.id IS DISTINCT FROM OLD.id
        OR NEW.case_id IS DISTINCT FROM OLD.case_id
        OR NEW.requester IS DISTINCT FROM OLD.requester
        OR NEW.purpose IS DISTINCT FROM OLD.purpose
        OR NEW.needed_by IS DISTINCT FROM OLD.needed_by
        OR NEW.requested_by_id IS DISTINCT FROM OLD.requested_by_id
        OR NEW.requested_at IS DISTINCT FROM OLD.requested_at
        OR (OLD.authorized_at IS NOT NULL AND (
            NEW.borrower IS DISTINCT FROM OLD.borrower
            OR NEW.authorization IS DISTINCT FROM OLD.authorization
            OR NEW.due_on IS DISTINCT FROM OLD.due_on
            OR NEW.authorized_by_id IS DISTINCT FROM OLD.authorized_by_id
            OR NEW.authorized_at IS DISTINCT FROM OLD.authorized_at))
        OR (OLD.cancelled_at IS NOT NULL AND (
            NEW.cancelled_by_id IS DISTINCT FROM OLD.cancelled_by_id
            OR NEW.cancelled_at IS DISTINCT FROM OLD.cancelled_at
            OR NEW.cancel_reason IS DISTINCT FROM OLD.cancel_reason
            OR NEW.authorized_at IS DISTINCT FROM OLD.authorized_at)) THEN
        RAISE EXCEPTION 'A loan keeps its request, and its details and cancellation are written once.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER archive_loan_is_fixed
    BEFORE UPDATE ON archive_loan
    FOR EACH ROW EXECUTE FUNCTION archive_loan_is_fixed();

CREATE FUNCTION archive_loanitem_is_fixed() RETURNS trigger AS $$
BEGIN
    IF OLD.returned_at IS NOT NULL
        OR NEW.id IS DISTINCT FROM OLD.id
        OR NEW.loan_id IS DISTINCT FROM OLD.loan_id
        OR NEW.block_id IS DISTINCT FROM OLD.block_id
        OR NEW.slide_id IS DISTINCT FROM OLD.slide_id
        OR NEW.sent_by_id IS DISTINCT FROM OLD.sent_by_id
        OR NEW.sent_at IS DISTINCT FROM OLD.sent_at THEN
        RAISE EXCEPTION 'A loan item keeps what was sent, and its return is written once.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER archive_loanitem_is_fixed
    BEFORE UPDATE ON archive_loanitem
    FOR EACH ROW EXECUTE FUNCTION archive_loanitem_is_fixed();
"""
DROP = """
DROP TRIGGER IF EXISTS archive_loanitem_is_fixed ON archive_loanitem;
DROP FUNCTION IF EXISTS archive_loanitem_is_fixed();
DROP TRIGGER IF EXISTS archive_loan_is_fixed ON archive_loan;
DROP FUNCTION IF EXISTS archive_loan_is_fixed();
DROP TRIGGER IF EXISTS archive_loanitem_is_kept ON archive_loanitem;
DROP TRIGGER IF EXISTS archive_loan_is_kept ON archive_loan;
"""


class Migration(migrations.Migration):
    dependencies = [("archive", "0003_loans")]

    operations = [migrations.RunSQL(CREATE, DROP)]
