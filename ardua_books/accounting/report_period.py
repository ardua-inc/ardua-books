"""
The reporting period of a date-filtered report, resolved from its GET params.

This is the single place that turns ``date_preset`` / ``date_from`` /
``date_to`` into dates. Both the on-screen report views and their Print, PDF
and CSV exports call ``resolve_report_period`` with the same per-report
default, so they cannot disagree about which period a report covers.

They used to. Each screen view and the export module had its own copy of the
parsing, with different defaults (the income statement screen defaulted to
year to date, its exports to all time) and different preset lists (the
exports did not know "last30"/"last90"). An export then silently covered a
different period from the one on screen and was headed "All Time".

The on-screen export links go further: they carry ``ReportPeriod.export_query``,
the resolved dates themselves rather than the screen's raw query string, so
an export reproduces exactly the period on screen whatever defaults or
presets exist, and even if the page was left open past midnight.
"""
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Optional

from django.http import QueryDict

ALL_TIME = "all"
# A custom range resolves to the empty preset, which is what the filter forms
# expect: they show "Custom range" when date_from/date_to are set.
CUSTOM = ""

PRESETS = ("mtd", "ytd", "last_month", "last_year", "last30", "last90", ALL_TIME)

# Each report's period when none is chosen. The screen views and the exports
# both resolve with these, so they always agree on an unfiltered report.
TRIAL_BALANCE_DEFAULT = ALL_TIME
INCOME_STATEMENT_DEFAULT = "ytd"
BANK_RECONCILIATION_DEFAULT = "last_year"
JOURNAL_ENTRIES_DEFAULT = ALL_TIME


@dataclass(frozen=True)
class ReportPeriod:
    """A resolved reporting period. ``None`` dates mean unbounded."""

    preset: str
    from_date: Optional[date]
    to_date: Optional[date]

    @property
    def is_custom(self) -> bool:
        return self.preset == CUSTOM

    @property
    def date_from(self) -> str:
        """Custom-range start for re-displaying the filter form ('' for presets)."""
        return self.from_date.isoformat() if self.is_custom and self.from_date else ""

    @property
    def date_to(self) -> str:
        """Custom-range end for re-displaying the filter form ('' for presets)."""
        return self.to_date.isoformat() if self.is_custom and self.to_date else ""

    @property
    def label(self) -> str:
        """Human-readable period, used in every report heading."""
        if self.from_date and self.to_date:
            return f"{self.from_date.strftime('%b %d, %Y')} - {self.to_date.strftime('%b %d, %Y')}"
        if self.from_date:
            return f"From {self.from_date.strftime('%b %d, %Y')}"
        if self.to_date:
            return f"Through {self.to_date.strftime('%b %d, %Y')}"
        return "All Time"

    @property
    def export_query(self) -> str:
        """
        Query string that makes an export cover exactly this period.

        Explicit dates, never a preset: a preset is re-evaluated against the
        export request's own "today" and its own default, which is how the
        exports drifted from the screen. All time is spelled out as
        ``date_preset=all`` because an empty query means "the report's
        default", and that default is not all time for every report.
        """
        qd = QueryDict(mutable=True)
        if self.from_date or self.to_date:
            if self.from_date:
                qd["date_from"] = self.from_date.isoformat()
            if self.to_date:
                qd["date_to"] = self.to_date.isoformat()
        else:
            qd["date_preset"] = ALL_TIME
        return qd.urlencode()

    @property
    def filename_part(self) -> str:
        """Period as it appears in an export's file name."""
        if self.from_date and self.to_date:
            return f"{self.from_date.isoformat()}-to-{self.to_date.isoformat()}"
        if self.from_date:
            return f"from-{self.from_date.isoformat()}"
        if self.to_date:
            return f"through-{self.to_date.isoformat()}"
        return "all-time"


def _parse_date(value: str) -> Optional[date]:
    """ISO date or None. A malformed date is ignored rather than raising a 500."""
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def _preset_range(preset: str, today: date):
    if preset == "mtd":
        return today.replace(day=1), today
    if preset == "ytd":
        return today.replace(month=1, day=1), today
    if preset == "last_month":
        last_month_end = today.replace(day=1) - timedelta(days=1)
        return last_month_end.replace(day=1), last_month_end
    if preset == "last_year":
        return date(today.year - 1, 1, 1), date(today.year - 1, 12, 31)
    if preset == "last30":
        return today - timedelta(days=30), today
    if preset == "last90":
        return today - timedelta(days=90), today
    if preset == ALL_TIME:
        return None, None
    raise ValueError(f"unknown date preset {preset!r}")


def resolve_report_period(params, default: str, today: Optional[date] = None) -> ReportPeriod:
    """
    Resolve a report's period from its GET params.

    Precedence: a known ``date_preset`` wins; otherwise a valid ``date_from``
    and/or ``date_to`` give a custom range; otherwise the report's
    ``default`` preset applies. An empty or unknown preset (including the
    forms' "custom" with no dates) falls through to the next rule.
    """
    if default not in PRESETS:
        raise ValueError(f"default must be one of {PRESETS}, got {default!r}")
    today = today or date.today()

    preset = params.get("date_preset", "")
    if preset in PRESETS:
        return ReportPeriod(preset, *_preset_range(preset, today))

    from_date = _parse_date(params.get("date_from", ""))
    to_date = _parse_date(params.get("date_to", ""))
    if from_date or to_date:
        return ReportPeriod(CUSTOM, from_date, to_date)

    return ReportPeriod(default, *_preset_range(default, today))


def period_context(period: ReportPeriod) -> dict:
    """Template context shared by every date-filtered report screen."""
    return {
        "period": period,
        "date_preset": period.preset,
        "date_from": period.date_from,
        "date_to": period.date_to,
    }
