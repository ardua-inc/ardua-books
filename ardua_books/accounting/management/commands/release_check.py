"""
Read-only post-deploy check: what is running, and do the invariants the
recent releases promised hold against live data?

    python manage.py release_check

On books it is run as (the exact string Jim's Claude Code allow rule and the
infrastructure SERVICES.md Verify line both name; keep them in step):

    ssh -o BatchMode=yes jramsey@books.ardua.lan \\
        'cd /opt/ardua_books && docker compose exec -T web python manage.py release_check'

It prints the running version and commit, then one line per check:

  migrations       every migration on disk is applied (the deploy runs
                   migrate; a deploy that died early would leave some out)
  offset accounts  no form that picks an offset account offers a bank or
                   card GL account, or an inactive one (3.3.10, 3.3.12)
  invoice number   the number the next invoice would get is unused and in
                   the scheme of the latest numbered invoice (3.3.13)

and exits 1 if any check fails, 0 otherwise. Nothing is written: it runs
in read_only_transaction(), so on PostgreSQL the database itself would
refuse a write. It takes no arguments, so that one exact command line is
all a permission rule has to allow.
"""

import re

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.db.migrations.executor import MigrationExecutor

from accounting.management.readonly import read_only_transaction


def check_migrations():
    """(ok, detail): every migration on disk is recorded as applied."""
    executor = MigrationExecutor(connection)
    plan = executor.migration_plan(executor.loader.graph.leaf_nodes())
    if not plan:
        return True, "all applied"
    names = ", ".join(f"{m.app_label}.{m.name}" for m, _ in plan[:5])
    more = f" (+{len(plan) - 5} more)" if len(plan) > 5 else ""
    return False, f"{len(plan)} unapplied: {names}{more}"


def offset_account_forms():
    """{form name: queryset of the accounts its offset field offers}. Every
    form whose offset account must exclude bank and card accounts."""
    from accounting.forms import (
        BulkRecategorizeForm,
        CSVImportForm,
        RecategorizeForm,
        UnmatchForm,
    )

    return {
        "CSVImportForm": CSVImportForm().fields["offset_account"].queryset,
        "RecategorizeForm": RecategorizeForm().fields["offset_account"].queryset,
        "BulkRecategorizeForm": BulkRecategorizeForm.base_fields["offset_account"].queryset,
        "UnmatchForm": UnmatchForm().fields["offset_account"].queryset,
    }


def check_offset_accounts():
    """(ok, detail): no offset field offers a bank/card or inactive account."""
    from accounting.models import BankAccount

    bank_gl = set(BankAccount.objects.values_list("account_id", flat=True))
    problems, offered = [], None
    for name, qs in offset_account_forms().items():
        codes = dict(qs.values_list("id", "code"))
        bad = sorted(codes[i] for i in codes.keys() & bank_gl)
        inactive = sorted(qs.filter(is_active=False).values_list("code", flat=True))
        if bad:
            problems.append(f"{name} offers bank/card {', '.join(bad)}")
        if inactive:
            problems.append(f"{name} offers inactive {', '.join(inactive)}")
        if name == "CSVImportForm":
            offered = len(codes)
    if problems:
        return False, "; ".join(problems)
    return True, f"{offered} offered for CSV import; {len(bank_gl)} bank/card account(s) excluded from every form"


def check_invoice_number():
    """(ok, detail): the next invoice number is unused and follows the scheme
    of the latest numbered invoice. Computed, never reserved."""
    from billing.models import PLAIN_INVOICE_NUMBER, YEAR_INVOICE_NUMBER, Invoice

    upcoming = Invoice.next_invoice_number()
    latest = (
        Invoice.objects.filter(invoice_number__regex=f"{PLAIN_INVOICE_NUMBER}|{YEAR_INVOICE_NUMBER}")
        .order_by("-pk")
        .values_list("invoice_number", flat=True)
        .first()
    )
    count = Invoice.objects.count()

    if Invoice.objects.filter(invoice_number=upcoming).exists():
        return False, f"next would be {upcoming}, which is already taken"
    if latest is None:
        return True, f"next {upcoming} ({count} invoice(s), none numbered yet)"

    def scheme(number):
        return "year-based" if re.fullmatch(YEAR_INVOICE_NUMBER, number) else "plain"

    def digits(number):
        return number.rsplit("-", 1)[-1]

    if scheme(upcoming) != scheme(latest):
        return False, f"next would be {upcoming} ({scheme(upcoming)}), but latest is {latest} ({scheme(latest)})"
    if scheme(upcoming) == "plain" and len(digits(upcoming)) < len(digits(latest)):
        return False, f"next would be {upcoming}, losing the zero-padding of latest {latest}"
    return True, f"next {upcoming}; latest {latest} ({scheme(latest)}); {count} invoice(s)"


def _first_line(exc):
    """'Type: message', cut to the message's first line (Postgres errors
    carry a multi-line LINE/caret excerpt after it)."""
    lines = str(exc).strip().splitlines()
    return f"{type(exc).__name__}: {lines[0]}" if lines else type(exc).__name__


def check_locked_period():
    """The closed period's balances equal the fingerprint taken when it was locked."""
    from accounting.models import PeriodLock
    from accounting.period_lock import differences, fingerprint, period_balances

    lock = PeriodLock.objects.order_by("-id").first()
    if lock is None or lock.closed_through is None:
        return True, "books not locked"
    now = period_balances(lock.closed_through)
    if fingerprint(now) == lock.fingerprint:
        return True, f"closed through {lock.closed_through}, unchanged since {lock.created_at:%Y-%m-%d}"
    diffs = differences(lock.balances, now)
    return False, f"closed through {lock.closed_through} but changed: " + "; ".join(diffs[:5]) + (
        f" (+{len(diffs) - 5} more)" if len(diffs) > 5 else "")


CHECKS = [
    ("migrations", check_migrations),
    ("offset accounts", check_offset_accounts),
    ("invoice number", check_invoice_number),
    ("locked period", check_locked_period),
]


class Command(BaseCommand):
    help = "Read-only: print the running version and check the release invariants (exit 1 on failure)"

    def handle(self, *args, **options):
        out = self.stdout.write
        out(f"Ardua Books {settings.VERSION}")
        out(f"commit    {settings.APP_VERSION} {settings.APP_COMMIT_DATE}".rstrip())
        out(f"database  {connection.vendor}")

        failed = []
        with read_only_transaction():
            for name, check in CHECKS:
                try:
                    # Own savepoint: a database error in one check must not
                    # abort the transaction under the checks after it.
                    with transaction.atomic():
                        ok, detail = check()
                except Exception as exc:  # one broken check must not hide the others
                    ok, detail = False, f"error: {_first_line(exc)}"
                out(f"{'OK  ' if ok else 'FAIL'}  {name:<16} {detail}")
                if not ok:
                    failed.append(name)

        if failed:
            raise CommandError(f"{len(failed)} check(s) failed: {', '.join(failed)}")
        out("All checks passed.")
