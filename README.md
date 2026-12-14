# Ardua Books

Ardua Books is a lightweight billing, invoicing, and accounting system designed for an independent consultant or small consulting firm.

---
## License
MIT License © 2026 Ardua, Inc.

## Features

### Billing & Invoicing
- **Client Management** – Contact info, default rates, payment terms, active/inactive status
- **Time Entry Tracking** – Billable hours with consultant attribution and rate snapshots
- **Expense Tracking** – Categorized expenses with receipt uploads (images/PDFs)
- **Recurring Charges** – Define monthly, quarterly, or annual charges per client (e.g., hosting fees, retainers) that automatically appear as due when creating invoices
- **Invoice Generation** – Auto-numbered invoices (continues the existing sequence, plain or YYYY-NNN; assigned atomically on save) with status workflow; attach time entries, expenses, and recurring charges
- **PDF Generation** – Professional invoice PDFs with attached receipt pages

### Accounting
- **Chart of Accounts** – Asset, Liability, Equity, Income, Expense account types
- **Journal Entries** – Automatic GL posting when invoices are issued/voided
- **Payment Tracking** – Record payments, allocate to invoices, track unapplied amounts
- **Bank Accounts** – Track checking, savings, credit card, and cash accounts
- **Bank Transaction Import** – CSV import with configurable column mapping and sign rules. Safe to re-import a growing year-to-date file: rows already present are skipped, while genuinely repeated transactions (two identical charges on the same day) are all kept
- **Recategorize & Unmatch** – Move an unmatched bank transaction to any account (one at a time, or tick several in the register), and undo an expense link or transfer match
- **Owner-funded Expenses** – Expenses paid outside the business accounts post against a funding account such as 2500 Loan from Shareholder
- **Manual Journal Entries** – Balanced adjustments and reclassifications, corrected by reversing
- **Closing the Books** – `lock_books --through DATE` freezes everything dated on or before DATE (journal entries, lines, bank transactions); refused in the app and, on PostgreSQL, by a database trigger. CSV import skips locked rows and lists them

### Reporting
- **Trial Balance** – Aggregated debits/credits with date filtering
- **Income Statement** – Revenue, expenses, and net income with date filtering.
  Invoice revenue is split by line type: consulting time on the client's revenue
  account (set on the client; default 4000), hosting (recurring charges) on 4500,
  rebilled expenses on 4900
  On an **accrual** (default) or **cash** basis: on the cash basis, invoices issued
  on or after `CASH_BASIS_START` (default 2026-01-01) count as revenue when paid,
  split across revenue accounts as the invoice posted; earlier invoices count when
  issued, as filed. Expenses are the same on both bases
- **AR Aging** – Overdue invoice analysis by aging buckets with client filtering
- **Client Balance Summary** – Outstanding balances by client with sortable columns
- **Journal Entries** – Searchable journal with date filtering and pagination

All list views support:
- Date range presets (MTD, YTD, Last 30 days, Last year, Custom)
- Pagination with configurable page sizes
- Auto-submit filters for quick navigation

Date-filtered reports (trial balance, income statement, journal entries, bank
reconciliation schedule) offer Print, PDF and CSV exports that cover, and are
headed with, exactly the period shown on screen; the file name carries the
period too (e.g. `income-statement-2026-01-01-to-2026-12-13.csv`). One
resolver, `accounting/report_period.py`, turns the date filters into dates for
both the screens and the exports, and holds each report's default period
(trial balance and journal: all time; income statement: year to date; bank
reconciliation: last year). The export links carry the resolved dates rather
than the screen's query string, so an export cannot fall back to a different
default.

### Mobile/PWA
- **Mobile Entry Shell** – Quick time and expense entry at `/m/`
- **Progressive Web App** – Installable on iOS/Android via "Add to Home Screen"
- **Offline Caching** – Service worker caches shell and static assets

---

## Owner Funding and Corrections (3.3.6)

