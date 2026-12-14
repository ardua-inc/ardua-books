# Ardua Books

## Requirements and Design Document

---

## 1. Overview

Ardua Books is a lightweight, integrated billing and accounting platform designed for an independent consultant or a very small consulting firm. The system provides:

- Client management
- Time entry and expense capture with receipt uploads
- Invoice generation with PDF output
- General ledger accounting with automatic posting
- Payment tracking and allocation
- Bank account management with transaction import
- Financial reporting (Trial Balance, Income Statement, AR Aging)
- Mobile/PWA quick-entry interface

The system is **not** intended to be a full ERP or multi-entity accounting system, but is architected to evolve and support additional accounting functions over time.

---

## 2. Functional Requirements

### 2.1 Client Management

Users can create, update, and list clients. Each client record stores:

| Field | Description |
|-------|-------------|
| name | Unique client identifier |
| billing_address | Full billing address (text) |
| email | Contact email |
| phone | Contact phone |
| default_hourly_rate | Default rate for time entries |
| payment_terms_days | Net payment terms (e.g., 30 days) |
| is_active | Active/inactive flag |

**Behavior:**
- List views show active clients by default
- Option to include inactive clients in listings
- Client name must be unique

### 2.2 Consultant Management

Each Django `User` may have an associated `Consultant` record:

| Field | Description |
|-------|-------------|
| user | One-to-one link to Django User |
| display_name | Name shown on reports/invoices |
| default_hourly_rate | Optional rate override |

Consultant records are used for time entry attribution and rate defaults.

### 2.3 Time Entry Management

Time entries represent billable work performed.

| Field | Description |
|-------|-------------|
| client | Associated client |
| consultant | Who performed the work |
| work_date | Date work was performed |
| hours | Number of hours worked |
| description | Work description |
| billing_rate | Rate at time of entry (snapshot) |
| status | UNBILLED, BILLED, or WRITTEN_OFF |
| invoice_line | Link to InvoiceLine when billed |

**Behavior:**
- Billing rate defaults from client, then consultant if not set
- Only UNBILLED entries can be attached to invoices
- Status changes to BILLED when invoice is issued
- List view shows latest entries first

### 2.4 Expense Management

Expenses represent reimbursable or non-reimbursable costs.

| Field | Description |
|-------|-------------|
| client | Optional (required if billable) |
| category | ExpenseCategory reference |
| expense_date | Date of expense |
| amount | Expense amount |
| description | Expense description |
| billable | Whether expense is billable |
| status | UNBILLED, BILLED, or WRITTEN_OFF |
| receipt | File upload (image or PDF) |
| invoice_line | Link to InvoiceLine when billed |

**Behavior:**
- Billable expenses must have a client assigned
- If saved as billable without client, automatically set to non-billable
- Receipts stored in date-organized directories (`receipts/%Y/%m/%d/`)
- Only billable, UNBILLED expenses can be attached to invoices
- An expense linked to a bank transaction is posted by that transaction's journal entry; saving the expense rebuilds the entry in the same database transaction (category → the debit's GL account; description). The entry keeps the transaction's date and amount, so an amount that no longer mirrors the transaction is refused (unmatch first)

### 2.5 Expense Categories

| Field | Description |
|-------|-------------|
| name | Category name (unique) |
| billable_by_default | Default billable flag for new expenses |
| account | GL expense account; changing it rebuilds the journal entries of the category's posted expenses, and it cannot be cleared while any are posted |

### 2.6 Recurring Charges

Recurring charges represent fixed-fee items billed on a regular schedule (e.g., monthly hosting fees, quarterly retainers).

| Field | Description |
|-------|-------------|
| client | Associated client |
| description | Charge description |
| amount | Charge amount |
| frequency | MONTHLY, QUARTERLY, or ANNUALLY |
| start_date | Date charge becomes active |
| end_date | Optional end date (null for indefinite) |
| is_active | Active/inactive flag |
| last_billed_date | Date of most recent billing (auto-updated) |

**Behavior:**
- Active charges with `start_date` on or before today appear when creating invoices
- System calculates all unbilled periods since `start_date` or `last_billed_date`
- Each period shown as separate selectable row (e.g., "January 2026", "February 2026")
- When attached to invoice, creates `RecurringChargeOccurrence` record
- `last_billed_date` updated to latest billed period
- If invoice voided/deleted, occurrences removed and `last_billed_date` recomputed

