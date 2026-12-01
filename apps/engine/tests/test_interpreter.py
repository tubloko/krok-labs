from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from engine.marketdata.funding import FUNDING_RESEARCH_AREA
from engine.marketdata.long_short import write_long_short
from engine.marketdata.open_interest import OPEN_INTEREST_RESEARCH_AREA
from engine.marketdata.storage import month_path, write_month
from engine.research.loader import ResearchDataNotFoundError
from engine.strategyspec.interpreter import (
    BtcCandlesRequiredError,
    entries_from_spec,
    required_entry_data_sources,
    spec_entry_signals,
    uses_btc_data,
)
from engine.strategyspec.spec import StrategySpec
from engine.utc import milliseconds_from_datetime

# Close positions within the bar's range: 0.2, 0.5, 1.0, 0.5.
CANDLES = pd.DataFrame(
    {
        "open_time": [8, 9, 10, 11],
        "open": [5.0] * 4,
        "high": [10.0] * 4,
        "low": [0.0] * 4,
        "close": [2.0, 5.0, 10.0, 5.0],
        "volume": [1.0] * 4,
    }
)


def candle_position(operator: str, threshold: float) -> dict[str, Any]:
    return {"block": "candle_position", "operator": operator, "threshold_fraction": threshold}


def spec_with_entry(*items: dict[str, Any]) -> StrategySpec:
    return StrategySpec.model_validate(
        {
            "name": "test",
            "symbols": ["ETHUSDT"],
            "timeframe": "4h",
            "entry": {"all": list(items)},
            "stop_loss_fraction": 0.03,
            "max_hold_candles": 12,
            "equity_fraction": 1.0,
        }
    )


def test_top_level_conditions_must_all_hold() -> None:
    spec = spec_with_entry(candle_position(">=", 0.5), candle_position("<=", 0.5))

    assert entries_from_spec(spec, CANDLES, None).tolist() == [False, True, False, True]


def test_any_group_holds_when_one_of_its_conditions_holds() -> None:
    spec = spec_with_entry(
        {"any": [candle_position("<=", 0.25), candle_position(">=", 0.75)]},
        candle_position("<=", 0.9),
    )

    # The group is true on bars 0 and 2; bar 2 (position 1.0) fails the AND.
    assert entries_from_spec(spec, CANDLES, None).tolist() == [True, False, False, False]


def test_btc_regime_is_false_where_btc_has_no_bar_instead_of_carrying_the_last_value() -> None:
    spec = spec_with_entry({"block": "btc_regime", "window_candles": 10, "relation": "above"})
    btc_open_times = [*range(10), 11]
    btc_candles = pd.DataFrame(
        {
            "open_time": btc_open_times,
            "open": [100.0] * 11,
            "high": [100.0] * 11,
            "low": [100.0] * 11,
            "close": [100.0] * 9 + [120.0, 130.0],
            "volume": [1.0] * 11,
        }
    )

    # BTC SMA(10) at open_time 9 is 102 (close 120 above), at 11 is 105 (130 above);
    # open_time 8 is still warm-up and open_time 10 has no BTC bar.
    assert entries_from_spec(spec, CANDLES, btc_candles).tolist() == [False, True, False, True]


@pytest.mark.parametrize(
    "condition",
    [
        {"block": "btc_regime", "window_candles": 10, "relation": "above"},
        {
            "block": "relative_change_vs_btc",
            "lookback_candles": 1,
            "operator": ">=",
            "threshold_fraction": 0.0,
        },
    ],
    ids=lambda condition: str(condition["block"]),
)
def test_block_reading_btc_without_btc_candles_is_an_error(condition: dict[str, Any]) -> None:
    spec = spec_with_entry({"any": [candle_position(">=", 0.0), condition]})

    assert uses_btc_data(spec)
    with pytest.raises(BtcCandlesRequiredError):
        entries_from_spec(spec, CANDLES, None)


def test_any_group_with_average_range_fraction() -> None:
    average_range = {
        "block": "average_range_fraction",
        "window_candles": 2,
        "operator": ">=",
        "threshold_fraction": 0.5,
    }
    spec = spec_with_entry({"any": [candle_position("<=", 0.25), average_range]})

    # True ranges: -, 10, 10, 10 -> mean over 2 rows / close: -, -, 10/10 = 1, 10/5 = 2.
    # Bar 0 holds through candle_position alone, bar 1 is average_range warm-up.
    assert not uses_btc_data(spec)
    assert entries_from_spec(spec, CANDLES, None).tolist() == [True, False, True, True]


WARM_UP_DATA_START = datetime(2024, 1, 1, tzinfo=UTC)
FOUR_HOURS = timedelta(hours=4)


