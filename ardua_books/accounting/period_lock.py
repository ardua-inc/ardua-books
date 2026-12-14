"""
Closing the books through a date (3.3.19).

Added 2026-12-13 because 2025 kept changing after its return was filed:
between January and December 2026 a repair, re-matching and three late
imports all rewrote 2025-dated entries, and nothing stopped them.

While a lock is in force (accounting.models.PeriodLock, latest row), nothing
dated on or before closed_through can be created, changed or deleted:

    journal entries   by posted_at (its UTC date, as the reports use)
    journal lines     by their entry's date
    bank transactions by date

Two layers enforce it:

1. Here, with pre_save/pre_delete signals, so every path through Django --
   services, views, admin, management commands, QuerySet.delete() -- raises
   LockedPeriodError before writing. A change that moves a record's date
   out of, or into, the closed period is refused too.
2. In PostgreSQL, a trigger (migration accounting 0017) refusing the same
   writes, which also catches QuerySet.update() and raw SQL.

To change a closed period on purpose: unlock (`lock_books --unlock`), make
the change, and lock again, which records a new fingerprint. There is no
override switch: every reopening leaves a row in PeriodLock.
"""
import hashlib
import json
from datetime import datetime
from datetime import timezone as dt_timezone
from decimal import Decimal

from django.db.models import Count, Sum
from django.db.models.signals import pre_delete, pre_save


CENT = Decimal("0.01")


class LockedPeriodError(ValueError):
    pass


def closed_through():
    """The date the books are closed through, or None."""
    from accounting.models import PeriodLock

    lock = PeriodLock.objects.order_by("-id").first()
    return lock.closed_through if lock else None


def entry_date(posted_at):
    """The date an entry counts on: the UTC date of posted_at (a date as is:
    some posting code sets posted_at from a transaction's date)."""
    if posted_at is None:
        return None
    if not isinstance(posted_at, datetime):
        return posted_at
    if posted_at.tzinfo is not None:
        posted_at = posted_at.astimezone(dt_timezone.utc)
    return posted_at.date()


def check_dates(what, *dates):
    """Raise LockedPeriodError if any of dates is in the closed period."""
    closed = closed_through()
    if closed is None:
        return
    for d in dates:
        if d is not None and d <= closed:
            raise LockedPeriodError(
                f"The books are closed through {closed:%Y-%m-%d}: {what} dated "
                f"{d:%Y-%m-%d} cannot be created, changed or deleted. Unlock the "
                "period first if this change is intended."
            )


# -----------------------------------------------------------------------------
# Fingerprint
# -----------------------------------------------------------------------------

def period_balances(through):
    """
    Debits, credits and line counts per account for entries dated on or
    before `through`, plus entry and bank-transaction totals. Anything that
    changes the closed period changes one of these numbers.
    """
    from accounting.models import BankTransaction, JournalEntry, JournalLine

    # Same filter as the trigger and the reports: the UTC date of posted_at.
    lines = (
        JournalLine.objects.filter(entry__posted_at__date__lte=through)
        .values("account__code")
        .annotate(debit=Sum("debit"), credit=Sum("credit"), n=Count("id"))
        .order_by("account__code")
    )
    txns = BankTransaction.objects.filter(date__lte=through).aggregate(n=Count("id"), total=Sum("amount"))
    return {
        # Amounts quantized: SQLite and PostgreSQL return sums at different scales.
        "accounts": {
            r["account__code"]: {
                "debit": str((r["debit"] or Decimal("0")).quantize(CENT)),
                "credit": str((r["credit"] or Decimal("0")).quantize(CENT)),
                "lines": r["n"],
            }
            for r in lines
        },
        "entries": JournalEntry.objects.filter(posted_at__date__lte=through).count(),
        "bank_transactions": txns["n"],
        "bank_total": str((txns["total"] or Decimal("0")).quantize(CENT)),
    }


def fingerprint(balances):
    return hashlib.sha256(json.dumps(balances, sort_keys=True).encode()).hexdigest()


def differences(old, new):
    """Readable list of what differs between two period_balances() results."""
    out = []
    for code in sorted(set(old["accounts"]) | set(new["accounts"])):
        a = old["accounts"].get(code, {"debit": "0", "credit": "0", "lines": 0})
        b = new["accounts"].get(code, {"debit": "0", "credit": "0", "lines": 0})
        if a != b:
            out.append(
                f"{code}: debits {a['debit']} -> {b['debit']}, credits {a['credit']} -> "
                f"{b['credit']}, lines {a['lines']} -> {b['lines']}"
            )
    for key in ("entries", "bank_transactions", "bank_total"):
        if old.get(key) != new.get(key):
            out.append(f"{key}: {old.get(key)} -> {new.get(key)}")
    return out


# -----------------------------------------------------------------------------
# Enforcement in the app
# -----------------------------------------------------------------------------

