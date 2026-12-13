"""
Batch expense matching (Bank account -> Match Expenses).

Same defect as batch payment matching (see test_batch_match_payments): the
row's ChoiceField rejected every posted expense id before clean_expense
could run, so linking an existing expense from this page silently did
nothing. Creating a new expense from a category worked, because that field
was a ModelChoiceField.
"""
from datetime import date
from decimal import Decimal

import pytest
from django.urls import reverse

from accounting.services.banking import BankTransactionService
from accounting.tests.helpers import message_texts, posted_against, register_equals_gl
from accounting.models import ChartOfAccount
from accounting import gl_codes
from billing.models import Expense

D = Decimal


def batch_url(account):
    return (
        reverse("accounting:batch_match_expenses", args=[account.pk])
        + "?date_preset=custom&date_from=2026-02-01&date_to=2026-02-28"
    )


def submit(logged_in, account, rows):
    """rows: (txn_id, expense_id or None, category_id or None)."""
    data = {
        "expenses-TOTAL_FORMS": str(len(rows)),
        "expenses-INITIAL_FORMS": str(len(rows)),
        "expenses-MIN_NUM_FORMS": "0",
        "expenses-MAX_NUM_FORMS": "1000",
    }
    for i, (txn_id, expense_id, category_id) in enumerate(rows):
        data[f"expenses-{i}-transaction_id"] = str(txn_id)
        data[f"expenses-{i}-expense"] = "" if expense_id is None else str(expense_id)
        data[f"expenses-{i}-category"] = "" if category_id is None else str(category_id)
    return logged_in.post(batch_url(account), data, follow=True)


def charge(card, amount):
    """An unmatched card charge as the importer posts it (offset Owner Equity)."""
    return posted_against(card, f"-{amount}", ChartOfAccount.objects.get(code=gl_codes.OWNER_EQUITY))


def unposted_expense(category, amount):
    return Expense.objects.create(
        category=category, expense_date=date(2026, 2, 1), amount=D(amount),
        description="Flight", billable=False,
    )


@pytest.mark.django_db
class TestBatchMatchExpenses:
    def test_page_offers_the_expense_for_the_charge(self, logged_in, card, travel):
        txn = charge(card, "321.00")
        expense = unposted_expense(travel, "321.00")

        response = logged_in.get(batch_url(card))
        (form, data), = response.context["forms_with_data"]

        assert data["txn"] == txn
        assert str(expense.pk) in [value for value, _ in form.fields["expense"].choices]
        assert f'<option value="{expense.pk}">' in response.content.decode()

    def test_linking_an_existing_expense(self, logged_in, card, travel):
        txn = charge(card, "321.00")
        expense = unposted_expense(travel, "321.00")

        response = submit(logged_in, card, [(txn.pk, expense.pk, None)])

        assert "Successfully linked 1 expense(s)." in message_texts(response)
        txn.refresh_from_db()
        assert txn.expense == expense
        assert register_equals_gl(card)

    def test_creating_an_expense_from_a_category(self, logged_in, card, travel):
        txn = charge(card, "45.00")

        response = submit(logged_in, card, [(txn.pk, None, travel.pk)])

        assert "Successfully created 1 new expense(s)." in message_texts(response)
        txn.refresh_from_db()
        assert txn.expense.category == travel
        assert txn.expense.amount == D("45.00")

    def test_unknown_expense_is_reported_not_silently_dropped(self, logged_in, card):
        txn = charge(card, "10.00")

        response = submit(logged_in, card, [(txn.pk, 999999, None)])

        texts = message_texts(response)
        assert any("Invalid expense" in t for t in texts), texts
        txn.refresh_from_db()
        assert txn.expense is None

    def test_both_expense_and_category_is_reported(self, logged_in, card, travel):
        txn = charge(card, "10.00")
        expense = unposted_expense(travel, "10.00")

        response = submit(logged_in, card, [(txn.pk, expense.pk, travel.pk)])

        texts = message_texts(response)
        assert any("not both" in t for t in texts), texts

    def test_failed_link_does_not_leave_the_new_expense_behind(self, logged_in, card, travel, monkeypatch):
        txn = charge(card, "45.00")
        before = Expense.objects.count()

        def refuse(**kwargs):
            raise ValueError("refused for the test")

        monkeypatch.setattr(BankTransactionService, "link_expense", staticmethod(refuse))
        response = submit(logged_in, card, [(txn.pk, None, travel.pk)])

        assert any("refused for the test" in t for t in message_texts(response))
        assert Expense.objects.count() == before
