"""
Invoice revenue posted by line type (3.3.18).

Reported 2026-12-13: Blue Boutique's 2026 consulting revenue showed nothing
on 4100 and was not in multiples of the $100 rate, because every invoice
credited its whole total to 4000 Consulting Revenue -- hosting charges and
rebilled expenses included. Now consulting time goes to the client's revenue
account, hosting to 4500 and rebilled expenses to 4900; existing invoices are
brought in line by `repost_invoice_revenue`.
"""
import importlib
from datetime import date, datetime, time
from decimal import Decimal
from io import StringIO

import pytest
from django.apps import apps
from django.contrib.contenttypes.models import ContentType
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from accounting import gl_codes
from accounting.models import AccountType, ChartOfAccount, JournalEntry, JournalLine
from accounting.services.posting import (
    InvoicePostingError,
    current_posting_entry,
    post_invoice,
    repost_invoice,
    repost_needed,
    reverse_invoice,
)
from billing.forms import ClientForm
from billing.models import Invoice, InvoiceLine, InvoiceStatus
from conftest import ClientFactory

D = Decimal
T = InvoiceLine.LineType


@pytest.fixture
def gl(db):
    for code, name, kind in [
        (gl_codes.ACCOUNTS_RECEIVABLE, "Accounts Receivable", AccountType.ASSET),
        (gl_codes.REVENUE, "Consulting Revenue", AccountType.INCOME),
    ]:
        ChartOfAccount.objects.get_or_create(code=code, defaults={"name": name, "type": kind})
    # 4500 and 4900 come from migration billing 0008.
    assert ChartOfAccount.objects.filter(code__in=[gl_codes.HOSTING_REVENUE, gl_codes.REIMBURSED_EXPENSES]).count() == 2


@pytest.fixture
def bb_revenue(gl):
    return ChartOfAccount.objects.create(
        code="4100", name="Consulting Revenue - Blue Boutique", type=AccountType.INCOME
    )


@pytest.fixture
def blue_boutique(bb_revenue):
    return ClientFactory(name="Blue Boutique", revenue_account=bb_revenue)


def invoice_with(client, *lines, total=None, number="678", issued=date(2026, 11, 11)):
    """lines: (line_type, quantity, unit_price)."""
    computed = sum((D(q) * D(p) for _, q, p in lines), D("0"))
    invoice = Invoice.objects.create(
        client=client, invoice_number=number, issue_date=issued, due_date=issued,
        status=InvoiceStatus.ISSUED, subtotal=computed,
        total=computed if total is None else D(total),
    )
    for kind, quantity, price in lines:
        InvoiceLine.objects.create(
            invoice=invoice, line_type=kind, description=str(kind),
            quantity=D(quantity), unit_price=D(price),
        )
    return invoice


def posted(entry):
    """{code: (debit, credit)} for an entry."""
    return {l.account.code: (l.debit, l.credit) for l in entry.lines.all()}


def balance(code):
    lines = JournalLine.objects.filter(account__code=code)
    return sum((l.debit - l.credit for l in lines), D("0"))


def invoice_678(client):
    """Invoice 678 as issued on 2026-11-11: time, hosting and rebilled expenses."""
    return invoice_with(
        client,
        (T.TIME, "22", "100.00"),
        (T.RECURRING, "1", "35.00"), (T.RECURRING, "1", "15.00"),
        (T.EXPENSE, "1", "2151.92"), (T.EXPENSE, "1", "33.61"),
        (T.EXPENSE, "1", "27.34"), (T.EXPENSE, "1", "19.51"),
    )


def legacy_posting(invoice, when=datetime(2026, 11, 11)):
    """The entry pre-3.3.18 code made: the whole total to 4000."""
    entry = JournalEntry.objects.create(
        description=f"Invoice {invoice.invoice_number} posted",
        source_content_type=ContentType.objects.get_for_model(Invoice),
        source_object_id=invoice.id,
        posted_at=timezone.make_aware(datetime.combine(when.date(), time.min)),
    )
    JournalLine.objects.create(entry=entry, account=gl_codes.gl_account(gl_codes.ACCOUNTS_RECEIVABLE), debit=invoice.total)
    JournalLine.objects.create(entry=entry, account=gl_codes.gl_account(gl_codes.REVENUE), credit=invoice.total)
    return entry


# =============================================================================
# Posting
# =============================================================================

