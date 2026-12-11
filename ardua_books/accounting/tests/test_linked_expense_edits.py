"""
Tests for 3.3.10: the GL follows edits to an expense linked to a bank
transaction, and a new bank transaction is never offset by a bank account.

A. Editing a linked expense. The transaction's JE is rebuilt in place when the
   category (its GL account) or description changes; an amount edit that no
   longer mirrors the transaction is refused (the bank is authoritative and
   the register must equal the GL); a date edit leaves the JE on the bank
   date; an unlinked expense posts nothing.
B. Changing an expense category's GL account rebuilds every posted expense in
   it, linked and funded.
C. check_expense_entries finds drift that predates the fix, and writes nothing.
D. BankTransactionForm / OffsetAccountFilterView offer no bank or card GL
   account (backlog: other banks' accounts were offered).

Every ledger test ends with assert_books_consistent(): each register equals
its GL account and every journal entry balances.
"""

from datetime import date
from decimal import Decimal
from io import StringIO

import pytest
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.urls import reverse

from accounting import gl_codes
from accounting.forms import BankTransactionForm
from accounting.models import AccountType, BankTransaction, JournalEntry, JournalLine
from accounting.services.banking import BankTransactionService, offset_accounts_for_amount
from accounting.tests.helpers import (
    assert_books_consistent,
    balance,
    deposit,
    entry_date,
    lines,
)
from billing.forms import ExpenseForm
from billing.models import Expense, ExpenseCategory
from conftest import ChartOfAccountFactory, ExpenseCategoryFactory

D = Decimal
TXN_DATE = date(2026, 1, 13)  # helpers.deposit's default date


@pytest.fixture
def supplies(db):
    return ExpenseCategoryFactory(name="Supplies", account=ChartOfAccountFactory(type=AccountType.EXPENSE))


@pytest.fixture
def loan(gl):
    return gl_codes.gl_account(gl_codes.SHAREHOLDER_LOAN)


def link(card, category, txn_amount, description="Office chair"):
    """A card transaction of txn_amount linked to a new expense mirroring it."""
    txn = deposit(card, txn_amount, "STORE")
    expense = Expense.objects.create(
        category=category, expense_date=date(2026, 1, 10), amount=-D(txn_amount),
        description=description, billable=False,
    )
    BankTransactionService.link_expense(txn, expense)
    txn.refresh_from_db()
    expense.refresh_from_db()
    return txn, expense


def form_data(expense, **changes):
    data = {
        "expense_date": expense.expense_date.isoformat(),
        "client": "",
        "category": expense.category_id,
        "amount": str(expense.amount),
        "description": expense.description,
        "funding_account": "",
    }
    data.update(changes)
    return data


def check_output():
    out = StringIO()
    call_command("check_expense_entries", stdout=out)
    return out.getvalue()


# --- A. editing a linked expense ---------------------------------------------------

