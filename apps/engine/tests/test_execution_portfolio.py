from collections.abc import Sequence

import numpy as np
import pandas as pd
import pytest

from engine.research.execution import (
    PortfolioLedger,
    PortfolioSymbolInput,
    simulate_portfolio,
    simulate_symbol_trades,
)

FOUR_HOURS = 4 * 60 * 60 * 1000
JANUARY_FIRST_2024 = 1_704_067_200_000
INITIAL_EQUITY = 10_000.0


def time_of(bar: int) -> pd.Timestamp:
    return pd.Timestamp(JANUARY_FIRST_2024 + bar * FOUR_HOURS, unit="ms", tz="UTC")


def candles(
    bars: Sequence[int], opens: Sequence[float], closes: Sequence[float] | None = None
) -> pd.DataFrame:
    """Bars are positions on one shared 4h clock, so symbols can cover different stretches."""
    closes = list(opens) if closes is None else list(closes)
    return pd.DataFrame(
        {
            "open_time": [JANUARY_FIRST_2024 + bar * FOUR_HOURS for bar in bars],
            "open": list(opens),
            "high": [max(pair) + 1.0 for pair in zip(opens, closes, strict=True)],
            "low": [min(pair) - 1.0 for pair in zip(opens, closes, strict=True)],
            "close": closes,
            "volume": [1.0] * len(bars),
        }
    )


def flat_candles(bars: Sequence[int], price: float = 100.0) -> pd.DataFrame:
    return candles(bars, [price] * len(bars))


def symbol(name: str, bar_candles: pd.DataFrame, *signal_bars: int) -> PortfolioSymbolInput:
    signal_times = {JANUARY_FIRST_2024 + bar * FOUR_HOURS for bar in signal_bars}
    signals = bar_candles["open_time"].isin(signal_times).astype(bool)
    return PortfolioSymbolInput(name, bar_candles, signals)


def simulate(
    symbols: Sequence[PortfolioSymbolInput],
    spec_symbol_order: Sequence[str],
    equity_fraction: float,
    max_hold_candles: int = 3,
    fee_rate: float = 0.0,
    slippage_fraction: float = 0.0,
    stop_loss_fraction: float | None = None,
    take_profit_fraction: float | None = None,
) -> PortfolioLedger:
    return simulate_portfolio(
        symbols,
        spec_symbol_order,
        stop_loss_fraction=stop_loss_fraction,
        take_profit_fraction=take_profit_fraction,
        max_hold_candles=max_hold_candles,
        equity_fraction=equity_fraction,
        fee_rate=fee_rate,
        slippage_fraction=slippage_fraction,
        initial_equity=INITIAL_EQUITY,
        timeframe="4h",
    )


def entries(ledger: PortfolioLedger) -> list[tuple[str, pd.Timestamp]]:
    return list(zip(ledger.trades["symbol"], ledger.trades["entry_time"], strict=True))


def random_walk_symbols(symbol_count: int, bar_count: int) -> list[PortfolioSymbolInput]:
    generator = np.random.default_rng(20261108)
    symbols = []
    for index in range(symbol_count):
        closes = 100.0 * np.cumprod(1.0 + generator.normal(0.0, 0.02, bar_count))
        opens = np.concatenate(([100.0], closes[:-1])) * (
            1.0 + generator.normal(0, 0.005, bar_count)
        )
        frame = candles(range(bar_count), opens.tolist(), closes.tolist())
        frame["high"] = np.maximum(opens, closes) * (1.0 + generator.uniform(0, 0.02, bar_count))
        frame["low"] = np.minimum(opens, closes) * (1.0 - generator.uniform(0, 0.02, bar_count))
        signals: pd.Series[bool] = pd.Series(generator.uniform(size=bar_count) < 0.15)
        symbols.append(PortfolioSymbolInput(f"S{index}", frame, signals))
    return symbols


def simulate_random_walk(
    symbols: Sequence[PortfolioSymbolInput], fraction: float
) -> PortfolioLedger:
    return simulate(
        symbols,
        [item.symbol for item in symbols],
        equity_fraction=fraction,
        max_hold_candles=6,
        fee_rate=0.001,
        slippage_fraction=0.0005,
        stop_loss_fraction=0.03,
        take_profit_fraction=0.05,
    )


