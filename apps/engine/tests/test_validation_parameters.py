"""Walk-forward windows, parameter perturbation and regime classification."""

from datetime import UTC, date, datetime
from typing import Any

import pandas as pd
import pytest
from pydantic import ValidationError

from engine.research.validation.perturbation import parameter_variants
from engine.research.validation.regime import (
    classify_btc_regime,
    closed_trades_by_regime,
    regime_window_candles,
)
from engine.research.validation.windows import DateRange, walk_forward_windows
from engine.settings import MarketConfig
from engine.strategyspec.spec import StrategySpec

HOUR = 3_600_000


def utc(year: int, month: int, day: int = 1, hour: int = 0) -> datetime:
    return datetime(year, month, day, hour, tzinfo=UTC)


def test_walk_forward_windows_cover_the_train_range_and_keep_a_nine_month_final_window() -> None:
    windows = walk_forward_windows(utc(2017, 8, 17, 4), utc(2024, 11))

    # Starts every 6 months from the data's first month; 2024-02 cannot fit 12
    # months before train_end, so it is cut at 2024-11 and kept (exactly 9 months).
    assert windows[0] == DateRange(utc(2017, 8), utc(2018, 8))
    assert windows[1] == DateRange(utc(2018, 2), utc(2019, 2))
    assert windows[-2] == DateRange(utc(2023, 8), utc(2024, 8))
    assert windows[-1] == DateRange(utc(2024, 2), utc(2024, 11))
    assert len(windows) == 14


def test_walk_forward_final_window_shorter_than_nine_months_is_dropped() -> None:
    windows = walk_forward_windows(utc(2017, 8, 17, 4), utc(2024, 10))

    # The window from 2024-02 would hold only 8 months.
    assert windows[-1] == DateRange(utc(2023, 8), utc(2024, 8))
    assert len(windows) == 13


def test_walk_forward_stops_after_the_first_window_that_reaches_train_end() -> None:
    assert walk_forward_windows(utc(2020, 1), utc(2022, 1)) == [
        DateRange(utc(2020, 1), utc(2021, 1)),
        DateRange(utc(2020, 7), utc(2021, 7)),
        DateRange(utc(2021, 1), utc(2022, 1)),
    ]


def spec_from(entry: list[dict[str, Any]], **overrides: Any) -> StrategySpec:
    return StrategySpec.model_validate(
        {
            "name": "test",
            "symbols": ["BTCUSDT"],
            "timeframe": "4h",
            "entry": {"all": entry},
            "stop_loss_fraction": 0.25,
            "max_hold_candles": 200,
            "equity_fraction": 1.0,
            **overrides,
        }
    )


def test_perturbation_rounds_clamps_and_drops_variants_that_change_nothing() -> None:
    spec = spec_from(
        [
            {
                "block": "price_change",
                "lookback_candles": 1,
                "operator": "<=",
                "threshold_fraction": -0.05,
            },
            {"block": "candle_position", "operator": "<=", "threshold_fraction": 0.9},
        ]
    )

    variants = parameter_variants(spec)

    # lookback 1 rounds back to 1 both ways; stop 0.25 and max hold 200 sit at
    # their upper bounds, so only their downward variants exist; the
    # candle_position 0.9 x1.2 nudge leaves the 0..1 scale and is dropped
    # rather than clamped to the degenerate boundary value 1.0 (a clamped
    # boundary variant once killed a four-gate strategy with a zero-trade
    # artifact); take profit is unset and equity_fraction is never perturbed.
    assert [(variant.name, variant.perturbed_value) for variant in variants] == [
        ("entry.all[0].threshold_fraction x0.8", -0.04),
        ("entry.all[0].threshold_fraction x1.2", -0.06),
        ("entry.all[1].threshold_fraction x0.8", 0.72),
        ("stop_loss_fraction x0.8", 0.2),
        ("max_hold_candles x0.8", 160),
    ]


