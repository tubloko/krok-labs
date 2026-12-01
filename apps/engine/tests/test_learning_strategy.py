import pandas as pd

from engine.research.learning_strategy import mean_reversion_entries
from engine.research.signals import single_position_signals, time_based_exits


def signals(*values: bool) -> "pd.Series[bool]":
    return pd.Series(values, dtype=bool)


def true_rows(series: "pd.Series[bool]") -> list[int]:
    return [int(row) for row in series[series].index]


def test_entries_fire_on_drops_at_or_beyond_threshold_and_never_in_the_head() -> None:
    # Values chosen so every ratio is exact in binary floating point.
    candles = pd.DataFrame({"close": [100.0, 100.0, 75.0, 80.0, 100.0, 60.0, 70.0]})

    entries = mean_reversion_entries(candles, lookback_candles=2, drop_fraction=0.25)

    # bar 2: 75/100 = -25% (boundary, inclusive); bar 3: 80/100 = -20%;
    # bar 5: 60/80 = -25%; bar 6: 70/100 = -30%.
    assert entries.tolist() == [False, False, True, False, False, True, True]


def test_single_entry_exits_exactly_hold_bars_after_the_signal_bar() -> None:
    entries = signals(False, True, False, False, False, False, False)

    assert true_rows(time_based_exits(entries, hold_candles=3)) == [4]


def test_entries_while_position_is_open_are_ignored_and_schedule_no_exit() -> None:
    # Entry at 1 holds through bar 4; the entries at 3 and at the exit bar 4 are dropped.
    entries = signals(False, True, False, True, True, False, False, False, False)

    result = single_position_signals(entries, hold_candles=3)

    assert true_rows(result.entries) == [1]
    assert true_rows(result.exits) == [4]


def test_entry_on_the_bar_after_an_exit_opens_a_new_position() -> None:
    entries = signals(False, True, False, False, False, True, False, False, False, False)

    result = single_position_signals(entries, hold_candles=3)

    assert true_rows(result.entries) == [1, 5]
    assert true_rows(result.exits) == [4, 8]


def test_exit_beyond_the_last_bar_is_not_emitted() -> None:
    entries = signals(False, False, False, True, False)

    result = single_position_signals(entries, hold_candles=3)

    assert true_rows(result.entries) == [3]
    assert true_rows(result.exits) == []
