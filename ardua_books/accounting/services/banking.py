from decimal import Decimal
from django.contrib.contenttypes.models import ContentType
from django.db import transaction

from accounting import gl_codes
from accounting.models import (
    BankAccount,
    BankAccountType,
    BankTransaction,
    ChartOfAccount,
    AccountType,
    JournalEntry,
    JournalLine,
    Payment,
    TransactionRule,
)

from billing.models import Invoice


def non_bank_accounts():
    """
    Active accounts that any posting may name: the chart less the GL accounts
    behind bank and card accounts. A bank's GL account moves only with a
    transaction in its register (an import, or a matched transfer), so that
    register and GL stay equal; posting to it any other way breaks that.
    """
    return ChartOfAccount.objects.filter(is_active=True, bank_account__isnull=True).order_by("type", "code")


def offset_accounts_for_amount(amount):
    """
    Accounts a new bank transaction of amount may be posted against: a
    deposit offsets income, liability or equity; a withdrawal expense,
    liability or equity. Never a bank or card account (non_bank_accounts):
    money moving between them is matched as a transfer. None, zero or a
    non-finite amount offers nothing.
    """
    if amount is None or not Decimal(amount).is_finite() or amount == 0:
        return ChartOfAccount.objects.none()
    if amount > 0:
        types = [AccountType.INCOME, AccountType.LIABILITY, AccountType.EQUITY]
    else:
        types = [AccountType.EXPENSE, AccountType.LIABILITY, AccountType.EQUITY]
    return non_bank_accounts().filter(type__in=types)


def is_bank_account(account):
    return BankAccount.objects.filter(account=account).exists()


class BankAccountService:
    """
    Handles coordinated creation of BankAccounts,
    their associated ChartOfAccount records, and opening balance JEs.
    """

    @staticmethod
    def _next_coa_code():
        """
        Generates next COA code in the 1110–1199 range.
        Uses numeric sorting on existing string codes.
        """
        existing = (
            ChartOfAccount.objects
            .filter(code__gte="1110", code__lte="1199")
            .order_by("-code")
            .first()
        )

        if not existing:
            return "1110"

        try:
            n = int(existing.code)
            return str(n + 1)
        except ValueError:
            # Should never happen unless someone manually creates bad codes.
            raise RuntimeError(f"Invalid COA code encountered: {existing.code}")

    @staticmethod
    @transaction.atomic
    def create_bank_account(type, institution, masked, opening_balance):
        """
        Creates:
        1. A new COA asset or liability account
        2. A BankAccount row linked to that COA
        3. A JournalEntry for the opening balance (if nonzero)
        """

        is_credit_card = (type == "CREDIT_CARD")

        if is_credit_card:
            coa_type = AccountType.LIABILITY
        else:
            coa_type = AccountType.ASSET

        # Create COA record
        coa_code = BankAccountService._next_coa_code()
        coa_name = f"{institution} ({masked})"

        coa = ChartOfAccount.objects.create(
            code=coa_code,
            name=coa_name,
            type=coa_type,
            is_active=True,
        )

        # Create BankAccount wrapper
        ba = BankAccount.objects.create(
            account=coa,
            type=type,
            institution=institution,
            account_number_masked=masked,
            opening_balance=opening_balance,
        )

        if Decimal(opening_balance) != 0:
            BankAccountService._create_opening_balance_je(
                bank_account=ba,
                opening_balance=Decimal(opening_balance),
            )

        return ba

    @staticmethod
    def _create_opening_balance_je(bank_account, opening_balance):
        """
        Posts:
        ASSET account:
            positive opening:   Dr Bank / Cr Owner Equity
            negative opening:   Dr Owner Equity / Cr Bank
        LIABILITY account (credit cards):
           positive opening:   Dr Owner Equity / Cr Liability
        """
        owner_equity = gl_codes.gl_account(gl_codes.OWNER_EQUITY)

        je = JournalEntry.objects.create(
            description=f"Opening balance for {bank_account}",
            posted_by=None,
        )

        je.content_type = ContentType.objects.get_for_model(bank_account)
        je.object_id = bank_account.id
        je.save()

        is_asset = (bank_account.account.type == AccountType.ASSET)
        is_liability = (bank_account.account.type == AccountType.LIABILITY)

        if is_asset:
            if opening_balance > 0:
                # Dr Bank
                JournalLine.objects.create(
                    entry=je,
                    account=bank_account.account,
                    debit=opening_balance,
                    credit=0,
                )
                # Cr Equity
                JournalLine.objects.create(
                    entry=je,
                    account=owner_equity,
                    debit=0,
                    credit=opening_balance,
                )
            else:
                ob = abs(opening_balance)
                # Dr Equity
                JournalLine.objects.create(
                    entry=je,
                    account=owner_equity,
                    debit=ob,
                    credit=0,
                )
                # Cr Bank
                JournalLine.objects.create(
                    entry=je,
                    account=bank_account.account,
                    debit=0,
                    credit=ob,
                )

        elif is_liability:
            ob = opening_balance
            # Dr Owner Equity
            JournalLine.objects.create(
                entry=je,
                account=owner_equity,
                debit=ob,
                credit=0,
            )
            # Cr Liability
            JournalLine.objects.create(
                entry=je,
                account=bank_account.account,
                debit=0,
                credit=ob,
            )


