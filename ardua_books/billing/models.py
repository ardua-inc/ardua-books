from django.conf import settings
from django.db import models, transaction
from django.db.models.signals import pre_delete
from django.dispatch import receiver
from django.utils import timezone
from django.urls import reverse
from django.core.exceptions import ValidationError


class TimeStampedModel(models.Model):
    """Abstract base for created/updated timestamps."""
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class Company(models.Model):
    """
    Singleton model for company information.
    Only one record should exist; managed via Django admin.
    """
    name = models.CharField(max_length=255)
    address = models.TextField(blank=True, help_text="Full mailing address")
    phone = models.CharField(max_length=50, blank=True)
    email = models.EmailField(blank=True)

    class Meta:
        verbose_name_plural = "Company"

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        # Ensure only one Company record exists
        if not self.pk and Company.objects.exists():
            raise ValidationError("Only one Company record is allowed.")
        super().save(*args, **kwargs)

    @classmethod
    def get_instance(cls):
        """Get the company instance, or return None if not configured."""
        return cls.objects.first()


class Client(TimeStampedModel):
    name = models.CharField(max_length=255, unique=True)
    billing_address = models.TextField(blank=True)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=50, blank=True)

    # Default hourly rate for time entries for this client
    default_hourly_rate = models.DecimalField(
        max_digits=8, decimal_places=2, null=True, blank=True
    )

    # e.g. 30 = Net 30
    payment_terms_days = models.PositiveIntegerField(default=30)

    is_active = models.BooleanField(default=True)

    # Where this client's consulting time (and general/adjustment lines) is
    # credited when an invoice posts. Blank: 4000 Consulting Revenue.
    # Hosting and rebilled expenses have their own accounts whatever the client.
    revenue_account = models.ForeignKey(
        "accounting.ChartOfAccount",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        limit_choices_to={"type": "INCOME"},
        related_name="revenue_clients",
        help_text="Consulting revenue account. Blank: 4000 Consulting Revenue.",
    )

    def __str__(self):
        return self.name


class Consultant(TimeStampedModel):
    """
    For Stage 1, you can have a single Consultant linked to your Django user.
    Later, multiple consultants/users can be added.
    """
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE
    )
    display_name = models.CharField(max_length=255)

    # Optional consultant-specific default rate; if null, use client default
    default_hourly_rate = models.DecimalField(
        max_digits=8, decimal_places=2, null=True, blank=True
    )

    def __str__(self):
        return self.display_name


class ExpenseCategory(TimeStampedModel):
    """
    Categories like Lodging, Airfare, Meals, Software, etc.
    """
    name = models.CharField(max_length=100, unique=True)
    billable_by_default = models.BooleanField(default=True)
    account = models.ForeignKey(
        "accounting.ChartOfAccount",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        help_text="GL expense account for this category",
    )

    def __str__(self):
        return self.name

    def _posted_expenses(self):
        """This category's expenses that have a JE: funded, or linked to a bank transaction."""
        return self.expense_set.filter(
            models.Q(funding_account__isnull=False) | models.Q(bank_transactions__isnull=False)
        ).distinct()

    def clean(self):
        super().clean()
        if self.pk and self.account_id is None and self._posted_expenses().exists():
            raise ValidationError({
                "account": "Expenses in this category are posted to the ledger, so it needs a GL account."
            })

    def save(self, *args, **kwargs):
        """
        A category's GL account is the debit of every posted expense in it,
        so changing the account rebuilds those JEs (funded and linked alike),
        in the same transaction as the change.
        """
        from accounting.services.expenses import ExpenseLedgerService

        is_new = self.pk is None
        previous = (
            None if is_new
            else ExpenseCategory.objects.filter(pk=self.pk).values_list("account_id", flat=True).first()
        )
        with transaction.atomic():
            super().save(*args, **kwargs)
            if not is_new and previous != self.account_id:
                for expense in self._posted_expenses().select_related("category__account", "funding_account"):
                    ExpenseLedgerService.sync_funding_entry(expense)
                    ExpenseLedgerService.sync_linked_entries(expense)


