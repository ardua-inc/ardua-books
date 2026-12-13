"""
Report periods: the shared resolver, and the guarantee it exists for -- a
report's Print, PDF and CSV exports cover, and are headed with, exactly the
period shown on screen.

Regression for 2026-12-13: an income statement and a trial balance exported
with a period selected both came out headed "All Time". The screens and the
exports each parsed date_preset/date_from/date_to with their own code and
their own defaults (the income statement screen defaults to year to date, the
exports defaulted to all time; the exports also did not know the journal
list's "last30"/"last90" presets).
"""
import csv
import html
import io
import re
from datetime import date, datetime, time, timedelta
from decimal import Decimal

import pytest
from django.http import QueryDict
from django.urls import reverse
from django.utils import timezone

from accounting.models import AccountType, ChartOfAccount, JournalEntry, JournalLine
from accounting.report_period import (
    ALL_TIME,
    BANK_RECONCILIATION_DEFAULT,
    INCOME_STATEMENT_DEFAULT,
    JOURNAL_ENTRIES_DEFAULT,
    PRESETS,
    TRIAL_BALANCE_DEFAULT,
    ReportPeriod,
    resolve_report_period,
)

TODAY = date(2026, 12, 13)


def resolve(query, default="all", today=TODAY):
    return resolve_report_period(QueryDict(query), default=default, today=today)


# =============================================================================
# The resolver
# =============================================================================

@pytest.mark.parametrize("preset,expected", [
    ("mtd", (date(2026, 12, 1), TODAY)),
    ("ytd", (date(2026, 1, 1), TODAY)),
    ("last_month", (date(2026, 11, 1), date(2026, 11, 30))),
    ("last_year", (date(2025, 1, 1), date(2025, 12, 31))),
    ("last30", (TODAY - timedelta(days=30), TODAY)),
    ("last90", (TODAY - timedelta(days=90), TODAY)),
    ("all", (None, None)),
])
def test_each_preset(preset, expected):
    period = resolve(f"date_preset={preset}")
    assert (period.from_date, period.to_date) == expected
    assert period.preset == preset
    assert period.date_from == period.date_to == ""  # the form shows no custom dates


def test_last_month_in_january_is_previous_december():
    period = resolve("date_preset=last_month", today=date(2027, 1, 5))
    assert (period.from_date, period.to_date) == (date(2026, 12, 1), date(2026, 12, 31))


def test_custom_range():
    period = resolve("date_preset=custom&date_from=2026-01-01&date_to=2026-06-30")
    assert (period.from_date, period.to_date) == (date(2026, 1, 1), date(2026, 6, 30))
    assert period.is_custom
    assert (period.date_from, period.date_to) == ("2026-01-01", "2026-06-30")


@pytest.mark.parametrize("query,expected", [
    ("date_from=2026-03-01", (date(2026, 3, 1), None)),
    ("date_to=2026-03-31", (None, date(2026, 3, 31))),
])
def test_open_ended_custom_range(query, expected):
    period = resolve(query)
    assert (period.from_date, period.to_date) == expected
    assert period.is_custom


def test_known_preset_wins_over_dates():
    """The filter forms clear the dates when a preset is picked; a stale pair must not override it."""
    period = resolve("date_preset=ytd&date_from=2020-01-01&date_to=2020-12-31")
    assert (period.from_date, period.to_date) == (date(2026, 1, 1), TODAY)


@pytest.mark.parametrize("query", [
    "",
    "date_preset=",
    "date_preset=&date_from=&date_to=",
    "date_preset=custom",            # "Custom range" picked, no dates entered
    "date_preset=bogus",
    "date_from=not-a-date",          # malformed: ignored, never a 500
    "date_from=2026-02-30&date_to=x",
])
@pytest.mark.parametrize("default", PRESETS)
def test_falls_back_to_the_report_default(query, default):
    assert resolve(query, default=default) == resolve(f"date_preset={default}", default=default)


def test_malformed_date_beside_a_valid_one_keeps_the_valid_one():
    period = resolve("date_from=garbage&date_to=2026-06-30")
    assert (period.from_date, period.to_date) == (None, date(2026, 6, 30))


def test_unknown_default_is_a_programming_error():
    with pytest.raises(ValueError):
        resolve("", default="ytd_typo")


