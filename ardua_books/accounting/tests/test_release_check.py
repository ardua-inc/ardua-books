"""
release_check: the read-only post-deploy check (3.3.15).

Each check passes on a healthy database and fails, with exit status 1 and a
FAIL line naming the problem, when its invariant is broken. The command
writes nothing: on PostgreSQL its transaction is READ ONLY, so a write
inside it is refused by the database.
"""

from datetime import date, timedelta
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError, connection

from accounting.forms import CSVImportForm
from accounting.management.commands import release_check
from accounting.management.readonly import read_only_transaction
from accounting.models import AccountType, BankAccountType, ChartOfAccount
from billing.models import Invoice, InvoiceStatus
from conftest import BankAccountFactory, ChartOfAccountFactory, ClientFactory


def run():
    """(exit_ok, output). exit_ok is False when the command raised CommandError."""
    out = StringIO()
    try:
        call_command("release_check", stdout=out)
    except CommandError as exc:
        return False, out.getvalue() + str(exc)
    return True, out.getvalue()


def line(output, check):
    """The OK/FAIL line for check."""
    return next(l for l in output.splitlines() if l[6:].startswith(check))


def invoice(number):
    return Invoice.objects.create(
        client=ClientFactory(),
        invoice_number=number,
        issue_date=date.today(),
        due_date=date.today() + timedelta(days=30),
        status=InvoiceStatus.ISSUED,
    )


@pytest.fixture
def books(db):
    """A small healthy book: one card, one checking account, a few categories,
    and production's invoice numbering (plain, up to 678)."""
    BankAccountFactory(type=BankAccountType.CREDIT_CARD, account=ChartOfAccountFactory(type=AccountType.LIABILITY))
    BankAccountFactory(type=BankAccountType.CHECKING, account=ChartOfAccountFactory(type=AccountType.ASSET))
    ChartOfAccountFactory(type=AccountType.EXPENSE)
    ChartOfAccountFactory(type=AccountType.EQUITY)
    for n in ("676", "677", "678"):
        invoice(n)


class TestHealthy:
    def test_all_checks_pass(self, books):
        ok, output = run()

        assert ok, output
        assert output.startswith("Ardua Books ")
        assert "commit    " in output
        assert line(output, "migrations").startswith("OK")
        assert line(output, "offset accounts").startswith("OK")
        assert "2 bank/card account(s) excluded" in line(output, "offset accounts")
        assert line(output, "invoice number").startswith("OK")
        assert "next 679; latest 678 (plain); 3 invoice(s)" in line(output, "invoice number")
        assert output.rstrip().endswith("All checks passed.")

    def test_empty_database_passes(self, db):
        ok, output = run()

        assert ok, output
        assert "next 1 (0 invoice(s), none numbered yet)" in line(output, "invoice number")

    def test_reports_the_version(self, books, settings):
        settings.VERSION = "9.9.9"
        settings.APP_VERSION = "abc123"
        settings.APP_COMMIT_DATE = "2026-12-12T13:13:00Z"

        _, output = run()

        assert output.splitlines()[:2] == [
            "Ardua Books 9.9.9",
            "commit    abc123 2026-12-12T13:13:00Z",
        ]

    def test_year_based_numbering_passes(self, db):
        invoice(f"{date.today().year}-007")

        ok, output = run()

        assert ok, output
        assert f"next {date.today().year}-008" in line(output, "invoice number")

    def test_writes_nothing(self, books):
        before = (Invoice.objects.count(), ChartOfAccount.objects.count())
        run()
        assert (Invoice.objects.count(), ChartOfAccount.objects.count()) == before


