"""
Post a reviewed journal entry from a JSON spec (3.3.19).

Any manual entry a person has reviewed as a file, rather than typed into
the manual-entry screen. Specs carrying tax-return figures are kept outside
this (public) repository and copied to the server when they are posted.

    python manage.py post_journal_entry SPEC.json            # dry run
    python manage.py post_journal_entry SPEC.json --apply    # post it

Spec:
    {
      "date": "2025-12-31",
      "description": "...",
      "create_accounts": [{"code": "1500", "name": "Equipment", "type": "ASSET"}],
      "expect": [
        {"to": "2025-12-31", "balances": {"3000": "-1000.00"}},
        {"from": "2025-01-01", "to": "2025-12-31", "balances": {"6040": "500.00"}}
      ],
      "lines": [{"account": "1500", "debit": "1000.00"}, {"account": "3000", "credit": "..."}]
    }

"expect" is what the entry was drafted against: balances (debits less
credits) over a date range. If any differs now -- something changed after
the draft was reviewed -- nothing is posted. Accounts in create_accounts are
created if missing; one that exists with another name or type is refused.
The entry is manual (is_manual) and goes through the manual-entry checks:
balanced, one side per line, no bank or card accounts. A closed period is
refused (accounting.period_lock): unlock first.
"""
import json
from datetime import date, datetime, time
from datetime import timezone as dt_timezone
from decimal import Decimal, InvalidOperation

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Sum

from accounting.models import AccountType, ChartOfAccount, JournalLine
from accounting.period_lock import check_dates
from accounting.services.journal import JournalEntryService


def amount(value, where):
    try:
        d = Decimal(str(value or "0"))
    except InvalidOperation:
        raise CommandError(f"{where}: {value!r} is not an amount.")
    if d != d.quantize(Decimal("0.01")):
        raise CommandError(f"{where}: {value} has more than two decimal places.")
    return d


def balance(code, from_date, to_date):
    lines = JournalLine.objects.filter(account__code=code, entry__posted_at__date__lte=to_date)
    if from_date:
        lines = lines.filter(entry__posted_at__date__gte=from_date)
    sums = lines.aggregate(d=Sum("debit"), c=Sum("credit"))
    return (sums["d"] or Decimal("0")) - (sums["c"] or Decimal("0"))


class Command(BaseCommand):
    help = "Post a reviewed journal entry from a JSON spec (dry run unless --apply)."

    def add_arguments(self, parser):
        parser.add_argument("spec", help="Path to the JSON spec.")
        parser.add_argument("--apply", action="store_true", help="Post the entry.")

    def handle(self, *args, spec, apply, **options):
        out = self.stdout.write
        try:
            with open(spec) as f:
                data = json.load(f)
            posted_on = date.fromisoformat(data["date"])
            description = data["description"].strip()
            lines_spec = data["lines"]
        except (OSError, ValueError, KeyError) as exc:
            raise CommandError(f"Cannot read {spec}: {exc}")
        if not description:
            raise CommandError("The spec needs a description.")
        check_dates("this entry", posted_on)

        out(("POSTING" if apply else "DRY RUN: nothing will be posted") + f". {spec}")
        out(f"Entry dated {posted_on}: {description}")
        out("")

        # 1. Accounts to create: missing, or already there exactly as specified.
        to_create = []
        for acct in data.get("create_accounts", []):
            code, name, kind = acct["code"], acct["name"], acct["type"]
            if kind not in AccountType.values:
                raise CommandError(f"Account {code}: type {kind!r} is not one of {', '.join(AccountType.values)}.")
            existing = ChartOfAccount.objects.filter(code=code).first()
            if existing is None:
                to_create.append(ChartOfAccount(code=code, name=name, type=kind, is_active=True))
                out(f"  create account {code} {name} ({kind})")
            elif (existing.name, existing.type, existing.is_active) != (name, kind, True):
                raise CommandError(
                    f"Account {code} exists as {existing.name!r} ({existing.type}, "
                    f"{'active' if existing.is_active else 'inactive'}), not {name!r} ({kind}, active)."
                )
            else:
                out(f"  account {code} {name} already exists")

        # 2. The balances the entry was drafted against.
        stale = []
        for block in data.get("expect", []):
            from_date = date.fromisoformat(block["from"]) if block.get("from") else None
            to_date = date.fromisoformat(block["to"])
            for code, expected in sorted(block["balances"].items()):
                actual = balance(code, from_date, to_date)
                if actual != amount(expected, f"expect {code}"):
                    span = f"{from_date} to {to_date}" if from_date else f"through {to_date}"
                    stale.append(f"{code} {span}: expected {expected}, now {actual}")
        if stale:
            for s in stale:
                out(self.style.ERROR(f"  ! {s}"))
            raise CommandError("The books changed since this entry was drafted; nothing posted. Redraft it.")
        n_expect = sum(len(b["balances"]) for b in data.get("expect", []))
        out(f"  {n_expect} expected balance(s) match the books")
        out("")

        # 3. The lines.
        known = {a.code: a for a in ChartOfAccount.objects.filter(code__in=[l["account"] for l in lines_spec])}
        known.update({a.code: a for a in to_create})
        lines = []
        for i, spec_line in enumerate(lines_spec, 1):
            code = spec_line["account"]
            if code not in known:
                raise CommandError(f"Line {i}: account {code} does not exist and is not in create_accounts.")
            lines.append((known[code], amount(spec_line.get("debit"), f"line {i}"), amount(spec_line.get("credit"), f"line {i}")))
        debits = sum(d for _, d, _ in lines)
        credits = sum(c for _, _, c in lines)
        out(f"  {'Account':46}{'Debit':>14}{'Credit':>14}")
        for account, debit, credit in lines:
            out(f"  {account.code + ' ' + account.name:46}{(f'{debit:,.2f}' if debit else ''):>14}{(f'{credit:,.2f}' if credit else ''):>14}")
        out(f"  {'Total':46}{debits:>14,.2f}{credits:>14,.2f}")
        if debits != credits:
            raise CommandError(f"Debits ({debits}) do not equal credits ({credits}).")
        out("")

        if not apply:
            out("Dry run: nothing was posted. Re-run with --apply to post it.")
            return

        posted_at = datetime.combine(posted_on, time.min, tzinfo=dt_timezone.utc)
        with transaction.atomic():
            for account in to_create:
                account.save()
            # Resolve the new accounts' primary keys for the manual-entry checks.
            lines = [(ChartOfAccount.objects.get(code=a.code), d, c) for a, d, c in lines]
            entry = JournalEntryService.create_manual_entry(posted_at, description, lines)
        out(self.style.SUCCESS(f"Posted JE #{entry.id} dated {posted_on} ({len(lines)} lines, {debits:,.2f})."))
