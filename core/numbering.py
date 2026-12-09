"""Record numbers taken from a counter that never goes back.

A numbered record (a patient, later a case) takes its number from a counter row in the same
transaction that saves the record: `next_number` adds one to the row and returns the new value
under the row's lock, which the transaction holds until it ends. A second transaction asking the
same counter waits for the first and then reads its committed value, so two records never get the
same number; a transaction that rolls back returns its number with it, so a number is issued only
when its record commits. A committed number is never handed out again: the counter only grows
(each counter table's migration adds a trigger that refuses a decrease, a change of series or a
deletion of a counter row; TRUNCATE, which the demonstration's reset and the test runner use,
fires no row trigger).

Each app keeps its own counter table, a subclass of `Counter`, so one app's counter is never
another app's row: `class PatientNumberCounter(Counter)` in patients. The table's rows are made on
first use; `key` names a series within it ("" for a single series, "2026" for a year's).

Take the number as the last step before saving the record: the counter row is the one lock every
creation of that kind of record shares, so holding it briefly keeps them from queuing. A
transaction that takes numbers from several counters takes them in the order of their tables'
names.
"""

from django.db import connection, models


class Counter(models.Model):
    """The last number given in each series (`key`) of one kind of record."""

    key = models.CharField(max_length=40, unique=True)
    last = models.PositiveBigIntegerField(default=0)

    class Meta:
        abstract = True

    def __str__(self):
        return f"{self.key or 'default'}: {self.last}"


def next_number(counter_model, key=""):
    """The next number of series `key` in `counter_model` (a Counter subclass): 1 for a new
    series. The counter row stays locked until the caller's transaction ends."""
    if not connection.in_atomic_block:
        raise RuntimeError("A number is taken inside the transaction that saves its record.")
    quote = connection.ops.quote_name
    table = quote(counter_model._meta.db_table)
    key_column = quote(counter_model._meta.get_field("key").column)
    last_column = quote(counter_model._meta.get_field("last").column)
    with connection.cursor() as cursor:
        cursor.execute(
            f"INSERT INTO {table} ({key_column}, {last_column}) VALUES (%s, 1) "
            f"ON CONFLICT ({key_column}) DO UPDATE SET {last_column} = {table}.{last_column} + 1 "
            f"RETURNING {last_column}",
            [key],
        )
        return cursor.fetchone()[0]