def test_entry_without_free_cash_is_skipped_and_the_symbol_stays_flat() -> None:
    first = symbol("AAA", flat_candles(range(10)), 1)
    second = symbol("BBB", flat_candles(range(10)), 1, 6)

    ledger = simulate([second, first], ["AAA", "BBB"], equity_fraction=0.6, fee_rate=0.001)

    assert ledger.skipped_entries.to_dict("records") == [
        {
            "symbol": "BBB",
            "signal_time": time_of(1),
            "fill_time": time_of(2),
            "reason": "insufficient_cash",
        }
    ]
    assert entries(ledger) == [("AAA", time_of(2)), ("BBB", time_of(7))]
    # 6000 committed, fee included: 6000 / 1.001 of notional buys units at 100.
    assert ledger.trades["size"].iloc[0] == pytest.approx(6000 / 1.001 / 100)
    cash_after_first_trade = 4000 + 6000 / 1.001 * 0.999
    second_commitment = 0.6 * cash_after_first_trade
    assert ledger.trades["entry_fees"].iloc[1] == pytest.approx(
        second_commitment - second_commitment / 1.001
    )


def rising_after_entry() -> pd.DataFrame:
    return candles(range(10), [100, 100, 100, 140, *[150] * 6])


def test_entry_size_marks_open_positions_at_the_fill_open() -> None:
    rising = symbol("AAA", rising_after_entry(), 1)
    later = symbol("BBB", flat_candles(range(10)), 3)

    ledger = simulate([rising, later], ["AAA", "BBB"], equity_fraction=0.4, max_hold_candles=8)

    # Cash 6000 plus 40 units marked at bar 4's open of 150: equity 12000, 40% of it is 4800.
    assert ledger.trades["size"].tolist() == pytest.approx([40.0, 48.0])
    assert ledger.cash_after_each_fill == pytest.approx((6000.0, 1200.0))


def test_marked_size_beyond_free_cash_skips_the_entry() -> None:
    rising = symbol("AAA", rising_after_entry(), 1)
    later = symbol("BBB", flat_candles(range(10)), 3)

    ledger = simulate([rising, later], ["AAA", "BBB"], equity_fraction=0.5, max_hold_candles=8)

    # Equity 5000 + 50 x 150 = 12500 asks for 6250 while only 5000 is free.
    assert entries(ledger) == [("AAA", time_of(2))]
    assert ledger.skipped_entries["symbol"].tolist() == ["BBB"]


def test_exit_inside_a_bar_cannot_fund_an_entry_at_that_bars_open() -> None:
    stopped_prices = flat_candles(range(10))
    stopped_prices.loc[4, "low"] = 90.0
    stopped = symbol("AAA", stopped_prices, 1)
    later = symbol("BBB", flat_candles(range(10)), 3)

    ledger = simulate(
        [stopped, later],
        ["AAA", "BBB"],
        equity_fraction=0.6,
        max_hold_candles=5,
        stop_loss_fraction=0.05,
    )

    assert ledger.trades["exit_reason"].tolist() == ["stop_loss"]
    assert ledger.skipped_entries["fill_time"].tolist() == [time_of(4)]


def test_exit_at_a_bars_open_funds_an_entry_at_that_same_open() -> None:
    timed_out = symbol("AAA", flat_candles(range(10)), 1)
    later = symbol("BBB", flat_candles(range(10)), 3)

    ledger = simulate([timed_out, later], ["AAA", "BBB"], equity_fraction=0.6, max_hold_candles=2)

    assert entries(ledger) == [("AAA", time_of(2)), ("BBB", time_of(4))]
    assert ledger.trades["exit_time"].iloc[0] == time_of(4)


def test_symbols_with_different_coverage_mark_absent_symbols_at_their_last_close() -> None:
    early = symbol("AAA", candles(range(6), [100.0] * 6, [100.0] * 5 + [120.0]), 1)
    late = symbol("BBB", candles(range(3, 10), [200.0] * 7, [200.0] * 6 + [210.0]), 6)

    ledger = simulate([early, late], ["AAA", "BBB"], equity_fraction=0.4, max_hold_candles=20)

    # At bar 7 AAA has no bar: 40 units marked at its last close 120, equity 10800, 40% = 4320.
    assert ledger.trades["size"].tolist() == pytest.approx([40.0, 4320.0 / 200.0])
    assert ledger.equity_curve.index.tolist() == [time_of(bar) for bar in range(10)]
    assert ledger.equity_curve.tolist() == pytest.approx(
        [10_000.0] * 5 + [10_800.0] * 4 + [1680.0 + 40 * 120.0 + 21.6 * 210.0]
    )
    assert ledger.trades["status"].tolist() == ["Open", "Open"]


