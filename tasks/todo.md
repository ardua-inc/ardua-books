# Period lock, cash-basis income statement, 2025 return adjustment (3.3.19) — 2026-12-13

Decisions (Jim, 2026-12-13): 2025 books to match the filed 1120-S (Option B: balance sheet to
Schedule L and 2025 P&L lines to the return; differences to retained earnings); lock 2025;
2026 revenue reported on a cash basis. Nothing posted to production without Jim's review.
Decided (2026-12-13): the entry carries the "liabilities per return" line (2090).

- [x] PeriodLock: append-only rows (closed_through or none, fingerprint, note, when); current = latest
- [x] Enforce in the app: JournalEntry/JournalLine/BankTransaction create, edit (incl. moving a date
      out of or into the period) and delete (incl. queryset.delete, via signals) refused with
      LockedPeriodError; middleware turns it into a message, not a 500
- [x] Enforce in Postgres: trigger on journalentry/journalline/banktransaction (catches update(), admin, SQL)
- [x] CSV import: rows dated in the locked period are not imported; listed in a warning; rest imports
- [x] `lock_books --through DATE | --unlock | --show` (records fingerprint of balances through the date)
- [x] release_check: "locked period" check compares balances with the fingerprint
- [x] Cash-basis income statement: `basis=cash` on screen, print, PDF, CSV; invoices issued on or after
      CASH_BASIS_START (2026-01-01) count when paid, split like the invoice's posting; earlier invoices
      stay accrual; unapplied remainder counts when received; expenses unchanged. One shared data function.
- [x] `post_journal_entry FILE [--apply]`: JSON spec (accounts to create, lines, expected balances);
      dry run by default; refuses stale balances, unbalanced lines, account mismatches
