"""
Find expenses whose journal entries are out of step with the expense.

Read-only. Built for the bug fixed in 3.3.10: editing an expense linked to a
bank transaction (its category, amount or description) left the
transaction's JE as it was, so the books drifted silently. This lists every
expense whose JE no longer says what the expense and its transaction say it
should, and changes nothing.

    python manage.py check_expense_entries

For each expense linked to a bank transaction it checks that the
transaction's JE exists and belongs to the expense; that its lines are the
ones linking would post today (DR the category's GL account / CR the bank
for a charge, the reverse for a refund, for the transaction's amount); that
it is dated on the transaction; that the expense's amount mirrors the
transaction's; and that the transaction's offset account is the category's.
For each funded expense (paid outside the business accounts) it checks the
funding JE the same way. A JE whose description alone is stale is reported
separately: it does not change any balance.

Nothing is written. On PostgreSQL the work runs in a READ ONLY transaction,
so it works under the books_readonly login against live data, and a write
would be refused by the database rather than merely not attempted.
"""

from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import connection, transaction
from django.utils import timezone

from accounting.models import BankTransaction
from accounting.services.banking import BankTransactionService
from accounting.services.expenses import ExpenseLedgerService
from billing.models import Expense


def _fmt(lines):
    """[(account, debit, credit)] -> 'DR 6100 40.00 / CR 2101 40.00'"""
    parts = []
    for account, debit, credit in lines:
        if debit:
            parts.append(f"DR {account.code if account else '?'} {debit}")
        if credit:
            parts.append(f"CR {account.code if account else '?'} {credit}")
    return " / ".join(parts) or "(no lines)"


def _key(lines):
    return sorted((a.id if a else None, d, c) for a, d, c in lines)


def _je_lines(je):
    return [(l.account, l.debit, l.credit) for l in je.lines.select_related("account").order_by("id")]


def linked_findings(txn):
    """Ways txn's JE differs from what its linked expense says. (kind, detail) pairs."""
    expense = txn.expense
    account = expense.category.account
    found = []
    if account is None:
        found.append(("ledger", f"category '{expense.category.name}' has no GL account"))
    je = txn.journal_entry
    if je is None:
        found.append(("ledger", "transaction has no journal entry"))
    else:
        try:
            BankTransactionService.check_expense_entry(je, expense)
        except ValueError as e:
            found.append(("ledger", str(e)))
        if account is not None:
            wanted = BankTransactionService.expense_entry_lines(txn, account)
            have = _je_lines(je)
            if _key(have) != _key(wanted):
                found.append(("ledger", f"JE #{je.id} lines {_fmt(have)}; expected {_fmt(wanted)}"))
        if timezone.localdate(je.posted_at) != txn.date:
            found.append(("ledger", f"JE #{je.id} dated {timezone.localdate(je.posted_at)}; transaction {txn.date}"))
        wanted_desc = BankTransactionService.linked_expense_description(expense)
        if je.description != wanted_desc:
            found.append(("description", f"JE #{je.id} says {je.description!r}; expected {wanted_desc!r}"))
    if account is not None and txn.offset_account_id != account.id:
        offset = txn.offset_account.code if txn.offset_account else None
        found.append(("ledger", f"transaction offset {offset}; category account {account.code}"))
    return found


def amount_findings(expense, txns):
    total = -sum((t.amount for t in txns), Decimal("0"))
    if expense.amount != total:
        return [("ledger", f"expense amount {expense.amount}; linked transaction(s) say {total}")]
    return []


def funded_findings(expense):
    found = []
    je = expense.funding_entry
    if expense.bank_transactions.exists():
        found.append(("ledger", "expense is both funded and linked to a bank transaction"))
    if je is None:
        return found + [("ledger", "funded expense has no funding journal entry")]
    if expense.category.account_id is None:
        return found + [("ledger", f"category '{expense.category.name}' has no GL account")]
    wanted = ExpenseLedgerService.funding_entry_lines(expense)
    have = _je_lines(je)
    if _key(have) != _key(wanted):
        found.append(("ledger", f"JE #{je.id} lines {_fmt(have)}; expected {_fmt(wanted)}"))
    if timezone.localdate(je.posted_at) != expense.expense_date:
        found.append(("ledger", f"JE #{je.id} dated {timezone.localdate(je.posted_at)}; expense {expense.expense_date}"))
    wanted_desc = ExpenseLedgerService.funding_description(expense)
    if je.description != wanted_desc:
        found.append(("description", f"JE #{je.id} says {je.description!r}; expected {wanted_desc!r}"))
    return found


class Command(BaseCommand):
    help = "Read-only: list expenses whose journal entries are out of step with the expense"

    def handle(self, *args, **options):
        with transaction.atomic():
            if connection.vendor == "postgresql":
                with connection.cursor() as cursor:
                    cursor.execute("SET TRANSACTION READ ONLY")
            try:
                self._check()
            finally:
                # Belt and braces on databases without READ ONLY transactions.
                transaction.set_rollback(True)

    def _check(self):
        rows = []  # (expense id, txn id or None, kind, detail)

        txns_by_expense = {}
        linked = (
            BankTransaction.objects.filter(expense__isnull=False)
            .select_related("expense__category__account", "journal_entry", "bank_account__account", "offset_account")
            .order_by("expense_id", "id")
        )
        for txn in linked:
            txns_by_expense.setdefault(txn.expense_id, (txn.expense, []))[1].append(txn)
            rows += [(txn.expense_id, txn.id, k, d) for k, d in linked_findings(txn)]
        for expense_id, (expense, txns) in txns_by_expense.items():
            rows += [(expense_id, None, k, d) for k, d in amount_findings(expense, txns)]

        funded = (
            Expense.objects.filter(funding_account__isnull=False)
            .select_related("category__account", "funding_account", "funding_entry")
            .order_by("id")
        )
        for expense in funded:
            rows += [(expense.id, None, k, d) for k, d in funded_findings(expense)]

        rows.sort(key=lambda r: (r[0], r[1] or 0))
        ledger = [r for r in rows if r[2] == "ledger"]
        cosmetic = [r for r in rows if r[2] == "description"]

        self.stdout.write(
            f"Checked {linked.count()} linked transaction(s) on {len(txns_by_expense)} expense(s), "
            f"and {funded.count()} funded expense(s)."
        )
        for title, group in (("Out of step (balances affected)", ledger), ("Stale description only", cosmetic)):
            self.stdout.write(f"\n{title}: {len(group)} finding(s) on {len({r[0] for r in group})} expense(s)")
            for expense_id, txn_id, _, detail in group:
                where = f"expense {expense_id}" + (f", txn {txn_id}" if txn_id else "")
                self.stdout.write(f"  {where}: {detail}")
        self.stdout.write("\nNothing was changed.")