class TestEditLinkedExpense:
    def test_category_edit_moves_the_debit_in_the_same_entry(self, card, travel, supplies):
        txn, expense = link(card, travel, "-40.00")
        je_id = txn.journal_entry_id

        expense.category = supplies
        expense.save()

        txn.refresh_from_db()
        assert txn.journal_entry_id == je_id
        assert lines(txn.journal_entry) == sorted([
            (supplies.account.code, D("40.00"), D("0")),
            (card.account.code, D("0"), D("40.00")),
        ])
        assert txn.offset_account == supplies.account
        assert balance(travel.account) == D("0")
        assert balance(supplies.account) == D("40.00")
        assert JournalEntry.objects.count() == 1
        assert_books_consistent()

    def test_category_edit_on_a_refund_moves_the_credit(self, card, travel, supplies):
        txn, expense = link(card, travel, "15.00")  # a statement credit: a negative expense
        assert expense.amount == D("-15.00")

        expense.category = supplies
        expense.save()

        txn.refresh_from_db()
        assert lines(txn.journal_entry) == sorted([
            (card.account.code, D("15.00"), D("0")),
            (supplies.account.code, D("0"), D("15.00")),
        ])
        assert balance(supplies.account) == D("-15.00")
        assert_books_consistent()

    def test_description_edit_updates_the_entry(self, card, travel):
        txn, expense = link(card, travel, "-40.00")
        expense.description = "Standing desk"
        expense.save()
        txn.journal_entry.refresh_from_db()
        assert txn.journal_entry.description == "Expense: Standing desk"

    def test_long_description_is_truncated_to_fit_the_entry(self, card, travel):
        txn, expense = link(card, travel, "-40.00", description="x" * 400)
        assert len(txn.journal_entry.description) == 255
        expense.description = "y" * 400
        expense.save()
        txn.journal_entry.refresh_from_db()
        assert txn.journal_entry.description == ("Expense: " + "y" * 400)[:255]

    def test_amount_edit_is_refused_and_nothing_changes(self, card, travel):
        txn, expense = link(card, travel, "-40.00")
        before = lines(txn.journal_entry)

        expense.amount = D("45.00")
        with pytest.raises(ValueError, match="must stay 40.00"):
            expense.save()

        expense.refresh_from_db()
        assert expense.amount == D("40.00")
        txn.refresh_from_db()
        assert lines(txn.journal_entry) == before
        assert_books_consistent()

    def test_amount_and_category_edit_together_is_refused_atomically(self, card, travel, supplies):
        txn, expense = link(card, travel, "-40.00")
        expense.category = supplies
        expense.amount = D("41.00")
        with pytest.raises(ValueError):
            expense.save()
        expense.refresh_from_db()
        assert expense.category == travel
        assert balance(travel.account) == D("40.00")
        assert_books_consistent()

    def test_amount_edit_shows_a_form_error(self, card, travel):
        _, expense = link(card, travel, "-40.00")
        form = ExpenseForm(data=form_data(expense, amount="45.00"), instance=expense)
        assert not form.is_valid()
        assert "unmatch the transaction first" in str(form.errors["amount"])

    def test_unchanged_amount_passes_the_form(self, card, travel, supplies):
        _, expense = link(card, travel, "-40.00")
        form = ExpenseForm(data=form_data(expense, category=supplies.pk), instance=expense)
        assert form.is_valid(), form.errors

    def test_date_edit_keeps_the_entry_on_the_bank_date(self, card, travel):
        txn, expense = link(card, travel, "-40.00")
        before = lines(txn.journal_entry)

        expense.expense_date = date(2026, 1, 2)  # the receipt date, say
        expense.save()

        txn.refresh_from_db()
        assert entry_date(txn.journal_entry) == TXN_DATE
        assert lines(txn.journal_entry) == before
        assert_books_consistent()

    def test_category_without_gl_account_is_refused(self, card, travel):
        _, expense = link(card, travel, "-40.00")
        uncategorized = ExpenseCategoryFactory(account=None)

        form = ExpenseForm(data=form_data(expense, category=uncategorized.pk), instance=expense)
        assert not form.is_valid()
        assert "no GL account" in str(form.errors["category"])

        expense.category = uncategorized
        with pytest.raises(ValueError, match="no GL account"):
            expense.save()
        expense.refresh_from_db()
        assert expense.category == travel

    def test_funding_account_on_a_linked_expense_is_refused(self, card, travel, loan):
        _, expense = link(card, travel, "-40.00")
        form = ExpenseForm(data=form_data(expense, funding_account=loan.pk), instance=expense)
        assert not form.is_valid()
        assert "linked to a bank transaction" in str(form.errors["funding_account"])

    def test_save_with_unrelated_update_fields_does_not_rebuild(self, card, travel, supplies):
        txn, expense = link(card, travel, "-40.00")
        Expense.objects.filter(pk=expense.pk).update(category=supplies)  # drift, bypassing save()
        expense.refresh_from_db()
        expense.save(update_fields=["billable"])
        txn.refresh_from_db()
        assert balance(travel.account) == D("40.00")  # left alone: not a ledger field

    def test_unlinked_expense_edit_posts_nothing(self, travel, supplies):
        expense = Expense.objects.create(
            category=travel, expense_date=date(2026, 1, 10), amount=D("40.00"), billable=False,
        )
        expense.category = supplies
        expense.amount = D("55.00")
        expense.expense_date = date(2026, 1, 11)
        expense.description = "Changed"
        expense.save()
        assert not JournalEntry.objects.exists()
        assert not JournalLine.objects.exists()

    def test_link_refuses_an_amount_that_does_not_mirror(self, card, travel):
        txn = deposit(card, "-40.00", "STORE")
        expense = Expense.objects.create(
            category=travel, expense_date=date(2026, 1, 10), amount=D("39.99"), billable=False,
        )
        with pytest.raises(ValueError, match="does not mirror"):
            BankTransactionService.link_expense(txn, expense)
        txn.refresh_from_db()
        assert txn.expense is None
        assert_books_consistent()

    def test_link_refuses_a_second_transaction_for_one_expense(self, card, travel):
        _, expense = link(card, travel, "-40.00")
        second = deposit(card, "-40.00", "STORE AGAIN")
        with pytest.raises(ValueError, match="already linked"):
            BankTransactionService.link_expense(second, expense)
        assert_books_consistent()

    def test_edit_through_the_view(self, logged_in, card, travel, supplies):
        txn, expense = link(card, travel, "-40.00")
        logged_in.post(reverse("billing:expense_edit", args=[expense.pk]), form_data(expense, category=supplies.pk))
        assert balance(supplies.account) == D("40.00")
        assert balance(travel.account) == D("0")

        response = logged_in.post(
            reverse("billing:expense_edit", args=[expense.pk]), form_data(expense, amount="99.00"),
        )
        assert response.status_code == 200
        assert "amount" in response.context["form"].errors
        expense.refresh_from_db()
        assert expense.amount == D("40.00")
        assert_books_consistent()