def test_perturbation_drops_a_zero_relative_change_threshold_and_nudges_the_rest() -> None:
    spec = spec_from(
        [
            {
                "block": "relative_change_vs_btc",
                "lookback_candles": 10,
                "operator": "<=",
                "threshold_fraction": 0.0,
            },
            {
                "block": "average_range_fraction",
                "window_candles": 14,
                "operator": ">=",
                "threshold_fraction": 0.02,
            },
        ]
    )

    # 0 x0.8 and 0 x1.2 are both 0: no-op variants, dropped. 14 x0.8 = 11.2 -> 11.
    assert [(variant.name, variant.perturbed_value) for variant in parameter_variants(spec)] == [
        ("entry.all[0].lookback_candles x0.8", 8),
        ("entry.all[0].lookback_candles x1.2", 12),
        ("entry.all[1].window_candles x0.8", 11),
        ("entry.all[1].window_candles x1.2", 17),
        ("entry.all[1].threshold_fraction x0.8", 0.016),
        ("entry.all[1].threshold_fraction x1.2", 0.024),
        ("stop_loss_fraction x0.8", 0.2),
        ("max_hold_candles x0.8", 160),
    ]


def test_perturbation_nudges_funding_parameters_and_drops_zero_threshold_variants() -> None:
    spec = spec_from(
        [
            {
                "block": "funding_rate_average",
                "settlement_count": 21,
                "operator": ">=",
                "threshold_fraction": 0.0005,
            },
            {"block": "funding_rate_level", "operator": "<=", "threshold_fraction": 0.0},
        ]
    )

    # 21 x0.8 = 16.8 -> 17, 21 x1.2 = 25.2 -> 25; the zero level threshold is a no-op both ways.
    assert [(variant.name, variant.perturbed_value) for variant in parameter_variants(spec)] == [
        ("entry.all[0].settlement_count x0.8", 17),
        ("entry.all[0].settlement_count x1.2", 25),
        ("entry.all[0].threshold_fraction x0.8", 0.0004),
        ("entry.all[0].threshold_fraction x1.2", 0.0006),
        ("stop_loss_fraction x0.8", 0.2),
        ("max_hold_candles x0.8", 160),
    ]


def test_perturbation_drops_an_hour_variant_that_collapses_the_window() -> None:
    spec = spec_from(
        [
            {"block": "hour_of_day", "start_hour": 10, "end_hour": 12},
            {"block": "round_level_distance", "operator": "<=", "threshold_fraction": 0.005},
        ]
    )

    # start 10 x1.2 = 12 and end 12 x0.8 = 9.6 -> 10 would equal the other hour,
    # an always-true window the spec rejects, so both are dropped.
    assert [(variant.name, variant.perturbed_value) for variant in parameter_variants(spec)] == [
        ("entry.all[0].start_hour x0.8", 8),
        ("entry.all[0].end_hour x1.2", 14),
        ("entry.all[1].threshold_fraction x0.8", 0.004),
        ("entry.all[1].threshold_fraction x1.2", 0.006),
        ("stop_loss_fraction x0.8", 0.2),
        ("max_hold_candles x0.8", 160),
    ]


def test_perturbation_drops_a_bars_since_high_variant_whose_threshold_leaves_the_window() -> None:
    spec = spec_from(
        [
            {
                "block": "bars_since_high",
                "window_candles": 20,
                "operator": ">=",
                "threshold_bars": 18,
            }
        ]
    )

    # window 20 x0.8 = 16 and threshold 18 x1.2 = 21.6 -> 22 break threshold < window,
    # so both are dropped rather than raising.
    assert [(variant.name, variant.perturbed_value) for variant in parameter_variants(spec)] == [
        ("entry.all[0].window_candles x1.2", 24),
        ("entry.all[0].threshold_bars x0.8", 14),
        ("stop_loss_fraction x0.8", 0.2),
        ("max_hold_candles x0.8", 160),
    ]


def test_day_of_week_days_are_never_perturbed() -> None:
    spec = spec_from([{"block": "day_of_week", "days": [0, 4]}])

    assert [variant.path for variant in parameter_variants(spec)] == [
        "stop_loss_fraction",
        "max_hold_candles",
    ]