### 2.6.1 Recurring Charge Occurrences

Each time a recurring charge is billed, an occurrence record is created:

| Field | Description |
|-------|-------------|
| recurring_charge | Parent RecurringCharge |
| invoice_line | Associated InvoiceLine |
| amount_billed | Amount at time of billing (snapshot) |
| occurrence_date | First day of the billing period |

### 2.7 Invoice Management

Invoices aggregate billable time and expenses for a client.

| Field | Description |
|-------|-------------|
| client | Associated client |
| invoice_number | Auto-assigned on save when blank (see 7.3); may be typed |
| sequence | Vestigial, always 0 (backlog: remove) |
| issue_date | Date invoice was issued |
| due_date | Payment due date |
| status | DRAFT, ISSUED, PAID, or VOID |
| notes | Additional invoice notes |
| subtotal | Cached subtotal amount |
| tax_amount | Cached tax amount |
| total | Cached total amount |

**Constraints:**
- Only one DRAFT invoice per client at any time
- A blank invoice number is assigned on save, following the scheme of the latest numbered invoice (7.3)
- Due date defaults to issue_date + client.payment_terms_days
- Cached totals recalculated when lines change

### 2.8 Invoice Lines

Each invoice contains one or more line items:

| Field | Description |
|-------|-------------|
| invoice | Parent invoice |
| line_type | TIME, EXPENSE, RECURRING, ADJUSTMENT, or GENERAL |
| description | Line item description |
| quantity | Quantity (hours for time, 1 for expenses/recurring) |
| unit_price | Rate or amount |
| line_total | Auto-calculated (quantity x unit_price) |

**Behavior:**
- TIME lines link back to TimeEntry records
- EXPENSE lines link back to Expense records
- RECURRING lines link back to RecurringChargeOccurrence records
- Line total automatically computed on save
- Lines ordered by creation time

### 2.9 Attaching Unbilled Items

From invoice create/edit, users select unbilled time, expenses, and recurring charge periods to attach:

**Selection Criteria for Time/Expenses:**
- Same client as invoice
- Status is UNBILLED
- Not already attached to any invoice

**Selection Criteria for Recurring Charges:**
- Same client as invoice
- Charge is active
- `start_date` on or before today
- Has unbilled periods (based on `last_billed_date` and frequency)

**Attachment Process:**
- TIME line created: quantity = hours, unit_price = billing_rate
- EXPENSE line created: quantity = 1, unit_price = amount
- RECURRING line created: quantity = 1, unit_price = charge amount, description includes period label
- Source item links to new InvoiceLine via `invoice_line` field
- For recurring charges, RecurringChargeOccurrence created and `last_billed_date` updated
- Invoice totals recalculated immediately

### 2.10 Invoice Status Transitions

| Transition | Actions |
|------------|---------|
| DRAFT → ISSUED | Attached items marked BILLED; GL entry created (DR A/R, CR Revenue) |
| ISSUED → VOID | GL reversing entry created; items may revert to UNBILLED |
| ISSUED → DRAFT | GL reversing entry created; allows line editing |
| Delete DRAFT | Attached items detached and reverted to UNBILLED |

### 2.11 PDF Generation

The system generates:

1. **Print-friendly HTML** – Invoice with header, lines, totals
2. **Combined PDF** – Invoice PDF with receipt pages appended
   - Invoice rendered via WeasyPrint
   - PDF receipts appended directly
   - Image receipts rendered to PDF pages and appended

---

## 3. Accounting Requirements

### 3.1 Chart of Accounts

The system maintains a chart of accounts with five account types:

| Type | Normal Balance | Examples |
|------|----------------|----------|
| ASSET | Debit | Cash, Accounts Receivable |
| LIABILITY | Credit | Accounts Payable |
| EQUITY | Credit | Owner Equity |
| INCOME | Credit | Consulting Revenue |
| EXPENSE | Debit | Operating Expenses |

**Default Accounts (created via migration):**