@pytest.mark.parametrize("period,label,filename_part", [
    (ReportPeriod("", date(2026, 1, 1), date(2026, 12, 13)), "Jan 01, 2026 - Dec 13, 2026", "2026-01-01-to-2026-12-13"),
    (ReportPeriod("", date(2026, 1, 1), None), "From Jan 01, 2026", "from-2026-01-01"),
    (ReportPeriod("", None, date(2026, 12, 13)), "Through Dec 13, 2026", "through-2026-12-13"),
    (ReportPeriod(ALL_TIME, None, None), "All Time", "all-time"),
])
def test_label_and_filename(period, label, filename_part):
    assert period.label == label
    assert period.filename_part == filename_part


@pytest.mark.parametrize("query", [
    "date_preset=mtd", "date_preset=ytd", "date_preset=last_month", "date_preset=last_year",
    "date_preset=last30", "date_preset=last90", "date_preset=all",
    "date_from=2026-01-01&date_to=2026-06-30", "date_from=2026-01-01", "date_to=2026-06-30", "",
])
@pytest.mark.parametrize("screen_default", PRESETS)
@pytest.mark.parametrize("export_default", PRESETS)
def test_export_query_reproduces_the_period_under_any_default(query, screen_default, export_default):
    """
    The core guarantee. Whatever period the screen resolved, its export_query
    resolves to the same dates even if the export's default differed -- and
    even on a later day, because it carries dates, not a preset.
    """
    on_screen = resolve(query, default=screen_default)
    exported = resolve(on_screen.export_query, default=export_default, today=TODAY + timedelta(days=1))
    assert (exported.from_date, exported.to_date) == (on_screen.from_date, on_screen.to_date)
    assert exported.label == on_screen.label


def test_screens_and_exports_share_defaults():
    """Each report's unfiltered default, as the 2026-12-13 bug report expects to see it."""
    assert TRIAL_BALANCE_DEFAULT == "all"
    assert INCOME_STATEMENT_DEFAULT == "ytd"
    assert BANK_RECONCILIATION_DEFAULT == "last_year"
    assert JOURNAL_ENTRIES_DEFAULT == "all"


# =============================================================================
# Screen -> export links, end to end
# =============================================================================

REPORTS = {
    # screen url name: export url-name prefix
    "accounting:trial_balance": "accounting:trial_balance",
    "accounting:income_statement": "accounting:income_statement",
    "accounting:journal_list": "accounting:journal_entries",
    "accounting:bank_reconciliation_schedule": "accounting:bank_reconciliation",
}

# The journal list shows its period only in the filter dropdown.
SCREENS_WITH_HEADING = {
    "accounting:trial_balance",
    "accounting:income_statement",
    "accounting:bank_reconciliation_schedule",
}

QUERIES = [
    "",  # landing on the report with nothing chosen: the report's own default
    "date_preset=ytd&date_from=&date_to=",
    "date_preset=last_month&date_from=&date_to=",
    "date_preset=last_year",
    "date_preset=last30",  # journal list only; other screens fall back to their default
    "date_preset=all",
    "date_preset=custom&date_from=2026-01-01&date_to=2026-06-30",
    "date_preset=custom",
]


@pytest.fixture
def logged_in(client, user):
    client.force_login(user)
    return client


def screen_heading(body):
    return " ".join(re.search(r'class="report-date-range">(.*?)</p>', body, re.S).group(1).split())


def export_links(body, prefix):
    links = {}
    for kind in ("print", "pdf", "csv"):
        base = reverse(f"{prefix}_{kind}")
        match = re.search(r'href="(%s\?[^"]*)"' % re.escape(base), body)
        assert match, f"no {kind} link to {base}"
        links[kind] = html.unescape(match.group(1))
    return links


def csv_rows(response):
    return list(csv.reader(io.StringIO(response.content.decode())))