def write_research_closes(data_dir: Path, symbol: str, closes: list[float]) -> None:
    """Flat 4h bars (open = high = low = close) from WARM_UP_DATA_START, one file per month."""
    open_times = [WARM_UP_DATA_START + index * FOUR_HOURS for index in range(len(closes))]
    frame = pd.DataFrame(
        {
            "open_time": pd.Series(
                [milliseconds_from_datetime(moment) for moment in open_times], dtype="int64"
            ),
            "open": closes,
            "high": closes,
            "low": closes,
            "close": closes,
            "volume": [1.0] * len(closes),
        }
    )
    months = pd.Series([(moment.year, moment.month) for moment in open_times])
    for (year, month), rows in frame.groupby(months):
        write_month(
            rows.reset_index(drop=True),
            month_path(data_dir, symbol, "4h", year, month, date(2030, 1, 1)),
        )


def test_a_sliced_window_warms_its_indicators_up_on_bars_before_start(tmp_path: Path) -> None:
    # Close 100 for bars 0-299, then 90: the 50-bar price change is -10% on bars 300-349.
    write_research_closes(tmp_path, "ETHUSDT", [100.0] * 300 + [90.0] * 100)
    spec = spec_with_entry(
        {
            "block": "price_change",
            "lookback_candles": 50,
            "operator": "<=",
            "threshold_fraction": -0.05,
        }
    )
    window_start = WARM_UP_DATA_START + 320 * FOUR_HOURS

    window = spec_entry_signals(spec, "ETHUSDT", tmp_path, window_start, None)

    # Bar 320 is the window's first bar; it fires only because bars 270-319 are loaded as
    # warm-up (from bar 0 alone, the change has no value until bar 370, by when it is 0).
    # The warm-up bars 300-319 fire too, but are not part of the window.
    assert window.candles["open_time"].iloc[0] == milliseconds_from_datetime(window_start)
    assert window.raw_entry_signals.tolist() == [True] * 30 + [False] * 50


def test_warm_up_before_the_first_bar_of_data_is_clamped_to_the_data(tmp_path: Path) -> None:
    write_research_closes(tmp_path, "ETHUSDT", [100.0] * 300 + [90.0] * 100)
    spec = spec_with_entry(candle_position(">=", 0.0))

    from_data_start = spec_entry_signals(spec, "ETHUSDT", tmp_path, WARM_UP_DATA_START, None)
    whole_history = spec_entry_signals(spec, "ETHUSDT", tmp_path, None, None)

    pd.testing.assert_frame_equal(from_data_start.candles, whole_history.candles)
    pd.testing.assert_series_equal(
        from_data_start.raw_entry_signals, whole_history.raw_entry_signals
    )


FUNDING_LEVEL = {"block": "funding_rate_level", "operator": ">=", "threshold_fraction": -0.01}
FUNDING_AVERAGE = {
    "block": "funding_rate_average",
    "settlement_count": 3,
    "operator": ">=",
    "threshold_fraction": -0.01,
}


def test_funding_is_required_unless_an_any_group_can_fire_without_it() -> None:
    assert required_entry_data_sources(spec_with_entry(FUNDING_LEVEL)) == {"funding"}
    assert (
        required_entry_data_sources(
            spec_with_entry({"any": [FUNDING_LEVEL, candle_position(">=", 0.0)]})
        )
        == frozenset()
    )
    assert required_entry_data_sources(
        spec_with_entry(
            {"any": [FUNDING_LEVEL, FUNDING_AVERAGE]},
            {"block": "btc_regime", "window_candles": 10, "relation": "above"},
        )
    ) == {"funding", "btc_candles"}


def test_bars_before_the_first_funding_settlement_have_no_data_for_the_entry(
    tmp_path: Path,
) -> None:
    write_research_closes(tmp_path, "ETHUSDT", [100.0] * 10)
    # Settled at the close of bar 5 (the open of bar 6): bars 5 onward can read it.
    first_settlement = milliseconds_from_datetime(WARM_UP_DATA_START + 6 * FOUR_HOURS)
    funding_file = tmp_path / FUNDING_RESEARCH_AREA / "ETHUSDT.parquet"
    funding_file.parent.mkdir(parents=True)
    pd.DataFrame(
        {"funding_time": pd.Series([first_settlement], dtype="int64"), "funding_rate": [0.0001]}
    ).to_parquet(funding_file)

    signals = spec_entry_signals(spec_with_entry(FUNDING_LEVEL), "ETHUSDT", tmp_path, None, None)

    assert signals.data_ready.tolist() == [False] * 5 + [True] * 5
    assert signals.raw_entry_signals.tolist() == [False] * 5 + [True] * 5


OPEN_INTEREST_CHANGE = {
    "block": "open_interest_change",
    "lookback_candles": 1,
    "operator": ">=",
    "threshold_fraction": -0.9,
}


def test_open_interest_is_required_like_funding_and_an_any_group_of_both_needs_neither() -> None:
    assert required_entry_data_sources(spec_with_entry(OPEN_INTEREST_CHANGE, FUNDING_LEVEL)) == {
        "open_interest",
        "funding",
    }
    assert (
        required_entry_data_sources(spec_with_entry({"any": [OPEN_INTEREST_CHANGE, FUNDING_LEVEL]}))
        == frozenset()
    )


def bar_close_milliseconds(bar: int) -> int:
    return milliseconds_from_datetime(WARM_UP_DATA_START + (bar + 1) * FOUR_HOURS)