# --- B. changing a category's GL account ---------------------------------------------

class TestCategoryAccountChange:
    def test_rebuilds_linked_and_funded_entries(self, card, travel, loan):
        txn, linked = link(card, travel, "-40.00")
        funded = Expense.objects.create(
            category=travel, expense_date=date(2026, 1, 20), amount=D("25.00"),
            funding_account=loan, billable=False,
        )
        old_account = travel.account
        new_account = ChartOfAccountFactory(type=AccountType.EXPENSE)

        travel.account = new_account
        travel.save()

        assert balance(old_account) == D("0")
        assert balance(new_account) == D("65.00")
        txn.refresh_from_db()
        assert txn.offset_account == new_account
        assert_books_consistent()
        assert "Out of step (balances affected): 0" in check_output()

    def test_clearing_the_account_of_a_posted_category_is_refused(self, card, travel):
        link(card, travel, "-40.00")
        travel.account = None
        with pytest.raises(ValidationError):
            travel.full_clean()
        with pytest.raises(ValueError):
            travel.save()
        travel.refresh_from_db()
        assert travel.account is not None

    def test_category_with_no_posted_expenses_changes_freely(self, travel):
        Expense.objects.create(category=travel, expense_date=date(2026, 1, 10), amount=D("5"), billable=False)
        travel.account = None
        travel.full_clean()
        travel.save()
        assert ExpenseCategory.objects.get(pk=travel.pk).account is None


# --- C. check_expense_entries -----------------------------------------------------

class TestCheckExpenseEntries:
    def test_clean_books_report_nothing(self, card, travel, loan):
        link(card, travel, "-40.00")
        Expense.objects.create(
            category=travel, expense_date=date(2026, 1, 20), amount=D("25.00"),
            funding_account=loan, billable=False,
        )
        out = check_output()
        assert "Checked 1 linked transaction(s) on 1 expense(s), and 1 funded expense(s)." in out
        assert "Out of step (balances affected): 0" in out
        assert "Stale description only: 0" in out

    def test_finds_pre_fix_drift_and_writes_nothing(self, card, travel, supplies):
        txn, expense = link(card, travel, "-40.00")
        # What an edit did before 3.3.10: the expense changed, the JE did not.
        Expense.objects.filter(pk=expense.pk).update(category=supplies, amount=D("45.00"), description="New")
        snapshot = list(JournalLine.objects.values_list("id", "account_id", "debit", "credit").order_by("id"))

        out = check_output()

        assert "Out of step (balances affected): 3 finding(s) on 1 expense(s)" in out
        assert f"expense {expense.id}, txn {txn.id}: JE #{txn.journal_entry_id} lines" in out
        assert f"expected DR {supplies.account.code} 40.00" in out
        assert "expense amount 45.00; linked transaction(s) say 40.00" in out
        assert f"transaction offset {travel.account.code}; category account {supplies.account.code}" in out
        assert "Stale description only: 1" in out
        assert list(JournalLine.objects.values_list("id", "account_id", "debit", "credit").order_by("id")) == snapshot
        expense.refresh_from_db()
        assert expense.category == supplies

    def test_finds_a_linked_transaction_with_no_entry(self, card, travel):
        txn, _ = link(card, travel, "-40.00")
        BankTransaction.objects.filter(pk=txn.pk).update(journal_entry=None)
        assert "transaction has no journal entry" in check_output()

    def test_finds_funded_drift(self, travel, loan):
        expense = Expense.objects.create(
            category=travel, expense_date=date(2026, 1, 20), amount=D("25.00"),
            funding_account=loan, billable=False,
        )
        Expense.objects.filter(pk=expense.pk).update(amount=D("30.00"), expense_date=date(2026, 1, 21))
        out = check_output()
        assert "Out of step (balances affected): 2 finding(s) on 1 expense(s)" in out
        assert "dated 2026-01-20; expense 2026-01-21" in out