Money the owner puts into Ardua, and business purchases the owner pays for personally,
are a **loan from the shareholder** (2500), not Owner Equity. Migration
`billing 0007` adds 2500 Loan from Shareholder, 6110 Rent, 6120 Vehicle Expenses
and 6130 Repairs & Maintenance, with matching expense categories (accounts that
already exist are left alone).

- **Recategorize a bank transaction.** Register → Match → *Recategorize…* re-posts
  an unmatched transaction against any account (e.g. a transfer in from personal
  checking or Wealthfront → 2500). To do several at once, search the register
  ("Description contains"), tick the rows and use *Recategorize selected*; the
  batch is all or none. *Mark as Owner Equity* remains as a shortcut.
- **Batch matching.** *Match Payments* (deposits) and *Match Expenses* (charges)
  on a bank account list the unmatched transactions with candidate payments or
  expenses of the same amount. Rows left at "-- Select --" are ignored; every
  row that cannot be linked (wrong amount, already matched, unknown record) is
  reported by name, and each row commits or rolls back on its own. Matching is
  always by hand: importing never links a deposit to a payment. To match one
  transaction, use Register → Match → *Link to existing payment*.
- **Unmatch.** A transaction linked to an expense, or matched as a transfer, has
  an *Unmatch* link in the register. The match's journal entry is deleted and the
  transaction (both, for a transfer) is posted against the account you choose
  (Owner Equity by default); the expense can be deleted at the same time unless
  it is on an invoice. Deleting a matched expense unmatches its transaction the
  same way. Payment links cannot be unmatched yet.
- **Expenses paid outside the business accounts.** Set *Paid from* on the expense
  (e.g. 2500): it posts DR the category's account / CR that account, and edits and
  deletes keep the entry in step. An expense is either funded or linked to a bank
  transaction, never both: linking a funded expense is refused until its funding
  account is cleared, so nothing changes what Ardua owes the owner without a
  deliberate edit. A purchase paid partly by card and partly another way is two
  expenses, one linked to the card charge and one funded.
- **Manual journal entries.** Journal → *New Journal Entry*: date, memo and two or
  more lines whose debits equal credits. Bank and card accounts are not offered
  (their GL moves only with the register). A manual entry is corrected with
  *Reverse this entry* on its detail page.
- **Apply an unapplied payment balance.** Payment detail → *Apply to an invoice…*
  moves an amount from 2200 Unapplied Payments to Accounts Receivable and
  updates the invoice's balance and status.

None of these can post to a bank or card account's GL account outside its
register, so every register still equals its GL account.

## Editing Expenses Linked to Bank Transactions (3.3.10)

An expense linked to a bank or card transaction is posted by that
transaction's journal entry. The entry now follows edits to the expense:

| Edit to a linked expense | What happens to the transaction's JE |
|---|---|
| Category | Rebuilt in place: the debit (a credit, for a refund) moves to the new category's GL account, and the transaction's offset account follows |
| Description | The entry's description follows |
| Date | Nothing: the entry stays on the bank transaction's date (an expense may carry its receipt date) |
| Amount | **Refused** with a form error. The amount must mirror the transaction's, because the bank statement is authoritative and the bank's GL account must equal its register. To change it, unmatch the transaction first |
| Category with no GL account, or a *Paid from* account | Refused |

The expense and its entry are saved in one database transaction, so an edit
that the entry cannot follow saves nothing. Changing an expense category's GL
account (admin) rebuilds the entry of every posted expense in that category,
linked or funded, and a category whose expenses are posted cannot lose its GL
account.

Before 3.3.10 these edits left the entry unchanged. `check_expense_entries`
(below) lists any entry left out of step; production had none on 2026-12-11.

New bank transactions entered by hand, and CSV imports (since 3.3.12), are
offered only non-bank accounts as their offset; money moving between two bank
or card accounts is matched as a transfer.

## Tech Stack

| Component | Technology |
|-----------|------------|
| Language | Python 3.11+ |
| Framework | Django 5.2 LTS |
| Database | SQLite (dev), PostgreSQL (production) |
| PDF Generation | WeasyPrint + pypdf |
| Authentication | Django sessions + CSRF, Google SSO via django-allauth |
| Static Files | WhiteNoise |
| Deployment | Docker + Gunicorn + NGINX |

