"""
Posting for expenses paid outside the business bank and card accounts.

An expense paid from a bank or card account reaches the GL when its bank
transaction is linked (BankTransactionService.link_expense). One paid any other
way -- by the owner personally, from a gift-card balance, by a family member's
card the owner reimburses -- names a funding_account instead, and is posted:

    DR the category's expense account / CR funding_account   (a purchase)
    DR funding_account / CR the category's expense account   (a refund)

An expense is funded or linked, never both, so it is posted exactly once. A
purchase paid partly by card and partly otherwise is two expenses: one linked
to the card charge, one funded.

An expense linked to a bank transaction is posted by that transaction's JE
(DR expense / CR bank for a charge), dated on the transaction and for its
amount: the bank statement is authoritative for both, and the bank's GL
account must stay equal to its register. What the expense decides is the
debit's account (its category's GL account) and the entry's description, so
editing those rebuilds the JE in place (sync_linked_entries). Its amount must
stay the mirror of the transaction's; an edit that breaks that is refused
(linked_problem), since rebuilding the JE for it would put the bank's GL
account out of step with its register. Its date is free: the JE keeps the
transaction's date.

Expense.save() calls sync_funding_entry and sync_linked_entries inside one
transaction, so the expense and its JE change together or not at all; deleting
an expense calls remove_from_ledger. The GL follows the expense on every path
(views, the mobile app, admin), and ExpenseCategory.save() does the same for
every expense of a category whose GL account changes.
"""

from decimal import Decimal

from django.contrib.contenttypes.models import ContentType
from django.utils import timezone

from accounting import gl_codes
from accounting.models import AccountType, JournalEntry
from accounting.services.banking import BankTransactionService, non_bank_accounts

# Expense fields the funding entry is built from; a save that touches none of
# them (link_expense saves payment_account only) leaves the entry alone.
FUNDING_FIELDS = {"funding_account", "category", "amount", "expense_date", "description"}

# Expense fields a linked transaction's JE depends on. expense_date is not one:
# the JE is dated on the bank transaction.
LINKED_FIELDS = {"category", "amount", "description"}


def rewrite_entry(je, posted_at, description, wanted):
    """
    Bring an existing JE to posted_at, description and wanted lines
    ((account, debit, credit) tuples), touching only what differs.
    """
    if timezone.localdate(je.posted_at) != posted_at or je.description != description:
        je.posted_at = posted_at
        je.description = description
        je.save(update_fields=["posted_at", "description"])
    current = sorted((l.account_id, l.debit, l.credit) for l in je.lines.all())
    if current != sorted((a.id, d, c) for a, d, c in wanted):
        je.lines.all().delete()
        BankTransactionService.create_lines(je, wanted)