def test_each_variant_changes_exactly_its_own_parameter() -> None:
    spec = spec_from(
        [
            {
                "any": [
                    {"block": "rsi", "period": 14, "operator": "<=", "threshold": 30.0},
                    {"block": "moving_average", "window_candles": 50, "relation": "close_below"},
                ]
            }
        ],
        stop_loss_fraction=0.03,
        take_profit_fraction=0.06,
        max_hold_candles=12,
    )

    variants = {variant.name: variant for variant in parameter_variants(spec)}

    assert set(variants) == {
        f"{path} x{factor}"
        for path in (
            "entry.all[0].any[0].period",
            "entry.all[0].any[0].threshold",
            "entry.all[0].any[1].window_candles",
            "stop_loss_fraction",
            "take_profit_fraction",
            "max_hold_candles",
        )
        for factor in ("0.8", "1.2")
    }
    period_variant = variants["entry.all[0].any[0].period x1.2"]
    expected = spec.model_dump()
    expected["entry"]["all"][0]["any"][0]["period"] = 17
    assert period_variant.spec.model_dump() == expected
    assert isinstance(period_variant.spec.entry.all[0].any[0].period, int)  # type: ignore[union-attr]


def test_regime_window_is_two_hundred_days_of_bars() -> None:
    assert regime_window_candles("4h") == 1200
    assert regime_window_candles("1h") == 4800


def test_btc_regime_is_strictly_above_sma_and_undefined_during_warm_up() -> None:
    btc_candles = pd.DataFrame(
        {"open_time": [i * HOUR for i in range(7)], "close": [1.0, 2.0, 3.0, 2.0, 1.0, 5.0, 3.0]}
    )

    regime = classify_btc_regime(btc_candles, window_candles=3)

    # SMA(3) from bar 2: 2, 2.33, 2, 2.67, 3; bar 6 closes exactly at its SMA.
    assert regime.tolist() == [
        "undefined",
        "undefined",
        "above_sma",
        "below_sma",
        "below_sma",
        "above_sma",
        "below_sma",
    ]
    assert regime.index.tolist() == btc_candles["open_time"].tolist()


def test_trades_take_the_regime_of_their_signal_bar_and_open_trades_are_ignored() -> None:
    regime = pd.Series(
        ["undefined", "above_sma", "below_sma", "above_sma"],
        index=[0, HOUR, 2 * HOUR, 3 * HOUR],
    )
    trades = pd.DataFrame(
        {
            # Entries fill one bar after their signal bar.
            "entry_time": pd.to_datetime(
                [2 * HOUR, 3 * HOUR, 4 * HOUR, 9 * HOUR, 4 * HOUR], unit="ms", utc=True
            ),
            "pnl": [10.0, -6.0, -4.0, 1.0, -100.0],
            "status": ["Closed", "Closed", "Closed", "Closed", "Open"],
        }
    )

    groups = {group.regime: group for group in closed_trades_by_regime(trades, regime, "1h")}

    assert groups["above_sma"].trade_count == 2
    assert groups["above_sma"].profit_factor == pytest.approx(2.5)
    assert groups["below_sma"].trade_count == 1
    assert groups["below_sma"].profit_factor == 0.0
    # The signal bar of the 9h entry is missing from the BTC series.
    assert groups["undefined"].trade_count == 1


def market_config(train_end: date) -> MarketConfig:
    return MarketConfig(
        symbols=["BTCUSDT"],
        aggregated_timeframes=["4h"],
        final_test_cutoff=date(2026, 5, 1),
        train_end=train_end,
    )


def test_train_end_must_be_a_month_start_before_the_final_test_cutoff() -> None:
    assert market_config(date(2024, 11, 1)).train_end == date(2024, 11, 1)
    with pytest.raises(ValidationError, match="first day of a month"):
        market_config(date(2024, 11, 2))
    with pytest.raises(ValidationError, match="strictly before"):
        market_config(date(2026, 5, 1))
