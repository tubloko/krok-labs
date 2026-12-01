import pandas as pd
import pytest

from engine.research.backtest import BacktestResult, run_backtest
from engine.research.report import BacktestRunDescription, render_report

FOUR_HOURS = 4 * 60 * 60 * 1000
JANUARY_FIRST_2024 = 1_704_067_200_000
BAR_COUNT = 15
SIGNAL_BAR = 3
EXIT_SIGNAL_BAR = 8
FEE_RATE = 0.001


@pytest.fixture
def candles() -> pd.DataFrame:
    """Open of bar i is 100 + i, so every fill price identifies its bar."""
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


def signal_on(*bars: int) -> "pd.Series[bool]":
    return pd.Series([i in bars for i in range(BAR_COUNT)], dtype=bool)


def backtest(
    candles: pd.DataFrame,
    entries: "pd.Series[bool]",
    stop_loss_fraction: float | None = None,
    take_profit_fraction: float | None = None,
) -> BacktestResult:
    return run_backtest(
        candles,
        entries,
        signal_on(EXIT_SIGNAL_BAR),
        timeframe="4h",
        fee_rate=FEE_RATE,
        slippage_fraction=0.0,
        stop_loss_fraction=stop_loss_fraction,
        take_profit_fraction=take_profit_fraction,
    )


def test_entry_and_exit_fill_at_the_open_of_the_bar_after_the_signal(
    candles: pd.DataFrame,
) -> None:
    trade = backtest(candles, signal_on(SIGNAL_BAR)).trades.iloc[0]

    assert trade["entry_price"] == candles["open"].iloc[SIGNAL_BAR + 1]
    assert trade["exit_price"] == candles["open"].iloc[EXIT_SIGNAL_BAR + 1]
    assert trade["entry_time"] == pd.Timestamp(
        candles["open_time"].iloc[SIGNAL_BAR + 1], unit="ms", tz="UTC"
    )


def test_fees_reduce_return_relative_to_the_before_costs_run(candles: pd.DataFrame) -> None:
    result = backtest(candles, signal_on(SIGNAL_BAR))

    # Buy at 104, sell at 109; with fees all equity buys 1/(104 * (1 + fee)) units.
    assert result.before_costs.total_return_fraction == pytest.approx(109 / 104 - 1)
    assert result.after_costs.total_return_fraction == pytest.approx(
        109 * (1 - FEE_RATE) / (104 * (1 + FEE_RATE)) - 1
    )
    assert result.after_costs.total_fees_paid > 0
    assert result.before_costs.total_fees_paid == 0


def test_stop_is_anchored_at_entry_fill_and_fills_at_the_stop_level(
    candles: pd.DataFrame,
) -> None:
    candles.loc[6, "low"] = 70.0

    trade = backtest(candles, signal_on(SIGNAL_BAR), stop_loss_fraction=0.25).trades.iloc[0]

    # Entry fill 104 -> stop level 78; bar 6 opens at 106 and trades down through it.
    # Anchoring on the entry bar's close (104.5) would give 78.375 instead.
    assert trade["exit_price"] == pytest.approx(78.0)
    assert trade["exit_time"] == pd.Timestamp(candles["open_time"].iloc[6], unit="ms", tz="UTC")


def test_take_profit_fills_at_the_target_before_the_time_exit(candles: pd.DataFrame) -> None:
    candles.loc[6, "high"] = 115.0

    trade = backtest(candles, signal_on(SIGNAL_BAR), take_profit_fraction=0.05).trades.iloc[0]

    # Entry fill 104 -> target 109.2; bar 6 opens at 106 and trades up through it,
    # three bars before the time exit at bar 9's open.
    assert trade["exit_price"] == pytest.approx(109.2)
    assert trade["exit_time"] == pd.Timestamp(candles["open_time"].iloc[6], unit="ms", tz="UTC")


def test_bar_touching_both_stop_and_target_resolves_to_the_stop(candles: pd.DataFrame) -> None:
    candles.loc[6, "high"] = 115.0
    candles.loc[6, "low"] = 70.0

    trade = backtest(
        candles, signal_on(SIGNAL_BAR), stop_loss_fraction=0.25, take_profit_fraction=0.05
    ).trades.iloc[0]

    assert trade["exit_price"] == pytest.approx(78.0)


def test_no_entries_yield_a_no_trades_result_and_report(candles: pd.DataFrame) -> None:
    result = backtest(candles, signal_on())

    assert not result.has_trades
    assert result.after_costs.trade_count == 0
    assert result.after_costs.win_rate is None
    assert result.after_costs.profit_factor is None
    assert result.after_costs.total_return_fraction == 0
    report = render_report(
        BacktestRunDescription(
            strategy_name="test",
            strategy_parameters={},
            symbol="BTCUSDT",
            timeframe="4h",
            fee_rate=FEE_RATE,
            slippage_fraction=0.0,
            stop_loss_fraction=None,
        ),
        candles,
        result,
    )
    assert "No trades" in report


def test_equity_fraction_scales_the_position_and_the_return(candles: pd.DataFrame) -> None:
    half_sized = run_backtest(
        candles,
        signal_on(SIGNAL_BAR),
        signal_on(EXIT_SIGNAL_BAR),
        timeframe="4h",
        fee_rate=0.0,
        slippage_fraction=0.0,
        stop_loss_fraction=None,
        take_profit_fraction=None,
        equity_fraction=0.5,
    )

    # Buy at 104, sell at 109 with half the equity: half the trade's return.
    assert half_sized.after_costs.total_return_fraction == pytest.approx((109 / 104 - 1) / 2)
