"""Walk-forward windows over the train range, in calendar months."""

from dataclasses import dataclass
from datetime import UTC, datetime

WINDOW_MONTHS = 12
STEP_MONTHS = 6
MINIMUM_FINAL_WINDOW_MONTHS = 9


@dataclass(frozen=True)
class DateRange:
    """[start, end): start inclusive, end exclusive, both UTC."""

    start: datetime
    end: datetime


def walk_forward_windows(
    data_start: datetime,
    train_end: datetime,
    window_months: int = WINDOW_MONTHS,
    step_months: int = STEP_MONTHS,
    minimum_final_window_months: int = MINIMUM_FINAL_WINDOW_MONTHS,
) -> list[DateRange]:
    """Overlapping windows of `window_months` stepping `step_months`.

    The first window starts on the first day of data_start's month, so it holds
    slightly less than a full window of data when the data begins mid-month.
    The first window that would run past train_end is cut at train_end and kept
    only if it still spans `minimum_final_window_months`; windows after it would
    lie entirely inside it, so generation stops there.
    """
    if data_start.tzinfo is None or train_end.tzinfo is None:
        raise ValueError("window boundaries must be timezone-aware UTC")
    if train_end.day != 1 or train_end.time() != datetime.min.time():
        raise ValueError("train_end must be midnight on the first day of a month")
    window_start = datetime(data_start.year, data_start.month, 1, tzinfo=UTC)
    windows: list[DateRange] = []
    while window_start < train_end:
        window_end = add_months(window_start, window_months)
        if window_end <= train_end:
            windows.append(DateRange(window_start, window_end))
        else:
            if months_between(window_start, train_end) >= minimum_final_window_months:
                windows.append(DateRange(window_start, train_end))
            break
        window_start = add_months(window_start, step_months)
    return windows


def add_months(moment: datetime, months: int) -> datetime:
    if moment.day != 1:
        raise ValueError("month arithmetic is only defined here for first-of-month dates")
    month_index = moment.year * 12 + (moment.month - 1) + months
    return moment.replace(year=month_index // 12, month=month_index % 12 + 1)


def months_between(start: datetime, end: datetime) -> int:
    """Whole calendar months from start to end, both first-of-month dates."""
    return (end.year - start.year) * 12 + (end.month - start.month)
