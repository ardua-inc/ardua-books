# Changelog

All notable changes to Ardua Books are recorded here. The canonical version
number lives in `ardua_books/ardua_books/settings.py` (`VERSION`) and is
surfaced by the `/about/` page.

## [3.3.19] - 2026-12-13
- Closing the books. `lock_books --through DATE` freezes everything dated on or before DATE: journal entries, their lines and bank transactions cannot be created, changed, moved or deleted (signals in the app; on PostgreSQL also a trigger, migration accounting 0017, which catches `QuerySet.update()` and raw SQL). Locks are append-only history; unlock, correct, lock again. CSV import skips and lists rows in the closed period. `release_check` gains a `locked period` check that fails if the closed period's totals change.
- Income statement on an accrual or cash basis (screen selector, carried to print, PDF and CSV). Cash basis counts invoices issued on or after `CASH_BASIS_START` (default 2026-01-01) when paid, split by revenue account as the invoice posted; earlier invoices, already reported when issued, are not counted again when paid.
- New command `post_journal_entry SPEC.json [--apply]` posts a reviewed manual entry from a JSON spec, refusing if the balances it was drafted against have moved. Specs with private figures are kept outside the repository; nothing is posted by the release.

## [3.3.18] - 2026-12-13
- Invoice revenue is posted by line type. Consulting time (and general and adjustment lines) goes to the client's own revenue account, hosting (recurring charges) to new 4500 Hosting Revenue, and rebilled expenses to new 4900 Reimbursed Expenses. Until now every invoice credited its whole total to 4000 Consulting Revenue, so Blue Boutique's 2026 consulting showed nothing on 4100 and was inflated by $500 of hosting and $2,573.58 of rebilled expenses. Clients get a revenue account field; migration billing 0008 adds 4500 and 4900 and links each client to an existing "Consulting Revenue - <client>" account (Blue Boutique 4100, Republic Floor 4200). Reversals now mirror the entry they reverse line for line. Issuing an invoice whose lines do not add up to its total is refused and leaves it a draft, instead of posting a mismatch. New command `repost_invoice_revenue --since <date> [--apply]` re-posts older invoices (a reversal and a new posting, both on the original date; refuses if AR or total revenue would move). Net income does not change.

## [3.3.17] - 2026-12-13
- Batch matching works again. On *Match Payments* and on *Match Expenses* (linking an existing expense), choosing a record and submitting did nothing and said nothing: each row's dropdown was a ChoiceField whose options exist only when the page is drawn, so on submit every selection failed "Select a valid choice", the formset was invalid, and the view redirected without a message. `clean_expense` (2026-01-01) never ran for the same reason. Both dropdowns are now `RecordSelectField`, which checks the id names an existing record. An invalid submission, a row skipped because its transaction is already matched, and every row error are now reported. Each expense row runs in its own savepoint, so a failed link no longer leaves a newly created expense behind. *Match Payments* reads its date filter through the shared period resolver (default: last 90 days), so a custom range without a preset is no longer replaced by the last 90 days.

## [3.3.16] - 2026-12-13
- Report exports now use the period on screen. Print, PDF and CSV of the trial balance, income statement, journal entries and bank reconciliation schedule could come out headed "All Time" while the screen showed a period: the income statement opened with nothing chosen (the screen defaults to year to date, the exports defaulted to all time), the income statement with "Custom range" and no dates, and the journal list's "Last 30/90 days" (presets the exports did not know). One resolver, `accounting/report_period.py`, now parses the period for every screen and export with each report's default, and the export links carry the resolved dates. Export file names include the period instead of the download date. A malformed date in the URL is ignored instead of raising a server error. The journal list's "All time" option now sticks instead of being replaced by the remembered filter.

## [3.3.15] - 2026-12-12
- New read-only `release_check` command: prints the running version and commit, checks that every migration is applied, that no offset-account form offers a bank, card or inactive account, and that the next invoice number is unused and in the latest invoice's scheme; exits 1 on any failure. Each check runs in its own savepoint, so one database error cannot hide the others. It is the sanctioned way to verify books after a deploy (the exact ssh command is in the README).
- The READ ONLY transaction shared by `audit_import_duplicates`, `check_expense_entries` and `repair_ledger_postings`' dry run is now one helper, `accounting.management.readonly.read_only_transaction`.

