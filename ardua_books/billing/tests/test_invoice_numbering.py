"""
Invoice numbering (Invoice.next_invoice_number, assigned in Invoice.save).

The scheme follows the most recently created numbered invoice:
  plain       "678" -> "679", zero-padding kept ("00668" -> "00669")
  year-based  "2026-007" -> "2026-008", restarting at "<year>-001" for the
              first invoice issued in a new year
Free-form numbers ("INV-3") are ignored. Production on 2026-12-11 held plain
numbers 663-678 only; TestProductionNumbers pins that the next one is 679.

Before 3.3.13 the generator scanned every invoice in Python, returned
str(max + 1) of the last digit group (so "2026-007" -> "8" and "00668" ->
"669"), and nothing stopped two saves from taking the same number.
"""
import threading
from datetime import date, timedelta

import pytest
from django.db import connection, connections, transaction

from billing.forms import InvoiceCreateForm
from billing.models import Invoice, InvoiceStatus
from conftest import ClientFactory

TODAY = date.today()


def make(number="", *, issue_date=TODAY, status=InvoiceStatus.ISSUED, client=None):
    """An invoice with number (blank = auto-assigned). ISSUED by default so the
    one-draft-per-client rule never gets in the way."""
    return Invoice.objects.create(
        client=client or ClientFactory(),
        invoice_number=number,
        issue_date=issue_date,
        due_date=issue_date + timedelta(days=30),
        status=status,
    )


def next_number(year=None):
    return Invoice.next_invoice_number(year=year)


@pytest.mark.django_db
class TestPlainNumbers:
    def test_first_invoice_ever_is_1(self):
        assert make().invoice_number == "1"

    def test_increments_the_highest_number(self):
        make("41")
        assert make().invoice_number == "42"

    def test_compares_numerically_not_as_text(self):
        make("99")
        make("100")
        make("98")  # most recent, but not the highest
        assert next_number() == "101"

    @pytest.mark.parametrize(
        "highest, expected",
        [("00668", "00669"), ("0009", "0010"), ("0999", "1000"), ("999", "1000"), ("678", "679")],
    )
    def test_keeps_zero_padding(self, highest, expected):
        make(highest)
        assert next_number() == expected

    def test_gaps_are_not_filled(self):
        make("10")
        make("15")
        assert next_number() == "16"

    def test_void_invoices_keep_their_number(self):
        make("20", status=InvoiceStatus.VOID)
        assert next_number() == "21"

    def test_free_form_numbers_are_ignored(self):
        make("41")
        make("INV-900")
        make("2025-POST01")
        make("12345678901234567890123")  # too long for a bigint: ignored, not an error
        assert next_number() == "42"

    def test_only_free_form_numbers_starts_at_1(self):
        make("INV-900")
        assert next_number() == "1"

    def test_explicit_number_is_kept(self):
        assert make("00668").invoice_number == "00668"

    def test_blanked_number_on_an_existing_invoice_is_reassigned(self):
        make("50")
        invoice = make("51")
        invoice.invoice_number = ""
        invoice.save()
        # The row still holds 51 until the update lands, so a blanked number
        # takes a fresh one, as a new invoice would; numbers are never reused.
        assert invoice.invoice_number == "52"


@pytest.mark.django_db
class TestYearNumbers:
    def test_increments_within_the_year(self):
        make("2026-007", issue_date=date(2026, 3, 1))
        assert make(issue_date=date(2026, 4, 1)).invoice_number == "2026-008"

    def test_keeps_the_year_prefix_and_padding(self):
        make("2026-099", issue_date=date(2026, 3, 1))
        assert next_number(2026) == "2026-100"

    def test_keeps_a_wider_suffix(self):
        make("2026-00041", issue_date=date(2026, 3, 1))
        assert next_number(2026) == "2026-00042"

    def test_rollover_restarts_at_001(self):
        make("2026-117", issue_date=date(2026, 12, 30))
        assert make(issue_date=date(2027, 1, 2)).invoice_number == "2027-001"

    def test_the_year_comes_from_the_issue_date(self):
        make("2026-117", issue_date=date(2026, 12, 30))
        make("2027-001", issue_date=date(2027, 1, 2))
        # A late invoice dated in the old year continues the old sequence.
        assert make(issue_date=date(2026, 12, 31)).invoice_number == "2026-118"

    def test_other_years_do_not_raise_this_years_sequence(self):
        make("2025-500", issue_date=date(2025, 6, 1))
        make("2026-003", issue_date=date(2026, 6, 1))
        assert next_number(2026) == "2026-004"

    def test_default_year_is_today(self):
        make(f"{TODAY.year}-001")
        assert next_number() == f"{TODAY.year}-002"