---

## Repository Layout

```
ardua_books/
├── ardua_books/              # Django project configuration
│   ├── settings.py
│   ├── urls.py
│   └── wsgi.py / asgi.py
│
├── billing/                  # Billing & invoicing module
│   ├── models.py             # Client, Consultant, TimeEntry, Expense, Invoice, RecurringCharge
│   ├── services.py           # Invoice generation, item attachment, recurring charge billing
│   ├── views/                # CRUD views + PDF generation
│   ├── forms.py
│   ├── urls.py
│   ├── management/commands/  # Import and utility commands
│   └── templates/billing/
│
├── accounting/               # GL & reporting module
│   ├── models.py             # ChartOfAccount, JournalEntry, Payment, BankAccount
│   ├── services/
│   │   ├── posting.py        # GL posting/reversing
│   │   ├── banking.py        # Bank transaction logic
│   │   ├── importing.py      # CSV import utilities
│   │   └── payment_allocation.py
│   ├── views/                # Payment, bank account, transaction views
│   └── templates/accounting/
│
├── templates/
│   ├── base.html
│   └── registration/
│
├── static/
│   ├── css/
│   └── pwa/                  # Manifest, service worker, mobile JS
│
├── media/                    # Runtime uploads (receipts)
├── deploy/
│   ├── nginx.conf
│   ├── readonly_role.sql     # Reporting role, re-applied on every deploy
│   └── remote_deploy.sh      # Run on books by the CI deploy job
│
├── docker_compose.yml
├── Dockerfile
├── requirements.txt          # Single source of truth for dependencies
└── manage.py
```

> **Dependencies:** `ardua_books/requirements.txt` is the only requirements
> file in this repo, and it is what the Docker image installs. A second copy
> previously sat at the repo root and drifted — pinning a different Django
> than the one that actually shipped. Don't reintroduce one.

---

## Local Development Setup

### 1. Create virtual environment

```bash
python3 -m venv venv
source venv/bin/activate
```

### 2. Install dependencies

```bash
pip install --upgrade pip
pip install -r ardua_books/requirements.txt
```

### 3. Configure environment

Create `ardua_books/.env`. `DJANGO_DEBUG` defaults to **False**, so local
development must opt in explicitly:

```bash
DJANGO_DEBUG=True
DJANGO_SECRET_KEY=any-long-random-string-for-local-use
```

Leaving `DJANGO_DEBUG` unset anywhere is safe by design — it fails closed
rather than exposing Django's debug pages.

### 4. Apply migrations and create superuser

```bash
cd ardua_books
python manage.py migrate
python manage.py createsuperuser
```

### 5. Run development server

```bash
python manage.py runserver 8000
```

> **Accounts are administrator-provisioned.** Self-service registration is
> closed (`NoSignupAccountAdapter`), and Google SSO only admits addresses that
> already match an existing user. Create users with `createsuperuser` or via
> the Django admin.

**URLs:**
- Main app: http://localhost:8000/
- Admin: http://localhost:8000/admin/
- Mobile: http://localhost:8000/m/

---

## Management Commands

Ardua Books includes several management commands for data import and maintenance.

### Running Commands

**Development (local):**
```bash
cd ardua_books
source ../venv/bin/activate
python manage.py <command> [options]
```

**Production (Docker):**
```bash
docker compose exec web python manage.py <command> [options]
```

### Available Commands

#### Import QuickBooks Invoices

Import historical invoices from a QuickBooks "Sales by Customer Detail" CSV export.

```bash
python manage.py import_qb_invoices path/to/file.csv \
    --income-account 4000 \
    --consultant 1 \
    --expense-category "Equipment" \
    --dry-run
```

**Options:**
| Option | Required | Description |
|--------|----------|-------------|
| `csv_file` | Yes | Path to QuickBooks CSV export |
| `--income-account` | Yes | GL account code for revenue (e.g., 4000) |
| `--consultant` | Yes | Consultant ID for time entries |
| `--expense-category` | No | Expense category name (default: "Equipment") |
| `--dry-run` | No | Preview without making changes |