- [x] Entry specs for Option B with and without 2090 (kept outside the public repo)
- [x] Tests for all of the above; full suite; Postgres trigger tests run in CI
- [x] Docs, backlog, version 3.3.19, changelog; PR
- [ ] After merge (Jim's review first): entry dry run on books -> Jim -> --apply -> lock_books --through 2025-12-31 -> release_check

Review (2026-12-13):
- Tests: test_period_lock (30), test_cash_basis_income_statement (14), test_post_journal_entry (12).
  Full suite on SQLite and on a local PostgreSQL 15: only the 6 known allauth/venv failures.
  The trigger tests ran on PostgreSQL locally, not just in CI.
- Fixes found by the tests: entry_date accepts a plain date (some posting code sets posted_at
  from a transaction date); fingerprint sums quantized (SQLite and PostgreSQL scales differ);
  trigger SQL executed with params=None (its RAISE uses %).
- Rehearsal on a local restore of books' pre-repost backup with this branch: migrate,
  repost_invoice_revenue, entry dry run (21 expected balances matched), --apply, a second
  --apply refused, lock_books, release_check all OK. Afterwards the 12/31/25 balances equal
  the return's balance sheet, 2025 expense lines equal the return's, and the trigger refused
  an UPDATE. 2026 cash-basis revenue equals accrual today (every 2026 invoice is paid).
- The repo is public: the specs (with return figures) and their generator are kept in
  ~/ardua-books-adjustments on homer, not committed.
  Rehearsal database and dumps deleted afterwards.

# Revenue by invoice line type (3.3.18) — 2026-12-13

Decisions (Jim, 2026-12-13): rebilled expenses to their own income account;
hosting (RECURRING) to its own; TIME/GENERAL/ADJUSTMENT to the client's
revenue account (Blue Boutique 4100, Republic Floor 4200, else 4000);
re-post 2026 invoices only (672-678), dry run reviewed before --apply.

- [x] gl_codes: HOSTING_REVENUE 4500, REIMBURSED_EXPENSES 4900; migration creates them (idempotent)
- [x] Client.revenue_account (nullable FK, INCOME only); data migration links "Consulting Revenue - <client name>" where it exists; editable on the client form
- [x] post_invoice: one credit line per revenue account, from the invoice lines; refuse if lines do not sum to the total
- [x] reverse_invoice: reverse the current posting entry line by line (not a recomputed split)
- [x] `repost_invoice_revenue --since 2026-01-01 [--apply]`: dry run by default; reversal + new posting on the original posting date; skips invoices already split correctly; one transaction
- [x] tests: split, per-client account, reversal mirrors posting, repost dry run/apply/idempotent, AR untouched, net income unchanged
- [x] docs, backlog, version 3.3.18, changelog; PR
- [x] after merge: dry run on prod, Jim reviewed, --apply (2026-12-13, 12 entries)

## Review
- 24 new tests (accounting/tests/test_invoice_revenue_posting.py); full suite 1040 passed, 6 known allauth failures (local venv)
- Deviations from the plan: 4500 and 4900 are created in migration billing 0008 (beside the client field), not accounting 0017; an invoice with no lines posts its total as consulting rather than being refused; the issue view now saves the status and the posting in one transaction, so a refused invoice stays a draft

# Owner funding, recategorize, manual JEs, apply unapplied, unmatch (3.3.6)

Spec: ~/.hermes/profiles/claude/cache/scratch/ardua-books-owner-funding-prompt.md (A-F)
Plan: ~/.claude/plans/zippy-roaming-rose.md (approved 2026-11-01)
Branch: feat/owner-funding (PR; main deploys to production; no production writes)

- [x] A: gl_codes 2500/6110/6120/6130; data migrations for accounts + categories
- [x] B: recategorize (single + bulk, register description search); no bank-backed offsets
- [x] C: Expense.funding_account/funding_entry; sync on save, clean up on delete; link refuses funded
- [x] D: manual journal entries + reverse (JournalEntry.is_manual)
- [x] E: apply a payment's unapplied balance to an invoice (DR 2200 / CR AR)
- [x] F: unmatch expense links and transfers; expense delete unmatches cleanly
- [x] Tests (shared helpers to accounting/tests/conftest.py); fail on main, pass on branch; full suite
- [x] Docs, CHANGELOG, VERSION 3.3.6; PR

## Review
- Tests: 228 passed (67 new in test_owner_funding.py; shared fixtures moved to accounting/tests/conftest.py and helpers.py, test_ledger_postings unchanged otherwise). Against main, the two behaviour changes to existing code fail as expected: retag to another bank's account broke that card's register == GL, and deleting a matched expense left its JE orphaned. The other new tests exercise code main does not have.
- Rehearsal on a fresh restored copy of production (1,100 JEs; local Postgres 15): migrations 0016/0007 apply; apply payment 9's 0.68 -> 2200 and AR 1100 both 0, invoice 670 PAID with 0 outstanding; unmatch txn 659 -> 2500; repair_ledger_postings finds 0 changes; every register == GL, every JE balances. Cluster stopped, dump deleted.
- Not done (flagged in backlog): editing a linked expense does not rebuild its bank JE; manual bank-transaction form offers other banks' GL accounts; unmatching payment links.

# Mark as Owner Equity + payment JE dates (3.3.5)

Branch: fix/owner-equity-and-payment-dates (PR; main deploys to production)

- [x] `mark_as_owner_equity`: retag to 3000; refuse matched transactions and JEs that belong to another record (guards in `retag_transaction`); create the JE if missing
- [x] `create_import_entry`: one place for an unmatched transaction's JE (post_transaction, retag, repair restore)
- [x] `link_existing_payment` dates the payment JE on the deposit date
- [x] `repair_ledger_postings` step 5: re-date payment JEs (shares step 1's skip rules)
- [x] Tests: service + view per bug, repair step; fail on main, pass on branch; full suite
- [x] Dry run against production (books_readonly)
- [x] Docs, CHANGELOG, VERSION 3.3.5

## Review
- Tests: 161 passed (10 new; 3 repair tests extended). Against main's code 11 failed before the last test was added (the 8 new bug tests and the 3 extended repair tests); the 10th, a retag guard against a JE that belongs to another transaction, calls mark_as_owner_equity and so cannot pass on main either. One new test passes on main as a guard: an unposted payment was already posted on the deposit date.
- Production dry run (read-only): 6 changes, all step 5 (JEs 28, 30, 32, 34, 36, 38 -> deposit dates); steps 1-4 find nothing; balances and registers unchanged.

# Ledger-posting bugs + repair_ledger_postings (3.3.4)

Spec: ~/.hermes/profiles/claude/cache/scratch/ardua-books-ledger-fixes-prompt.md
Plan: ~/.claude/plans/zippy-roaming-rose.md (approved 2026-11-01)
Branch: fix/ledger-posting-bugs (branch only; main deploys to production; never --apply on production)

Decisions:
- Bug 1: payments without a bank transaction keep debiting 1000 Cash (undeposited funds); linking moves the debit to the deposit's GL account and deletes the import JE.
- Bug 2: 1100 is canonical AR; codes centralised in accounting/gl_codes.py; repair deactivates 1200 once empty.
- Bug 3: credits post as contra-expense (DR bank / CR expense); Expense.amount == -txn.amount, so refunds are negative Expenses.
- Bug 4: transfers need one negative and one positive amount; repair restores both import JEs on 3000.

- [x] gl_codes module; Payment.post_to_accounting(deposit_account=); AR -> 1100
- [x] banking service: link_existing_payment, create_payment_from_transaction, link_expense, match_transfer
- [x] forms/views: expense + transfer candidate querysets; new expense amount = -txn.amount
- [x] repair_ledger_postings (plan/apply, dry-run default, READ ONLY on postgres, post-apply cross-check)
- [x] Tests: service + e2e per bug, repair command; fail on main, pass on branch; full suite
- [x] Dry run against production (books_readonly)
- [x] --apply rehearsal on a restored copy (local brew Postgres)
- [x] Docs, CHANGELOG, VERSION 3.3.4; commit; push branch only

## Review
- **Tests:** 151 passed (25 new in `accounting/tests/test_ledger_postings.py`; 2 payment tests updated from AR 1200 to 1100).
  - Against `main`'s code: 22 of the 25 fail for the right reasons. Cash and AR keep the money, the refund posts as a charge, same-sign transfers are accepted, and refunds become positive expenses; the repair tests fail because the command doesn't exist. The 3 that pass are regression guards: an unlinked payment still debits Cash, a charge still posts as an expense, and a real card payment still matches.
- **Dry run against production** (read-only, `books_readonly`): 48 changes.
  - Cash goes from 19,600.86 to 0.
  - AR moves onto 1100 only, at 4,740.83.
  - Owner Equity moves by +19,604.14: the spec's 19,600.86, plus 3.28 from the two restored withdrawals.
  - Expenses drop by 2,204.36.
  - All four registers equal their GL accounts.
- **`--apply` rehearsal** on a `pg_dump` copy restored into a local Postgres 15:
  - The copy's dry run was identical to production's.
  - `--apply` matched the prediction, and a second run found 0 changes.
  - An independent check found no orphan JEs and every JE balanced (921 → 910 JEs).
  - The register, trial balance, AR aging, client balances, reconciliation and expense pages all returned 200.
  - The copy was dropped and the dump deleted afterwards.
- **Out of scope; flagged in the backlog:** `mark_as_owner_equity` doesn't exist, and payment JE `posted_at` isn't updated when a payment is linked.