class BillableStatus(models.TextChoices):
    UNBILLED = "UNBILLED", "Unbilled"
    BILLED = "BILLED", "Billed"
    WRITTEN_OFF = "WRITTEN_OFF", "Written off"


class TimeEntry(TimeStampedModel):
    client = models.ForeignKey(Client, on_delete=models.PROTECT)
    consultant = models.ForeignKey(Consultant, on_delete=models.PROTECT)

    work_date = models.DateField(default=timezone.now)
    hours = models.DecimalField(max_digits=5, decimal_places=2)  # e.g. 999.99 max
    description = models.TextField()

    # Rate actually used for this entry (copied from client/consultant at entry time)
    billing_rate = models.DecimalField(max_digits=8, decimal_places=2)

    status = models.CharField(
        max_length=20,
        choices=BillableStatus.choices,
        default=BillableStatus.UNBILLED,
    )

    # Once billed, this can point back to the line that used it
    # (optional; helpful later for audit reports)
    # Use string reference because InvoiceLine is defined below.
    invoice_line = models.OneToOneField(
        "InvoiceLine",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="time_entry",
    )

    class Meta:
        ordering = ["-work_date", "-created_at"]

    def __str__(self):
        return f"{self.work_date} {self.client} {self.hours}"


class Expense(TimeStampedModel):
    client = models.ForeignKey(
        Client,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        help_text="Client, if this is a billable expense.",
    )
    category = models.ForeignKey(
        ExpenseCategory, on_delete=models.PROTECT
    )

    expense_date = models.DateField(default=timezone.now)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    description = models.TextField(blank=True)

    billable = models.BooleanField(default=True)

    status = models.CharField(
        max_length=20,
        choices=BillableStatus.choices,
        default=BillableStatus.UNBILLED,
    )

    receipt = models.FileField(
        upload_to="receipts/%Y/%m/%d", blank=True, null=True
    )

    invoice_line = models.OneToOneField(
        "InvoiceLine",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="expense",
    )

    payment_account = models.ForeignKey(
        "accounting.BankAccount",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        help_text="Bank account used to pay this expense",
    )

    # An expense paid outside the business bank and card accounts -- by the
    # owner personally, say -- is posted DR the category's account / CR
    # funding_account (e.g. 2500 Loan from Shareholder). funding_entry is that
    # JE; save() keeps it in step and deleting the expense deletes it (see
    # accounting.services.expenses). An expense is either funded or linked to
    # a bank transaction, never both.
    funding_account = models.ForeignKey(
        "accounting.ChartOfAccount",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="funded_expenses",
        help_text="Paid outside the business accounts (e.g. 2500 Loan from Shareholder). "
                  "Leave empty for an expense paid from a bank or card account.",
    )
    funding_entry = models.OneToOneField(
        "accounting.JournalEntry",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        editable=False,
        related_name="funded_expense",
    )

    class Meta:
        ordering = ["-expense_date", "-created_at"]

    def __str__(self):
        client_name = self.client.name if self.client else "No client"
        return f"{self.expense_date} {client_name} {self.amount}"

    def clean(self):
        from accounting.services.expenses import ExpenseLedgerService

        super().clean()
        problem = ExpenseLedgerService.funding_problem(self)
        if problem:
            raise ValidationError({"funding_account": problem})
        problem = ExpenseLedgerService.linked_problem(self)
        if problem:
            field, message = problem
            raise ValidationError({field: message})

    def save(self, *args, **kwargs):
        """
        Save the expense and bring its JE(s) into step, in one transaction:
        if the JE cannot follow (ValueError), the expense is not saved either.
        """
        from accounting.services.expenses import ExpenseLedgerService

        update_fields = kwargs.get("update_fields")
        with transaction.atomic():
            super().save(*args, **kwargs)
            ExpenseLedgerService.sync_funding_entry(self, update_fields=update_fields)
            ExpenseLedgerService.sync_linked_entries(self, update_fields=update_fields)


