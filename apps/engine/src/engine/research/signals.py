"""Turning raw entry signals into a single-position entry/exit schedule."""

from dataclasses import dataclass

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class SinglePositionSignals:
    entries: "pd.Series[bool]"
    exits: "pd.Series[bool]"


def single_position_signals(entries: "pd.Series[bool]", hold_candles: int) -> SinglePositionSignals:
    """Entry and exit signals for one position at a time with a fixed holding time.

    Walking left to right: an entry signal on bar s while flat is accepted and
    schedules an exit signal on bar s + hold_candles. The position counts as
    open on bars s .. s + hold_candles (inclusive), so entry signals on those
    bars, including the exit bar itself, are dropped and schedule nothing. The
    first bar on which a new entry can be accepted is s + hold_candles + 1.
    An exit that would land past the last bar is not emitted (the position is
    still open at the end of the data).

    The returned entries are the accepted ones only. Passing them, not the raw
    entries, to the backtest matters: a raw entry inside the holding window
    could otherwise reopen a position after a stop-loss exit and be closed by
    the earlier trade's scheduled exit, or coincide with an exit on the same
    bar, which vectorbt resolves by ignoring both.
    """
    if hold_candles < 1:
        raise ValueError("hold_candles must be at least 1")
    raw_entries = entries.to_numpy(dtype=bool)
    accepted_entries = np.zeros(len(raw_entries), dtype=bool)
    exits = np.zeros(len(raw_entries), dtype=bool)
    last_open_bar = -1
    # Only signal bars can change the schedule; walking them alone keeps the null-baseline
    # simulations (thousands of sparse signal columns) cheap.
    for bar in np.flatnonzero(raw_entries).tolist():
        if bar <= last_open_bar:
            continue
        accepted_entries[bar] = True
        exit_bar = bar + hold_candles
        if exit_bar < len(raw_entries):
            exits[exit_bar] = True
        last_open_bar = exit_bar
    return SinglePositionSignals(
        entries=pd.Series(accepted_entries, index=entries.index, dtype=bool),
        exits=pd.Series(exits, index=entries.index, dtype=bool),
    )


def time_based_exits(entries: "pd.Series[bool]", hold_candles: int) -> "pd.Series[bool]":
    """Exit signals under the single-position semantics of `single_position_signals`."""
    return single_position_signals(entries, hold_candles).exits
