"""MMEX's repeat rules for scheduled transactions (BILLSDEPOSITS_V1).

Follows MMEX's own src/data/_Repeat.cpp:
- REPEATS = mode * 100 + frequency
- NUMOCCURRENCES = the times left (-1: no end), or X for the "in X" and
  "every X" frequencies
- monthly steps keep the day of the month, clamped to the month's last day
  (31 Jan -> 28 Feb -> 28 Mar)
"""

import calendar
import datetime
from dataclasses import dataclass

# Modes. The app never writes a transaction by itself: a suggested or
# automated schedule keeps its mode (MMEX acts on it), and waits here for
# Enter like any other.
MANUAL, SUGGESTED, AUTOMATED = 0, 1, 2
MODES = {MANUAL: 'Manual', SUGGESTED: 'Suggested', AUTOMATED: 'Automated'}

ONCE, WEEKLY, FORTNIGHTLY, MONTHLY, TWO_MONTHS, QUARTERLY, HALF_YEARLY, YEARLY = range(8)
FOUR_MONTHS, FOUR_WEEKS, DAILY, IN_X_DAYS, IN_X_MONTHS, EVERY_X_DAYS, EVERY_X_MONTHS = range(8, 15)
MONTH_LAST_DAY, MONTH_LAST_BUSINESS_DAY = 15, 16

# In the order MMEX lists them.
FREQUENCIES = {
    ONCE: 'Once', DAILY: 'Daily', WEEKLY: 'Weekly', FORTNIGHTLY: 'Fortnightly', FOUR_WEEKS: 'Four weeks',
    MONTHLY: 'Monthly', MONTH_LAST_DAY: 'Monthly (last day)', MONTH_LAST_BUSINESS_DAY: 'Monthly (last business day)',
    TWO_MONTHS: 'Every 2 months', QUARTERLY: 'Quarterly', FOUR_MONTHS: 'Every 4 months', HALF_YEARLY: 'Half-yearly',
    YEARLY: 'Yearly', IN_X_DAYS: 'In X days', IN_X_MONTHS: 'In X months', EVERY_X_DAYS: 'Every X days',
    EVERY_X_MONTHS: 'Every X months'}
IN_X = (IN_X_DAYS, IN_X_MONTHS)
EVERY_X = (EVERY_X_DAYS, EVERY_X_MONTHS)
HAS_X = IN_X + EVERY_X
# The largest number of payments, days or months the app will write. MMEX
# reads the column as a 32-bit integer, and a huge step leaves the calendar.
MAX_COUNT = 9999

_DAYS = {DAILY: 1, WEEKLY: 7, FORTNIGHTLY: 14, FOUR_WEEKS: 28}
_MONTHS = {MONTHLY: 1, TWO_MONTHS: 2, QUARTERLY: 3, FOUR_MONTHS: 4, HALF_YEARLY: 6, YEARLY: 12}


@dataclass(frozen=True)
class Repeat:
    mode: int = MANUAL
    freq: int = ONCE
    num: int = 1   # times left, this one included; -1: no end
    x: int = -1    # the X of an "in X" / "every X" frequency, else -1


def make(mode, freq, num) -> Repeat:
    """`num` is the times left, or X for the "in X" / "every X" frequencies.
    Anything that makes no sense becomes a one-off, as MMEX reads it."""
    mode = mode if mode in MODES else MANUAL
    freq = freq if freq in FREQUENCIES else ONCE
    if freq == ONCE:
        return Repeat(mode, ONCE, 1, -1)
    if freq not in HAS_X and (num > 0 or num == -1):
        return Repeat(mode, freq, num, -1)
    if freq in IN_X and num > 0:
        return Repeat(mode, freq, 2, num)
    if freq in EVERY_X and num > 0:
        return Repeat(mode, freq, -1, num)
    return Repeat()


def decode(repeats, numoccurrences) -> Repeat:
    repeats = int(repeats or 0)
    return make(repeats // 100, repeats % 100, int(numoccurrences or 0))


def encode(r) -> tuple:
    """(REPEATS, NUMOCCURRENCES)"""
    return r.mode * 100 + r.freq, r.x if r.freq in HAS_X else r.num


def _add_months(day, months) -> datetime.date:
    year, month = divmod(day.year * 12 + day.month - 1 + months, 12)
    month += 1
    return datetime.date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def next_date(r, day) -> datetime.date:
    """The date after `day` in this schedule (the same day for a one-off)."""
    if r.freq in _DAYS:
        return day + datetime.timedelta(days=_DAYS[r.freq])
    if r.freq in _MONTHS:
        return _add_months(day, _MONTHS[r.freq])
    if r.freq in (MONTH_LAST_DAY, MONTH_LAST_BUSINESS_DAY):
        moved = _add_months(day, 1)
        last = moved.replace(day=calendar.monthrange(moved.year, moved.month)[1])
        if r.freq == MONTH_LAST_BUSINESS_DAY and last.weekday() >= 5:
            last -= datetime.timedelta(days=last.weekday() - 4)  # back to Friday
        return last
    if r.freq in (IN_X_DAYS, EVERY_X_DAYS):
        return day + datetime.timedelta(days=r.x)
    if r.freq in (IN_X_MONTHS, EVERY_X_MONTHS):
        return _add_months(day, r.x)
    return day


def advance(r) -> Repeat:
    """The repeat after one occurrence. Only for r.num != 1: the last
    occurrence removes the schedule instead."""
    num = r.num - 1 if r.num > 0 else r.num
    if r.freq in IN_X and num == 1:
        return Repeat(r.mode, ONCE, 1, -1)
    return Repeat(r.mode, r.freq, num, r.x)