@receiver(pre_delete, sender=Expense)
def _expense_pre_delete(sender, instance, **kwargs):
    """Take the expense out of the ledger before it goes, on every delete path
    (views, admin, queryset deletes): delete its funding JE and unmatch any
    bank transaction it is linked to. Runs inside the delete's transaction."""
    from accounting.services.expenses import ExpenseLedgerService

    ExpenseLedgerService.remove_from_ledger(instance)


def _year_of(value):
    """issue_date's year; the field default (timezone.now) is a datetime until saved."""
    return value.year if value else None


class InvoiceStatus(models.TextChoices):
    DRAFT = "DRAFT", "Draft"
    ISSUED = "ISSUED", "Issued"
    PAID = "PAID", "Paid"
    VOID = "VOID", "Void"


# Invoice numbering. A blank invoice_number is filled in on save with the next
# number in the scheme of the most recently created numbered invoice:
#   plain      "678"  -> "679"         (zero-padding kept: "00668" -> "00669")
#   year-based "2026-007" -> "2026-008"; the first invoice issued in a new year
#              restarts at "2027-001"   (suffix width kept, minimum 3)
# Any other format ("INV-3", typed by hand) is left alone and ignored.
# Production (2026-12-11) uses plain numbers 663-678, carried on from QuickBooks.
PLAIN_INVOICE_NUMBER = r"^[0-9]{1,18}$"          # fits a bigint
YEAR_INVOICE_NUMBER = r"^[0-9]{4}-[0-9]{1,18}$"

# Key of the Postgres advisory lock that serialises number assignment. Any
# constant works as long as nothing else in this database uses it.
INVOICE_NUMBER_LOCK_KEY = 0x41524442  # "ARDB"


def lock_invoice_numbering():
    """
    Hold the invoice-numbering lock until the current transaction ends, so two
    invoices saved at once cannot both compute the same next number. Must be
    called inside transaction.atomic(). SQLite (local dev only) has no advisory
    locks; it serialises writers itself, and the unique constraint on
    invoice_number remains the backstop everywhere.
    """
    from django.db import connection

    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", [INVOICE_NUMBER_LOCK_KEY])