**What it creates:**
- TimeEntry records (for JMR-* line items)
- Expense records (for EXP line items)
- Invoice with InvoiceLine records linked to time/expenses
- Payment and PaymentApplication (marks invoice as paid)
- Journal entries for both invoice and payment

**Notes:**
- Run one client at a time to specify different income accounts per client
- Work dates are extracted from the memo field (format: "mm/dd/yy - description")
- Duplicate invoice numbers are skipped automatically

#### Clear Transactional Data

Reset the database to a clean state while preserving configuration.

```bash
python manage.py clear_transactions
python manage.py clear_transactions --yes  # Skip confirmation
```

**Preserves:**
- Bank accounts & import profiles
- Chart of accounts (GL accounts)
- Users & groups
- Consultants
- Expense categories
- Clients
- Recurring charge definitions

**Deletes:**
- Journal entries & lines
- Time entries
- Expenses
- Invoices & invoice lines
- Recurring charge occurrences
- Payments & payment applications
- Bank transactions

#### Audit Bank Imports for Missing Duplicates

Read-only. Compares a bank or card CSV with the transactions Ardua Books
already holds for that account, and reports what re-importing the file would
do.

```bash
python manage.py audit_import_duplicates <bank_account_id> path/to/activity.csv
python manage.py audit_import_duplicates 2 activity.csv --all   # list every key
```

**How the import treats duplicates.** The importer counts matching rows rather
than asking whether a match exists. A match means the same date, description
and amount; descriptions are compared ignoring differences in spacing, because
banks re-pad them between exports. For each one it imports `count in file − count already in the
account`, never less than zero. So:

- re-importing a file adds nothing;
- a year-to-date file that has grown adds only the new rows;
- two identical charges on the same day are both kept.

Before 3.3.3 the importer kept only one of each such pair, and still reported
success, which left the account understated.

**What the audit prints.** For the file's date range:

- the keys the account is short of;
- any transactions in the account that are not in the file (manual entries,
  say, which a re-import leaves alone);
- how many rows a re-import would add.

It uses the same parser and planner as the import, so that prediction is what
an import would actually do. Nothing is written. On PostgreSQL it runs in a
`READ ONLY` transaction, and it works under the `books_readonly` login.

**Fixing an account it reports short:** re-import the same file through the
web UI. Only the missing rows are added.

#### Repair Ledger Postings (3.3.4, 3.3.5)

Repairs journal entries posted by the ledger bugs fixed in 3.3.4 and 3.3.5. **Dry run by
default**: it prints every change, the trial balance before and after, and
each bank register against its GL account, and writes nothing.

```bash
python manage.py repair_ledger_postings            # dry run (read-only)
python manage.py repair_ledger_postings --apply    # back up the database first
```

| Step | Finds | Repair |
|---|---|---|
| 1 | Deposits linked to payments | Delete the deposit's import JE; move the payment JE's Cash debit to the deposit's GL account |
| 2 | Payment credits on AR 1200 | Move them to AR 1100 (the account invoices use); deactivate 1200 once empty |
| 3 | Credits (refunds) linked to expenses, posted as charges | Rebuild as DR bank / CR expense; make the expense negative |
| 4 | Transfers pairing two withdrawals (or two deposits) | Unpair; restore each import JE against Owner Equity; print the likely real counterpart |
| 5 | Payment JEs dated differently from their deposit (3.3.5) | Re-date the JE to the deposit's date; balances unchanged |

Problems are found from the data, not fixed ids, so a second run reports
"0 change(s) found". Anything ambiguous is skipped with a warning rather
than guessed. `--apply` runs in one transaction and rolls back if the
resulting balances differ from the dry run's prediction; it refuses to start
if any bank register would still differ from its GL account.