class TestFailures:
    def test_bank_account_offered_as_an_offset_fails(self, books, monkeypatch):
        monkeypatch.setattr(
            release_check,
            "offset_account_forms",
            lambda: {"CSVImportForm": ChartOfAccount.objects.all()},
        )

        ok, output = run()

        assert not ok
        assert line(output, "offset accounts").startswith("FAIL")
        assert "CSVImportForm offers bank/card" in output
        assert "1 check(s) failed: offset accounts" in output

    def test_inactive_account_offered_fails(self, books, monkeypatch):
        ChartOfAccountFactory(type=AccountType.EXPENSE, is_active=False, code="6999")
        monkeypatch.setattr(
            release_check,
            "offset_account_forms",
            lambda: {"CSVImportForm": ChartOfAccount.objects.filter(bank_account__isnull=True)},
        )

        ok, output = run()

        assert not ok
        assert "CSVImportForm offers inactive 6999" in output

    def test_real_forms_are_the_ones_checked(self, books):
        """The check reads the live form fields, not a copy of their rule."""
        forms = release_check.offset_account_forms()

        assert set(forms) == {"CSVImportForm", "RecategorizeForm", "BulkRecategorizeForm", "UnmatchForm"}
        assert list(forms["CSVImportForm"]) == list(CSVImportForm().fields["offset_account"].queryset)

    def test_taken_invoice_number_fails(self, books, monkeypatch):
        monkeypatch.setattr(Invoice, "next_invoice_number", staticmethod(lambda year=None: "678"))

        ok, output = run()

        assert not ok
        assert "next would be 678, which is already taken" in line(output, "invoice number")

    def test_scheme_change_fails(self, books, monkeypatch):
        monkeypatch.setattr(Invoice, "next_invoice_number", staticmethod(lambda year=None: "2026-001"))

        ok, output = run()

        assert not ok
        assert "next would be 2026-001 (year-based), but latest is 678 (plain)" in output

    def test_lost_zero_padding_fails(self, db, monkeypatch):
        invoice("00668")
        monkeypatch.setattr(Invoice, "next_invoice_number", staticmethod(lambda year=None: "669"))

        ok, output = run()

        assert not ok
        assert "losing the zero-padding of latest 00668" in output

    def test_unapplied_migration_fails(self, books, monkeypatch):
        class FakeMigration:
            app_label, name = "billing", "9999_pending"

        monkeypatch.setattr(
            release_check.MigrationExecutor, "migration_plan", lambda self, targets: [(FakeMigration, False)]
        )

        ok, output = run()

        assert not ok
        assert "1 unapplied: billing.9999_pending" in line(output, "migrations")

    def test_a_crashing_check_fails_without_hiding_the_others(self, books, monkeypatch):
        def boom():
            raise RuntimeError("kaboom")

        monkeypatch.setattr(
            release_check, "CHECKS", [("migrations", boom), *release_check.CHECKS[1:]]
        )

        ok, output = run()

        assert not ok
        assert "error: RuntimeError: kaboom" in line(output, "migrations")
        assert line(output, "offset accounts").startswith("OK")
        assert line(output, "invoice number").startswith("OK")


@pytest.mark.django_db
def test_a_database_error_in_one_check_does_not_abort_the_others(monkeypatch):
    """On PostgreSQL a failed query aborts the transaction; each check runs in
    its own savepoint so the checks after it still report their own result."""
    def bad_sql():
        with connection.cursor() as cursor:
            cursor.execute("SELECT * FROM no_such_table_release_check")

    monkeypatch.setattr(
        release_check, "CHECKS", [("migrations", bad_sql), *release_check.CHECKS[1:]]
    )

    ok, output = run()

    assert not ok
    assert "no_such_table_release_check" in line(output, "migrations")
    assert line(output, "offset accounts").startswith("OK")
    assert line(output, "invoice number").startswith("OK")


@pytest.mark.skipif(connection.vendor != "postgresql", reason="READ ONLY is PostgreSQL-only")
@pytest.mark.django_db
def test_read_only_transaction_refuses_writes():
    before = ChartOfAccount.objects.count()
    with pytest.raises(DatabaseError, match="read-only transaction"):
        with read_only_transaction():
            ChartOfAccountFactory(type=AccountType.EXPENSE)
    assert ChartOfAccount.objects.count() == before
    # The enclosing transaction is writable again afterwards.
    ChartOfAccountFactory(type=AccountType.EXPENSE)
    assert ChartOfAccount.objects.count() == before + 1
