"""Identity of the candle, funding, open-interest and long/short files a research run read.

Metadata only.

Same fingerprint ⇒ same files (by path, size and modification time). It is a
cheap guard, not a content hash: rewriting a month with identical bytes still
changes the fingerprint, which errs on the side of "data may have changed".
"""

import hashlib
from collections.abc import Iterable
from pathlib import Path
from typing import Final

from engine.marketdata.funding import FUNDING_RESEARCH_AREA
from engine.marketdata.long_short import LONG_SHORT_RESEARCH_AREA
from engine.marketdata.open_interest import OPEN_INTEREST_RESEARCH_AREA
from engine.marketdata.storage import RESEARCH_AREA
from engine.strategyspec.interpreter import (
    BTC_SYMBOL,
    uses_btc_data,
    uses_funding_data,
    uses_long_short_data,
    uses_open_interest_data,
)
from engine.strategyspec.spec import StrategySpec

FINGERPRINT_LENGTH: Final = 16


def dataset_fingerprint(
    data_dir: Path,
    symbols: Iterable[str],
    timeframe: str,
    funding_symbols: Iterable[str] = (),
    open_interest_symbols: Iterable[str] = (),
    long_short_symbols: Iterable[str] = (),
) -> str:
    """Candle months of `symbols` on `timeframe`, plus the funding file of each funding symbol,
    the open-interest file of each open-interest symbol and the long/short file of each
    long/short symbol.

    Without funding, open-interest or long/short symbols the value is the same as before
    those sources existed, so fingerprints recorded for earlier runs stay comparable.
    """
    candle_root = data_dir / RESEARCH_AREA
    # Candle paths are keyed relative to the candle area (as they always were), the other
    # sources' paths relative to data_dir ("funding/BTCUSDT.parquet"); none collide.
    keyed_paths = (
        [
            (path.relative_to(candle_root).as_posix(), path)
            for symbol in set(symbols)
            for path in (candle_root / symbol / timeframe).glob("*.parquet")
        ]
        + [
            (path.relative_to(data_dir).as_posix(), path)
            for symbol in set(funding_symbols)
            if (path := data_dir / FUNDING_RESEARCH_AREA / f"{symbol}.parquet").exists()
        ]
        + [
            (path.relative_to(data_dir).as_posix(), path)
            for symbol in set(open_interest_symbols)
            if (path := data_dir / OPEN_INTEREST_RESEARCH_AREA / f"{symbol}.parquet").exists()
        ]
        + [
            (path.relative_to(data_dir).as_posix(), path)
            for symbol in set(long_short_symbols)
            if (path := data_dir / LONG_SHORT_RESEARCH_AREA / f"{symbol}.parquet").exists()
        ]
    )
    return file_set_fingerprint(keyed_paths)


def file_set_fingerprint(keyed_paths: Iterable[tuple[str, Path]]) -> str:
    """Identity of (key, path) pairs by key, size and modification time; order-independent."""
    entries = sorted(
        (key, stat.st_size, stat.st_mtime_ns) for key, path in keyed_paths for stat in [path.stat()]
    )
    digest = hashlib.sha256()
    for relative_path, size, modified_nanoseconds in entries:
        digest.update(f"{relative_path}\0{size}\0{modified_nanoseconds}\n".encode())
    return digest.hexdigest()[:FINGERPRINT_LENGTH]


def spec_dataset_symbols(spec: StrategySpec) -> list[str]:
    symbols = set(spec.symbols)
    if uses_btc_data(spec):
        symbols.add(BTC_SYMBOL)
    return sorted(symbols)


def validation_dataset_symbols(spec: StrategySpec, universe_symbols: Iterable[str]) -> list[str]:
    """Every symbol the validation suite reads for this spec.

    Wider than spec_dataset_symbols: the suite runs the spec on the whole
    universe (cross-asset check) and reads BTC for the regime split even when
    the spec has no block that reads BTC.
    """
    return sorted({*spec_dataset_symbols(spec), *universe_symbols, BTC_SYMBOL})


def validation_funding_symbols(spec: StrategySpec, universe_symbols: Iterable[str]) -> list[str]:
    """Every symbol whose funding the validation suite reads: none without a funding block,
    otherwise each symbol it backtests (the spec's own and the cross-asset universe)."""
    if not uses_funding_data(spec):
        return []
    return sorted({*spec.symbols, *universe_symbols})


def validation_open_interest_symbols(
    spec: StrategySpec, universe_symbols: Iterable[str]
) -> list[str]:
    """Every symbol whose open interest the validation suite reads, like the funding ones."""
    if not uses_open_interest_data(spec):
        return []
    return sorted({*spec.symbols, *universe_symbols})


def validation_long_short_symbols(spec: StrategySpec, universe_symbols: Iterable[str]) -> list[str]:
    """Every symbol whose long/short ratios the validation suite reads, like the funding ones."""
    if not uses_long_short_data(spec):
        return []
    return sorted({*spec.symbols, *universe_symbols})