@pytest.mark.django_db
class TestPostInvoice:
    def test_invoice_678_splits_by_line_type(self, blue_boutique):
        entry = post_invoice(invoice_678(blue_boutique))

        assert posted(entry) == {
            "1100": (D("4482.38"), D("0")),
            "4100": (D("0"), D("2200.00")),   # consulting time: multiples of $100
            "4500": (D("0"), D("50.00")),
            "4900": (D("0"), D("2232.38")),
        }

    def test_client_without_its_own_account_uses_4000(self, gl):
        entry = post_invoice(invoice_with(ClientFactory(), (T.TIME, "3", "100.00")))
        assert posted(entry) == {"1100": (D("300.00"), D("0")), "4000": (D("0"), D("300.00"))}

    def test_general_and_adjustment_lines_are_consulting(self, blue_boutique):
        entry = post_invoice(invoice_with(
            blue_boutique, (T.TIME, "10", "100.00"), (T.GENERAL, "1", "250.00"), (T.ADJUSTMENT, "1", "-100.00"),
        ))
        assert posted(entry)["4100"] == (D("0"), D("1150.00"))

    def test_a_net_negative_revenue_account_is_debited(self, blue_boutique):
        entry = post_invoice(invoice_with(
            blue_boutique, (T.TIME, "1", "100.00"), (T.ADJUSTMENT, "1", "-150.00"), (T.RECURRING, "1", "60.00"),
        ))
        assert posted(entry) == {
            "1100": (D("10.00"), D("0")),
            "4100": (D("50.00"), D("0")),
            "4500": (D("0"), D("60.00")),
        }

    def test_zero_lines_are_not_posted(self, blue_boutique):
        entry = post_invoice(invoice_with(blue_boutique, (T.TIME, "2", "100.00"), (T.RECURRING, "0", "35.00")))
        assert set(posted(entry)) == {"1100", "4100"}

    def test_invoice_without_lines_posts_its_total_as_consulting(self, blue_boutique):
        invoice = invoice_with(blue_boutique, total="500.00")
        assert posted(post_invoice(invoice)) == {"1100": (D("500.00"), D("0")), "4100": (D("0"), D("500.00"))}

    def test_lines_that_do_not_add_up_are_refused(self, blue_boutique):
        invoice = invoice_with(blue_boutique, (T.TIME, "2", "100.00"), total="250.00")
        with pytest.raises(InvoicePostingError, match="lines total 200.00"):
            post_invoice(invoice)
        assert current_posting_entry(invoice) is None

    def test_every_entry_balances(self, blue_boutique):
        entry = post_invoice(invoice_678(blue_boutique))
        assert sum(l.debit for l in entry.lines.all()) == sum(l.credit for l in entry.lines.all())

    def test_posting_twice_is_a_no_op(self, blue_boutique):
        invoice = invoice_678(blue_boutique)
        post_invoice(invoice)
        assert post_invoice(invoice) is None
        assert JournalEntry.objects.count() == 1


@pytest.mark.django_db
class TestReverseInvoice:
    def test_reversal_mirrors_the_posting(self, blue_boutique):
        invoice = invoice_678(blue_boutique)
        entry = post_invoice(invoice)
        reversal = reverse_invoice(invoice)

        assert posted(reversal) == {code: (cr, dr) for code, (dr, cr) in posted(entry).items()}
        for code in ("1100", "4100", "4500", "4900"):
            assert balance(code) == 0
        assert current_posting_entry(invoice) is None

    def test_reversal_uses_the_accounts_it_was_posted_to(self, blue_boutique, gl):
        """A legacy all-to-4000 posting is reversed on 4000, not re-split."""
        invoice = invoice_678(blue_boutique)
        legacy_posting(invoice)

        reverse_invoice(invoice)

        for code in ("1100", "4000", "4100", "4500", "4900"):
            assert balance(code) == 0

    def test_reversing_an_unposted_invoice_is_a_no_op(self, blue_boutique):
        assert reverse_invoice(invoice_678(blue_boutique)) is None


# =============================================================================
# Re-posting existing invoices
# =============================================================================

@pytest.mark.django_db
class TestRepostInvoice:
    def test_legacy_posting_is_split_on_its_original_date(self, blue_boutique):
        invoice = invoice_678(blue_boutique)
        original = legacy_posting(invoice)
        assert repost_needed(invoice)

        reversal, posting = repost_invoice(invoice)

        assert reversal.posted_at == posting.posted_at == original.posted_at
        assert balance("1100") == D("4482.38")      # AR untouched
        assert balance("4000") == 0
        assert balance("4100") == D("-2200.00")
        assert balance("4500") == D("-50.00")
        assert balance("4900") == D("-2232.38")
        assert current_posting_entry(invoice) == posting
        assert not repost_needed(invoice)

    def test_already_split_invoice_is_left_alone(self, blue_boutique):
        invoice = invoice_678(blue_boutique)
        post_invoice(invoice)
        assert repost_invoice(invoice) is None
        assert JournalEntry.objects.count() == 1

    def test_unposted_or_reversed_invoice_is_left_alone(self, blue_boutique):
        invoice = invoice_678(blue_boutique)
        legacy_posting(invoice)
        reverse_invoice(invoice)
        assert not repost_needed(invoice)
        assert repost_invoice(invoice) is None

    def test_reposted_invoice_can_still_be_voided(self, blue_boutique):
        invoice = invoice_678(blue_boutique)
        legacy_posting(invoice)
        repost_invoice(invoice)

        reverse_invoice(invoice)

        for code in ("1100", "4000", "4100", "4500", "4900"):
            assert balance(code) == 0


