MILLISECONDS_PER_MINUTE = 60_000

TIMEFRAME_MILLISECONDS: dict[str, int] = {
    "1m": MILLISECONDS_PER_MINUTE,
    "1h": 60 * MILLISECONDS_PER_MINUTE,
    "4h": 240 * MILLISECONDS_PER_MINUTE,
}


def timeframe_milliseconds(timeframe: str) -> int:
    if timeframe not in TIMEFRAME_MILLISECONDS:
        raise ValueError(f"unsupported timeframe: {timeframe}")
    return TIMEFRAME_MILLISECONDS[timeframe]