class ExpenseLedgerService:

    @staticmethod
    def funding_accounts():
        """
        Accounts an expense may be funded from: liabilities and equity (2500
        Loan from Shareholder, 3000 Owner Equity), less bank and card accounts
        (an expense paid from one of those is linked to its transaction) and
        2200 Unapplied Payments, which only payments use.
        """
        return (
            non_bank_accounts()
            .filter(type__in=[AccountType.LIABILITY, AccountType.EQUITY])
            .exclude(code=gl_codes.UNAPPLIED_PAYMENTS)
        )

    @staticmethod
    def funding_problem(expense):
        """Why expense cannot be funded as it stands, or None."""
        if expense.funding_account_id is None:
            return None
        if expense.pk and expense.bank_transactions.exists():
            return (
                "This expense is linked to a bank transaction, which already posts it; "
                "it cannot also be funded from another account."
            )
        if not ExpenseLedgerService.funding_accounts().filter(pk=expense.funding_account_id).exists():
            return (
                f"{expense.funding_account} cannot fund an expense; choose a liability or "
                "equity account such as Loan from Shareholder."
            )
        if expense.category.account_id is None:
            return (
                f"Expense category '{expense.category.name}' has no GL account assigned; "
                "assign one before recording a funded expense."
            )
        if not expense.amount:
            return "A funded expense needs a non-zero amount."
        return None

    @staticmethod
    def funding_description(expense):
        return f"Expense (funded): {expense.description or expense.category.name}"[:255]

    @staticmethod
    def funding_entry_lines(expense):
        amt = abs(expense.amount)
        zero = Decimal("0")
        expense_account = expense.category.account
        funding = expense.funding_account
        if expense.amount > 0:
            return [(expense_account, amt, zero), (funding, zero, amt)]
        return [(funding, amt, zero), (expense_account, zero, amt)]

    @staticmethod
    def sync_funding_entry(expense, update_fields=None):
        """
        Make expense's funding JE match the expense: create it, rebuild it in
        place, or delete it once the funding account is cleared.
        """
        from billing.models import Expense

        if update_fields is not None and not FUNDING_FIELDS & set(update_fields):
            return
        if expense.funding_account_id is None and expense.funding_entry_id is None:
            return

        je = JournalEntry.objects.filter(pk=expense.funding_entry_id).first() if expense.funding_entry_id else None

        if expense.funding_account_id is None:
            if je is not None:
                je.delete()
            Expense.objects.filter(pk=expense.pk).update(funding_entry=None)
            expense.funding_entry = None
            return

        problem = ExpenseLedgerService.funding_problem(expense)
        if problem:
            raise ValueError(problem)

        description = ExpenseLedgerService.funding_description(expense)
        wanted = ExpenseLedgerService.funding_entry_lines(expense)

        if je is None:
            je = JournalEntry.objects.create(
                posted_at=expense.expense_date,
                description=description,
                source_content_type=ContentType.objects.get_for_model(Expense),
                source_object_id=expense.id,
            )
            BankTransactionService.create_lines(je, wanted)
            Expense.objects.filter(pk=expense.pk).update(funding_entry=je)
            expense.funding_entry = je
            return

        rewrite_entry(je, expense.expense_date, description, wanted)

    @staticmethod
    def linked_problem(expense):
        """
        Why expense cannot stay linked to its bank transaction(s) as it
        stands, as (field, message), or None. Unsaved and unlinked expenses
        have no problem here.
        """
        if not expense.pk:
            return None
        txns = list(expense.bank_transactions.all())
        if not txns:
            return None
        if expense.category.account_id is None:
            return (
                "category",
                f"Expense category '{expense.category.name}' has no GL account assigned; this "
                "expense is linked to a bank transaction, so its category needs one.",
            )
        bank_total = -sum((t.amount for t in txns), Decimal("0"))
        if expense.amount != bank_total:
            return (
                "amount",
                f"This expense is linked to a bank transaction of ${abs(bank_total)}, so its amount "
                f"must stay {bank_total} (the bank statement is authoritative). To change it, "
                "unmatch the transaction first.",
            )
        return None

    @staticmethod
    def sync_linked_entries(expense, update_fields=None):
        """
        Rebuild, in place, the JE of every bank transaction linked to expense
        so it matches the expense: debit (or credit, for a refund) the
        category's GL account, described from the expense. Amount and date
        come from the transaction. Raises ValueError, before writing anything,
        if the expense can no longer be linked as it stands.
        """
        if update_fields is not None and not LINKED_FIELDS & set(update_fields):
            return
        if not expense.pk:
            return
        problem = ExpenseLedgerService.linked_problem(expense)
        if problem:
            raise ValueError(problem[1])

        expense_account = expense.category.account
        description = BankTransactionService.linked_expense_description(expense)
        for txn in expense.bank_transactions.select_related("bank_account__account", "journal_entry"):
            wanted = BankTransactionService.expense_entry_lines(txn, expense_account)
            je = txn.journal_entry
            if je is None:
                # Every link posts a JE; one without is repaired, not skipped.
                BankTransactionService.create_expense_entry(txn, expense)
                continue
            BankTransactionService.check_expense_entry(je, expense)
            rewrite_entry(je, txn.date, description, wanted)
            if txn.offset_account_id != expense_account.id:
                txn.offset_account = expense_account
                txn.save(update_fields=["offset_account"])

    @staticmethod
    def remove_from_ledger(expense):
        """
        Before an expense is deleted: unmatch any bank transaction linked to
        it (the transaction returns to unmatched on Owner Equity, its import
        entry restored) and delete its funding JE. Leaves no JE behind that
        points at the deleted expense.
        """
        for txn in expense.bank_transactions.all():
            BankTransactionService.unmatch(txn)
        if expense.funding_entry_id:
            JournalEntry.objects.filter(pk=expense.funding_entry_id).delete()
