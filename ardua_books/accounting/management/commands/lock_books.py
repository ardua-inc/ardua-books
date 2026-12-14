"""
Close the books through a date, reopen them, or show the lock (3.3.19).

    python manage.py lock_books --show
    python manage.py lock_books --through 2025-12-31 --note "2025 return filed"
    python manage.py lock_books --unlock --note "Correcting the Amex refund"

Locking records a fingerprint of every balance through the date; release_check
compares against it on each deploy. Moving the date earlier than the current
lock needs --allow-earlier, since it reopens part of a closed period. Every
lock and unlock is a new PeriodLock row: the history stays in the database.
See accounting.period_lock.
"""
from datetime import date

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from accounting.models import PeriodLock
from accounting.period_lock import closed_through, fingerprint, period_balances


class Command(BaseCommand):
    help = "Close the books through a date (--through), reopen them (--unlock), or --show the lock."

    def add_arguments(self, parser):
        action = parser.add_mutually_exclusive_group(required=True)
        action.add_argument("--through", type=date.fromisoformat, help="Close the books through this date (YYYY-MM-DD).")
        action.add_argument("--unlock", action="store_true", help="Reopen every period.")
        action.add_argument("--show", action="store_true", help="Print the lock in force and its history.")
        parser.add_argument("--note", default="", help="Why (stored with the lock).")
        parser.add_argument("--allow-earlier", action="store_true",
                            help="Allow a date earlier than the current lock.")

    def handle(self, *args, through, unlock, show, note, allow_earlier, **options):
        out = self.stdout.write
        if show:
            history = list(PeriodLock.objects.order_by("-id")[:10])
            if not history:
                out("The books have never been locked.")
            for row in history:
                out(f"{row.created_at:%Y-%m-%d %H:%M} UTC  {row}  {row.note}")
            return

        current = closed_through()
        with transaction.atomic():
            if unlock:
                if current is None:
                    raise CommandError("The books are not locked.")
                PeriodLock.objects.create(closed_through=None, note=note[:255])
                out(self.style.WARNING(f"Unlocked: the books were closed through {current}."))
                return

            if current and through < current and not allow_earlier:
                raise CommandError(
                    f"The books are closed through {current}; {through} would reopen part of that. "
                    "Pass --allow-earlier if that is intended."
                )
            balances = period_balances(through)
            lock = PeriodLock.objects.create(
                closed_through=through, balances=balances, fingerprint=fingerprint(balances), note=note[:255]
            )
        out(self.style.SUCCESS(
            f"Closed through {through}: {balances['entries']} entries, "
            f"{balances['bank_transactions']} bank transactions, fingerprint {lock.fingerprint[:12]}."
        ))