class BankTransactionService:
    """
    Centralized logic for:
      • Creating bank transactions
      • Creating opening balance journal entries
      • Posting transactions to accounting
      • Creating payments from transactions
      • Linking bank activity to existing payments
    """

    # ----------------------------------------------------------------------
    # 1. CREATE BANK TRANSACTION
    # ----------------------------------------------------------------------
    @staticmethod
    @transaction.atomic
    def post_transaction(bank_account, date, description, amount, offset_account):
        """
        Creates a BankTransaction AND its associated JournalEntry.

        amount: positive = deposit
                negative = withdrawal / charge
        """
        txn = BankTransaction.objects.create(
            bank_account=bank_account,
            date=date,
            description=description,
            amount=Decimal(amount),
            offset_account=offset_account,
        )
        BankTransactionService.create_import_entry(txn, offset_account)
        return txn

    @staticmethod
    def create_import_entry(txn, offset_account):
        """
        Post an unmatched transaction against offset_account: create its JE
        (see import_entry_lines) and point txn at it.
        """
        je = JournalEntry.objects.create(
            posted_at=txn.date,
            description=f"Bank txn: {txn.description}",
            source_content_type=ContentType.objects.get_for_model(BankTransaction),
            source_object_id=txn.id,
        )
        BankTransactionService.create_lines(
            je, BankTransactionService.import_entry_lines(txn, offset_account)
        )
        txn.journal_entry = je
        txn.offset_account = offset_account
        txn.save(update_fields=["journal_entry", "offset_account"])
        return je

    @staticmethod
    def import_entry_lines(txn, offset_account):
        """
        The (account, debit, credit) lines of an unmatched transaction's JE:
        a deposit debits the bank and credits the offset; a withdrawal the
        reverse.
        """
        amt = abs(txn.amount)
        bank = txn.bank_account.account
        if txn.amount > 0:
            return [(bank, amt, Decimal("0")), (offset_account, Decimal("0"), amt)]
        return [(offset_account, amt, Decimal("0")), (bank, Decimal("0"), amt)]

    @staticmethod
    def expense_entry_lines(txn, expense_account):
        """
        The (account, debit, credit) lines of a transaction linked to an
        expense. A charge debits the expense; a credit (refund) credits it.
        """
        amt = abs(txn.amount)
        bank = txn.bank_account.account
        if txn.amount > 0:
            return [(bank, amt, Decimal("0")), (expense_account, Decimal("0"), amt)]
        return [(expense_account, amt, Decimal("0")), (bank, Decimal("0"), amt)]

    @staticmethod
    def create_lines(je, lines):
        for account, debit, credit in lines:
            JournalLine.objects.create(entry=je, account=account, debit=debit, credit=credit)

    # ----------------------------------------------------------------------
    # 2. CREATE OPENING BALANCE JOURNAL ENTRY
    # ----------------------------------------------------------------------
    @staticmethod
    @transaction.atomic
    def create_opening_balance_entry(bank_account):
        """
        Creates a JE for the bank account's opening balance.
        Only used at account creation time.
        """
        ob = bank_account.opening_balance
        if ob == 0:
            return None

        je = JournalEntry.objects.create(
            posted_at=bank_account.created_at.date(),
            description=f"Opening Balance for {bank_account}",
            source_content_type=ContentType.objects.get_for_model(BankAccount),
            source_object_id=bank_account.id,
        )

        # Debit (increase) bank account asset
        JournalLine.objects.create(
            entry=je,
            account=bank_account.account,
            debit=ob,
            credit=Decimal("0"),
        )

        # Credit Owner Equity
        offset = gl_codes.gl_account(gl_codes.OWNER_EQUITY)
        JournalLine.objects.create(
            entry=je,
            account=offset,
            debit=Decimal("0"),
            credit=ob,
        )

        return je

    # ----------------------------------------------------------------------
    # 3. CREATE PAYMENT FROM BANK TRANSACTION
    # ----------------------------------------------------------------------
    @staticmethod
    @transaction.atomic
    def create_payment_from_transaction(txn, client, date, amount, method, memo):
        """
        Creates a Payment and links it to the BankTransaction, which posts it
        to the deposit's GL account (see link_existing_payment).
        """
        payment = Payment.objects.create(
            client=client,
            date=date,
            amount=Decimal(amount),
            method=method,
            memo=memo,
            unapplied_amount=Decimal(amount),
        )
        return BankTransactionService.link_existing_payment(txn, payment)

    # ----------------------------------------------------------------------
    # 4. LINK BANK TRANSACTION TO EXISTING PAYMENT
    # ----------------------------------------------------------------------
    @staticmethod
    @transaction.atomic
    def link_existing_payment(txn, payment):
        """
        Links a bank transaction to a pre-existing payment.

        Only allowed if:
          • txn.payment is None
          • payment.amount == txn.amount

        Also updates the payment date, and its JE's date, to match the bank
        transaction date, since the bank statement date is authoritative.

        Posting: the deposit and the payment are one receipt of money, so
        exactly one JE may remain -- the payment's, debiting the deposit's own
        GL account:
          • the transaction's import JE (DR bank / CR offset) is deleted;
          • a payment posted before it was linked debited Cash (undeposited
            funds); that debit moves to the deposit's account;
          • a payment not yet posted is posted straight to the deposit's account.
        """
        if txn.payment is not None:
            raise ValueError("Bank transaction is already linked to a payment.")

        if txn.is_matched:
            raise ValueError("Bank transaction is already matched to an expense or transfer.")

        other_txn = payment.bank_transactions.exclude(pk=txn.pk).first()
        if other_txn is not None:
            raise ValueError(
                f"Payment is already linked to another bank transaction ({other_txn})."
            )

        if Decimal(payment.amount) != Decimal(txn.amount):
            raise ValueError(
                f"Payment (${payment.amount}) and transaction (${txn.amount}) amounts do not match."
            )

        # Update payment date to match bank transaction (authoritative source)
        if payment.date != txn.date:
            payment.date = txn.date
            payment.save(update_fields=["date"])

        BankTransactionService._delete_import_entry(txn)

        deposit_account = txn.bank_account.account
        je = payment.post_to_accounting(deposit_account=deposit_account)
        je.lines.filter(account__code=gl_codes.CASH, debit__gt=0).update(account=deposit_account)
        # A payment posted before it was linked carries its old date; the
        # entry now records the deposit, so it takes the deposit's date too.
        je.posted_at = txn.date
        je.save(update_fields=["posted_at"])

        txn.payment = payment
        txn.journal_entry = je
        txn.save(update_fields=["payment", "journal_entry"])

        return payment

    @staticmethod
    def _delete_import_entry(txn):
        """
        Delete the JE post_transaction() created for txn, before the txn is
        matched to a payment, expense or transfer that posts its own JE.

        Only a JE sourced from this transaction is deleted. Callers check that
        txn is unmatched, so this is a guard, not a filter.
        """
        je = txn.journal_entry
        if je is None:
            return
        BankTransactionService._check_import_entry(txn, je)
        je.delete()
        txn.journal_entry = None

    @staticmethod
    def _check_import_entry(txn, je):
        """Raise unless je is the import JE post_transaction() made for txn."""
        if not (
            je.source_content_type_id == ContentType.objects.get_for_model(BankTransaction).id
            and je.source_object_id == txn.id
        ):
            raise ValueError(f"Journal entry {je.id} does not belong to bank transaction {txn.id}.")

    # ----------------------------------------------------------------------
    # 5. CHANGE OFFSET ACCOUNT ON EXISTING TRANSACTION
    # ----------------------------------------------------------------------
    @staticmethod
    @transaction.atomic
    def retag_transaction(txn, new_offset_account):
        """
        Retags (recategorizes) an unmatched bank transaction: its JE is
        rebuilt against new_offset_account, or created if it has none.

        A matched transaction's JE belongs to its payment, expense or
        transfer, so it is refused rather than rebuilt as an import entry.
        """
        if txn.is_matched:
            raise ValueError(
                "This transaction is matched to a payment, expense or transfer; "
                "only an unmatched transaction can be recategorized."
            )
        if is_bank_account(new_offset_account):
            raise ValueError(
                f"{new_offset_account} is a bank or card account; money moving between "
                "accounts is recorded with Match Transfer, not by recategorizing."
            )

        je = txn.journal_entry
        if je is None:
            BankTransactionService.create_import_entry(txn, new_offset_account)
            return txn

        BankTransactionService._check_import_entry(txn, je)
        je.lines.all().delete()
        BankTransactionService.create_lines(
            je, BankTransactionService.import_entry_lines(txn, new_offset_account)
        )

        txn.offset_account = new_offset_account
        txn.save(update_fields=["offset_account"])

        return txn

    @staticmethod
    @transaction.atomic
    def retag_transactions(bank_account, txns, new_offset_account):
        """
        Recategorize several unmatched transactions of one bank account, all
        or none: any matched transaction, or one from another account, refuses
        the whole batch.
        """
        txns = list(txns)
        if not txns:
            raise ValueError("No transactions selected.")
        for txn in txns:
            if txn.bank_account_id != bank_account.id:
                raise ValueError(f"Transaction {txn} is not in {bank_account}.")
            try:
                BankTransactionService.retag_transaction(txn, new_offset_account)
            except ValueError as e:
                raise ValueError(f"{txn}: {e}") from e
        return txns

    @staticmethod
    def mark_as_owner_equity(txn):
        """
        Record an unmatched transaction as an owner contribution (deposit) or
        draw (withdrawal): offset Owner Equity 3000.
        """
        return BankTransactionService.retag_transaction(
            txn, gl_codes.gl_account(gl_codes.OWNER_EQUITY)
        )

    # ----------------------------------------------------------------------
    # 6. LINK BANK TRANSACTION TO EXPENSE
    # ----------------------------------------------------------------------
    @staticmethod
    @transaction.atomic
    def link_expense(txn, expense):
        """
        Links a bank transaction to an expense and posts to GL.

        A charge (negative amount) is an expense:
            DR Expense Account (from expense.category.account)
            CR Bank Account (from txn.bank_account.account)

        A credit (positive amount: a refund or statement credit) reduces the
        expense, posted the other way round (a contra-expense):
            DR Bank Account
            CR Expense Account

        The expense's sign mirrors the transaction's (expense.amount ==
        -txn.amount): a refund is a negative expense, never a positive one.

        Also updates expense.payment_account to the bank account.
        """
        if txn.expense is not None:
            raise ValueError("Bank transaction is already linked to an expense.")

        if txn.payment is not None:
            raise ValueError("Bank transaction is already linked to a payment.")

        if expense.funding_account_id is not None:
            raise ValueError(
                f"This expense is recorded as paid from {expense.funding_account}, outside the "
                "business accounts. If the card or bank paid it instead, edit the expense and "
                "clear its funding account first (that removes its journal entry), then link it."
            )

        if txn.amount > 0 and expense.amount > 0:
            raise ValueError(
                f"This transaction is a credit (a refund) of ${txn.amount}. Link it to a "
                f"refund -- an expense with a negative amount -- not to an expense of ${expense.amount}."
            )
        if txn.amount < 0 and expense.amount < 0:
            raise ValueError(
                f"This transaction is a charge of ${abs(txn.amount)}; it cannot be linked to "
                f"a refund (an expense of ${expense.amount})."
            )

        if expense.amount != -txn.amount:
            raise ValueError(
                f"The expense (${expense.amount}) does not mirror the transaction "
                f"(${txn.amount}); a linked expense's amount is the transaction's."
            )

        if expense.pk and expense.bank_transactions.exclude(pk=txn.pk).exists():
            raise ValueError("This expense is already linked to another bank transaction.")

        expense_account = expense.category.account
        if not expense_account:
            raise ValueError(
                f"Expense category '{expense.category.name}' has no GL account assigned. "
                "Please assign a GL account to this category first."
            )

        # Delete the original JE from post_transaction() to avoid double-posting
        BankTransactionService._delete_import_entry(txn)

        # Update expense with payment account
        expense.payment_account = txn.bank_account
        expense.save(update_fields=["payment_account"])

        txn.expense = expense
        BankTransactionService.create_expense_entry(txn, expense)
        return expense

    @staticmethod
    def linked_expense_description(expense):
        return f"Expense: {expense.description or expense.category.name}"[:255]

    @staticmethod
    def create_expense_entry(txn, expense):
        """
        Post txn's JE as linked to expense (see link_expense) and point txn at
        it, offset by the expense's category account.
        """
        from billing.models import Expense

        expense_account = expense.category.account
        je = JournalEntry.objects.create(
            posted_at=txn.date,
            description=BankTransactionService.linked_expense_description(expense),
            source_content_type=ContentType.objects.get_for_model(Expense),
            source_object_id=expense.id,
        )
        BankTransactionService.create_lines(
            je, BankTransactionService.expense_entry_lines(txn, expense_account)
        )
        txn.offset_account = expense_account
        txn.journal_entry = je
        txn.save(update_fields=["expense", "offset_account", "journal_entry"])
        return je

    @staticmethod
    def check_expense_entry(je, expense):
        """Raise unless je is the JE posted for expense."""
        from billing.models import Expense

        if not (
            je.source_content_type_id == ContentType.objects.get_for_model(Expense).id
            and je.source_object_id == expense.id
        ):
            raise ValueError(f"Journal entry {je.id} does not belong to expense {expense.id}.")

    # ----------------------------------------------------------------------
    # 6b. UNMATCH
    # ----------------------------------------------------------------------
    @staticmethod
    @transaction.atomic
    def unmatch(txn, offset_account=None, delete_expense=False):
        """
        Undo an expense link or a transfer match, returning the transaction
        (both of them, for a transfer) to unmatched: the match's JE is deleted
        and an import entry is posted against offset_account (default Owner
        Equity 3000, where imports land).

        delete_expense also deletes the unlinked expense; an expense already
        on an invoice is refused. Payment links are not unmatched here.
        """
        offset = offset_account or gl_codes.gl_account(gl_codes.OWNER_EQUITY)

        if txn.payment_id:
            raise ValueError(
                "This transaction is linked to a payment; unmatching a payment is not supported."
            )

        if txn.expense_id:
            expense = txn.expense
            if delete_expense and not BankTransactionService.expense_deletable(expense):
                raise ValueError(
                    "This expense is on an invoice, so it cannot be deleted; unmatch it without deleting."
                )
            je = txn.journal_entry
            if je is not None:
                BankTransactionService.check_expense_entry(je, expense)
                je.delete()
            txn.expense = None
            txn.journal_entry = None
            txn.save(update_fields=["expense", "journal_entry"])
            if not expense.bank_transactions.exists():
                expense.payment_account = None
                expense.save(update_fields=["payment_account"])
            BankTransactionService.create_import_entry(txn, offset)
            if delete_expense:
                expense.delete()
            return txn

        if txn.transfer_pair_id:
            other = txn.transfer_pair
            je = txn.journal_entry
            if je is not None:
                if not (
                    je.source_content_type_id == ContentType.objects.get_for_model(BankTransaction).id
                    and je.source_object_id in (txn.id, other.id)
                ):
                    raise ValueError(f"Journal entry {je.id} does not belong to this transfer.")
                je.delete()
            for side in (txn, other):
                side.transfer_pair = None
                side.journal_entry = None
                side.save(update_fields=["transfer_pair", "journal_entry"])
            for side in (txn, other):
                BankTransactionService.create_import_entry(side, offset)
            return txn

        raise ValueError("This transaction is not matched.")

    @staticmethod
    def expense_deletable(expense):
        """An expense already on an invoice is kept: the invoice bills it."""
        from billing.models import BillableStatus

        return expense.status != BillableStatus.BILLED and not expense.invoice_line_id

    # ----------------------------------------------------------------------
    # 7. MATCH INTER-ACCOUNT TRANSFER
    # ----------------------------------------------------------------------
    @staticmethod
    @transaction.atomic
    def match_transfer(txn_from, txn_to):
        """
        Matches two bank transactions as an inter-account transfer.

        For example: paying a credit card from checking:
        - txn_from: checking withdrawal (-$500)
        - txn_to: credit card payment (+$500)

        Creates a single journal entry:
            DR destination account (liability/asset being paid)
            CR source account (asset/liability paying)

        Both transactions share the same JE and are linked via transfer_pair.
        """
        # Validation: neither should already be matched
        if txn_from.is_matched:
            raise ValueError("Source transaction is already matched to a payment, expense, or transfer.")
        if txn_to.is_matched:
            raise ValueError("Destination transaction is already matched to a payment, expense, or transfer.")

        # Must be different accounts
        if txn_from.bank_account_id == txn_to.bank_account_id:
            raise ValueError("Cannot match a transfer between the same account.")

        # Money leaves one account and arrives in the other: one amount must be
        # negative (withdrawal) and the other positive (deposit, or a payment
        # on a credit card). Two withdrawals of the same size are not a transfer.
        if txn_from.amount == 0 or txn_to.amount == 0:
            raise ValueError("Cannot match a zero-amount transaction as a transfer.")
        if (txn_from.amount > 0) == (txn_to.amount > 0):
            kind = "deposits or payments" if txn_from.amount > 0 else "withdrawals or charges"
            raise ValueError(
                f"A transfer needs one withdrawal and one deposit or payment; both transactions are {kind}."
            )

        if abs(txn_from.amount) != abs(txn_to.amount):
            raise ValueError(
                f"Transaction amounts don't match: ${abs(txn_from.amount)} vs ${abs(txn_to.amount)}"
            )

        # Delete original JEs from post_transaction() to avoid double-posting
        BankTransactionService._delete_import_entry(txn_from)
        BankTransactionService._delete_import_entry(txn_to)

        # The negative side is the source (money leaving); the positive side
        # the destination (a deposit, or a payment reducing a card balance).
        if txn_from.amount < 0:
            source_txn = txn_from
            dest_txn = txn_to
        else:
            source_txn = txn_to
            dest_txn = txn_from

        source_account = source_txn.bank_account.account
        dest_account = dest_txn.bank_account.account
        amt = abs(source_txn.amount)

        # Create journal entry for the transfer
        je = JournalEntry.objects.create(
            posted_at=source_txn.date,
            description=f"Transfer: {source_txn.bank_account.institution} → {dest_txn.bank_account.institution}",
            source_content_type=ContentType.objects.get_for_model(BankTransaction),
            source_object_id=source_txn.id,
        )

        # DR destination (receiving) account
        JournalLine.objects.create(
            entry=je,
            account=dest_account,
            debit=amt,
            credit=Decimal("0"),
        )

        # CR source (paying) account
        JournalLine.objects.create(
            entry=je,
            account=source_account,
            debit=Decimal("0"),
            credit=amt,
        )

        # Link both transactions to the JE and each other
        txn_from.journal_entry = je
        txn_from.transfer_pair = txn_to
        txn_from.offset_account = txn_to.bank_account.account
        txn_from.save(update_fields=["journal_entry", "transfer_pair", "offset_account"])

        txn_to.journal_entry = je
        txn_to.transfer_pair = txn_from
        txn_to.offset_account = txn_from.bank_account.account
        txn_to.save(update_fields=["journal_entry", "transfer_pair", "offset_account"])

        return je

    @staticmethod
    def suggest_category(txn):
        """
        Return the highest-priority matching TransactionRule's category for txn, or None.
        Rules are pre-ordered by (-priority, name).
        """
        from billing.models import ExpenseCategory

        rules = (
            TransactionRule.objects
            .filter(is_active=True)
            .select_related("category__account")
        )
        desc_lower = txn.description.lower()
        for rule in rules:
            if rule.bank_account_id and rule.bank_account_id != txn.bank_account_id:
                continue
            if rule.description_contains.lower() in desc_lower:
                return rule.category
        return None