def test_full_equity_fraction_holds_one_position_at_a_time_across_symbols() -> None:
    always = [symbol(name, flat_candles(range(10)), *range(10)) for name in ["AAA", "BBB", "CCC"]]

    ledger = simulate(
        always,
        ["AAA", "BBB", "CCC"],
        equity_fraction=1.0,
        max_hold_candles=2,
        fee_rate=0.001,
        slippage_fraction=0.0005,
    )

    # A time exit at the open frees the cash for the next symbol in spec order at that same
    # open; the symbol that just exited is flat but its own next fill is a bar later.
    assert entries(ledger) == [
        ("AAA", time_of(1)),
        ("BBB", time_of(3)),
        ("AAA", time_of(5)),
        ("BBB", time_of(7)),
        ("AAA", time_of(9)),
    ]
    exit_times = ledger.trades["exit_time"].tolist()
    assert exit_times[:4] == [time_of(3), time_of(5), time_of(7), time_of(9)]
    assert min(ledger.cash_after_each_fill) >= 0.0


def test_open_position_at_the_end_is_left_out_of_closed_trade_metrics() -> None:
    prices = candles(range(10), [100.0] * 5 + [110.0] * 5)
    ledger = simulate([symbol("AAA", prices, 1, 6)], ["AAA"], equity_fraction=1.0, fee_rate=0.001)

    closed, still_open = ledger.trades.to_dict("records")
    assert (closed["status"], still_open["status"]) == ("Closed", "Open")
    assert still_open["exit_reason"] == "end_of_data"
    assert pd.isna(still_open["exit_time"])
    metrics = ledger.after_costs
    assert metrics.trade_count == 1
    assert metrics.win_rate == 1.0
    assert metrics.profit_factor == float("inf")
    assert metrics.average_win_fraction == pytest.approx(110 / 100 * 0.999 - 1.001)
    assert metrics.position_open_at_end
    assert metrics.total_fees_paid == pytest.approx(
        closed["entry_fees"] + closed["exit_fees"] + still_open["entry_fees"]
    )


def test_one_symbol_portfolio_trades_exactly_the_symbol_lifecycle() -> None:
    (only,) = random_walk_symbols(symbol_count=1, bar_count=200)

    ledger = simulate_random_walk([only], fraction=1.0)
    lifecycle = simulate_symbol_trades(
        only.candles,
        only.raw_entry_signals,
        stop_loss_fraction=0.03,
        take_profit_fraction=0.05,
        max_hold_candles=6,
        fee_rate=0.001,
        slippage_fraction=0.0005,
    )

    assert len(lifecycle.trades) > 10
    assert entries(ledger) == [
        (only.symbol, time_of(trade.entry_bar)) for trade in lifecycle.trades
    ]
    assert ledger.trades["entry_price"].tolist() == [
        trade.entry_price for trade in lifecycle.trades
    ]
    assert ledger.trades["exit_reason"].tolist() == [
        trade.exit_reason for trade in lifecycle.trades
    ]
    closed = ledger.trades[ledger.trades["status"] == "Closed"]
    closed_lifecycle = [trade for trade in lifecycle.trades if trade.exit_bar is not None]
    assert closed["exit_price"].tolist() == [trade.exit_price for trade in closed_lifecycle]
    assert closed["return_fraction"].tolist() == pytest.approx(
        [trade.return_fraction for trade in closed_lifecycle]
    )
    assert ledger.skipped_entries.empty


def test_rerunning_a_simulation_yields_identical_ledgers() -> None:
    symbols = random_walk_symbols(symbol_count=3, bar_count=150)

    first = simulate_random_walk(symbols, fraction=0.45)
    second = simulate_random_walk(symbols, fraction=0.45)

    pd.testing.assert_frame_equal(first.trades, second.trades)
    pd.testing.assert_frame_equal(first.skipped_entries, second.skipped_entries)
    pd.testing.assert_series_equal(first.equity_curve, second.equity_curve)
    assert first.after_costs == second.after_costs


def test_cash_never_goes_negative_over_many_trades_and_skips() -> None:
    symbols = random_walk_symbols(symbol_count=3, bar_count=300)

    ledger = simulate_random_walk(symbols, fraction=0.45)

    assert len(ledger.trades) > 20
    assert len(ledger.skipped_entries) > 0
    assert min(ledger.cash_after_each_fill) >= 0.0
    assert (ledger.cash_curve >= 0.0).all()
    assert ledger.after_costs.sharpe_ratio is not None