## [3.3.14] - 2026-12-12
- Deploys can no longer overlap (the cause of the 2026-12-12 outage, 13:15-15:45 UTC). The workflow queues runs with a `concurrency` group (`cancel-in-progress: false`), the deploy job runs only on books-server (new runner label `ardua-books-deploy`; `[self-hosted]` also matched frink-runner), and the remote steps hold a `flock` on books.
- The remote deploy steps moved from inline ssh text into `ardua_books/deploy/remote_deploy.sh`, with tests. It runs under `set -euo pipefail` (a failed `migrate` used to be ignored), waits at most 120 s for Postgres, and on any failure prints the container state and `db` logs. The job has a 20-minute timeout.
- The GHCR token is no longer on the ssh command line, where `ps` showed it. It goes over stdin to `docker login --password-stdin`. The deploy job's other secrets now arrive as environment variables.

## [3.3.13] - 2026-12-11
- Invoice numbering is correct and atomic. A blank number follows the scheme of the latest numbered invoice: plain numbers keep their zero-padding (`00668` -> `00669`), year numbers keep their prefix (`2026-007` -> `2026-008`) and restart at `YYYY-001` in the issue date's new year. Computed by two one-row database queries instead of a Python scan of every invoice, and assigned in `Invoice.save()` under a Postgres advisory lock held to commit, so concurrent saves cannot collide. Production's plain numbers (663-678) continue at 679.
- The new-invoice form shows the next number as a placeholder instead of pre-filling it, so two invoices started at once no longer submit the same number.
- Removed the unused duplicate `generate_next_invoice_number()` from `billing/services.py`.

## [3.3.12] - 2026-12-11
- CSV import's offset account no longer offers bank or card GL accounts (the importing account's own included) or inactive accounts; it lists `non_bank_accounts()`, as the manual-entry form has since 3.3.10. A POST naming one is refused with a form error and imports nothing. The import form now shows field errors and the help text.

## [3.3.11] - 2026-12-11
- Upgrade django-allauth 0.61.1 -> 65.23.1 (security fixes across two years of releases). The pre-64.1 `ACCOUNT_AUTHENTICATION_METHOD` line is gone; `ACCOUNT_EMAIL_REQUIRED` is replaced by its exact equivalent, `ACCOUNT_SIGNUP_FIELDS`. New allauth migrations account 0006-0009 run on deploy (production's `account_emailaddress` is empty and no user email has upper case, so they change no data). `allauth.exceptions` import moved to `allauth.core.exceptions`.
- `ALLAUTH_TRUSTED_PROXY_COUNT = 1`, matching the single nginx hop, so allauth's rate limits key on the real client rather than the proxy.
- Transport hardening fitted to both ways in (HTTPS via the proxy, plain HTTP on the LAN at :8000): HSTS (1 day, public name only), cookies set over HTTPS marked Secure per request. No Django-level SSL redirect and no global secure-cookie flags, which would lock out the LAN path.

## [3.3.10] - 2026-12-11
- Editing an expense linked to a bank transaction now keeps the transaction's journal entry in step, in the same database transaction: a category change moves the debit (or a refund's credit) to the new GL account, a description change follows, and a date change leaves the entry on the bank date. An amount that no longer mirrors the transaction is refused with a form error (the bank is authoritative; unmatch first). Changing a category's GL account rebuilds every posted expense in it; a category with posted expenses cannot lose its account. Linking now refuses an expense whose amount does not mirror the transaction, or one already linked to another transaction (the batch matcher only filtered its choices).
- New read-only `check_expense_entries` command lists journal entries out of step with their expense. Production: 973 linked transactions and 12 funded expenses checked, 0 out of step.
- Entering a bank transaction by hand no longer offers another bank's or card's GL account as the offset (form and the live offset filter), and the filter no longer errors on an amount of "NaN".