def test_data_ready_needs_every_required_source_and_open_interest_starts_at_its_first_row(
    tmp_path: Path,
) -> None:
    write_research_closes(tmp_path, "ETHUSDT", [100.0] * 10)
    funding_file = tmp_path / FUNDING_RESEARCH_AREA / "ETHUSDT.parquet"
    funding_file.parent.mkdir(parents=True)
    pd.DataFrame(
        {"funding_time": pd.Series([bar_close_milliseconds(2)], dtype="int64"), "funding_rate": 0.0}
    ).to_parquet(funding_file)
    # One row published at each close from bar 5 on (stamped five minutes before it).
    open_interest_file = tmp_path / OPEN_INTEREST_RESEARCH_AREA / "ETHUSDT.parquet"
    open_interest_file.parent.mkdir(parents=True)
    pd.DataFrame(
        {
            "open_interest_time": pd.Series(
                [bar_close_milliseconds(bar) - 300_000 for bar in range(5, 10)], dtype="int64"
            ),
            "sum_open_interest": 100.0,
            "sum_open_interest_value": 10_000.0,
        }
    ).to_parquet(open_interest_file)
    spec = spec_with_entry(OPEN_INTEREST_CHANGE, FUNDING_LEVEL)

    signals = spec_entry_signals(spec, "ETHUSDT", tmp_path, None, None)

    # Funding alone would be ready from bar 2; open interest holds it back to bar 5, and the
    # one-bar change has its first value one bar later.
    assert signals.data_ready.tolist() == [False] * 5 + [True] * 5
    assert signals.raw_entry_signals.tolist() == [False] * 6 + [True] * 4


def test_a_spec_reading_open_interest_without_its_file_cannot_be_evaluated(
    tmp_path: Path,
) -> None:
    write_research_closes(tmp_path, "ETHUSDT", [100.0] * 10)

    with pytest.raises(ResearchDataNotFoundError, match="open interest"):
        spec_entry_signals(spec_with_entry(OPEN_INTEREST_CHANGE), "ETHUSDT", tmp_path, None, None)


TOP_TRADER_LEVEL = {"block": "top_trader_ratio_level", "operator": ">=", "threshold_ratio": 1.5}
TOP_TRADER_CHANGE = {
    "block": "top_trader_ratio_change",
    "lookback_candles": 1,
    "operator": ">=",
    "threshold_fraction": 0.0,
}


def test_long_short_is_required_like_open_interest_and_an_any_group_with_another_needs_none() -> (
    None
):
    assert required_entry_data_sources(
        spec_with_entry(TOP_TRADER_LEVEL, TOP_TRADER_CHANGE, OPEN_INTEREST_CHANGE)
    ) == {"long_short", "open_interest"}
    assert (
        required_entry_data_sources(spec_with_entry({"any": [TOP_TRADER_CHANGE, FUNDING_LEVEL]}))
        == frozenset()
    )
    assert required_entry_data_sources(
        spec_with_entry({"any": [TOP_TRADER_LEVEL, TOP_TRADER_CHANGE]})
    ) == {"long_short"}


def test_data_ready_starts_at_the_first_published_long_short_row(tmp_path: Path) -> None:
    write_research_closes(tmp_path, "ETHUSDT", [100.0] * 10)
    # One row published at each close from bar 4 on, the ratio rising 1.4, 1.5, ... 1.9.
    times = [bar_close_milliseconds(bar) - 300_000 for bar in range(4, 10)]
    write_long_short(
        pd.DataFrame(
            {
                "long_short_time": pd.Series(times, dtype="int64"),
                "top_trader_position_ratio": [1.4, 1.5, 1.6, 1.7, 1.8, 1.9],
                "account_ratio": 2.0,
                "taker_volume_ratio": 1.0,
            }
        ),
        tmp_path,
        "ETHUSDT",
        date(2030, 1, 1),
    )

    level = spec_entry_signals(spec_with_entry(TOP_TRADER_LEVEL), "ETHUSDT", tmp_path, None, None)
    rising = spec_entry_signals(spec_with_entry(TOP_TRADER_CHANGE), "ETHUSDT", tmp_path, None, None)

    assert level.data_ready.tolist() == [False] * 4 + [True] * 6
    # 1.4 at bar 4 is below the 1.5 threshold; from bar 5 on it is at or above it.
    assert level.raw_entry_signals.tolist() == [False] * 5 + [True] * 5
    assert rising.data_ready.tolist() == [False] * 4 + [True] * 6
    assert rising.raw_entry_signals.tolist() == [False] * 5 + [True] * 5


def test_a_spec_reading_long_short_without_its_file_cannot_be_evaluated(tmp_path: Path) -> None:
    write_research_closes(tmp_path, "ETHUSDT", [100.0] * 10)

    with pytest.raises(ResearchDataNotFoundError, match="long/short"):
        spec_entry_signals(spec_with_entry(TOP_TRADER_LEVEL), "ETHUSDT", tmp_path, None, None)