@pytest.mark.django_db
class TestSchemeSelection:
    def test_follows_the_most_recent_numbered_invoice(self):
        make("678")
        make(f"{TODAY.year}-001")
        assert next_number() == f"{TODAY.year}-002"

    def test_back_to_plain_after_a_plain_one(self):
        make(f"{TODAY.year}-001")
        make("678")
        assert next_number() == "679"

    def test_free_form_latest_does_not_change_the_scheme(self):
        make("678")
        make("INV-1")
        assert next_number() == "679"


@pytest.mark.django_db
class TestProductionNumbers:
    """Production as read (books_readonly) on 2026-12-11: plain 663-678,
    created out of order by the QuickBooks import (668 before 665)."""

    def test_next_production_number_is_679(self):
        for n in ["663", "664", "666", "667", "668", "665", "669", *map(str, range(670, 679))]:
            make(n)
        assert make().invoice_number == "679"


@pytest.mark.django_db
class TestCreateForm:
    def test_number_is_shown_but_not_prefilled(self):
        make("678")
        form = InvoiceCreateForm()

        assert "invoice_number" not in form.initial
        assert form.fields["invoice_number"].widget.attrs["placeholder"].startswith("679")
        assert 'placeholder="679 (assigned on save)"' in str(form["invoice_number"])

    def test_two_forms_opened_together_get_different_numbers(self):
        make("678")
        clients = [ClientFactory(), ClientFactory()]
        forms = [
            InvoiceCreateForm(data={"client": c.pk, "invoice_number": "", "issue_date": TODAY.isoformat()})
            for c in clients
        ]
        saved = []
        for form in forms:
            assert form.is_valid(), form.errors
            invoice = form.save(commit=False)
            invoice.due_date = TODAY
            invoice.save()
            saved.append(invoice.invoice_number)

        assert saved == ["679", "680"]


# --- concurrency (Postgres: the advisory lock) --------------------------------

postgres_only = pytest.mark.skipif(
    connection.vendor != "postgresql", reason="advisory lock is Postgres-only"
)


def _in_thread(target, results, index):
    try:
        results[index] = target()
    except Exception as exc:  # reported by the test, not swallowed
        results[index] = exc
    finally:
        connections.close_all()


@postgres_only
@pytest.mark.django_db(transaction=True)
class TestConcurrency:
    def test_a_second_save_waits_for_the_first_transaction(self):
        """Deterministic: A assigns a number and holds its transaction open; B
        must block until A commits, then take the next number."""
        make("678")
        client_a, client_b = ClientFactory(), ClientFactory()
        a_saved, a_release = threading.Event(), threading.Event()
        results = [None, None]

        def first():
            with transaction.atomic():
                number = make(client=client_a).invoice_number
                a_saved.set()
                assert a_release.wait(10)
            return number

        def second():
            assert a_saved.wait(10)
            return make(client=client_b).invoice_number

        threads = [
            threading.Thread(target=_in_thread, args=(first, results, 0)),
            threading.Thread(target=_in_thread, args=(second, results, 1)),
        ]
        for t in threads:
            t.start()
        assert a_saved.wait(10)
        threads[1].join(timeout=1.0)
        assert threads[1].is_alive(), "B finished while A still held the lock"

        a_release.set()
        for t in threads:
            t.join(timeout=10)

        assert results == ["679", "680"]

    def test_many_simultaneous_saves_get_distinct_consecutive_numbers(self):
        make("678")
        clients = [ClientFactory() for _ in range(8)]
        start = threading.Barrier(len(clients))
        results = [None] * len(clients)

        def create(client):
            def run():
                start.wait(10)
                return make(client=client).invoice_number
            return run

        threads = [
            threading.Thread(target=_in_thread, args=(create(c), results, i))
            for i, c in enumerate(clients)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)

        errors = [r for r in results if isinstance(r, Exception)]
        assert not errors, errors
        assert sorted(results, key=int) == [str(n) for n in range(679, 687)]