@pytest.mark.django_db
class TestRepostCommand:
    def run(self, *args):
        out = StringIO()
        call_command("repost_invoice_revenue", *args, stdout=out)
        return out.getvalue()

    def legacy_2025_and_2026(self, client):
        old = invoice_with(client, (T.EXPENSE, "1", "1759.68"), number="670", issued=date(2025, 12, 19))
        legacy_posting(old, when=datetime(2025, 12, 19))
        new = invoice_678(client)
        legacy_posting(new)
        return old, new

    def test_dry_run_reports_and_writes_nothing(self, blue_boutique):
        self.legacy_2025_and_2026(blue_boutique)
        entries = JournalEntry.objects.count()

        output = self.run("--since", "2026-01-01")

        assert "DRY RUN" in output and "1 to re-post" in output
        assert "Invoice 678" in output and "Invoice 670" not in output
        assert "4100:     2,200.00" in output   # balance change, credits positive
        assert "4000:    -4,482.38" in output
        assert JournalEntry.objects.count() == entries

    def test_apply_reposts_only_since_the_date_and_a_second_run_does_nothing(self, blue_boutique):
        old, new = self.legacy_2025_and_2026(blue_boutique)

        output = self.run("--since", "2026-01-01", "--apply")

        assert "Re-posted 1 invoice(s)." in output
        assert repost_needed(old)            # 2025 left as it was
        assert not repost_needed(new)
        assert balance("4000") == D("-1759.68")
        assert balance("1100") == D("6242.06")
        assert "0 to re-post" in self.run("--since", "2026-01-01", "--apply")

    def test_since_is_required(self, gl):
        with pytest.raises(CommandError):
            call_command("repost_invoice_revenue", stdout=StringIO())


# =============================================================================
# Client revenue account
# =============================================================================

@pytest.mark.django_db
class TestClientRevenueAccount:
    def migration(self):
        return importlib.import_module("billing.migrations.0008_client_revenue_account")

    def test_migration_links_clients_to_their_named_accounts(self, gl):
        bb = ClientFactory(name="Blue Boutique")
        other = ClientFactory(name="Keep Coming Back LLC")
        account = ChartOfAccount.objects.create(
            code="4100", name="Consulting Revenue - Blue Boutique", type=AccountType.INCOME
        )

        self.migration().add_revenue_accounts(apps, None)

        bb.refresh_from_db()
        other.refresh_from_db()
        assert bb.revenue_account == account
        assert other.revenue_account is None

    def test_migration_keeps_an_existing_choice_and_is_idempotent(self, gl, bb_revenue):
        chosen = ChartOfAccount.objects.create(code="4300", name="Consulting Revenue - Miscellaneous", type=AccountType.INCOME)
        bb = ClientFactory(name="Blue Boutique", revenue_account=chosen)

        self.migration().add_revenue_accounts(apps, None)
        self.migration().add_revenue_accounts(apps, None)

        bb.refresh_from_db()
        assert bb.revenue_account == chosen
        assert ChartOfAccount.objects.filter(code=gl_codes.HOSTING_REVENUE).count() == 1

    def test_client_form_offers_only_income_accounts(self, bb_revenue):
        offered = set(ClientForm().fields["revenue_account"].queryset.values_list("type", flat=True))
        assert offered == {AccountType.INCOME}


# =============================================================================
# Issuing through the view
# =============================================================================

@pytest.mark.django_db
class TestIssueView:
    def issue(self, client_http, invoice):
        from django.urls import reverse
        return client_http.post(
            reverse("billing:invoice_change_status", args=[invoice.pk, "issue"]), follow=True
        )

    def draft(self, client, *lines, total=None):
        invoice = invoice_with(client, *lines, total=total)
        invoice.status = InvoiceStatus.DRAFT
        invoice.save()
        return invoice

    def test_issuing_posts_by_line_type(self, logged_in, blue_boutique):
        invoice = self.draft(blue_boutique, (T.TIME, "2", "100.00"), (T.RECURRING, "1", "35.00"))

        self.issue(logged_in, invoice)

        invoice.refresh_from_db()
        assert invoice.status == InvoiceStatus.ISSUED
        assert posted(current_posting_entry(invoice)) == {
            "1100": (D("235.00"), D("0")), "4100": (D("0"), D("200.00")), "4500": (D("0"), D("35.00")),
        }

    def test_an_invoice_that_cannot_post_stays_a_draft(self, logged_in, blue_boutique):
        invoice = self.draft(blue_boutique, (T.TIME, "2", "100.00"), total="250.00")

        response = self.issue(logged_in, invoice)

        invoice.refresh_from_db()
        assert invoice.status == InvoiceStatus.DRAFT
        assert current_posting_entry(invoice) is None
        assert any("Invoice not issued" in str(m) for m in response.context["messages"])
