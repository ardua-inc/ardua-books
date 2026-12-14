"""
Closing the books through a date (3.3.19).

2025 kept changing after its return was filed (a repair, re-matching and
three late imports between January and December 2026). With the books closed
through a date, nothing dated on or before it can be created, changed or
deleted: journal entries, journal lines, bank transactions.
"""
from datetime import date, datetime, time
from datetime import timezone as dt_timezone
from decimal import Decimal as D
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError, connection, transaction
from django.urls import reverse

from accounting import gl_codes
from accounting.management.commands.release_check import check_locked_period
from accounting.models import BankTransaction, JournalEntry, JournalLine, PeriodLock
from accounting.period_lock import LockedPeriodError, closed_through, entry_date
from accounting.services.journal import JournalEntryService
from accounting.tests.helpers import deposit
from accounting.tests.test_csv_import import amex_csv, make_card, upload, message_texts

CLOSED = date(2025, 12, 31)


def at(d):
    return datetime.combine(d, time.min, tzinfo=dt_timezone.utc)


def refused(fn):
    """fn raises LockedPeriodError. In its own transaction: Django's delete
    runs without a savepoint, and the test itself runs in a transaction."""
    with pytest.raises(LockedPeriodError, match="closed through"):
        with transaction.atomic():
            fn()


def lock(through=CLOSED):
    call_command("lock_books", "--through", through.isoformat(), stdout=StringIO())


def manual_entry(gl, on, amount="100.00"):
    return JournalEntryService.create_manual_entry(
        at(on), "test", [(gl[gl_codes.REVENUE], D(amount), D(0)), (gl[gl_codes.OWNER_EQUITY], D(0), D(amount))]
    )


@pytest.fixture
def closed_2025(gl):
    """An entry on each side of the line, then the books closed through 2025."""
    entries = {"2025": manual_entry(gl, date(2025, 12, 31)), "2026": manual_entry(gl, date(2026, 1, 1))}
    lock()
    return entries


@pytest.mark.django_db
class TestJournalEntries:
    def test_nothing_is_locked_until_a_lock_is_set(self, gl):
        assert closed_through() is None
        manual_entry(gl, date(2020, 1, 1))

    def test_creating_an_entry_dated_in_the_closed_period_is_refused(self, closed_2025, gl):
        count = JournalEntry.objects.count()
        with pytest.raises(LockedPeriodError, match="closed through 2025-12-31"):
            manual_entry(gl, date(2025, 6, 30))
        assert JournalEntry.objects.count() == count

    def test_the_day_after_is_open(self, closed_2025, gl):
        manual_entry(gl, date(2026, 1, 1))

    def test_editing_a_closed_entry_is_refused(self, closed_2025):
        je = closed_2025["2025"]
        je.description = "changed"
        with pytest.raises(LockedPeriodError):
            je.save()

    def test_moving_an_entry_out_of_the_closed_period_is_refused(self, closed_2025):
        je = closed_2025["2025"]
        je.posted_at = at(date(2026, 2, 1))
        with pytest.raises(LockedPeriodError):
            je.save()

    def test_moving_an_entry_into_the_closed_period_is_refused(self, closed_2025):
        je = closed_2025["2026"]
        je.posted_at = at(date(2025, 12, 1))
        with pytest.raises(LockedPeriodError):
            je.save()

    def test_deleting_a_closed_entry_is_refused_including_queryset_delete(self, closed_2025):
        refused(closed_2025["2025"].delete)
        refused(JournalEntry.objects.filter(pk=closed_2025["2025"].pk).delete)
        assert JournalEntry.objects.filter(pk=closed_2025["2025"].pk).exists()

    def test_open_entries_can_still_be_edited_and_deleted(self, closed_2025):
        je = closed_2025["2026"]
        je.description = "changed"
        je.save()
        je.delete()

    def test_reversing_a_closed_entry_in_the_open_period_is_allowed(self, closed_2025):
        reversal = JournalEntryService.reverse_entry(closed_2025["2025"], at(date(2026, 1, 15)))
        assert entry_date(reversal.posted_at) == date(2026, 1, 15)

    def test_the_date_is_the_utc_date_of_posted_at(self, gl):
        lock(date(2025, 12, 31))
        with pytest.raises(LockedPeriodError):
            manual_entry_at(gl, datetime(2025, 12, 31, 23, 59, tzinfo=dt_timezone.utc))
        manual_entry_at(gl, datetime(2026, 1, 1, 0, 0, tzinfo=dt_timezone.utc))


