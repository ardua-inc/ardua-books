"""
Shared by the read-only management commands (audit_import_duplicates,
check_expense_entries, release_check, and repair_ledger_postings' dry run).
"""

from contextlib import contextmanager

from django.db import connection, transaction


@contextmanager
def read_only_transaction():
    """
    Run the block in a transaction that cannot write. On PostgreSQL it is
    a READ ONLY transaction, so the database refuses any write (and the
    command works under the books_readonly login). It is always rolled back
    as well, which also covers SQLite, where READ ONLY does not exist.
    """
    with transaction.atomic():
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION READ ONLY")
        try:
            yield
        finally:
            transaction.set_rollback(True)
