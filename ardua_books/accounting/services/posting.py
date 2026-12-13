"""
Posting invoices to the ledger.

An issued invoice debits Accounts Receivable with its total and credits
revenue by line type (since 3.3.18):

    TIME, GENERAL, ADJUSTMENT  -> the client's revenue account
                                  (Client.revenue_account, else 4000)
    RECURRING (hosting)        -> 4500 Hosting Revenue
    EXPENSE (rebilled)         -> 4900 Reimbursed Expenses

Before 3.3.18 the whole total was credited to 4000, so consulting revenue
also held hosting charges and rebilled expenses (reported 2026-12-13).

Whether an invoice is currently posted is the parity of its entries: each
posting is followed, if ever, by exactly one reversal.
"""
from collections import defaultdict
from decimal import Decimal

from django.contrib.contenttypes.models import ContentType
from django.db import transaction

from accounting import gl_codes
from accounting.models import JournalEntry, JournalLine
from billing.models import Invoice, InvoiceLine

# Line types with an income account of their own; any other type is the
# client's consulting revenue.
LINE_TYPE_ACCOUNTS = {
    InvoiceLine.LineType.RECURRING: gl_codes.HOSTING_REVENUE,
    InvoiceLine.LineType.EXPENSE: gl_codes.REIMBURSED_EXPENSES,
}


class InvoicePostingError(ValueError):
    pass


def client_revenue_account(client):
    return client.revenue_account or gl_codes.gl_account(gl_codes.REVENUE)


def invoice_posting_lines(invoice):
    """
    The (account, debit, credit) lines an invoice posts, AR first, then one
    line per revenue account in code order. A revenue account whose lines net
    negative (a credit adjustment larger than the time it adjusts) is debited.

    An invoice with no lines (one entered with only a total) has nothing to
    split: its total is consulting revenue. Refuses an invoice whose lines do
    not add up to its total: the difference would have nowhere to go.
    """
    by_account = defaultdict(Decimal)
    accounts = {}
    consulting = client_revenue_account(invoice.client)
    invoice_lines = list(invoice.lines.all())
    for line in invoice_lines:
        code = LINE_TYPE_ACCOUNTS.get(line.line_type)
        account = gl_codes.gl_account(code) if code else consulting
        accounts[account.pk] = account
        by_account[account.pk] += Decimal(line.line_total)
    if not invoice_lines:
        accounts[consulting.pk] = consulting
        by_account[consulting.pk] = Decimal(invoice.total)

    lines_total = sum(by_account.values(), Decimal("0"))
    if lines_total != Decimal(invoice.total):
        raise InvoicePostingError(
            f"Invoice {invoice.invoice_number}: lines total {lines_total} "
            f"but the invoice total is {invoice.total}; not posted."
        )

    ar = gl_codes.gl_account(gl_codes.ACCOUNTS_RECEIVABLE)
    lines = [(ar, Decimal(invoice.total), Decimal("0"))]
    for pk in sorted(by_account, key=lambda pk: accounts[pk].code):
        amount = by_account[pk]
        if amount > 0:
            lines.append((accounts[pk], Decimal("0"), amount))
        elif amount < 0:
            lines.append((accounts[pk], -amount, Decimal("0")))
    return lines


def _invoice_entries(invoice):
    ct = ContentType.objects.get_for_model(Invoice)
    return JournalEntry.objects.filter(
        source_content_type=ct, source_object_id=invoice.id
    ).order_by("id")


def _invoice_currently_posted(invoice):
    return (_invoice_entries(invoice).count() % 2) == 1


def current_posting_entry(invoice):
    """The entry that posts the invoice now, or None if it is not posted."""
    if not _invoice_currently_posted(invoice):
        return None
    return _invoice_entries(invoice).last()


def _create_entry(invoice, description, lines, user=None, posted_at=None):
    ct = ContentType.objects.get_for_model(Invoice)
    fields = dict(
        posted_by=user,
        description=description,
        source_content_type=ct,
        source_object_id=invoice.id,
    )
    if posted_at is not None:
        fields["posted_at"] = posted_at
    entry = JournalEntry.objects.create(**fields)
    for account, debit, credit in lines:
        JournalLine.objects.create(entry=entry, account=account, debit=debit, credit=credit)
    return entry


def _reversal_lines(entry):
    """Each line of entry with debit and credit swapped."""
    return [(line.account, line.credit, line.debit) for line in entry.lines.order_by("id")]


def _line_set(lines):
    """Comparable form of posting lines: net amount per account code."""
    net = defaultdict(Decimal)
    for account, debit, credit in lines:
        net[account.code] += Decimal(debit) - Decimal(credit)
    return {code: amount for code, amount in net.items() if amount != 0}


@transaction.atomic
def post_invoice(invoice, user=None):
    """Called when an invoice goes DRAFT -> ISSUED. No-op if already posted."""
    if _invoice_currently_posted(invoice):
        return None
    return _create_entry(
        invoice, f"Invoice {invoice.invoice_number} posted", invoice_posting_lines(invoice), user
    )


@transaction.atomic
def reverse_invoice(invoice, user=None):
    """
    Called when an invoice goes ISSUED -> VOID or ISSUED -> DRAFT.

    Reverses the entry that posted it, line for line, rather than
    recomputing: the invoice or the posting rules may have changed since.
    """
    entry = current_posting_entry(invoice)
    if entry is None:
        return None
    return _create_entry(
        invoice, f"Invoice {invoice.invoice_number} reversed", _reversal_lines(entry), user
    )


def repost_needed(invoice):
    """True if the invoice is posted and its entry differs from today's rules."""
    entry = current_posting_entry(invoice)
    if entry is None:
        return False
    current = _line_set([(l.account, l.debit, l.credit) for l in entry.lines.all()])
    return current != _line_set(invoice_posting_lines(invoice))


@transaction.atomic
def repost_invoice(invoice, user=None):
    """
    Bring a posted invoice's entry in line with today's posting rules.

    Never edits an entry: adds a reversal of the current posting and a new
    posting, both dated on the original posting date, so the invoice stays
    in the period it was issued in. Returns (reversal, posting), or None if
    nothing needed to change.
    """
    if not repost_needed(invoice):
        return None
    entry = current_posting_entry(invoice)
    reversal = _create_entry(
        invoice,
        f"Invoice {invoice.invoice_number} reversed (re-posted by line type)",
        _reversal_lines(entry),
        user,
        posted_at=entry.posted_at,
    )
    posting = _create_entry(
        invoice,
        f"Invoice {invoice.invoice_number} posted (by line type)",
        invoice_posting_lines(invoice),
        user,
        posted_at=entry.posted_at,
    )
    return reversal, posting