def manual_entry_at(gl, when):
    return JournalEntryService.create_manual_entry(
        when, "test", [(gl[gl_codes.REVENUE], D("1.00"), D(0)), (gl[gl_codes.OWNER_EQUITY], D(0), D("1.00"))]
    )


@pytest.mark.django_db
class TestJournalLines:
    def test_adding_changing_or_deleting_a_line_of_a_closed_entry_is_refused(self, closed_2025, gl):
        je = closed_2025["2025"]
        with pytest.raises(LockedPeriodError):
            JournalLine.objects.create(entry=je, account=gl[gl_codes.CASH], debit=D("1"))
        line = je.lines.first()
        line.debit += 1
        with pytest.raises(LockedPeriodError):
            line.save()
        refused(line.delete)

    def test_moving_a_line_from_a_closed_entry_to_an_open_one_is_refused(self, closed_2025):
        line = closed_2025["2025"].lines.first()
        line.entry = closed_2025["2026"]
        with pytest.raises(LockedPeriodError):
            line.save()


@pytest.mark.django_db
class TestBankTransactions:
    def test_closed_bank_transactions_cannot_be_created_changed_or_deleted(self, checking):
        txn = deposit(checking, "50.00", when=date(2025, 11, 3))
        lock()
        with pytest.raises(LockedPeriodError):
            deposit(checking, "75.00", when=date(2025, 12, 1))
        txn.description = "changed"
        with pytest.raises(LockedPeriodError):
            txn.save()
        refused(BankTransaction.objects.filter(pk=txn.pk).delete)
        deposit(checking, "75.00", when=date(2026, 1, 2))

    def test_csv_import_skips_closed_rows_lists_them_and_imports_the_rest(self, client, db, gl):
        from conftest import ChartOfAccountFactory, UserFactory
        from accounting.models import AccountType

        client.force_login(UserFactory())
        amex = make_card("CC_CHARGES_POSITIVE")
        offset = ChartOfAccountFactory(type=AccountType.EXPENSE)
        lock()

        response = upload(client, amex, offset, amex_csv(
            ("12/31/2025", "DIGITALOCEAN.COM", "24.23"),
            ("01/02/2026", "OPENAI", "20.00"),
        ))

        assert list(BankTransaction.objects.filter(bank_account=amex).values_list("description", flat=True)) == ["OPENAI"]
        texts = message_texts(response)
        assert any("Not imported: 1 transaction(s) dated on or before 2025-12-31" in t and "DIGITALOCEAN" in t for t in texts)
        assert any("Imported 1 transaction(s)" in t for t in texts)


@pytest.mark.django_db
class TestRefusalInTheBrowser:
    def test_a_refused_manual_entry_shows_the_reason_on_the_form(self, closed_2025, gl, logged_in):
        count = JournalEntry.objects.count()
        response = logged_in.post(
            reverse("accounting:journal_create"),
            {
                "date": "2025-06-30", "memo": "late adjustment",
                "lines-TOTAL_FORMS": "2", "lines-INITIAL_FORMS": "0",
                "lines-MIN_NUM_FORMS": "0", "lines-MAX_NUM_FORMS": "1000",
                "lines-0-account": gl[gl_codes.REVENUE].pk, "lines-0-debit": "10.00", "lines-0-credit": "",
                "lines-1-account": gl[gl_codes.OWNER_EQUITY].pk, "lines-1-debit": "", "lines-1-credit": "10.00",
            },
        )
        assert response.status_code == 200
        assert "closed through 2025-12-31" in response.content.decode()
        assert JournalEntry.objects.count() == count


class TestMiddleware:
    """Views that do not catch the refusal get a message and a redirect, not a 500."""

    def call(self, referer):
        from django.contrib.messages.storage.fallback import FallbackStorage
        from django.test import RequestFactory

        from ardua_books.middleware import LockedPeriodMiddleware

        request = RequestFactory().post("/accounting/x/", HTTP_REFERER=referer)
        request.session = {}
        request._messages = FallbackStorage(request)
        middleware = LockedPeriodMiddleware(lambda r: None)
        return request, middleware.process_exception(request, LockedPeriodError("The books are closed through 2025-12-31"))

    def test_redirects_back_with_the_message(self):
        request, response = self.call("http://testserver/accounting/journal/new/")
        assert response.status_code == 302 and response["Location"] == "http://testserver/accounting/journal/new/"
        assert [str(m) for m in request._messages] == ["The books are closed through 2025-12-31"]

    def test_a_foreign_referer_is_not_followed(self):
        _, response = self.call("https://evil.example/phish")
        assert response["Location"] == "/"

    def test_other_exceptions_pass_through(self):
        from ardua_books.middleware import LockedPeriodMiddleware

        assert LockedPeriodMiddleware(lambda r: None).process_exception(None, ValueError("x")) is None


