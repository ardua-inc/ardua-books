
from decimal import Decimal

from django import forms
from django.forms import formset_factory
from .models import Payment, PaymentMethod, BankAccountType, ChartOfAccount, AccountType, TransactionRule
from billing.models import Client, Invoice, Expense


class PaymentForInvoiceForm(forms.ModelForm):
    class Meta:
        model = Payment
        fields = ["date", "amount", "method", "memo"]

    def __init__(self, *args, client=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.client = client

class PaymentGeneralForm(forms.ModelForm):
    class Meta:
        model = Payment
        fields = ["client", "date", "amount", "method", "memo"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.fields["client"].queryset = Client.objects.all().order_by("name")

        # Only apply initial defaults on GET, not POST
        if not self.is_bound:
            self.fields["date"].initial = forms.fields.datetime.date.today

            # Choose first method by default
            method_choices = self.fields["method"].choices
            if method_choices:
                self.fields["method"].initial = method_choices[1][0]  # skip blank


class PaymentAllocationForm(forms.Form):
    def has_changed(self):
        return True
    invoice_id = forms.IntegerField(widget=forms.HiddenInput)
    amount_to_apply = forms.DecimalField(required=False, min_value=0)

PaymentAllocationFormSet = formset_factory(
    PaymentAllocationForm,
    extra=0,
)

class CreatePaymentFromTransactionForm(forms.Form):
    client = forms.ModelChoiceField(
        queryset=Client.objects.all().order_by("name"),
        widget=forms.Select(attrs={"class": "form-select"}),
        required=True,
    )

    amount = forms.DecimalField(
        max_digits=12,
        decimal_places=2,
        widget=forms.NumberInput(attrs={"class": "form-control", "readonly": "readonly"}),
    )

    method = forms.ChoiceField(
        choices=PaymentMethod.choices,
        widget=forms.Select(attrs={"class": "form-select"}),
        required=True,
    )

    memo = forms.CharField(
        max_length=255,
        required=False,
        widget=forms.TextInput(attrs={"class": "form-control"}),
    )

    invoices = forms.ModelMultipleChoiceField(
        queryset=Invoice.objects.none(),   # dynamically populated in __init__
        widget=forms.SelectMultiple(attrs={"class": "form-select"}),
        required=False,
    )

    def __init__(self, *args, **kwargs):
        client = kwargs.pop("client", None)
        super().__init__(*args, **kwargs)

        # Pre-fill invoice dropdown if client is known (view will pass it)
        if client:
            self.fields["invoices"].queryset = (
                Invoice.objects.filter(client=client)
                .exclude(status="PAID")
                .order_by("-issue_date")
            )

class LinkPaymentToTransactionForm(forms.Form):
    payment = forms.ModelChoiceField(
        queryset=Payment.objects.none(),  # populated in __init__
        widget=forms.Select(attrs={"class": "form-select"}),
        required=True,
    )

    def __init__(self, *args, **kwargs):
        txn = kwargs.pop("txn")
        super().__init__(*args, **kwargs)

        amt = txn.amount
        client = None

        # If txn already has a payment, form should not be used
        if txn.payment:
            self.fields["payment"].queryset = Payment.objects.none()
            return

        # If txn description hints at client, we could parse it later…
        # For now, do not infer.

        qs = Payment.objects.filter(amount=amt)

        # Payments not already linked to a bank transaction
        qs = qs.filter(bank_transactions__isnull=True)

        self.fields["payment"].queryset = qs.order_by("-date")

class BankAccountForm(forms.Form):
    """
    This is intentionally NOT a ModelForm because BankAccount
    creation involves coordinated service-layer operations
    (COA creation + opening balance JE).
    """

    type = forms.ChoiceField(
        choices=BankAccountType.choices,
        widget=forms.Select(attrs={"class": "form-control"}),
    )

    institution = forms.CharField(
        max_length=255,
        widget=forms.TextInput(attrs={"class": "form-control"}),
    )

    account_number_masked = forms.CharField(
        max_length=20,
        widget=forms.TextInput(attrs={"class": "form-control"}),
        help_text="Use a masked value such as ***1234",
    )

    opening_balance = forms.DecimalField(
        max_digits=12,
        decimal_places=2,
        initial=0,
        widget=forms.NumberInput(attrs={"class": "form-control"}),
    )


class BankTransactionForm(forms.Form):
    date = forms.DateField(
        widget=forms.DateInput(attrs={"type": "date", "class": "form-control"}),
    )

    description = forms.CharField(
        widget=forms.TextInput(attrs={"class": "form-control"}),
    )

    amount = forms.DecimalField(
        max_digits=12,
        decimal_places=2,
        widget=forms.NumberInput(attrs={"class": "form-control"}),
        help_text="Positive = deposit; Negative = withdrawal/charge",
    )

    offset_account = forms.ModelChoiceField(
        queryset=ChartOfAccount.objects.none(),
        widget=forms.Select(attrs={"class": "form-control"}),
        help_text="Choose the category to offset this transaction",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        # Initially set queryset to empty; will be filtered later
        self.fields["offset_account"].queryset = ChartOfAccount.objects.none()
     
    def filter_accounts(self):
        """
        Offer the accounts this transaction's amount may be posted against
        (offset_accounts_for_amount): never a bank or card account, this one
        or another.
        """
        from accounting.services.banking import offset_accounts_for_amount

        self.fields["offset_account"].queryset = offset_accounts_for_amount(
            self.cleaned_data.get("amount")
        )

class BankTransactionLinkExpenseForm(forms.Form):
    expense = forms.ModelChoiceField(
        queryset=Expense.objects.none(),
        required=False,
        label="Expense",
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    create_new = forms.BooleanField(
        required=False,
        label="Create and link new expense",
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )
    category = forms.ModelChoiceField(
        queryset=None,
        required=False,
        label="Expense Category",
        widget=forms.Select(attrs={"class": "form-select"}),
    )

    def __init__(self, *args, **kwargs):
        from billing.models import ExpenseCategory
        txn = kwargs.pop("transaction")
        super().__init__(*args, **kwargs)

        # Candidate expenses:
        # - Not already linked to a bank transaction
        # - payment_account not set yet (unlinked) or null
        # - Amount mirrors the transaction: a charge matches a positive expense,
        #   a credit (refund) a negative one (see BankTransactionService.link_expense)
        self.fields["expense"].queryset = (
            Expense.objects
            .filter(payment_account__isnull=True)  # Not yet linked to any bank account
            .filter(bank_transactions__isnull=True)  # Not already matched to a bank txn
            .filter(funding_account__isnull=True)  # Funded expenses are posted already
            .filter(amount=-txn.amount)
            .select_related("category")
            .order_by("-expense_date")
        )

        # Category choices for creating new expense
        self.fields["category"].queryset = (
            ExpenseCategory.objects
            .filter(account__isnull=False)  # Only categories with GL accounts
            .order_by("name")
        )

    def clean(self):
        cleaned_data = super().clean()
        create_new = cleaned_data.get("create_new")
        expense = cleaned_data.get("expense")
        category = cleaned_data.get("category")

        if create_new:
            if not category:
                raise forms.ValidationError("Please select an expense category.")
        else:
            if not expense:
                raise forms.ValidationError("Please select an expense to link.")

        return cleaned_data

class BankTransactionMatchTransferForm(forms.Form):
    """Form to select a matching transaction for inter-account transfer."""
    target_transaction = forms.ModelChoiceField(
        queryset=None,
        widget=forms.Select(attrs={"class": "form-select"}),
        required=True,
        label="Matching Transaction",
    )

    def __init__(self, *args, **kwargs):
        from accounting.models import BankTransaction
        source_txn = kwargs.pop("source_transaction")
        super().__init__(*args, **kwargs)

        # Find candidate transactions:
        # - Different bank account
        # - Opposite amount: money leaving one account arrives in the other
        # - Not already matched (no payment, expense, or transfer_pair)
        self.fields["target_transaction"].queryset = (
            BankTransaction.objects
            .exclude(bank_account=source_txn.bank_account)
            .filter(payment__isnull=True)
            .filter(expense__isnull=True)
            .filter(transfer_pair__isnull=True)
            .filter(amount=-source_txn.amount)
            .select_related("bank_account")
            .order_by("-date")
        )

    def label_from_instance(self, obj):
        """Custom label for the transaction dropdown."""
        return f"{obj.date} | {obj.bank_account.institution} | {obj.description} | ${abs(obj.amount)}"


class RecordSelectField(forms.IntegerField):
    """
    A dropdown that selects one record by id, for the batch matching rows.

    Each row's options are built by the view only when the page is rendered.
    On POST the formset is rebuilt without them, so a ChoiceField (used here
    until 3.3.17) rejected every selection with "Select a valid choice" before
    any clean_<field> could run: the formset was invalid and the batch pages
    silently matched nothing. This field validates the id itself -- it must
    name an existing record -- and leaves the business rules (amounts, already
    matched) to the service the view calls.

    ``choices`` is kept as a property so views can still set per-row options
    for rendering.
    """

    widget = forms.Select

    def __init__(self, *, model, **kwargs):
        self.model = model
        kwargs.setdefault("required", False)
        super().__init__(**kwargs)
        self.choices = [("", "-- Select --")]

    @property
    def choices(self):
        return self.widget.choices

    @choices.setter
    def choices(self, value):
        self.widget.choices = list(value)

    def clean(self, value):
        pk = super().clean(value)
        if pk is None:
            return None
        if not self.model.objects.filter(pk=pk).exists():
            raise forms.ValidationError(
                f"Invalid {self.model._meta.verbose_name} selected (id {pk} does not exist)."
            )
        return pk


class ExpenseMatchRowForm(forms.Form):
    """
    Form for a single row in the batch expense matching table.
    Each row corresponds to one unmatched withdrawal transaction.
    """
    transaction_id = forms.IntegerField(widget=forms.HiddenInput)
    expense = RecordSelectField(
        model=Expense,
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )
    category = forms.ModelChoiceField(
        queryset=None,
        required=False,
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )

    def __init__(self, *args, expense_choices=None, **kwargs):
        from billing.models import ExpenseCategory
        super().__init__(*args, **kwargs)

        if expense_choices:
            self.fields["expense"].choices = expense_choices

        # Category choices for creating new expense
        self.fields["category"].queryset = (
            ExpenseCategory.objects
            .filter(account__isnull=False)
            .order_by("name")
        )
        self.fields["category"].empty_label = "-- Create New --"

    def clean(self):
        cleaned_data = super().clean()
        expense = cleaned_data.get("expense")
        category = cleaned_data.get("category")

        # Both can be empty (no action taken for this row)
        # But if both are filled, that's an error
        if expense and category:
            raise forms.ValidationError(
                "Select either an existing expense OR a category to create new, not both."
            )

        return cleaned_data


ExpenseMatchFormSet = formset_factory(
    ExpenseMatchRowForm,
    extra=0,
)


class PaymentMatchRowForm(forms.Form):
    """
    Form for a single row in the batch payment matching table.
    Each row corresponds to one unmatched deposit transaction.
    """
    transaction_id = forms.IntegerField(widget=forms.HiddenInput)
    payment = RecordSelectField(
        model=Payment,
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )

    def __init__(self, *args, payment_choices=None, **kwargs):
        super().__init__(*args, **kwargs)

        if payment_choices:
            self.fields["payment"].choices = payment_choices


PaymentMatchFormSet = formset_factory(
    PaymentMatchRowForm,
    extra=0,
)


class TransactionRuleForm(forms.ModelForm):
    class Meta:
        model = TransactionRule
        fields = ["name", "description_contains", "bank_account", "category", "priority", "is_active"]
        widgets = {
            "name": forms.TextInput(attrs={"class": "form-control"}),
            "description_contains": forms.TextInput(attrs={"class": "form-control"}),
            "bank_account": forms.Select(attrs={"class": "form-select"}),
            "category": forms.Select(attrs={"class": "form-select"}),
            "priority": forms.NumberInput(attrs={"class": "form-control"}),
            "is_active": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }

    def __init__(self, *args, **kwargs):
        from billing.models import ExpenseCategory
        super().__init__(*args, **kwargs)
        self.fields["category"].queryset = (
            ExpenseCategory.objects.filter(account__isnull=False).order_by("name")
        )

# ---------------------------------------------------------------------------
# Recategorize, unmatch, manual journal entries, apply unapplied (3.3.6)
# ---------------------------------------------------------------------------

def _offset_account_field(**kwargs):
    from accounting.services.banking import non_bank_accounts

    return forms.ModelChoiceField(
        queryset=non_bank_accounts(),
        widget=forms.Select(attrs={"class": "form-select"}),
        **kwargs,
    )


class CSVImportForm(forms.Form):
    """
    Bank/card CSV upload. The offset is never a bank or card GL account
    (non_bank_accounts): posting an import against another register's account
    would move that account's GL balance away from its register.
    """
    file = forms.FileField()
    offset_account = _offset_account_field(
        help_text="Bank and card accounts are not listed: use Match Transfer for money between them.",
    )


class RecategorizeForm(forms.Form):
    offset_account = _offset_account_field(
        label="Category (offset account)",
        help_text="Bank and card accounts are not listed: use Match Transfer for money between them.",
    )


class BulkRecategorizeForm(forms.Form):
    """The register's "Recategorize selected": its checkboxes are txn_ids."""
    offset_account = _offset_account_field(label="Recategorize selected to")
    txn_ids = forms.ModelMultipleChoiceField(
        queryset=None, error_messages={"required": "Select at least one transaction."},
    )

    def __init__(self, *args, bank_account, **kwargs):
        from accounting.models import BankTransaction

        super().__init__(*args, **kwargs)
        self.fields["txn_ids"].queryset = BankTransaction.objects.filter(bank_account=bank_account)


class UnmatchForm(forms.Form):
    offset_account = _offset_account_field(
        label="Return the transaction to",
        help_text="Owner Equity is where imports land; you can also recategorize it later.",
    )
    delete_expense = forms.BooleanField(
        required=False,
        label="Also delete the expense",
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )

    def __init__(self, *args, **kwargs):
        from accounting import gl_codes

        super().__init__(*args, **kwargs)
        self.fields["offset_account"].initial = (
            ChartOfAccount.objects.filter(code=gl_codes.OWNER_EQUITY).values_list("pk", flat=True).first()
        )


class ManualJournalEntryForm(forms.Form):
    date = forms.DateField(widget=forms.DateInput(attrs={"type": "date", "class": "form-control"}))
    memo = forms.CharField(max_length=255, widget=forms.TextInput(attrs={"class": "form-control"}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.is_bound:
            self.fields["date"].initial = forms.fields.datetime.date.today


class ManualJournalLineForm(forms.Form):
    account = forms.ModelChoiceField(
        queryset=ChartOfAccount.objects.none(),
        required=False,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    debit = forms.DecimalField(
        max_digits=12, decimal_places=2, min_value=0, required=False,
        widget=forms.NumberInput(attrs={"class": "form-control", "step": "0.01"}),
    )
    credit = forms.DecimalField(
        max_digits=12, decimal_places=2, min_value=0, required=False,
        widget=forms.NumberInput(attrs={"class": "form-control", "step": "0.01"}),
    )

    def __init__(self, *args, **kwargs):
        from accounting.services.journal import JournalEntryService

        super().__init__(*args, **kwargs)
        self.fields["account"].queryset = JournalEntryService.manual_entry_accounts()

    def clean(self):
        cleaned = super().clean()
        has_amount = cleaned.get("debit") or cleaned.get("credit")
        if has_amount and not cleaned.get("account"):
            raise forms.ValidationError("Choose an account for this line.")
        if cleaned.get("account") and not has_amount:
            raise forms.ValidationError("Enter a debit or a credit for this line.")
        return cleaned


class BaseManualJournalLineFormSet(forms.BaseFormSet):
    def lines(self):
        """(account, debit, credit) for each line with an account."""
        return [
            (f.cleaned_data["account"], f.cleaned_data.get("debit") or 0, f.cleaned_data.get("credit") or 0)
            for f in self.forms
            if f.cleaned_data.get("account")
        ]


ManualJournalLineFormSet = formset_factory(
    ManualJournalLineForm, formset=BaseManualJournalLineFormSet, extra=4,
)


class ReverseEntryForm(forms.Form):
    date = forms.DateField(
        label="Reversal date",
        widget=forms.DateInput(attrs={"type": "date", "class": "form-control"}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.is_bound:
            self.fields["date"].initial = forms.fields.datetime.date.today


class ApplyUnappliedForm(forms.Form):
    invoice = forms.ModelChoiceField(
        queryset=Invoice.objects.none(),
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    amount = forms.DecimalField(
        max_digits=10, decimal_places=2, min_value=Decimal("0.01"),
        widget=forms.NumberInput(attrs={"class": "form-control", "step": "0.01"}),
    )
    date = forms.DateField(widget=forms.DateInput(attrs={"type": "date", "class": "form-control"}))

    def __init__(self, *args, payment, **kwargs):
        from accounting.services.payments import PaymentService

        super().__init__(*args, **kwargs)
        invoices = PaymentService.invoices_open_to(payment)
        self.fields["invoice"].queryset = Invoice.objects.filter(pk__in=[i.pk for i in invoices]).order_by("issue_date", "id")
        self.fields["invoice"].label_from_instance = (
            lambda inv: f"{inv.invoice_number} ({inv.issue_date}) - ${inv.outstanding_balance()} outstanding"
        )
        if not self.is_bound:
            self.fields["date"].initial = forms.fields.datetime.date.today
            if len(invoices) == 1:
                self.fields["invoice"].initial = invoices[0].pk
                self.fields["amount"].initial = min(payment.unapplied_amount, invoices[0].outstanding_balance())