The dry run works under the `books_readonly` login, so it can be checked
against live data from homer before anyone applies it. After applying in
production, match Wells Fargo txn 293 to Marriott txn 488 ("Payment Thank
You-Mobile") as a transfer, and link Marriott txn 489 (Costco) to an expense.
Steps 1–4 were applied to production on 2026-11-01 and the transfer was
re-matched; step 5 was applied after 3.3.5 deployed, the same day (6 changes).

#### Check Expense Entries (3.3.10)

Read-only. Lists every expense whose journal entry no longer says what the
expense and its bank transaction say it should, the drift that editing a
linked expense left before 3.3.10.

```bash
python manage.py check_expense_entries
```

For each linked transaction it checks that the JE exists and belongs to the
expense, that its lines are the ones linking would post (the transaction's
amount, against the category's GL account), that it is dated on the
transaction, that the expense amount mirrors the transaction, and that the
transaction's offset is the category's account. Funded expenses are checked
against their funding JE the same way. A stale description alone is listed
separately, since it moves no balance. It fixes nothing; on PostgreSQL it runs
in a `READ ONLY` transaction and works under the `books_readonly` login.

Production, 2026-12-11: 973 linked transactions and 12 funded expenses
checked, 0 out of step.

#### Release Check (3.3.15)

Read-only post-deploy check. Prints the running version and commit, then one
`OK`/`FAIL` line per check, and exits 1 if any fails:

- **migrations**: every migration on disk is applied (a deploy that died
  before `migrate` would leave some out)
- **offset accounts**: no form that picks an offset account (CSV import,
  recategorize, bulk recategorize, unmatch) offers a bank or card GL account,
  or an inactive one
- **invoice number**: the number the next invoice would get is unused and in
  the scheme of the latest numbered invoice (computed, never reserved)
- **locked period**: if the books are closed, nothing dated in the closed
  period has changed since the lock (fingerprint)

```bash
python manage.py release_check
```

It takes no arguments and runs in a `READ ONLY` transaction, each check in its
own savepoint so one failure cannot hide the others. On books it is run as
this exact command, which is also the `Verify` line of the infrastructure
repo's SERVICES.md entry and the one Claude Code allow rule for books; change
all three together:

```bash
ssh -o BatchMode=yes jramsey@books.ardua.lan 'cd /opt/ardua_books && docker compose exec -T web python manage.py release_check'
```

#### Close the Books Through a Date (3.3.19)

`lock_books` closes the books through a date. Afterwards nothing dated on or
before it can be created, changed or deleted: journal entries (by the UTC
date of `posted_at`), their lines, and bank transactions. The app refuses
(a message in the browser, an error in commands), and on PostgreSQL a trigger
also refuses `QuerySet.update()` and raw SQL. Corrections go in the open
period (reverse, then re-post on a later date). CSV import skips rows dated in
the closed period and lists them.

```bash
python manage.py lock_books --through 2025-12-31 --note "2025 closed"
python manage.py lock_books --show
python manage.py lock_books --unlock --note "reason"   # then lock again when done
```

Each lock records a fingerprint of the closed period (per-account totals, entry
and bank-transaction counts); `release_check` reports `FAIL locked period` and
names the accounts if it has changed. Moving the lock earlier needs
`--allow-earlier`. Locks are kept as history; the newest is in force.

#### Post a Reviewed Journal Entry (3.3.19)

`post_journal_entry SPEC.json [--apply]` posts a manual entry drafted as a JSON
file and reviewed before posting. Without `--apply` it prints the entry and
writes nothing. The spec gives the date, description, lines, any accounts to
create (refused if the code exists with another name or type), and `expect`:
balances the entry was drafted against. If any has moved, nothing is posted.
This repository is public, so specs that carry tax-return or other private
figures are not committed: keep them outside the repository, copy the one to
post into the web container, and post it from there.

```bash
docker compose cp entry.json web:/tmp/entry.json
docker compose exec -T web python manage.py post_journal_entry /tmp/entry.json           # dry run
docker compose exec -T web python manage.py post_journal_entry /tmp/entry.json --apply
```

#### Standard Django Commands

```bash
# Create a superuser
python manage.py createsuperuser

# Apply database migrations
python manage.py migrate

# Collect static files (production)
python manage.py collectstatic

# Create migrations after model changes
python manage.py makemigrations

# Run tests
python manage.py test
# or with pytest
pytest
```

---

## Mobile API Endpoints

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/m/` | GET | Mobile capture shell |
| `/m/api/time-entries/` | POST | Create time entry (JSON) |
| `/m/api/expenses/` | POST | Create expense (JSON) |
| `/m/api/meta/` | GET | Client/category metadata |
| `/m/time/` | GET | Mobile time entry list |
| `/m/expenses/` | GET | Mobile expense list |

---

## Production Deployment

### Requirements
- Ubuntu 22.04+ (or similar)
- Docker + Docker Compose
- Domain name with DNS configured

### Environment Variables

Create a `.env` file:

```bash
DJANGO_SECRET_KEY=your-secure-secret-key
DJANGO_DEBUG=False          # default; never set this to True in production
DJANGO_ALLOWED_HOSTS=your-domain.com
DJANGO_CSRF_TRUSTED_ORIGINS=https://your-domain.com
DJANGO_SECURE_HSTS_SECONDS=86400   # optional; default 1 day, see "Transport security"

POSTGRES_DB=ardua_books
POSTGRES_USER=ardua
POSTGRES_PASSWORD=strong-password
POSTGRES_HOST=db
POSTGRES_PORT=5432

CASH_BASIS_START=2026-01-01      # optional; first day of cash-basis revenue
```

### Deploy with Docker

```bash
# Initial deployment
docker compose up -d --build

# Run migrations
docker compose exec web python manage.py migrate

# Create superuser
docker compose exec web python manage.py createsuperuser

# Collect static files
docker compose exec web python manage.py collectstatic --noinput
```

### Running Management Commands in Production

```bash
# Import QuickBooks data
docker compose exec web python manage.py import_qb_invoices /path/to/file.csv \
    --income-account 4000 --consultant 1

# Clear transactional data
docker compose exec web python manage.py clear_transactions --yes

# Database backup (PostgreSQL)
docker compose exec db pg_dump -U ardua ardua_books > backup.sql
```

### Data Migration (SQLite → PostgreSQL)

When moving from local development (SQLite) to production (PostgreSQL), use the migration scripts to transfer your data.

#### Quick Migration

```bash
# Migrate metadata only (clients, accounts, categories, etc.)
./scripts/migrate_to_production.sh --metadata-only

# Migrate everything (metadata + all transactions)
./scripts/migrate_to_production.sh
```

The script automatically:
1. Exports data from local SQLite
2. Copies export to the Docker container
3. Imports into PostgreSQL
4. Cleans up temporary files

#### Manual Migration

If you need more control, use the management command directly:

**Export from local:**
```bash
# Metadata only
python manage.py migrate_data export --metadata-only --output ./data_export

# Everything
python manage.py migrate_data export --output ./data_export
```

**Import to production:**
```bash
# Copy export to container
docker cp ./data_export <container>:/app/data_export

# Run import
docker compose exec web python manage.py migrate_data import --input /app/data_export
```

#### What Gets Migrated

| Category | Models |
|----------|--------|
| **Metadata** | Users, Groups, Clients, Consultants, ExpenseCategories, ChartOfAccounts, BankAccounts, BankImportProfiles, RecurringCharges |
| **Transactions** | TimeEntries, Expenses, Invoices, InvoiceLines, RecurringChargeOccurrences, JournalEntries, JournalLines, Payments, PaymentApplications, BankTransactions |

#### Migration Tips

- **Migrate metadata first** with `--metadata-only`, verify it looks correct, then migrate transactions
- **Create a backup** of your production database before importing
- The import handles foreign key dependencies automatically by importing in the correct order
- If you need to re-migrate, use `clear_transactions` in production first to avoid duplicates

### Transport Security (3.3.11)

Production is reached two ways, and the `check --deploy` hardening is fitted
to both:

- **https://books.ardua.com**: nginx on sideshowbob (infrastructure repo,
  `files/sideshowbob/nginx/books.ardua.com`) terminates TLS, answers port 80
  with a 301 to HTTPS, and proxies to gunicorn on `books.ardua.lan:8000`,
  setting `X-Forwarded-Proto` and overwriting `X-Forwarded-For` with the client
  address. That is one proxy hop.
- **http://books.ardua.lan:8000**: plain HTTP straight to gunicorn from the
  LAN (accepted risk; backlog item "serve HTTPS directly on :8000").

| Setting | Value | Why |
|---|---|---|
| `SECURE_SSL_REDIRECT` | off | The proxy already redirects port 80. On the LAN path Django would redirect to `https://books.ardua.lan:8000`, which does not speak TLS |
| `SECURE_HSTS_SECONDS` | 86400 (`DJANGO_SECURE_HSTS_SECONDS`) | Sent only on secure requests, so only the public name gets it; no `includeSubDomains`/`preload`. Raise it once it has run cleanly |
| `SESSION_COOKIE_SECURE`, `CSRF_COOKIE_SECURE` | off | Set, LAN users on plain HTTP could not stay logged in. `SecureCookiesOverHttpsMiddleware` marks every cookie set over HTTPS `Secure` instead, which covers every cookie of the public name |
| `ALLAUTH_TRUSTED_PROXY_COUNT` | 1 | allauth (65.14.2+) ignores `X-Forwarded-For` unless told how many proxies to trust; without it every public user's rate limits share the proxy's address |

`check --deploy` therefore still lists W008, W012 and W016. They are
deliberate until the LAN path is HTTPS too; then turn on the two cookie
settings and drop the middleware. If the proxy changes (another hop, a CDN),
revisit `ALLAUTH_TRUSTED_PROXY_COUNT`.

### NGINX

`deploy/nginx.conf` is a generic example and is not what production runs; the
live proxy is described under "Transport Security" above. For a new deployment:
- Configure TLS with Let's Encrypt/Certbot
- Serve static files from the Docker volume
- Proxy application traffic to Gunicorn

### Read-only Database Access

`books_readonly` is a Postgres login for reporting and ad-hoc queries against
production. It can read the business data and nothing else.

**What it can and cannot do**

- `SELECT` on every table in `public`, except the ones that hold credentials:
  `django_session`, `socialaccount_socialtoken`, `socialaccount_socialapp`,
  `account_emailconfirmation`, and anything matching `mfa_%`,
  `usersessions_%` or `%token%`. Read access to those would let a
  "read-only" login hijack a live admin session or impersonate a user.
- `auth_user` is readable except the `password` column, so
  `SELECT * FROM auth_user` is denied: name the columns you want.
- No `INSERT`/`UPDATE`/`DELETE`/DDL. That is enforced by privileges; the
  role's `default_transaction_read_only` is only a convenience.
- Queries time out after 2 minutes, and a transaction left idle for 5 minutes
  is ended. An open transaction holds locks that would otherwise stall the
  next deploy's `migrate`, and every app query behind it.

**How it is maintained**

- `ardua_books/deploy/readonly_role.sql` defines the role, its grants and the
  denylist. It is idempotent, contains no secret, and the deploy workflow
  re-applies it after every `migrate`. New tables become readable (or stay
  denied) on the same deploy that creates them. Deliberately, there are no
  default privileges, so a new table is never readable before the denylist
  has seen it.
- Postgres is published on books' loopback only (`127.0.0.1:5432`). It is not
  reachable from the LAN; access is through SSH.

**Setting or rotating the password** (from homer)

```bash
python3 ardua_books/deploy/set_readonly_password.py
```

This generates a password, sends only its SCRAM-SHA-256 verifier to the
server (the plaintext never leaves your machine), and writes it to
`~/.pgpass` (mode 0600) plus an `[ardua-books-ro]` profile in
`~/.pg_service.conf`. It never prints the password. Run it again to rotate.

**Connecting with psql**

```bash
brew install libpq          # one-time; keg-only, so use the full path below
ssh -fN -L 15432:127.0.0.1:5432 jramsey@books.ardua.lan
/opt/homebrew/opt/libpq/bin/psql service=ardua-books-ro
```

**Connecting with DBeaver** (uses its own SSH tunnel; no `ssh -L` needed)

- *Main*: host `127.0.0.1`, port `5432`, database `ardua_books`,
  user `books_readonly`
- *SSH*: enable "Use SSH Tunnel": host `books.ardua.lan`, user `jramsey`,
  public key `~/.ssh/id_ed25519`
- To copy the password to the clipboard without displaying it:
  `awk -F: '$4=="books_readonly"{print $5}' ~/.pgpass | pbcopy`

---

## Testing

```bash
# Run all tests with pytest
cd ardua_books
pytest

# Run with coverage
pytest --cov=billing --cov=accounting

# Configuration guards (signup closed, login method, URL mounting)
pytest tests/

# Run specific test file
pytest billing/tests/test_models.py

# Run Django's test runner
python manage.py test
```

On macOS, WeasyPrint needs Homebrew's `pango`; if tests fail with
`cannot load library 'libgobject-2.0-0'`, run them with
`DYLD_FALLBACK_LIBRARY_PATH=/opt/homebrew/lib pytest`.

### CI gate

`.github/workflows/deploy.yml` runs a `test` job (Python 3.11 and Postgres 15,
matching production) on every pull request to `main` and every push to `main`:
`makemigrations --check`, then the full pytest suite. The `build` job `needs`
`test`, and `deploy` `needs` `build`, so a failing test or a missing migration
means no image is pushed and nothing is deployed. Pull requests run the test
job only; build and deploy run only on pushes to `main`.

### Automated deploy (push to `main`)

The `deploy` job runs on the self-hosted runner **books-server** only, selected
by the custom label `ardua-books-deploy` (repo Settings -> Actions -> Runners).
The org-scoped `frink-runner` also carries `self-hosted`, so a bare
`[self-hosted]` would let either runner take the job. If a deploy sits queued
and never starts, check that books-server is online and still has that label.

The job copies `docker-compose.yml`, `deploy/readonly_role.sql` and
`deploy/remote_deploy.sh` to `/opt/ardua_books` on books, then runs
`remote_deploy.sh` over SSH. The script pulls `web`, recreates the stack, waits
for Postgres, runs `migrate` and `collectstatic`, and re-applies the read-only
role. Safeguards added after the 2026-12-12 outage (two merges 16 s apart
deployed at once, from two runners, and both hung on `pg_isready` for 2 h 20 m):

- **Queued, never concurrent.** The workflow has a `concurrency` group per ref
  with `cancel-in-progress: false`, so on `main` each build-then-deploy waits
  for the previous one. GitHub keeps only the newest pending run, so with
  several quick merges an intermediate one may be skipped. That is harmless,
  because the newest image contains it.
- **A lock on books.** `remote_deploy.sh` takes `flock` on
  `/opt/ardua_books/.deploy.lock` (waits 10 min, then fails), so a deploy
  started any other way cannot overlap either.
- **Bounded waits.** Postgres gets 120 s. After that the step fails, printing
  the last 50 `db` log lines and `docker compose ps -a`. Any failed step
  (`set -euo pipefail`) prints the container state and stops the deploy; a
  failed `migrate` no longer goes unnoticed. The job has `timeout-minutes: 20`.
- **No secrets on a command line.** Secrets reach the job as environment
  variables. The GHCR token is sent on SSH's stdin and passed to
  `docker login --password-stdin`, so it is never visible in `ps` on the runner
  or on books.

Tests: `ardua_books/tests/test_remote_deploy.py` runs the script against a fake
`docker`. Lint the workflow with `actionlint`, which reads the custom runner
label from `.github/actionlint.yaml`.

To run the suite against Postgres locally, set `POSTGRES_DB`,
`POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_HOST` and `POSTGRES_PORT`
for a throwaway database; settings switch engines when the first three are set.

---

## Future Roadmap

- Credit card reconciliation
- Vendor payables module
- Balance sheet reporting
- Expense category → GL account mapping
- Improved offline support with background sync
- Export to external accounting systems

---

## License

Private / Proprietary

---

## Author

Ardua, Inc.
Jim Ramsey