@pytest.mark.django_db
class TestLockCommand:
    def run(self, *args):
        out = StringIO()
        call_command("lock_books", *args, stdout=out)
        return out.getvalue()

    def test_lock_records_a_fingerprint_and_history(self, closed_2025):
        lock_row = PeriodLock.objects.order_by("-id").first()
        assert lock_row.closed_through == CLOSED
        assert len(lock_row.fingerprint) == 64
        assert lock_row.balances["entries"] == 1
        assert "Closed through 2025-12-31" in self.run("--show")

    def test_unlock_reopens_and_keeps_the_history(self, closed_2025, gl):
        self.run("--unlock", "--note", "fix")
        assert closed_through() is None
        manual_entry(gl, date(2025, 6, 30))
        assert PeriodLock.objects.count() == 2

    def test_unlocking_unlocked_books_is_an_error(self, gl):
        with pytest.raises(CommandError, match="not locked"):
            self.run("--unlock")

    def test_moving_the_lock_earlier_needs_a_flag(self, closed_2025):
        with pytest.raises(CommandError, match="--allow-earlier"):
            self.run("--through", "2025-06-30")
        self.run("--through", "2025-06-30", "--allow-earlier")
        assert closed_through() == date(2025, 6, 30)

    def test_one_action_is_required(self, gl):
        with pytest.raises(CommandError):
            self.run()


@pytest.mark.django_db
class TestReleaseCheck:
    def test_not_locked_passes(self, gl):
        assert check_locked_period() == (True, "books not locked")

    def test_unchanged_period_passes(self, closed_2025):
        ok, detail = check_locked_period()
        assert ok and "closed through 2025-12-31, unchanged" in detail

    def test_a_change_that_bypassed_the_app_fails_and_names_the_account(self, closed_2025, gl):
        if connection.vendor == "postgresql":
            pytest.skip("PostgreSQL's trigger refuses the bypass itself (TestPostgresTrigger).")
        JournalLine.objects.filter(entry=closed_2025["2025"], debit__gt=0).update(debit=D("150.00"))
        ok, detail = check_locked_period()
        assert not ok
        assert f"{gl_codes.REVENUE}: debits 100.00 -> 150.00" in detail

    def test_release_check_reports_the_line(self, closed_2025):
        out = StringIO()
        call_command("release_check", stdout=out)
        assert "OK    locked period" in out.getvalue()


@pytest.mark.django_db
@pytest.mark.skipif(connection.vendor != "postgresql", reason="The trigger exists only on PostgreSQL (CI, production).")
class TestPostgresTrigger:
    """What the app's signals cannot see: QuerySet.update() and raw SQL."""

    def refused(self, fn):
        with pytest.raises(DatabaseError, match="closed through 2025-12-31"):
            with transaction.atomic():
                fn()

    def test_update_of_closed_lines_entries_and_transactions_is_refused(self, closed_2025, checking):
        txn = deposit(checking, "50.00", when=date(2026, 1, 5))
        self.refused(lambda: JournalLine.objects.filter(entry=closed_2025["2025"]).update(debit=D("1")))
        self.refused(lambda: JournalEntry.objects.filter(pk=closed_2025["2025"].pk).update(description="x"))
        self.refused(lambda: BankTransaction.objects.filter(pk=txn.pk).update(date=date(2025, 12, 30)))

    def test_raw_sql_insert_and_delete_are_refused(self, closed_2025, gl):
        with connection.cursor() as cursor:
            self.refused(lambda: cursor.execute(
                "INSERT INTO accounting_journalentry (posted_at, description, is_manual) VALUES (%s, 'x', false)",
                [at(date(2025, 3, 1))],
            ))
            self.refused(lambda: cursor.execute(
                "DELETE FROM accounting_journalline WHERE entry_id = %s", [closed_2025["2025"].pk]
            ))

    def test_open_period_updates_still_work(self, closed_2025):
        JournalEntry.objects.filter(pk=closed_2025["2026"].pk).update(description="fine")