# --- D. offset accounts for a new bank transaction -----------------------------------

class TestOffsetAccounts:
    def test_no_bank_or_card_account_is_offered(self, gl, checking, card, other_card, travel):
        bank_gl = {checking.account_id, card.account_id, other_card.account_id}
        for amount in (D("-10"), D("10")):
            offered = set(offset_accounts_for_amount(amount).values_list("pk", flat=True))
            assert offered, amount
            assert not offered & bank_gl, amount
        assert travel.account_id in set(offset_accounts_for_amount(D("-10")).values_list("pk", flat=True))
        assert gl[gl_codes.REVENUE].pk in set(offset_accounts_for_amount(D("10")).values_list("pk", flat=True))

    def test_inactive_accounts_are_not_offered(self, gl):
        retired = ChartOfAccountFactory(type=AccountType.EXPENSE, is_active=False)
        assert not offset_accounts_for_amount(D("-10")).filter(pk=retired.pk).exists()

    @pytest.mark.parametrize("amount", [None, D("0"), D("NaN"), D("Infinity")])
    def test_no_usable_amount_offers_nothing(self, gl, amount):
        assert not offset_accounts_for_amount(amount).exists()

    def test_form_refuses_another_banks_account(self, checking, card):
        form = BankTransactionForm(data={
            "date": "2026-02-01", "description": "x", "amount": "-25.00", "offset_account": card.account_id,
        })
        form.cleaned_data = {"amount": D("-25.00")}
        form.filter_accounts()
        assert not form.is_valid()
        assert "offset_account" in form.errors

    def test_create_view_refuses_another_banks_account(self, logged_in, checking, card):
        url = reverse("accounting:banktransaction_create", args=[checking.pk])
        response = logged_in.post(url, {
            "date": "2026-02-01", "description": "x", "amount": "-25.00", "offset_account": card.account_id,
        })
        assert response.status_code == 200
        assert "offset_account" in response.context["form"].errors
        assert not BankTransaction.objects.exists()

    def test_create_view_posts_against_a_non_bank_account(self, logged_in, checking, travel):
        url = reverse("accounting:banktransaction_create", args=[checking.pk])
        logged_in.post(url, {
            "date": "2026-02-01", "description": "x", "amount": "-25.00", "offset_account": travel.account_id,
        })
        assert BankTransaction.objects.get().offset_account == travel.account
        assert_books_consistent()

    @pytest.mark.parametrize("amount", ["-25.00", "25.00"])
    def test_filter_view_offers_no_bank_account(self, logged_in, gl, checking, card, travel, amount):
        response = logged_in.get(
            reverse("accounting:filter_offset_account"),
            {"amount": amount, "bank_account": checking.account_id},
        )
        accounts = set(response.context["accounts"].values_list("pk", flat=True)) if response.context else None
        html = response.content.decode()
        assert f'value="{card.account_id}"' not in html
        assert f'value="{checking.account_id}"' not in html
        if amount.startswith("-"):
            assert f'value="{travel.account_id}"' in html
        else:
            assert f'value="{gl[gl_codes.REVENUE].pk}"' in html
        assert accounts is None or not accounts & {card.account_id, checking.account_id}

    @pytest.mark.parametrize("amount", ["", "abc", "NaN"])
    def test_filter_view_tolerates_bad_amounts(self, logged_in, gl, amount):
        response = logged_in.get(reverse("accounting:filter_offset_account"), {"amount": amount})
        assert response.status_code == 200