## [3.3.9] - 2026-12-11
- CI now runs the full test suite (Python 3.11, Postgres 15) and `makemigrations --check` before building; a failing test stops the image push and the production deploy. Pull requests to `main` run the tests too, without building or deploying.
- Viewer (read-only) users can no longer send mutating requests to the transaction rule list; all four rule views now carry the read-only guard, with tests.

## [3.3.8] - 2026-12-07
- Import duplicate check now ignores all whitespace in descriptions, so a bank deleting a space (Amex's "Q4XXVP G.CO/HELPPAY#" -> "Q4XXVPG.CO/HELPPAY#") no longer makes an already-imported charge look new. Stored descriptions are unchanged; repeated charges in one file are still all imported.

## [3.3.7] - 2026-11-25
- Add a real favicon (green open book), replacing the 0-byte `static/favicon.ico` placeholder; `/favicon.ico` now answers at the root and every page links the icons.

## [3.3.6] - 2026-11-01

- New accounts 2500 Loan from Shareholder, 6110 Rent, 6120 Vehicle Expenses and 6130 Repairs & Maintenance, with matching expense categories (data migration; existing codes are left alone).
- Recategorize an unmatched bank transaction to any account, one at a time or by ticking several in the register (all or none); the register can search descriptions. Bank and card accounts are never offered as an offset, since their GL account moves only with their register.
- Expenses paid outside the business accounts: an expense's new *Paid from* account (e.g. 2500) posts DR expense / CR that account; editing rebuilds the entry and deleting removes it. Linking such an expense to a bank transaction is refused until its funding account is cleared; a split purchase is two expenses. The 7 existing unposted expenses are left as they are.
- Manual journal entries (balanced, two or more lines, no bank or card accounts) with a reverse action; listed in the journal with a Manual badge.
- Apply a payment's unapplied balance to an invoice: DR 2200 / CR AR, and the invoice's balance and status follow.
- Unmatch an expense link or a transfer: the match's entry is deleted and the transaction is posted against a chosen account (Owner Equity by default). Deleting a matched expense now unmatches its transaction instead of leaving its journal entry behind.

## [3.3.5] - 2026-11-01

- "Mark as Owner Equity" in the bank register works. It called a service method that did not exist, so every use failed with "Could not mark as equity". It re-posts an unmatched transaction against Owner Equity 3000 (a deposit as a contribution, a withdrawal as a draw), rebuilding its journal entry in place, or creating one if it has none. A transaction matched to a payment, expense or transfer is refused, since its entry belongs to that match.
- Linking a bank deposit to a payment dates the payment's journal entry on the deposit date, as it already did the payment itself. A payment entered before its deposit kept an entry dated on the earlier day, so dated reports showed the cash and the receivable settling in the wrong period (production: payments 1–6, by 5 to 31 days).
- `repair_ledger_postings` gains step 5: re-date payment entries to their deposit's date. Balances do not change. Production dry run: 6 changes (payments 1–6), nothing else.
- `BankTransactionService.create_import_entry` is the one place an unmatched transaction's journal entry is created (import, recategorize, and the repair's restore step).

## [3.3.4] - 2026-11-01

