"""
Cash-basis income statement (3.3.19).

2026 revenue is reported on a cash basis. Invoices issued on or after
CASH_BASIS_START (2026-01-01) count when paid, split across revenue accounts
as the invoice posted. Invoices issued earlier were reported for 2025 when
issued, so their payments are not counted again.
"""
from datetime import date, datetime, time
from datetime import timezone as dt_timezone
from decimal import Decimal as D

import pytest
from django.urls import reverse

from accounting import gl_codes
from accounting.income_statement import ACCRUAL, CASH, income_statement_data, resolve_basis, split
from accounting.models import AccountType, ChartOfAccount, Payment, PaymentApplication, PaymentMethod
from accounting.services.journal import JournalEntryService
from accounting.services.posting import post_invoice
from accounting.tests.test_invoice_revenue_posting import invoice_with
from billing.models import InvoiceLine
from conftest import ClientFactory

T = InvoiceLine.LineType


@pytest.fixture
def bb(gl):
    revenue = ChartOfAccount.objects.create(code="4100", name="Consulting Revenue - Blue Boutique", type=AccountType.INCOME)
    return ClientFactory(name="Blue Boutique", revenue_account=revenue)


@pytest.fixture
def invoice_678(bb):
    """Issued 2026-11-11: time 2,200, hosting 50, rebilled expenses 2,232.38."""
    invoice = invoice_with(
        bb, (T.TIME, "22", "100.00"), (T.RECURRING, "1", "50.00"), (T.EXPENSE, "1", "2232.38"),
        number="678", issued=date(2026, 11, 11),
    )
    post_on_issue(invoice)
    return invoice


def post_on_issue(invoice):
    """Post the invoice dated on its issue date, as issuing it that day would."""
    entry = post_invoice(invoice)
    entry.posted_at = datetime.combine(invoice.issue_date, time.min, tzinfo=dt_timezone.utc)
    entry.save()
    return entry


def pay(client, amount, on, invoice=None, applied=None):
    payment = Payment.objects.create(
        client=client, date=on, amount=D(amount), method=PaymentMethod.CHECK, unapplied_amount=D(amount),
    )
    if invoice is not None:
        applied = D(applied or amount)
        PaymentApplication.objects.create(payment=payment, invoice=invoice, amount=applied)
        payment.unapplied_amount = D(amount) - applied
        payment.save()
    payment.post_to_accounting()
    return payment


def revenue(from_date, to_date, basis):
    data = income_statement_data(from_date, to_date, basis)
    return {a.code: a.balance for a in data["revenue_accounts"] if a.balance}, data


NOV = (date(2026, 11, 1), date(2026, 11, 30))
DEC = (date(2026, 12, 1), date(2026, 12, 31))
Y2026 = (date(2026, 1, 1), date(2026, 12, 31))


