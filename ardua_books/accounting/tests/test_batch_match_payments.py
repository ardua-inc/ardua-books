"""
Batch payment matching (Bank account -> Match Payments).

Regression for 2026-12-13: a Wells Fargo mobile deposit ($4,482.38) was
matched to the payment that settled invoice 678, and nothing happened. The
page offered the payment, but on submit the row form's ChoiceField had no
choices (they are built only when the page is rendered), so every selected
payment id failed validation, the formset was invalid, and the view
redirected with neither a success nor an error message. The expense batch
form had already been fixed for the same trap (clean_expense); the payment
form had not.
"""
from datetime import date
from decimal import Decimal

import pytest
from django.urls import reverse

from accounting import gl_codes
from accounting.models import BankTransaction
from accounting.tests.helpers import (
    code_balance,
    deposit,
    issued_invoice,
    message_texts,
    recorded_payment,
    register_equals_gl,
    txn_entries,
)
from conftest import ClientFactory

D = Decimal
DEPOSIT_DATE = date(2026, 1, 13)  # helpers.deposit's default date


def batch_url(account):
    # A custom range covering the deposit, so the result never depends on today's date.
    return (
        reverse("accounting:batch_match_payments", args=[account.pk])
        + "?date_from=2026-01-01&date_to=2026-01-31"
    )


def submit(logged_in, account, rows):
    """POST the batch form the way the page does: one row per (txn, payment id)."""
    data = {
        "payments-TOTAL_FORMS": str(len(rows)),
        "payments-INITIAL_FORMS": str(len(rows)),
        "payments-MIN_NUM_FORMS": "0",
        "payments-MAX_NUM_FORMS": "1000",
    }
    for i, (txn_id, payment_id) in enumerate(rows):
        data[f"payments-{i}-transaction_id"] = str(txn_id)
        data[f"payments-{i}-payment"] = "" if payment_id is None else str(payment_id)
    return logged_in.post(batch_url(account), data, follow=True)


@pytest.fixture
def blue_boutique(db):
    return ClientFactory(name="Blue Boutique")


@pytest.mark.django_db
class TestBatchMatchPayments:
    def test_page_offers_the_payment_for_the_deposit(self, logged_in, checking, blue_boutique):
        txn = deposit(checking, "4482.38")
        payment = recorded_payment(blue_boutique, "4482.38")

        response = logged_in.get(batch_url(checking))

        (form, data), = response.context["forms_with_data"]
        assert data["txn"] == txn
        assert str(payment.pk) in [value for value, _ in form.fields["payment"].choices]
        assert f'<option value="{payment.pk}">' in response.content.decode()

    def test_matching_a_deposit_to_the_payment_of_a_paid_invoice(self, logged_in, checking, blue_boutique):
        """The reported case: the invoice was already settled by a recorded payment."""
        invoice = issued_invoice(blue_boutique, "4482.38")
        payment = recorded_payment(blue_boutique, "4482.38", invoice=invoice)
        txn = deposit(checking, "4482.38")
        # Before matching, the money is counted twice: Cash from the payment,
        # the bank account (offset Owner Equity) from the import.
        assert code_balance(gl_codes.CASH) == D("4482.38")
        assert code_balance(gl_codes.OWNER_EQUITY) == D("-4482.38")

        response = submit(logged_in, checking, [(txn.pk, payment.pk)])

        assert "Successfully linked 1 payment(s)." in message_texts(response)
        txn.refresh_from_db()
        payment.refresh_from_db()
        assert txn.payment == payment
        assert payment.date == DEPOSIT_DATE
        assert txn.journal_entry.source_object == payment
        assert not txn_entries(txn).exists()  # the Owner Equity import entry is gone
        assert code_balance(gl_codes.CASH) == 0
        assert code_balance(gl_codes.OWNER_EQUITY) == 0
        assert register_equals_gl(checking)

    def test_rows_left_blank_are_ignored(self, logged_in, checking, blue_boutique):
        first = deposit(checking, "100.00")
        second = deposit(checking, "250.00")
        payment = recorded_payment(blue_boutique, "250.00")

        response = submit(logged_in, checking, [(first.pk, None), (second.pk, payment.pk)])

        assert "Successfully linked 1 payment(s)." in message_texts(response)
        first.refresh_from_db()
        second.refresh_from_db()
        assert first.payment is None
        assert second.payment == payment

    def test_unknown_payment_is_reported_not_silently_dropped(self, logged_in, checking):
        txn = deposit(checking, "100.00")

        response = submit(logged_in, checking, [(txn.pk, 999999)])

        texts = message_texts(response)
        assert any("Invalid payment" in t for t in texts), texts
        txn.refresh_from_db()
        assert txn.payment is None

    def test_amount_mismatch_is_reported(self, logged_in, checking, blue_boutique):
        txn = deposit(checking, "100.00")
        payment = recorded_payment(blue_boutique, "99.00")

        response = submit(logged_in, checking, [(txn.pk, payment.pk)])

        texts = message_texts(response)
        assert any("amounts do not match" in t for t in texts), texts
        txn.refresh_from_db()
        assert txn.payment is None
        assert txn_entries(txn).exists()  # import entry untouched

    def test_already_matched_deposit_is_reported(self, logged_in, checking, blue_boutique):
        txn = deposit(checking, "100.00")
        first = recorded_payment(blue_boutique, "100.00")
        second = recorded_payment(blue_boutique, "100.00")
        submit(logged_in, checking, [(txn.pk, first.pk)])

        response = submit(logged_in, checking, [(txn.pk, second.pk)])

        texts = message_texts(response)
        assert any("already matched" in t for t in texts), texts
        txn.refresh_from_db()
        assert txn.payment == first

    def test_one_bad_row_does_not_stop_the_good_ones(self, logged_in, checking, blue_boutique):
        good = deposit(checking, "100.00")
        bad = deposit(checking, "200.00")
        payment = recorded_payment(blue_boutique, "100.00")
        wrong_amount = recorded_payment(blue_boutique, "1.00")

        response = submit(logged_in, checking, [(good.pk, payment.pk), (bad.pk, wrong_amount.pk)])

        texts = message_texts(response)
        assert "Successfully linked 1 payment(s)." in texts
        assert any("amounts do not match" in t for t in texts), texts
        assert BankTransaction.objects.get(pk=good.pk).payment == payment
        assert BankTransaction.objects.get(pk=bad.pk).payment is None


@pytest.mark.django_db
def test_single_transaction_link_view_handles_the_same_case(logged_in, checking, blue_boutique):
    """Register -> deposit -> "Link to existing payment": the workaround while batch matching was broken."""
    invoice = issued_invoice(blue_boutique, "4482.38")
    payment = recorded_payment(blue_boutique, "4482.38", invoice=invoice)
    txn = deposit(checking, "4482.38")

    response = logged_in.post(
        reverse("accounting:banktransaction_link_payment", args=[txn.pk]),
        {"payment": payment.pk},
        follow=True,
    )

    assert "Transaction linked to payment." in message_texts(response)
    txn.refresh_from_db()
    assert txn.payment == payment
    assert code_balance(gl_codes.CASH) == 0
    assert code_balance(gl_codes.OWNER_EQUITY) == 0
