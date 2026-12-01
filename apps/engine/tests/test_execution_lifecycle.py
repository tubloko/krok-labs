import pandas as pd
import pytest

from engine.research.execution import SymbolTrade, simulate_symbol_trades

FOUR_HOURS = 4 * 60 * 60 * 1000
JANUARY_FIRST_2024 = 1_704_067_200_000
BAR_COUNT = 12
FEE_RATE = 0.001
SLIPPAGE = 0.0005


def rising_candles() -> pd.DataFrame:
    """Open of bar i is 100 + i, so every fill at an open identifies its bar."""
    opens = [100.0 + i for i in range(BAR_COUNT)]
    return pd.DataFrame(
        {
            "open_time": [JANUARY_FIRST_2024 + i * FOUR_HOURS for i in range(BAR_COUNT)],
            "open": opens,
            "high": [value + 1.0 for value in opens],
            "low": [value - 1.0 for value in opens],
            "close": [value + 0.5 for value in opens],
            "volume": [1.0] * BAR_COUNT,
        }
    )


def with_bar(candles: pd.DataFrame, bar: int, open: float, high: float, low: float) -> pd.DataFrame:
    candles.loc[bar, ["open", "high", "low"]] = [open, high, low]
    return candles


def signals_on(*bars: int) -> "pd.Series[bool]":
    return pd.Series([i in bars for i in range(BAR_COUNT)], dtype=bool)


def simulate(
    candles: pd.DataFrame,
    signals: "pd.Series[bool]",
    stop_loss_fraction: float | None = None,
    take_profit_fraction: float | None = None,
    max_hold_candles: int = 4,
    slippage_fraction: float = 0.0,
) -> tuple[SymbolTrade, ...]:
    return simulate_symbol_trades(
        candles,
        signals,
        stop_loss_fraction=stop_loss_fraction,
        take_profit_fraction=take_profit_fraction,
        max_hold_candles=max_hold_candles,
        fee_rate=FEE_RATE,
        slippage_fraction=slippage_fraction,
    ).trades


def test_entry_fills_at_the_next_open_with_slippage_and_both_fees_count() -> None:
    (trade,) = simulate(
        rising_candles(), signals_on(2), max_hold_candles=3, slippage_fraction=SLIPPAGE
    )

    assert trade.entry_signal_bar == 2
    assert trade.entry_bar == 3
    assert trade.entry_price == pytest.approx(103.0515)
    assert trade.exit_bar == 6
    assert trade.exit_price == pytest.approx(105.947)
    # Per 1.0 of notional: buy 1/103.0515 units paying 0.001 fee, sell them at 105.947 less 0.1%.
    assert trade.return_fraction == pytest.approx(105.947 / 103.0515 * 0.999 - 1.001)


def test_fill_bar_low_touching_the_stop_exits_on_the_fill_bar_at_the_stop_level() -> None:
    candles = with_bar(rising_candles(), 3, open=103.0, high=104.0, low=95.0)

    (trade,) = simulate(candles, signals_on(2), stop_loss_fraction=0.05)

    assert (trade.entry_bar, trade.exit_bar, trade.exit_reason) == (3, 3, "stop_loss")
    assert trade.exit_price == pytest.approx(97.85)


def test_open_gapping_below_the_stop_exits_at_that_open_less_slippage() -> None:
    candles = with_bar(rising_candles(), 5, open=90.0, high=91.0, low=89.0)

    (trade,) = simulate(candles, signals_on(2), stop_loss_fraction=0.05, slippage_fraction=SLIPPAGE)

    # Stop level 103.0515 * 0.95 is about 97.9; the bar never trades there, it opens at 90.
    assert (trade.exit_bar, trade.exit_reason) == (5, "stop_loss")
    assert trade.exit_price == pytest.approx(90.0 * (1 - SLIPPAGE))


@pytest.mark.parametrize("both_levels_bar", [3, 5])
def test_bar_touching_both_levels_resolves_to_the_stop(both_levels_bar: int) -> None:
    bar_open = 103.0 if both_levels_bar == 3 else 105.0
    candles = with_bar(rising_candles(), both_levels_bar, open=bar_open, high=110.0, low=95.0)

    (trade,) = simulate(candles, signals_on(2), stop_loss_fraction=0.05, take_profit_fraction=0.05)

    assert (trade.exit_bar, trade.exit_reason) == (both_levels_bar, "stop_loss")
    assert trade.exit_price == pytest.approx(97.85)


def test_open_already_beyond_the_target_exits_at_that_open_even_if_the_bar_later_falls() -> None:
    candles = with_bar(rising_candles(), 5, open=112.0, high=113.0, low=95.0)

    (trade,) = simulate(candles, signals_on(2), stop_loss_fraction=0.05, take_profit_fraction=0.05)

    assert (trade.exit_bar, trade.exit_reason) == (5, "take_profit")
    assert trade.exit_price == pytest.approx(112.0)


def test_high_touching_the_target_exits_at_the_target() -> None:
    candles = with_bar(rising_candles(), 4, open=104.0, high=109.0, low=103.0)

    (trade,) = simulate(candles, signals_on(2), take_profit_fraction=0.05)

    assert (trade.exit_bar, trade.exit_reason) == (4, "take_profit")
    assert trade.exit_price == pytest.approx(108.15)


def test_time_exit_fills_at_the_open_of_entry_bar_plus_max_hold() -> None:
    (trade,) = simulate(rising_candles(), signals_on(2), max_hold_candles=4)

    assert (trade.entry_bar, trade.exit_bar, trade.exit_reason) == (3, 7, "time")
    assert trade.exit_price == pytest.approx(107.0)


def test_signal_on_the_stop_bar_re_enters_on_the_next_open() -> None:
    candles = with_bar(rising_candles(), 5, open=105.0, high=106.0, low=95.0)

    first, second = simulate(candles, signals_on(2, 5), stop_loss_fraction=0.05, max_hold_candles=5)

    # The stopped position does not hold its slot until its time exit at bar 8.
    assert (first.exit_bar, first.exit_reason) == (5, "stop_loss")
    assert (second.entry_signal_bar, second.entry_bar) == (5, 6)
    assert second.entry_price == pytest.approx(106.0)


def test_signal_on_the_time_exit_bar_re_enters_on_the_next_open() -> None:
    first, second = simulate(rising_candles(), signals_on(2, 5), max_hold_candles=2)

    assert (first.exit_bar, first.exit_reason) == (5, "time")
    assert second.entry_bar == 6


def test_signals_while_a_position_is_open_are_ignored() -> None:
    trades = simulate(rising_candles(), signals_on(2, 3, 5), max_hold_candles=4)

    assert [(trade.entry_bar, trade.exit_bar) for trade in trades] == [(3, 7)]


def test_signal_on_the_last_bar_never_fills() -> None:
    assert simulate(rising_candles(), signals_on(BAR_COUNT - 1)) == ()


def test_position_without_an_exit_before_the_data_ends_stays_open() -> None:
    (trade,) = simulate(rising_candles(), signals_on(8), max_hold_candles=4)

    assert trade.entry_bar == 9
    assert (trade.exit_bar, trade.exit_price, trade.return_fraction) == (None, None, None)
    assert trade.exit_reason == "end_of_data"