class Invoice(TimeStampedModel):
    def save(self, *args, **kwargs):
        self.full_clean()
        if self.invoice_number:
            super().save(*args, **kwargs)
            return
        # Auto-number. The lock is held until the outermost transaction
        # commits, which is after this row is inserted, so the next caller
        # sees it.
        with transaction.atomic():
            lock_invoice_numbering()
            self.invoice_number = self.next_invoice_number(year=_year_of(self.issue_date))
            super().save(*args, **kwargs)

    @staticmethod
    def next_invoice_number(year=None):
        """
        The number a new invoice issued in year would get now (see the scheme
        above). Two queries, each answered by the database with one row; no
        invoices are loaded into Python. Only save() reserves the number:
        anywhere else, use it for display only.
        """
        import re

        from django.db.models import BigIntegerField, Q
        from django.db.models.functions import Cast, Substr

        year = year or timezone.localdate().year
        numbered = Invoice.objects.filter(
            Q(invoice_number__regex=PLAIN_INVOICE_NUMBER)
            | Q(invoice_number__regex=YEAR_INVOICE_NUMBER)
        )
        latest = numbered.order_by("-pk").values_list("invoice_number", flat=True).first()
        if latest is None:
            return "1"

        if re.fullmatch(YEAR_INVOICE_NUMBER, latest):
            prefix = f"{year}-"
            width = max(3, len(latest.split("-", 1)[1]))
            top = (
                Invoice.objects.filter(invoice_number__regex=YEAR_INVOICE_NUMBER)
                .filter(invoice_number__startswith=prefix)
                .annotate(seq=Cast(Substr("invoice_number", len(prefix) + 1), BigIntegerField()))
                .order_by("-seq")
                .values_list("seq", flat=True)
                .first()
            ) or 0
            return f"{prefix}{top + 1:0{width}d}"

        top = (
            Invoice.objects.filter(invoice_number__regex=PLAIN_INVOICE_NUMBER)
            .annotate(num=Cast("invoice_number", BigIntegerField()))
            .order_by("-num", "-pk")
            .values_list("invoice_number", flat=True)
            .first()
        )
        return f"{int(top) + 1:0{len(top)}d}"

    def clean(self):
        super().clean()

        if self.status == InvoiceStatus.DRAFT:
            qs = Invoice.objects.filter(client=self.client, status=InvoiceStatus.DRAFT)
            if self.pk:
                qs = qs.exclude(pk=self.pk)
            if qs.exists():
                raise ValidationError(
                    "This client already has an invoice in Draft status. "
                    "Please issue or delete the existing draft before creating a new one."
                )

    def get_absolute_url(self):
        return reverse("billing:invoice_detail", args=[self.pk])

    def applied_payments_total(self):
        return sum(app.amount for app in self.paymentapplication_set.all())

    def outstanding_balance(self):
        return self.total - self.applied_payments_total()

    def is_paid(self):
        return self.outstanding_balance() <= 0
    
    def update_status(self):
        if self.status == InvoiceStatus.DRAFT:
            return
        bal = self.outstanding_balance()
        if bal <=0:
            if self.status != InvoiceStatus.PAID:
                self.status = InvoiceStatus.PAID
                self.save(update_fields=["status"])

    client = models.ForeignKey(Client, on_delete=models.PROTECT)

    invoice_number = models.CharField(
        max_length=50, unique=True, help_text="e.g. 2025-001", blank=True,
    )
    sequence = models.PositiveIntegerField(default=0, editable=False)

    issue_date = models.DateField(default=timezone.now)
    due_date = models.DateField()

    status = models.CharField(
        max_length=10,
        choices=InvoiceStatus.choices,
        default=InvoiceStatus.DRAFT,
    )

    # Optional freeform notes printed on invoice
    notes = models.TextField(blank=True)

    # Cached totals for performance; recomputed whenever lines change
    subtotal = models.DecimalField(
        max_digits=10, decimal_places=2, default=0
    )
    tax_amount = models.DecimalField(
        max_digits=10, decimal_places=2, default=0
    )
    total = models.DecimalField(
        max_digits=10, decimal_places=2, default=0
    )

    def __str__(self):
        return f"Invoice {self.invoice_number} - {self.client.name}"

    @property
    def other_draft_exists(self):
        return (
            Invoice.objects
            .filter(client=self.client, status=InvoiceStatus.DRAFT)
            .exclude(pk=self.pk)
            .exists()
        )
    
    def recalculate_totals(self):
        subtotal = sum(
            line.line_total for line in self.lines.all()
        )
        self.subtotal = subtotal
        # For Stage 1, assume no tax (or apply a simple flat rate if you like)
        self.tax_amount = 0
        self.total = subtotal
        self.save(update_fields=["subtotal", "tax_amount", "total"])


class FrequencyChoices(models.TextChoices):
    MONTHLY = "MONTHLY", "Monthly"
    QUARTERLY = "QUARTERLY", "Quarterly"
    ANNUALLY = "ANNUALLY", "Annually"