| Code | Name | Type |
|------|------|------|
| 1000 | Cash | Asset |
| 1100 | Accounts Receivable | Asset |
| 3000 | Owner Equity | Equity |
| 4000 | Consulting Revenue | Income |
| 4100 / 4200 | Consulting Revenue - <client> (a client's own revenue account, set on the client) | Income |
| 4500 | Hosting Revenue | Income |
| 4900 | Reimbursed Expenses | Income |

### 3.2 Journal Entries

Journal entries record all financial transactions:

| Field | Description |
|-------|-------------|
| posted_at | Timestamp of posting |
| posted_by | User who created entry |
| description | Transaction description |
| content_type | Generic FK type (Invoice, Payment, etc.) |
| object_id | Generic FK ID |

**Journal Lines:**

| Field | Description |
|-------|-------------|
| entry | Parent JournalEntry |
| account | ChartOfAccount reference |
| debit | Debit amount |
| credit | Credit amount |

**Constraints:**
- Total debits must equal total credits per entry
- All posting/reversing wrapped in `transaction.atomic()`

### 3.3 Automatic Posting Rules

**Invoice Issued (DRAFT → ISSUED)** — revenue is credited by line type (3.3.18):
```
Dr Accounts Receivable (1100)          [invoice total]
    Cr client's revenue account        [TIME, GENERAL and ADJUSTMENT lines]
                                       (Client.revenue_account, else 4000)
    Cr Hosting Revenue (4500)          [RECURRING lines]
    Cr Reimbursed Expenses (4900)      [EXPENSE lines]
```
Each account gets one line; an account whose lines net negative is debited.
An invoice with no lines posts its total to the client's revenue account. An
invoice whose lines do not add up to its total is refused and stays a draft.
Before 3.3.18 the whole total went to 4000; `repost_invoice_revenue --since
<date>` re-posts older invoices (dry run unless `--apply`).

**Invoice Voided/Reverted (ISSUED → VOID/DRAFT):** the entry that posted the
invoice is reversed line for line (not recomputed), so an invoice posted under
older rules is reversed on the accounts it was posted to.

**Duplicate Prevention:**
- System checks count of JournalEntries for document
- Odd count = currently posted
- Even count = currently reversed
- Prevents duplicate postings

### 3.3.1 Closed Periods

- `PeriodLock` rows (append-only; newest in force) record `closed_through`, a
  note, and a fingerprint of the closed period's per-account totals
- Nothing dated on or before `closed_through` may be created, changed, moved in
  or out, or deleted: `JournalEntry` (UTC date of `posted_at`), `JournalLine`
  (its entry's date), `BankTransaction` (`date`)
- Enforced twice: `pre_save`/`pre_delete` signals raise `LockedPeriodError`
  (a `ValueError`, so views that already catch it show it on the form;
  `LockedPeriodMiddleware` turns any other into a message and a redirect), and
  on PostgreSQL the `period_lock_guard` trigger (migration accounting 0017)
  refuses inserts, updates and deletes that bypass the ORM's signals
- No override: unlock (`lock_books --unlock`), correct, lock again; each step is
  a history row
- CSV import skips rows dated in the closed period and lists them
- `release_check` compares the closed period with the lock's fingerprint
- Reviewed adjustments are posted with `post_journal_entry` from a JSON spec
  that names the balances it was drafted against

### 3.4 Payment Management

Payments record money received from clients:

| Field | Description |
|-------|-------------|
| client | Client making payment |
| date | Payment date |
| amount | Total payment amount |
| method | CHECK, ACH, CASH, CARD, or OTHER |
| memo | Payment reference/notes |
| unapplied_amount | Portion not yet allocated |

**Payment Applications:**

| Field | Description |
|-------|-------------|
| payment | Parent Payment |
| invoice | Invoice receiving payment |
| amount | Amount applied to this invoice |

**GL Entry on Payment:**
```
Dr Cash (1000)                   [total amount]
    Cr Accounts Receivable (1100) [applied amount]
    Cr Unapplied Payments         [unapplied amount]
```

### 3.5 Bank Account Management

Bank accounts track cash positions:

| Field | Description |
|-------|-------------|
| account | One-to-one link to ChartOfAccount |
| type | CHECKING, SAVINGS, CREDIT_CARD, or CASH |
| institution | Bank/institution name |
| account_number_masked | Last 4 digits for display |
| opening_balance | Starting balance |

**Balance Calculation:**
- Computed from GL entries against linked ChartOfAccount
- Opening balance + sum of debits - sum of credits

### 3.6 Bank Transactions

Individual transactions within bank accounts:

| Field | Description |
|-------|-------------|
| bank_account | Parent BankAccount |
| date | Transaction date |
| description | Transaction description |
| amount | Positive = deposit, negative = withdrawal |
| journal_entry | Link to GL entry when posted |
| offset_account | Offset account for GL posting |
| payment | Link to Payment if matched |

### 3.7 Bank Import

CSV import with configurable mapping:

| Field | Description |
|-------|-------------|
| bank_account | Account for import |
| date_column_index | CSV column for date |
| description_column_index | CSV column for description |
| amount_column_index | CSV column for amount |
| date_format | Python strptime format |
| sign_rule | How to interpret amounts |
| skip_if_description_contains | Filter unwanted transactions |

**Sign Rules:**
- AS_IS: Use amount as provided
- NEGATE: Flip sign
- SEPARATE_COLUMNS: Debit/credit in different columns

---

## 4. Reporting Requirements

### 4.1 Trial Balance

- Lists all accounts with aggregated debit and credit totals
- Computes net balance per account
- Verifies total debits = total credits
- Filterable by date range (default: all time)
- Print, PDF and CSV exports use the period on screen and show it in their heading

### 4.2 Income Statement

- Lists INCOME and EXPENSE accounts only
- Computes total revenue
- Computes total expenses
- Calculates net income (revenue - expenses)
- Filterable by date range (default: year to date)
- Basis: accrual (default) or cash, chosen on screen and carried to the exports,
  which name it (print and PDF heading, CSV second row, file name)
- Cash basis (`accounting/income_statement.py`, one function for screen and
  exports): journal lines from invoices issued on or after `CASH_BASIS_START`
  (default 2026-01-01) are left out; instead each payment dated in the period
  counts its applications to those invoices, split across revenue accounts in
  proportion to the invoice's current posting (to the cent, the last account
  taking the rounding). Applications to earlier invoices are not counted: those
  invoices were reported when issued (the filed 2025 return). A payment's
  unapplied remainder counts on the client's revenue account when received
  (if on or after the start date) and, once applied, moves to the accounts of
  the invoice it paid, still on the payment's date. No journal entries change;
  the basis is a report setting
- Print, PDF and CSV exports use the period on screen and show it in their heading

### 4.3 AR Aging Report

- Lists all outstanding (ISSUED, unpaid) invoices
- Groups by aging buckets: Current, 1-30, 31-60, 61-90, 90+ days
- Shows invoice details and amounts
- Summarizes totals by bucket

### 4.4 Client Balance Summary

- Lists all clients with outstanding balances
- Shows total invoiced, total paid, balance due
- Sorted by balance amount

---

## 5. Mobile/PWA Requirements

### 5.1 Mobile Entry Shell

Available at `/m/`, optimized for small screens:

- "New Time Entry" button
- "New Expense" button
- Quick access to recent entries

### 5.2 Mobile API Endpoints

| Endpoint | Method | Purpose |
|----------|--------|---------|
| `/m/api/time-entries/` | POST | Create time entry (JSON) |
| `/m/api/expenses/` | POST | Create expense (JSON) |
| `/m/api/meta/` | GET | Retrieve client/category lists |

**Authentication:**
- Session-based login (same as desktop)
- CSRF token required via `X-CSRFToken` header

### 5.3 PWA Features

- **Web App Manifest** – App name, icons, theme colors, start URL
- **Service Worker** – Caches shell, JS, CSS, manifest for offline access
- **Add to Home Screen** – Supported on iOS and Android
- **Icons** – 192px and 512px PNG icons

---

## 6. Domain Model

### 6.1 Entity Relationships

```
Client (1) ─────────────── (*) TimeEntry
   │                              │
   │                              │ invoice_line
   │                              ▼
   ├──────────────────── (*) InvoiceLine ◄─── (*) Expense
   │                              │
   │                              │ ▲
   │                              │ │ invoice_line
   │                              │ │
   │                              │ RecurringChargeOccurrence
   │                              │         │
   │                              │         │ recurring_charge
   │                              │         ▼
   ├──────────────────── (*) RecurringCharge
   │                              │
   │                              │ invoice
   │                              ▼
   └─────────────────────── (*) Invoice
                                  │
                                  │ (generic FK)
                                  ▼
                            JournalEntry ◄─── Payment
                                  │
                                  ▼
                            (*) JournalLine ──── ChartOfAccount
                                                       │
                                                       │ (1:1)
                                                       ▼
                                                  BankAccount
                                                       │
                                                       ▼
                                              (*) BankTransaction
```

### 6.2 Key Relationships

| Relationship | Type | Description |
|--------------|------|-------------|
| Client → TimeEntry | 1:N | Client has many time entries |
| Client → Expense | 1:N | Client has many expenses (if billable) |
| Client → RecurringCharge | 1:N | Client has many recurring charges |
| Client → Invoice | 1:N | Client has many invoices |
| Invoice → InvoiceLine | 1:N | Invoice has many lines |
| TimeEntry → InvoiceLine | 1:1 | Time entry links to one line |
| Expense → InvoiceLine | 1:1 | Expense links to one line |
| RecurringChargeOccurrence → InvoiceLine | 1:1 | Occurrence links to one line |
| RecurringCharge → RecurringChargeOccurrence | 1:N | Charge has many occurrences |
| Invoice → JournalEntry | 1:N | Invoice may have multiple entries (post/reverse) |
| Payment → JournalEntry | 1:1 | Payment creates one GL entry |
| Payment → PaymentApplication | 1:N | Payment allocated to multiple invoices |
| ChartOfAccount → BankAccount | 1:1 | Bank account links to GL account |
| BankAccount → BankTransaction | 1:N | Account has many transactions |

---

## 7. Technical Architecture

### 7.1 Application Layers

```
┌─────────────────────────────────────────────────────────┐
│                    Presentation Layer                    │
│  Django Templates │ Mobile PWA │ PDF Generation          │
├─────────────────────────────────────────────────────────┤
│                    Application Layer                     │
│  Views (CRUD) │ Forms │ URL Routing                      │
├─────────────────────────────────────────────────────────┤
│                    Business Logic Layer                  │
│  billing/services.py │ accounting/services/              │
├─────────────────────────────────────────────────────────┤
│                    Data Access Layer                     │
│  Django ORM │ Models │ Migrations                        │
├─────────────────────────────────────────────────────────┤
│                    Infrastructure                        │
│  PostgreSQL/SQLite │ File Storage │ Static Files         │
└─────────────────────────────────────────────────────────┘
```

### 7.2 Module Organization

**billing/** – Operational billing and receivables
- `models.py` – Client, Consultant, TimeEntry, Expense, Invoice, InvoiceLine, RecurringCharge, RecurringChargeOccurrence
- `services.py` – Item attachment/detachment, recurring charge billing (invoice numbering lives on the `Invoice` model)
- `views.py` – CRUD views, PDF generation, mobile endpoints
- `forms.py` – Django forms for data entry
- `templatetags/` – Custom template filters

**accounting/** – General ledger and financial reporting
- `models.py` – ChartOfAccount, JournalEntry, JournalLine, Payment, BankAccount, BankTransaction
- `services/posting.py` – GL posting and reversing logic
- `services/banking.py` – Bank transaction operations
- `services/importing.py` – CSV import utilities
- `services/payment_allocation.py` – Payment formset logic
- `views.py` – Payment, bank account, transaction management
- `views_reports.py` – Trial balance, income statement, AR aging
- `views_dashboard.py` – Reports navigation hub

### 7.3 Key Business Logic

**Invoice Number Generation** (`Invoice.next_invoice_number`, `billing/models.py`):
- Follows the most recently created numbered invoice. Plain numbers (production: 663-678, carried on from QuickBooks) take the highest plus one, keeping zero-padding (`00668` -> `00669`). Year numbers (`YYYY-NNN`) take the highest in the issue date's year plus one, and restart at `YYYY-001` in a new year.
- Free-form numbers (`INV-3`) are ignored. Gaps are not filled; void invoices keep their number.
- Computed by the database (two one-row queries), and assigned in `Invoice.save()` under a transaction-scoped Postgres advisory lock (`pg_advisory_xact_lock`), so two invoices saved at once never get the same number. The unique constraint on `invoice_number` is the backstop.
- The create form shows the next number as a placeholder rather than pre-filling it: a pre-filled value would be submitted as a typed number and bypass the lock.

**Item Attachment** (`billing/services.py`):
- Creates InvoiceLine for each selected item
- Links source item to line via `invoice_line` FK
- Recalculates invoice totals

**Recurring Charge Billing** (`billing/services.py`):
- Calculates due periods based on frequency and `last_billed_date`
- Creates InvoiceLine with period label in description (e.g., "Hosting Fee (January 2026)")
- Creates RecurringChargeOccurrence linking charge to line
- Updates `last_billed_date` to latest billed period
- On invoice void/delete, removes occurrences and recomputes `last_billed_date`

**GL Posting** (`accounting/services/posting.py`):
- Creates JournalEntry with balanced lines
- Uses generic FK to link to source document
- Wrapped in atomic transaction
- Idempotency via entry count check

**Payment Allocation** (`accounting/services/payment_allocation.py`):
- Distributes payment across selected invoices
- Tracks unapplied remainder
- Updates invoice paid status

---

## 8. Security Design

### 8.1 Authentication

- Django built-in authentication system
- Session-based login with secure cookies
- Login required for all billing/accounting views
- Admin access restricted to staff users

### 8.2 Authorization

- Currently coarse-grained: any authenticated user can access all data
- Admin operations via Django admin restricted to staff
- Future: per-consultant scoping, read-only roles

### 8.3 CSRF Protection

- Enabled and enforced for all unsafe HTTP methods
- Mobile JS sends `X-CSRFToken` header from cookie
- Django middleware validates on all POST/PUT/DELETE

### 8.4 File Upload Security

- Receipts stored outside web root in MEDIA_ROOT
- Served through Django (dev) or NGINX (prod)
- File type validation on upload

### 8.5 Transport Security

- Production deployment requires HTTPS (TLS terminated at the sideshowbob nginx proxy; see README "Transport Security")
- CSRF_TRUSTED_ORIGINS configured for domain
- Cookies set over HTTPS are marked Secure (per request, so the plain-HTTP LAN path on :8000 keeps working); HSTS on secure responses; no Django-level SSL redirect (the proxy redirects)

---

## 9. Deployment Architecture

### 9.1 Development Environment

- Django development server (`runserver`)
- SQLite database
- Local file storage for media
- Static files served by Django

### 9.2 Production Environment

```
                    ┌─────────────┐
                    │   NGINX     │
                    │ (TLS/Proxy) │
                    └──────┬──────┘
                           │
              ┌────────────┴────────────┐
              │                         │
              ▼                         ▼
       ┌─────────────┐          ┌─────────────┐
       │   Static    │          │   Gunicorn  │
       │   Files     │          │   (WSGI)    │
       └─────────────┘          └──────┬──────┘
                                       │
                                       ▼
                                ┌─────────────┐
                                │   Django    │
                                │   App       │
                                └──────┬──────┘
                                       │
                    ┌──────────────────┴──────────────────┐
                    │                                     │
                    ▼                                     ▼
             ┌─────────────┐                      ┌─────────────┐
             │ PostgreSQL  │                      │   Media     │
             │  Database   │                      │   Storage   │
             └─────────────┘                      └─────────────┘
```

### 9.3 Docker Services

| Service | Image | Purpose |
|---------|-------|---------|
| web | Custom (Dockerfile) | Django + Gunicorn |
| db | postgres:15 | PostgreSQL database |

**Volumes:**
- `db_data` – PostgreSQL data persistence
- `static_volume` – Collected static files
- `media_volume` – Uploaded media files

### 9.4 WeasyPrint Dependencies

System libraries required for PDF generation:
- Cairo
- Pango
- GDK-PixBuf
- libffi

Installed in Dockerfile for production builds.

---

## 10. Non-Functional Requirements

### 10.1 Performance

- Designed for small dataset (single consultant/small firm)
- Query optimization for invoice and report views
- Cached totals on Invoice model to avoid repeated calculation
- Pagination on list views as needed

### 10.2 Usability

- Desktop UI: Clear tables, straightforward forms
- Mobile UI: Minimal taps for quick entry
- PDF output: Professional appearance suitable for clients

### 10.3 Maintainability

- Django conventions throughout
- Clear separation: models, forms, views, templates
- Business logic isolated in services modules
- Migrations track all schema changes

### 10.4 Reliability

- Atomic transactions for multi-step operations
- Idempotent posting logic prevents duplicates
- Validation at model and form levels

---

## 11. Future Roadmap

### 11.1 Near Term

- Credit card account reconciliation
- Vendor payables module
- Balance sheet report

### 11.2 Medium Term

- Expense category → GL account mapping
- Automatic expense GL posting
- Enhanced audit trail

### 11.3 Long Term

- Improved offline support with background sync
- Multi-currency support
- Export to external accounting systems
- API for third-party integrations