def _stored(model, pk, field):
    return model.objects.filter(pk=pk).values_list(field, flat=True).first() if pk else None


def _guard_entry(sender, instance, **kwargs):
    old = entry_date(_stored(sender, instance.pk, "posted_at"))
    check_dates("a journal entry", old, entry_date(instance.posted_at))


def _guard_entry_delete(sender, instance, **kwargs):
    check_dates("a journal entry", entry_date(instance.posted_at))


def _guard_line(sender, instance, **kwargs):
    from accounting.models import JournalEntry

    old_entry = _stored(sender, instance.pk, "entry_id")
    dates = [entry_date(_stored(JournalEntry, instance.entry_id, "posted_at"))]
    if old_entry and old_entry != instance.entry_id:
        dates.append(entry_date(_stored(JournalEntry, old_entry, "posted_at")))
    check_dates("a journal line", *dates)


def _guard_line_delete(sender, instance, **kwargs):
    from accounting.models import JournalEntry

    check_dates("a journal line", entry_date(_stored(JournalEntry, instance.entry_id, "posted_at")))


def _guard_txn(sender, instance, **kwargs):
    check_dates("a bank transaction", _stored(sender, instance.pk, "date"), instance.date)


def _guard_txn_delete(sender, instance, **kwargs):
    check_dates("a bank transaction", instance.date)


def connect_signals():
    """Called from AccountingConfig.ready()."""
    from accounting.models import BankTransaction, JournalEntry, JournalLine

    for model, on_save, on_delete in [
        (JournalEntry, _guard_entry, _guard_entry_delete),
        (JournalLine, _guard_line, _guard_line_delete),
        (BankTransaction, _guard_txn, _guard_txn_delete),
    ]:
        pre_save.connect(on_save, sender=model, dispatch_uid=f"period_lock_save_{model.__name__}")
        pre_delete.connect(on_delete, sender=model, dispatch_uid=f"period_lock_delete_{model.__name__}")


# -----------------------------------------------------------------------------
# Enforcement in PostgreSQL (installed by migration accounting 0017)
# -----------------------------------------------------------------------------

TRIGGER_TABLES = ["accounting_journalentry", "accounting_journalline", "accounting_banktransaction"]

INSTALL_TRIGGER_SQL = """
CREATE OR REPLACE FUNCTION accounting_period_lock_guard() RETURNS trigger AS $$
DECLARE
    closed date;
    d_old date;
    d_new date;
BEGIN
    SELECT closed_through INTO closed FROM accounting_periodlock ORDER BY id DESC LIMIT 1;
    IF closed IS NULL THEN
        RETURN COALESCE(NEW, OLD);
    END IF;
    IF TG_TABLE_NAME = 'accounting_journalentry' THEN
        IF TG_OP <> 'INSERT' THEN d_old := (OLD.posted_at AT TIME ZONE 'UTC')::date; END IF;
        IF TG_OP <> 'DELETE' THEN d_new := (NEW.posted_at AT TIME ZONE 'UTC')::date; END IF;
    ELSIF TG_TABLE_NAME = 'accounting_journalline' THEN
        IF TG_OP <> 'INSERT' THEN
            SELECT (posted_at AT TIME ZONE 'UTC')::date INTO d_old
              FROM accounting_journalentry WHERE id = OLD.entry_id;
        END IF;
        IF TG_OP <> 'DELETE' THEN
            SELECT (posted_at AT TIME ZONE 'UTC')::date INTO d_new
              FROM accounting_journalentry WHERE id = NEW.entry_id;
        END IF;
    ELSE
        IF TG_OP <> 'INSERT' THEN d_old := OLD.date; END IF;
        IF TG_OP <> 'DELETE' THEN d_new := NEW.date; END IF;
    END IF;
    IF d_old <= closed OR d_new <= closed THEN
        RAISE EXCEPTION 'The books are closed through %: % on % refused (dated %)',
            closed, TG_OP, TG_TABLE_NAME, COALESCE(d_old, d_new)
            USING ERRCODE = 'P0001';
    END IF;
    RETURN COALESCE(NEW, OLD);
END;
$$ LANGUAGE plpgsql;
""" + "".join(
    f"""
DROP TRIGGER IF EXISTS period_lock_guard ON {table};
CREATE TRIGGER period_lock_guard BEFORE INSERT OR UPDATE OR DELETE ON {table}
    FOR EACH ROW EXECUTE FUNCTION accounting_period_lock_guard();
"""
    for table in TRIGGER_TABLES
)

REMOVE_TRIGGER_SQL = "".join(
    f"DROP TRIGGER IF EXISTS period_lock_guard ON {table};\n" for table in TRIGGER_TABLES
) + "DROP FUNCTION IF EXISTS accounting_period_lock_guard();\n"
