"""
post_journal_entry: posting a reviewed entry from a JSON spec (3.3.19).
"""
import json
from datetime import date
from decimal import Decimal as D
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from accounting import gl_codes
from accounting.models import AccountType, ChartOfAccount, JournalEntry
from accounting.period_lock import LockedPeriodError, entry_date


def run(tmp_path, spec, *args):
    path = tmp_path / "entry.json"
    path.write_text(json.dumps(spec))
    out = StringIO()
    call_command("post_journal_entry", str(path), *args, stdout=out)
    return out.getvalue()


@pytest.fixture
def spec(gl):
    return {
        "date": "2025-12-31",
        "description": "Equipment",
        "create_accounts": [{"code": "1500", "name": "Equipment", "type": "ASSET"}],
        "expect": [{"to": "2025-12-31", "balances": {gl_codes.OWNER_EQUITY: "0.00"}}],
        "lines": [
            {"account": "1500", "debit": "1000.00"},
            {"account": gl_codes.OWNER_EQUITY, "credit": "1000.00"},
        ],
    }


@pytest.mark.django_db
class TestPostJournalEntry:
    def test_dry_run_shows_the_entry_and_writes_nothing(self, tmp_path, spec):
        output = run(tmp_path, spec)
        assert "DRY RUN" in output and "create account 1500 Equipment" in output
        assert "1 expected balance(s) match" in output
        assert not ChartOfAccount.objects.filter(code="1500").exists()
        assert JournalEntry.objects.count() == 0

    def test_apply_creates_the_accounts_and_a_manual_entry_on_the_date(self, tmp_path, spec):
        output = run(tmp_path, spec, "--apply")
        je = JournalEntry.objects.get()
        assert f"Posted JE #{je.id}" in output
        assert je.is_manual and entry_date(je.posted_at) == date(2025, 12, 31)
        assert {(l.account.code, l.debit, l.credit) for l in je.lines.all()} == {
            ("1500", D("1000.00"), D("0")), (gl_codes.OWNER_EQUITY, D("0"), D("1000.00")),
        }

    def test_a_changed_balance_refuses_to_post(self, tmp_path, spec, gl):
        from accounting.services.journal import JournalEntryService

        JournalEntryService.create_manual_entry(
            date(2025, 6, 1), "moved", [(gl[gl_codes.REVENUE], D("5"), 0), (gl[gl_codes.OWNER_EQUITY], 0, D("5"))]
        )
        with pytest.raises(CommandError, match="changed since this entry was drafted"):
            run(tmp_path, spec, "--apply")
        assert not ChartOfAccount.objects.filter(code="1500").exists()

    def test_unbalanced_lines_are_refused(self, tmp_path, spec):
        spec["lines"][1]["credit"] = "62269.99"
        with pytest.raises(CommandError, match="do not equal"):
            run(tmp_path, spec, "--apply")
        assert JournalEntry.objects.count() == 0

    def test_an_existing_account_with_another_name_is_refused(self, tmp_path, spec):
        ChartOfAccount.objects.create(code="1500", name="Furniture", type=AccountType.ASSET)
        with pytest.raises(CommandError, match="exists as 'Furniture'"):
            run(tmp_path, spec)

    def test_an_existing_matching_account_is_reused(self, tmp_path, spec):
        ChartOfAccount.objects.create(code="1500", name="Equipment", type=AccountType.ASSET)
        run(tmp_path, spec, "--apply")
        assert ChartOfAccount.objects.filter(code="1500").count() == 1

    def test_an_unknown_account_is_refused(self, tmp_path, spec):
        spec["lines"][0]["account"] = "9999"
        with pytest.raises(CommandError, match="9999 does not exist"):
            run(tmp_path, spec)

    def test_more_than_two_decimals_are_refused(self, tmp_path, spec):
        spec["lines"][0]["debit"] = "1.005"
        with pytest.raises(CommandError, match="two decimal places"):
            run(tmp_path, spec)

    def test_a_closed_period_is_refused(self, tmp_path, spec):
        call_command("lock_books", "--through", "2025-12-31", stdout=StringIO())
        with pytest.raises(LockedPeriodError):
            run(tmp_path, spec)