@pytest.mark.django_db
class TestCashBasisRevenue:
    def test_an_unpaid_invoice_is_revenue_on_accrual_but_not_cash(self, invoice_678):
        assert revenue(*NOV, ACCRUAL)[0] == {"4100": D("2200.00"), "4500": D("50.00"), "4900": D("2232.38")}
        assert revenue(*NOV, CASH)[0] == {}

    def test_payment_counts_when_received_split_like_the_invoice(self, invoice_678, bb):
        pay(bb, "4482.38", date(2026, 12, 10), invoice_678)

        assert revenue(*NOV, CASH)[0] == {}
        assert revenue(*DEC, CASH)[0] == {"4100": D("2200.00"), "4500": D("50.00"), "4900": D("2232.38")}
        assert revenue(*DEC, ACCRUAL)[0] == {}

    def test_a_partial_payment_is_split_in_proportion_to_the_cent(self, invoice_678, bb):
        pay(bb, "1000.00", date(2026, 12, 10), invoice_678)

        got = revenue(*DEC, CASH)[0]
        assert sum(got.values()) == D("1000.00")
        assert got["4100"] == D("490.81")   # 1000 x 2200 / 4482.38
        assert got["4500"] == D("11.15")    # 1000 x 50 / 4482.38

    def test_2025_invoices_paid_in_2026_are_not_counted_again(self, bb):
        """Invoice 671: issued 2025-12-30, in 2025 revenue, paid 2026-01-26."""
        inv = invoice_with(bb, (T.TIME, "7", "100.00"), number="671", issued=date(2025, 12, 30))
        post_on_issue(inv)
        pay(bb, "700.00", date(2026, 1, 26), inv)

        assert revenue(*Y2026, CASH)[0] == {}
        assert revenue(*Y2026, ACCRUAL)[0] == {}
        # 2025 is reported as filed: when issued, on both bases.
        assert revenue(date(2025, 1, 1), date(2025, 12, 31), CASH)[0] == {"4100": D("700.00")}

    def test_unapplied_money_counts_when_received_and_only_once(self, bb):
        payment = pay(bb, "500.00", date(2026, 3, 1))
        assert revenue(date(2026, 3, 1), date(2026, 3, 31), CASH)[0] == {"4100": D("500.00")}

        later = invoice_with(bb, (T.RECURRING, "1", "500.00"), number="680", issued=date(2026, 4, 1))
        post_on_issue(later)
        PaymentApplication.objects.create(payment=payment, invoice=later, amount=D("500.00"))

        # Applied later: now split like the invoice it paid, still in March, never in April.
        assert revenue(date(2026, 3, 1), date(2026, 3, 31), CASH)[0] == {"4500": D("500.00")}
        assert revenue(date(2026, 4, 1), date(2026, 4, 30), CASH)[0] == {}

    def test_unapplied_money_received_before_the_start_is_not_cash_revenue(self, bb):
        pay(bb, "300.00", date(2025, 12, 15))
        assert revenue(date(2025, 1, 1), date(2025, 12, 31), CASH)[0] == {}

    def test_a_client_without_its_own_account_uses_4000(self, gl):
        other = ClientFactory(name="Keep Coming Back LLC")
        inv = invoice_with(other, (T.TIME, "3", "100.00"), number="690", issued=date(2026, 5, 1))
        post_on_issue(inv)
        pay(other, "300.00", date(2026, 5, 20), inv)
        assert revenue(date(2026, 5, 1), date(2026, 5, 31), CASH)[0] == {gl_codes.REVENUE: D("300.00")}

    def test_expenses_and_non_invoice_income_are_the_same_on_both_bases(self, invoice_678, gl):
        travel = ChartOfAccount.objects.create(code="6040", name="Travel", type=AccountType.EXPENSE)
        JournalEntryService.create_manual_entry(
            date(2026, 11, 20), "expense", [(travel, D("80.00"), 0), (gl[gl_codes.OWNER_EQUITY], 0, D("80.00"))]
        )
        JournalEntryService.create_manual_entry(
            date(2026, 11, 21), "other income", [(gl[gl_codes.OWNER_EQUITY], D("25.00"), 0), (gl[gl_codes.REVENUE], 0, D("25.00"))]
        )
        cash = income_statement_data(*NOV, CASH)
        accrual = income_statement_data(*NOV, ACCRUAL)
        assert cash["expense_total"] == accrual["expense_total"] == D("80.00")
        assert {a.code: a.balance for a in cash["revenue_accounts"] if a.balance} == {gl_codes.REVENUE: D("25.00")}
        assert cash["net_income"] == D("-55.00")


class TestHelpers:
    def test_resolve_basis_defaults_to_accrual(self):
        assert resolve_basis({}) == ACCRUAL
        assert resolve_basis({"basis": "cash"}) == CASH
        assert resolve_basis({"basis": "bogus"}) == ACCRUAL

    def test_split_rounds_to_the_cent_and_sums_exactly(self):
        parts = split(D("100.00"), [("a", D("1")), ("b", D("1")), ("c", D("1"))])
        assert [p for _, p in parts] == [D("33.33"), D("33.33"), D("33.34")]
        assert split(D("10"), []) == []


@pytest.mark.django_db
class TestScreenAndExports:
    def get(self, client, name, **params):
        return client.get(reverse(f"accounting:{name}"), {"date_preset": "custom", "date_from": "2026-12-01", "date_to": "2026-12-31", **params})

    def test_screen_shows_the_basis_and_carries_it_to_the_exports(self, logged_in, invoice_678, bb):
        pay(bb, "4482.38", date(2026, 12, 10), invoice_678)
        response = self.get(logged_in, "income_statement", basis="cash")
        html = response.content.decode()
        assert response.context["basis"] == CASH and response.context["revenue_total"] == D("4482.38")
        assert "Cash basis" in html and "count as revenue when paid" in html
        for name in ("income_statement_print", "income_statement_pdf", "income_statement_csv"):
            assert f"{reverse('accounting:' + name)}?" in html
        assert html.count("&basis=cash") == 3

    def test_accrual_is_the_default(self, logged_in, invoice_678):
        response = self.get(logged_in, "income_statement")
        assert response.context["basis"] == ACCRUAL and "Accrual basis" in response.content.decode()

    def test_csv_names_the_basis(self, logged_in, invoice_678, bb):
        pay(bb, "4482.38", date(2026, 12, 10), invoice_678)
        response = self.get(logged_in, "income_statement_csv", basis="cash")
        body = response.content.decode()
        assert "cash-basis" in response["Content-Disposition"]
        assert body.splitlines()[1] == "Basis,Cash basis"
        assert "4900,Reimbursed Expenses,2232.38" in body

    def test_print_names_the_basis(self, logged_in, invoice_678):
        response = self.get(logged_in, "income_statement_print", basis="cash")
        assert "Cash basis" in response.content.decode()
