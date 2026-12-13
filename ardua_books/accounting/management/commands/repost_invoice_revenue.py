"""
Re-post invoices so their revenue is split by line type (3.3.18).

Before 3.3.18 an invoice credited its whole total to 4000 Consulting Revenue,
hosting charges and rebilled expenses included. This command brings posted
invoices issued on or after --since in line with today's posting rules (see
accounting.services.posting): consulting time to the client's revenue
account, hosting to 4500, rebilled expenses to 4900.

    python manage.py repost_invoice_revenue --since 2026-01-01           # dry run
    python manage.py repost_invoice_revenue --since 2026-01-01 --apply   # make the changes

Dry run by default: prints each invoice's entry now and after, and the change
in each account's balance, and writes nothing. On PostgreSQL the dry run runs
in a READ ONLY transaction, so it works under the books_readonly login.

No entry is edited. Each invoice gets a reversal of its current posting and a
new posting, both dated on the original posting date, so nothing moves
between periods. Only revenue accounts change: the command refuses to apply
if Accounts Receivable or total revenue would move, and --apply runs in one
transaction that is rolled back if the balances afterwards differ from the
dry run's prediction. Invoices already posted by line type are skipped, so a
second run does nothing.
"""

from collections import defaultdict
from datetime import date
from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Sum

from accounting import gl_codes
from accounting.management.readonly import read_only_transaction
from accounting.models import AccountType, ChartOfAccount, JournalLine
from accounting.services.posting import (
    current_posting_entry,
    invoice_posting_lines,
    repost_invoice,
    repost_needed,
)
from billing.models import Invoice


def balances():
    """Debits minus credits per account code, over the whole ledger."""
    rows = JournalLine.objects.values("account__code").annotate(d=Sum("debit"), c=Sum("credit"))
    return {r["account__code"]: (r["d"] or Decimal("0")) - (r["c"] or Decimal("0")) for r in rows}


def net_by_code(lines):
    net = defaultdict(Decimal)
    for account, debit, credit in lines:
        net[account.code] += Decimal(debit) - Decimal(credit)
    return net


class Command(BaseCommand):
    help = "Re-post invoices issued since a date so revenue is split by line type (dry run unless --apply)."

    def add_arguments(self, parser):
        parser.add_argument("--since", required=True, type=date.fromisoformat,
                            help="First issue date to include (YYYY-MM-DD).")
        parser.add_argument("--apply", action="store_true", help="Make the changes.")

    def handle(self, *args, since, apply, **options):
        with (transaction.atomic() if apply else read_only_transaction()):
            self._run(since, apply)

    def _run(self, since, apply):
        out = self.stdout.write
        invoices = list(
            Invoice.objects.filter(issue_date__gte=since)
            .select_related("client", "client__revenue_account")
            .order_by("issue_date", "id")
        )
        todo = [inv for inv in invoices if repost_needed(inv)]

        out(("APPLYING" if apply else "DRY RUN: nothing will be changed")
            + f". {len(invoices)} invoice(s) issued since {since}; {len(todo)} to re-post.")
        out("")

        delta = defaultdict(Decimal)
        for inv in todo:
            entry = current_posting_entry(inv)
            now = net_by_code([(l.account, l.debit, l.credit) for l in entry.lines.all()])
            new = net_by_code(invoice_posting_lines(inv))
            out(self.style.MIGRATE_HEADING(
                f"Invoice {inv.invoice_number} ({inv.client.name}, issued {inv.issue_date}, "
                f"total {inv.total}), entry {entry.id} dated {entry.posted_at.date()}"
            ))
            for code in sorted(set(now) | set(new)):
                change = new[code] - now[code]
                delta[code] += change
                out(f"  {code}: {self._cr(now[code]):>12} -> {self._cr(new[code]):>12}")
            out("")

        income = set(
            ChartOfAccount.objects.filter(type=AccountType.INCOME).values_list("code", flat=True)
        )
        out(self.style.MIGRATE_HEADING("Change in balances (credit shown positive for income)"))
        for code in sorted(c for c in delta if delta[c] != 0):
            out(f"  {code}: {self._cr(delta[code]):>12}")
        out("")

        problems = []
        if delta.get(gl_codes.ACCOUNTS_RECEIVABLE, Decimal("0")) != 0:
            problems.append("Accounts Receivable would change.")
        if sum((delta[c] for c in delta if c in income), Decimal("0")) != 0:
            problems.append("Total revenue would change.")
        non_income = [c for c in delta if delta[c] != 0 and c not in income]
        if non_income:
            problems.append(f"Accounts other than revenue would change: {', '.join(sorted(non_income))}.")
        for p in problems:
            out(self.style.ERROR(f"  ! {p}"))

        if not apply:
            out("Dry run: nothing was changed. Back up the database, then re-run with --apply.")
            return
        if problems:
            raise CommandError("Refusing to apply.")

        before = balances()
        for inv in todo:
            repost_invoice(inv)
        after = balances()

        for code in set(before) | set(after) | set(delta):
            expected = before.get(code, Decimal("0")) + delta.get(code, Decimal("0"))
            if after.get(code, Decimal("0")) != expected:
                raise CommandError(
                    f"Account {code} ended at {after.get(code)} but {expected} was predicted; rolled back."
                )
        out(self.style.SUCCESS(f"Re-posted {len(todo)} invoice(s)."))

    @staticmethod
    def _cr(amount):
        """Show a balance as a credit (income) amount: credits positive."""
        return f"{-amount:,.2f}"
