"""
Income statement figures on an accrual or a cash basis (cash basis: 3.3.19).

One function for the screen and its print, PDF and CSV exports.

Accrual basis: the ledger. Invoices are revenue when issued.

Cash basis: for invoices issued on or after settings.CASH_BASIS_START
(2026-01-01), revenue counts when it is received.
  - Each payment applied to such an invoice counts on the payment's date.
    It is split across revenue accounts in the proportions the invoice
    posted (consulting / 4500 hosting / 4900 rebilled expenses), so the
    cash report shows the same breakdown as the ledger.
  - The part of a payment applied to no invoice (an unapplied credit),
    received on or after CASH_BASIS_START, is revenue when received, on the
    client's revenue account. Applying it to an invoice later does not count
    it again: a payment counts once, on its own date.
  - Invoices issued before CASH_BASIS_START keep their accrual treatment:
    their revenue was reported when issued (the filed 2025 return included
    invoices 670 and 671, unpaid at year end), so the 2026 payments of them
    are not counted again.
Every other income or expense line -- expenses, manual entries, anything not
posted by an invoice -- is the same on both bases. Card charges and bank
payments are already recorded when paid.
"""
from collections import defaultdict
from decimal import Decimal

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.db.models import Sum

from accounting.models import AccountType, ChartOfAccount, JournalLine, Payment
from billing.models import Invoice

ACCRUAL = "accrual"
CASH = "cash"
BASIS_LABELS = {ACCRUAL: "Accrual basis", CASH: "Cash basis"}
CENT = Decimal("0.01")


def resolve_basis(params):
    basis = params.get("basis", ACCRUAL)
    return basis if basis in BASIS_LABELS else ACCRUAL


def invoice_revenue_shares(invoice):
    """
    [(account, amount)] the invoice credited to income accounts: from the
    entry that posts it, else (voided since) from today's posting rules.
    """
    from accounting.services.posting import current_posting_entry, invoice_posting_lines

    shares = defaultdict(Decimal)
    accounts = {}
    entry = current_posting_entry(invoice)
    if entry is not None:
        lines = [(l.account, l.debit, l.credit) for l in entry.lines.select_related("account")]
    else:
        lines = invoice_posting_lines(invoice)
    for account, debit, credit in lines:
        if account.type == AccountType.INCOME:
            accounts[account.pk] = account
            shares[account.pk] += Decimal(credit) - Decimal(debit)
    return [(accounts[pk], amount) for pk, amount in sorted(shares.items(), key=lambda i: accounts[i[0]].code)]


def split(amount, shares):
    """amount divided in proportion to shares, to the cent; the last share takes the rounding."""
    total = sum((s for _, s in shares), Decimal("0"))
    if not shares or total == 0:
        return []
    parts, given = [], Decimal("0")
    for i, (account, share) in enumerate(shares):
        part = amount - given if i == len(shares) - 1 else (amount * share / total).quantize(CENT)
        given += part
        parts.append((account, part))
    return parts


def cash_revenue(from_date, to_date):
    """{account pk: revenue received in the period} for the cash basis."""
    from accounting.services.posting import client_revenue_account

    start = settings.CASH_BASIS_START
    payments = Payment.objects.select_related("client__revenue_account").prefetch_related("applications__invoice__client")
    if from_date:
        payments = payments.filter(date__gte=from_date)
    if to_date:
        payments = payments.filter(date__lte=to_date)

    received = defaultdict(Decimal)
    for payment in payments:
        applied = Decimal("0")
        for application in payment.applications.all():
            applied += application.amount
            invoice = application.invoice
            if invoice.issue_date < start:
                continue  # revenue when issued (accrual): already counted
            parts = split(application.amount, invoice_revenue_shares(invoice))
            if not parts:
                parts = [(client_revenue_account(invoice.client), application.amount)]
            for account, part in parts:
                received[account.pk] += part
        unapplied = payment.amount - applied
        if unapplied and payment.date >= start:
            received[client_revenue_account(payment.client).pk] += unapplied
    return received


def income_statement_data(from_date, to_date, basis=ACCRUAL):
    lines = JournalLine.objects.filter(account__type__in=[AccountType.INCOME, AccountType.EXPENSE])
    if from_date:
        lines = lines.filter(entry__posted_at__date__gte=from_date)
    if to_date:
        lines = lines.filter(entry__posted_at__date__lte=to_date)
    cash = {}
    if basis == CASH:
        # Revenue of invoices on the cash basis comes from their payments.
        cash_invoices = list(
            Invoice.objects.filter(issue_date__gte=settings.CASH_BASIS_START).values_list("id", flat=True)
        )
        lines = lines.exclude(
            entry__source_content_type=ContentType.objects.get_for_model(Invoice),
            entry__source_object_id__in=cash_invoices,
        )
        cash = cash_revenue(from_date, to_date)

    sums = {
        r["account"]: (r["debit"] or Decimal("0"), r["credit"] or Decimal("0"))
        for r in lines.values("account").annotate(debit=Sum("debit"), credit=Sum("credit"))
    }
    accounts = list(
        ChartOfAccount.objects.filter(type__in=[AccountType.INCOME, AccountType.EXPENSE]).order_by("type", "code")
    )
    for a in accounts:
        a.debit_sum, a.credit_sum = sums.get(a.pk, (Decimal("0"), Decimal("0")))
        if a.type == AccountType.INCOME:
            a.credit_sum += cash.get(a.pk, Decimal("0"))
            a.balance = a.credit_sum - a.debit_sum
        else:
            a.balance = a.debit_sum - a.credit_sum

    revenue_accounts = [a for a in accounts if a.type == AccountType.INCOME]
    expense_accounts = [a for a in accounts if a.type == AccountType.EXPENSE]
    revenue_total = sum((a.balance for a in revenue_accounts), Decimal("0"))
    expense_total = sum((a.balance for a in expense_accounts), Decimal("0"))
    return {
        "revenue_accounts": revenue_accounts,
        "expense_accounts": expense_accounts,
        "revenue_total": revenue_total,
        "expense_total": expense_total,
        "net_income": revenue_total - expense_total,
        "basis": basis,
        "basis_label": BASIS_LABELS[basis],
        "cash_basis_start": settings.CASH_BASIS_START,
    }