class RecurringCharge(TimeStampedModel):
    client = models.ForeignKey(
        Client,
        on_delete=models.PROTECT,
        related_name="recurring_charges",
    )
    description = models.TextField()
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    frequency = models.CharField(
        max_length=20,
        choices=FrequencyChoices.choices,
        default=FrequencyChoices.MONTHLY,
    )
    start_date = models.DateField()
    end_date = models.DateField(
        null=True,
        blank=True,
        help_text="Leave blank for an indefinite recurring charge.",
    )
    is_active = models.BooleanField(default=True)
    last_billed_date = models.DateField(
        null=True,
        blank=True,
        help_text="Automatically updated when this charge is added to an invoice.",
    )

    class Meta:
        ordering = ["client__name", "description"]

    def __str__(self):
        return f"{self.client.name} \u2014 {self.description} ({self.get_frequency_display()})"

    @property
    def is_due(self):
        """True if this charge has never been billed, or the billing period has rolled over."""
        return len(self.get_due_periods()) > 0

    def get_due_periods(self):
        """
        Returns a list of (period_date, period_label) tuples for each unbilled period.
        period_date is the first day of the billing period.
        """
        from datetime import date as _date

        def add_months(d, months):
            """Add months to a date, returning first of that month."""
            month = d.month - 1 + months
            year = d.year + month // 12
            month = month % 12 + 1
            return _date(year, month, 1)

        today = _date.today()
        periods = []

        # Determine the first period to check
        if self.last_billed_date:
            # Start from the period after the last billed one
            if self.frequency == FrequencyChoices.MONTHLY:
                first_period = add_months(self.last_billed_date, 1)
            elif self.frequency == FrequencyChoices.QUARTERLY:
                first_period = add_months(self.last_billed_date, 3)
            elif self.frequency == FrequencyChoices.ANNUALLY:
                first_period = _date(self.last_billed_date.year + 1, 1, 1)
            else:
                return periods
        else:
            # Never billed - start from start_date's period
            first_period = self.start_date.replace(day=1)

        # Don't go before start_date
        start_period = self.start_date.replace(day=1)
        if first_period < start_period:
            first_period = start_period

        # Generate periods up to current period
        current_period = today.replace(day=1)
        period = first_period

        while period <= current_period:
            # Check end_date constraint
            if self.end_date and period > self.end_date:
                break

            if self.frequency == FrequencyChoices.MONTHLY:
                label = period.strftime("%B %Y")
                periods.append((period, label))
                period = add_months(period, 1)
            elif self.frequency == FrequencyChoices.QUARTERLY:
                quarter = (period.month - 1) // 3 + 1
                label = f"Q{quarter} {period.year}"
                periods.append((period, label))
                period = add_months(period, 3)
            elif self.frequency == FrequencyChoices.ANNUALLY:
                label = str(period.year)
                periods.append((period, label))
                period = _date(period.year + 1, 1, 1)
            else:
                break

        return periods


class InvoiceLine(TimeStampedModel):
    class LineType(models.TextChoices):
        TIME = "TIME", "Time entry"
        EXPENSE = "EXPENSE", "Expense"
        ADJUSTMENT = "ADJUSTMENT", "Adjustment"
        GENERAL = "GENERAL", "General line"
        RECURRING = "RECURRING", "Recurring charge"

    invoice = models.ForeignKey(
        Invoice,
        on_delete=models.CASCADE,
        related_name="lines",
    )

    line_type = models.CharField(
        max_length=20, choices=LineType.choices
    )

    description = models.TextField()

    quantity = models.DecimalField(
        max_digits=8, decimal_places=2, default=1
    )  # hours for time, units for expenses
    unit_price = models.DecimalField(
        max_digits=10, decimal_places=2, default=0
    )
    line_total = models.DecimalField(
        max_digits=10, decimal_places=2, default=0
    )

    # FK back to specific TimeEntry / Expense are on those models
    # via their 'invoice_line' OneToOne fields.

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return f"{self.invoice.invoice_number}: {self.description}"

    def save(self, *args, **kwargs):
        # Always compute line_total
        self.line_total = (self.quantity or 0) * (self.unit_price or 0)
        super().save(*args, **kwargs)


class RecurringChargeOccurrence(TimeStampedModel):
    """
    Records each time a RecurringCharge is added to an invoice.
    Preserves the amount billed at that point in time.
    """
    recurring_charge = models.ForeignKey(
        RecurringCharge,
        on_delete=models.PROTECT,
        related_name="occurrences",
    )
    invoice_line = models.OneToOneField(
        InvoiceLine,
        on_delete=models.CASCADE,
        related_name="recurring_charge_occurrence",
    )
    amount_billed = models.DecimalField(max_digits=10, decimal_places=2)
    occurrence_date = models.DateField()

    class Meta:
        ordering = ["-occurrence_date"]

    def __str__(self):
        return f"{self.recurring_charge} \u2014 {self.occurrence_date}"