- Linking a bank deposit to a client payment now leaves exactly one journal entry: the payment's, debiting the deposit's own GL account. Previously the deposit's import entry (DR bank / CR Owner Equity) stayed live and the payment debited 1000 Cash, so every linked receipt was counted twice (production: 12 payments, $19,600.86 in Cash that was really in Wells Fargo, Owner Equity overstated by the same). A payment recorded without a deposit still debits 1000 Cash (undeposited funds) until it is linked. A payment can no longer be linked to two deposits.
- Payments credit Accounts Receivable 1100, the account invoices debit. They credited a second "Accounts Receivable", 1200, since the QuickBooks import (production: −$12,442.49 on 1200 against $17,183.32 on 1100). GL codes now live in one module, `accounting/gl_codes.py`.
- A credit (refund or statement credit) linked to an expense is posted as a contra-expense (DR bank / CR expense) and recorded as a negative expense. It was posted as a charge, overstating expenses by twice the amount (production: 7 transactions, $2,204.36). Linking a credit to a positive expense, or a charge to a negative one, is refused.
- A transfer must pair one withdrawal with one deposit or payment; the transfer form only offers opposite amounts. Two same-sized withdrawals could be paired and were posted backwards (production: Wells Fargo txn 293 with Marriott's Costco charge 489).
- New `repair_ledger_postings` command repairs data posted by these bugs. Dry run by default (read-only, and runnable under `books_readonly`); `--apply` makes every change in one transaction and rolls back unless the result matches the dry run and every bank register equals its GL account.

## [3.3.3] - 2026-11-01

- Bank CSV import counts duplicates instead of collapsing them. Genuinely repeated transactions (identical date, description and amount, e.g. two same-day Uber charges) are all imported. Re-importing a file, or a grown year-to-date file, still adds only the rows not already present. Previously such repeats were silently dropped, and production's Amex account was short 6 charges ($5.77).
- Duplicate matching ignores differences in spacing within a description. Amex re-padded some descriptions between 2026 exports (`AMAZON MARKEPLACE NA PA` → `AMAZON MARKEPLACE NA  PA`); compared exactly, a re-import would have booked those 3 charges ($607.30) a second time. Stored descriptions keep the bank's spacing.
- The import validates every row before writing anything. A bad row (too few columns, unparseable date or amount, more than 2 decimal places, over-long description) rejects the file with its line number instead of a 500 or a partial import.
- Blank rows, headers and empty date cells are skipped without crashing. A UTF-8 byte-order mark no longer hides the first row of a header-less file.
- Amount cells tolerate `$`, thousands separators and spaces (Citi's `-$ 1,308.35`).
- Imports into the same account are serialised (row lock), so two concurrent imports of one file cannot both insert it.
- New read-only `audit_import_duplicates` command: compares a CSV with an account and predicts what a re-import would add.

## [3.3.2] - 2026-11-01

- Added `books_readonly`, a read-only Postgres login for production reporting. Credential-bearing tables and `auth_user.password` are denied, and statement and idle-transaction timeouts protect deploys.
- The role is defined by the idempotent `ardua_books/deploy/readonly_role.sql`, which every deploy re-applies after `migrate`.
- Published Postgres on books' loopback (`127.0.0.1:5432`) for SSH-tunnelled access; it is not reachable from the LAN.
- Added `ardua_books/deploy/set_readonly_password.py` to set or rotate the password from homer. It sends only a SCRAM verifier to the server and writes `~/.pgpass` and `~/.pg_service.conf`.
- Restore Runbook: `pg_restore --no-acl`, then re-apply the role.

## [3.3.1] - 2026-08-11

- Consolidated dependencies into a single `ardua_books/requirements.txt`; removed the drifted root-level copy that pinned a different Django.
- Corrected the Django pin from `==5.0,<6.0` (an exact pin to end-of-life 5.0) to `>=5.2,<5.3`.
- Pinned `django-allauth[socialaccount]` so the SSO dependencies survive the pending upgrade to allauth 65.x.
- `DJANGO_DEBUG` now defaults to False instead of True, so a deployment with no value set fails closed.
- Closed self-service registration at `/accounts/signup/` with `NoSignupAccountAdapter`; removed the no-op `ACCOUNT_ALLOW_REGISTRATION` setting that was believed to be doing this.
- Set `ACCOUNT_AUTHENTICATION_METHOD` alongside `ACCOUNT_LOGIN_METHODS` so email login works on both the pinned and the upcoming allauth.
- Added `tests/test_auth_access.py` covering the authentication surface.
- Fixed two long-standing invoice test failures: they asserted on `Invoice.sequence`, which stopped being assigned when invoice numbering was reworked. Rewritten to assert on `invoice_number`; the numbering logic itself is unchanged.

## [3.3.0] - baseline

- Baseline entry. Changes prior to 3.3.1 were not tracked in this file; see
  the git history for detail.