@pytest.mark.django_db
@pytest.mark.parametrize("screen", REPORTS)
@pytest.mark.parametrize("query", QUERIES)
def test_exports_cover_and_are_headed_with_the_screen_period(logged_in, screen, query):
    url = reverse(screen) + (f"?{query}" if query else "")
    response = logged_in.get(url, follow=True)
    assert response.status_code == 200
    body = response.content.decode()
    period = response.context["period"]
    if screen in SCREENS_WITH_HEADING:
        assert screen_heading(body) == period.label

    links = export_links(body, REPORTS[screen])

    printed = logged_in.get(links["print"])
    assert printed.status_code == 200
    assert printed.context["date_range"] == period.label
    assert f'class="report-date-range">{period.label}</p>' in printed.content.decode()

    pdf = logged_in.get(links["pdf"])
    assert pdf.status_code == 200
    assert pdf["Content-Type"] == "application/pdf"
    assert f"-{period.filename_part}.pdf" in pdf["Content-Disposition"]

    exported = logged_in.get(links["csv"])
    assert exported.status_code == 200
    assert csv_rows(exported)[0][1] == period.label
    assert f"-{period.filename_part}.csv" in exported["Content-Disposition"]


@pytest.mark.django_db
def test_income_statement_default_export_is_year_to_date_not_all_time(logged_in):
    """The reported bug, literally: open the income statement, click CSV."""
    body = logged_in.get(reverse("accounting:income_statement")).content.decode()
    today = date.today()
    expected = ReportPeriod("ytd", today.replace(month=1, day=1), today).label

    assert screen_heading(body) == expected
    exported = logged_in.get(export_links(body, "accounting:income_statement")["csv"])
    assert csv_rows(exported)[0] == ["Income Statement", expected]


@pytest.mark.django_db
def test_journal_last30_export_is_not_all_time(logged_in):
    response = logged_in.get(reverse("accounting:journal_list") + "?date_preset=last30")
    today = date.today()
    expected = ReportPeriod("last30", today - timedelta(days=30), today).label
    assert response.context["period"].label == expected

    exported = logged_in.get(export_links(response.content.decode(), "accounting:journal_entries")["csv"])
    assert csv_rows(exported)[0] == ["Journal Entries", expected]


def post(account_debit, account_credit, amount, on):
    entry = JournalEntry.objects.create(
        posted_at=timezone.make_aware(datetime.combine(on, time.min)),
        description=f"test {on}",
    )
    JournalLine.objects.create(entry=entry, account=account_debit, debit=amount)
    JournalLine.objects.create(entry=entry, account=account_credit, credit=amount)


@pytest.mark.django_db
def test_exported_figures_are_for_the_selected_period(logged_in):
    """Not just the heading: the exported amounts exclude activity outside the period."""
    # Codes no migration seeds, so these accounts carry only this test's activity.
    cash = ChartOfAccount.objects.create(code="T1000", name="Test Cash", type=AccountType.ASSET)
    revenue = ChartOfAccount.objects.create(code="T4000", name="Test Revenue", type=AccountType.INCOME)
    rent = ChartOfAccount.objects.create(code="T6110", name="Test Rent", type=AccountType.EXPENSE)

    post(cash, revenue, Decimal("1000.00"), date(2025, 12, 31))  # day before the period
    post(cash, revenue, Decimal("300.00"), date(2026, 1, 1))     # first day
    post(rent, cash, Decimal("50.00"), date(2026, 6, 30))        # last day
    post(rent, cash, Decimal("7.00"), date(2026, 7, 1))          # day after

    query = "date_preset=custom&date_from=2026-01-01&date_to=2026-06-30"

    body = logged_in.get(reverse("accounting:income_statement") + "?" + query).content.decode()
    rows = csv_rows(logged_in.get(export_links(body, "accounting:income_statement")["csv"]))
    assert ["", "Total Revenue", "300.0"] in rows
    assert ["", "Total Expenses", "50.0"] in rows
    assert ["", "NET INCOME", "250.0"] in rows

    body = logged_in.get(reverse("accounting:trial_balance") + "?" + query).content.decode()
    rows = csv_rows(logged_in.get(export_links(body, "accounting:trial_balance")["csv"]))
    assert ["", "", "TOTALS", "350.0", "350.0", ""] in rows


@pytest.mark.django_db
def test_journal_all_time_choice_is_remembered(logged_in):
    """
    The journal list remembers its filters in the session. Its "All time"
    option used to submit an empty preset, which the persistence mixin read
    as "no filter" and replaced with the remembered one, so All time could
    not be chosen once another period had been.
    """
    url = reverse("accounting:journal_list")
    assert logged_in.get(url + "?date_preset=last30").context["period"].preset == "last30"

    assert logged_in.get(url + "?date_preset=all").context["period"].preset == ALL_TIME
    returning = logged_in.get(url, follow=True)
    assert returning.context["period"].preset == ALL_TIME
