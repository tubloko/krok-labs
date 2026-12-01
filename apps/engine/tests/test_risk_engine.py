"""Risk engine (domain rule 7): every rule's allow side, deny side and boundary.

Each test starts from a buy (or a closing sell) that passes every rule and changes the one
input the rule under test reads, so the verdict names that rule alone. Numbers are hand
set: BTC at 50000, a 0.0004 BTC order = 20 USDT notional, equity 200, free cash 150.

Mutation testing (make risk-mutmut) must kill every mutant of engine.risk. The only lines
excluded with "# pragma: no mutate" are the two sum(..., Decimal(0)) calls in
check_long_only and check_total_exposure, whose one surviving mutant (dropping the
Decimal(0) start) is provably equivalent: sum() then starts from the int 0, and 0 + d == d
for every Decimal d, exactly, with the same str() ("0" for an empty sum). The pragma sits
on the call's own line only, so the start value's other mutants (Decimal(1), Decimal(None))
stay in the run and are killed by the exact-boundary tests.
"""

import ast
import uuid
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import pytest
from pydantic import ValidationError

import engine.risk
from engine.risk.engine import (
    AccountState,
    Allowed,
    Denied,
    OpenPosition,
    OrderRequest,
    RiskVerdict,
    Side,
    evaluate_order,
)
from engine.risk.limits import RiskLimits, load_risk_limits

COMMITTED_RISK_CONFIG = Path(__file__).resolve().parents[1] / "config" / "risk.toml"

STRATEGY = uuid.UUID("00000000-0000-0000-0000-00000000000a")
OTHER_STRATEGY = uuid.UUID("00000000-0000-0000-0000-00000000000b")
NOW = datetime(2026, 11, 8, 12, 0, tzinfo=UTC)

LIVE_LIMITS = RiskLimits(live_trading_enabled=True)
OTHER_STRATEGY_ETH = OpenPosition(OTHER_STRATEGY, "ETHUSDT", Decimal("0.02"), Decimal("50"))
STRATEGY_BTC = OpenPosition(STRATEGY, "BTCUSDT", Decimal("0.0004"), Decimal("20"))

ACCOUNT = AccountState(
    free_cash=Decimal("150"),
    equity=Decimal("200"),
    peak_equity=Decimal("200"),
    realized_pnl_today=Decimal("0"),
    entries_today=0,
    open_positions=(OTHER_STRATEGY_ETH,),
    seen_idempotency_keys=frozenset({"signal-earlier"}),
)
BUY = OrderRequest(
    strategy_id=STRATEGY,
    symbol="BTCUSDT",
    side="buy",
    quantity=Decimal("0.0004"),
    reference_price=Decimal("50000"),
    last_closed_candle_close=Decimal("50000"),
    signal_expires_at=NOW + timedelta(hours=1),
    now=NOW,
    idempotency_key="signal-now",
    equity_fraction=Decimal("0.25"),
    strategy_live_enabled=True,
    symbol_in_spec=True,
    exchange_minimum_notional=Decimal("5"),
    exchange_quantity_step=Decimal("0.00001"),
)
ACCOUNT_HOLDING_BTC = replace(ACCOUNT, open_positions=(OTHER_STRATEGY_ETH, STRATEGY_BTC))
SELL = replace(BUY, side="sell", signal_expires_at=None, idempotency_key="exit-now")


def replace_limits(**changes: object) -> RiskLimits:
    """LIVE_LIMITS with some fields changed; decimal strings become Decimal."""
    values = {
        name: Decimal(value) if isinstance(value, str) else value for name, value in changes.items()
    }
    return LIVE_LIMITS.model_copy(update=values)


def evaluate_buy(
    request: OrderRequest = BUY,
    *,
    account: AccountState = ACCOUNT,
    limits: RiskLimits = LIVE_LIMITS,
) -> RiskVerdict:
    return evaluate_order(account, request, limits)


def evaluate_sell(
    request: OrderRequest = SELL,
    *,
    account: AccountState = ACCOUNT_HOLDING_BTC,
    limits: RiskLimits = LIVE_LIMITS,
) -> RiskVerdict:
    return evaluate_order(account, request, limits)


def test_baseline_buy_and_closing_sell_pass_every_rule() -> None:
    assert evaluate_buy() == Allowed()
    assert evaluate_sell() == Allowed()


def test_first_denial_wins_in_rule_order() -> None:
    expired_duplicate = replace(BUY, idempotency_key="signal-earlier", signal_expires_at=NOW)
    assert evaluate_buy(expired_duplicate) == Denied(
        "signal_fresh",
        "signal expired at 2026-11-08T12:00:00+00:00 (now 2026-11-08T12:00:00+00:00)",
    )
    assert evaluate_buy(expired_duplicate, limits=RiskLimits()) == Denied(
        "kill_switch", "live trading is disabled (risk.toml live_trading_enabled)"
    )


def test_kill_switch_denies_buys_by_default_and_allows_them_when_enabled() -> None:
    assert evaluate_buy(limits=RiskLimits()) == Denied(
        "kill_switch", "live trading is disabled (risk.toml live_trading_enabled)"
    )
    assert evaluate_buy(limits=RiskLimits(live_trading_enabled=True)) == Allowed()


def test_strategy_enabled() -> None:
    assert evaluate_buy(replace(BUY, strategy_live_enabled=False)) == Denied(
        "strategy_enabled", f"strategy {STRATEGY} is not enabled for live"
    )


def test_symbol_in_spec_applies_to_both_sides() -> None:
    reason = f"BTCUSDT is not a symbol of strategy {STRATEGY}'s spec"
    assert evaluate_buy(replace(BUY, symbol_in_spec=False)) == Denied("symbol_in_spec", reason)
    assert evaluate_sell(replace(SELL, symbol_in_spec=False)) == Denied("symbol_in_spec", reason)


def test_long_only_sell_needs_an_open_position_of_the_same_strategy_and_symbol() -> None:
    reason = f"sell of BTCUSDT with no open position of strategy {STRATEGY}; spot is long-only"
    other_strategy_btc = replace(STRATEGY_BTC, strategy_id=OTHER_STRATEGY)
    strategy_eth = replace(STRATEGY_BTC, symbol="ETHUSDT")
    for open_positions in [(), (other_strategy_btc,), (strategy_eth,)]:
        account = replace(ACCOUNT, open_positions=open_positions)
        assert evaluate_sell(account=account) == Denied("long_only", reason)


def test_long_only_sell_quantity_may_reach_but_not_exceed_the_held_quantity() -> None:
    assert evaluate_sell(replace(SELL, quantity=Decimal("0.0004"))) == Allowed()
    assert evaluate_sell(replace(SELL, quantity=Decimal("0.0002"))) == Allowed()
    assert evaluate_sell(replace(SELL, quantity=Decimal("0.00041"))) == Denied(
        "long_only", "sell quantity 0.00041 exceeds the held 0.0004 BTCUSDT"
    )


def test_long_only_denies_an_unknown_side() -> None:
    short = replace(BUY, side=cast(Side, "short"))
    assert evaluate_buy(short) == Denied("long_only", "unknown order side 'short'")


def test_single_position_per_strategy_and_symbol() -> None:
    assert evaluate_buy(account=ACCOUNT_HOLDING_BTC) == Denied(
        "single_position", f"strategy {STRATEGY} already holds an open BTCUSDT position"
    )
    other_strategy_btc = replace(STRATEGY_BTC, strategy_id=OTHER_STRATEGY)
    strategy_eth = replace(STRATEGY_BTC, symbol="ETHUSDT")
    for held in [other_strategy_btc, strategy_eth]:
        assert evaluate_buy(account=replace(ACCOUNT, open_positions=(held,))) == Allowed()


@pytest.mark.parametrize("evaluate", [evaluate_buy, evaluate_sell])
def test_quantity_must_be_positive(evaluate: Callable[..., RiskVerdict]) -> None:
    for quantity in ["0", "-0.0004"]:
        request = replace(SELL if evaluate is evaluate_sell else BUY, quantity=Decimal(quantity))
        assert evaluate(request) == Denied("quantity_valid", f"quantity {quantity} is not positive")


def test_quantity_step_must_be_positive() -> None:
    for step in ["0", "-0.00001"]:
        request = replace(BUY, exchange_quantity_step=Decimal(step))
        assert evaluate_buy(request) == Denied(
            "quantity_valid", f"exchange quantity step {step} is not positive"
        )


@pytest.mark.parametrize("evaluate", [evaluate_buy, evaluate_sell])
def test_notional_must_reach_the_exchange_minimum(evaluate: Callable[..., RiskVerdict]) -> None:
    base = SELL if evaluate is evaluate_sell else BUY
    assert evaluate(replace(base, quantity=Decimal("0.0001"))) == Allowed()
    assert evaluate(replace(base, quantity=Decimal("0.00009"))) == Denied(
        "quantity_valid", "notional 4.50000 is below the exchange minimum 5"
    )


@pytest.mark.parametrize("evaluate", [evaluate_buy, evaluate_sell])
def test_quantity_must_be_a_multiple_of_the_exchange_step(
    evaluate: Callable[..., RiskVerdict],
) -> None:
    base = SELL if evaluate is evaluate_sell else BUY
    assert evaluate(replace(base, quantity=Decimal("0.00039"))) == Allowed()
    assert evaluate(replace(base, quantity=Decimal("0.000395"))) == Denied(
        "quantity_valid", "quantity 0.000395 is not a multiple of the exchange step 0.00001"
    )


def test_order_notional_is_capped_by_equity_fraction_of_equity() -> None:
    at_fraction = replace(BUY, equity_fraction=Decimal("0.1"))
    assert evaluate_buy(at_fraction) == Allowed()
    assert evaluate_buy(replace(at_fraction, quantity=Decimal("0.00041"))) == Denied(
        "order_notional", "notional 20.50000 exceeds equity_fraction 0.1 x equity 200 = 20.0"
    )


def test_order_notional_is_capped_by_max_order_notional() -> None:
    whole_equity = replace(BUY, equity_fraction=Decimal("1"))
    assert evaluate_buy(replace(whole_equity, quantity=Decimal("0.001"))) == Allowed()
    assert evaluate_buy(replace(whole_equity, quantity=Decimal("0.00101"))) == Denied(
        "order_notional", "notional 50.50000 exceeds max_order_notional_usdt 50"
    )


def test_total_exposure_counts_every_open_position_plus_the_order() -> None:
    account = replace(
        ACCOUNT,
        open_positions=(
            OTHER_STRATEGY_ETH,
            OpenPosition(STRATEGY, "SOLUSDT", Decimal("1"), Decimal("130")),
        ),
    )
    assert evaluate_buy(account=account) == Allowed()
    over = replace(
        account,
        open_positions=(
            OTHER_STRATEGY_ETH,
            OpenPosition(STRATEGY, "SOLUSDT", Decimal("1"), Decimal("130.01")),
        ),
    )
    assert evaluate_buy(account=over) == Denied(
        "total_exposure",
        "exposure after fill 200.0100 (open 180.01 + order 20.0000) exceeds"
        " max_total_exposure_fraction 1.0 x equity 200 = 200.0",
    )


def test_total_exposure_fraction_scales_the_cap() -> None:
    assert evaluate_buy(limits=replace_limits(max_total_exposure_fraction="0.35")) == Allowed()
    assert evaluate_buy(limits=replace_limits(max_total_exposure_fraction="0.34")) == Denied(
        "total_exposure",
        "exposure after fill 70.0000 (open 50 + order 20.0000) exceeds"
        " max_total_exposure_fraction 0.34 x equity 200 = 68.00",
    )


@pytest.mark.parametrize("evaluate", [evaluate_buy, evaluate_sell])
def test_price_sanity_band_is_inclusive_on_both_sides(evaluate: Callable[..., RiskVerdict]) -> None:
    base = replace(SELL if evaluate is evaluate_sell else BUY, equity_fraction=Decimal("1"))
    for reference_price in ["52500", "47500"]:
        assert evaluate(replace(base, reference_price=Decimal(reference_price))) == Allowed()
    for reference_price in ["52500.05", "47499.95"]:
        beyond = replace(base, reference_price=Decimal(reference_price))
        verdict = evaluate(beyond)
        assert isinstance(verdict, Denied)
        assert verdict.rule == "price_sanity"
    above = replace(base, last_closed_candle_close=Decimal("40000"))
    assert evaluate(above) == Denied(
        "price_sanity",
        "reference price 50000 deviates 0.25 from the last closed candle close 40000,"
        " beyond the band 0.05",
    )
    below = replace(base, last_closed_candle_close=Decimal("62500"))
    assert evaluate(below) == Denied(
        "price_sanity",
        "reference price 50000 deviates 0.2 from the last closed candle close 62500,"
        " beyond the band 0.05",
    )


def test_price_sanity_band_follows_the_configured_fraction() -> None:
    wide_band = replace_limits(price_sanity_band_fraction="0.25")
    at_wide_band = replace(BUY, last_closed_candle_close=Decimal("40000"))
    assert evaluate_buy(at_wide_band, limits=wide_band) == Allowed()
    assert isinstance(evaluate_buy(at_wide_band), Denied)


def test_price_sanity_denies_a_last_close_that_is_not_positive() -> None:
    for last_close in ["0", "-1"]:
        request = replace(BUY, last_closed_candle_close=Decimal(last_close))
        assert evaluate_buy(request) == Denied(
            "price_sanity", f"last closed candle close {last_close} is not positive"
        )


def test_price_sanity_accepts_prices_below_one() -> None:
    sub_unit_coin = replace(
        BUY,
        symbol="ZILUSDT",
        quantity=Decimal("40"),
        reference_price=Decimal("0.5"),
        last_closed_candle_close=Decimal("0.5"),
    )
    assert evaluate_buy(sub_unit_coin) == Allowed()


def test_daily_loss_limit_reached_exactly_denies_entries() -> None:
    assert evaluate_buy(account=replace(ACCOUNT, realized_pnl_today=Decimal("-19.99"))) == (
        Allowed()
    )
    assert evaluate_buy(account=replace(ACCOUNT, realized_pnl_today=Decimal("-20"))) == Denied(
        "daily_loss", "realized PnL today -20 has reached the daily loss limit -20"
    )
    assert evaluate_buy(account=replace(ACCOUNT, realized_pnl_today=Decimal("25"))) == Allowed()


def test_entries_per_day_allows_up_to_the_maximum() -> None:
    assert evaluate_buy(account=replace(ACCOUNT, entries_today=9)) == Allowed()
    assert evaluate_buy(account=replace(ACCOUNT, entries_today=10)) == Denied(
        "entries_per_day", "10 entries today reached max_entries_per_day 10"
    )


def test_signal_fresh_until_but_not_at_its_expiry() -> None:
    just_fresh = replace(BUY, signal_expires_at=NOW + timedelta(microseconds=1))
    assert evaluate_buy(just_fresh) == Allowed()
    assert evaluate_buy(replace(BUY, signal_expires_at=NOW - timedelta(minutes=1))) == Denied(
        "signal_fresh",
        "signal expired at 2026-11-08T11:59:00+00:00 (now 2026-11-08T12:00:00+00:00)",
    )


def test_signal_fresh_needs_an_expiry_for_a_buy() -> None:
    assert evaluate_buy(replace(BUY, signal_expires_at=None)) == Denied(
        "signal_fresh", "a buy needs the expiry of the signal it executes"
    )


def test_signal_fresh_needs_timezone_aware_utc_moments() -> None:
    naive_now = NOW.replace(tzinfo=None)
    naive_expiry = (NOW + timedelta(hours=1)).replace(tzinfo=None)
    kyiv_expiry = (NOW + timedelta(hours=1)).astimezone(timezone(timedelta(hours=2)))
    for now, expires_at in [
        (naive_now, BUY.signal_expires_at),
        (NOW, naive_expiry),
        (NOW, kyiv_expiry),
    ]:
        assert expires_at is not None
        request = replace(BUY, now=now, signal_expires_at=expires_at)
        assert evaluate_buy(request) == Denied(
            "signal_fresh",
            f"now {now!r} and signal expiry {expires_at!r} must be timezone-aware UTC",
        )


def test_idempotency_key_must_be_unused() -> None:
    assert evaluate_buy(replace(BUY, idempotency_key="signal-earlier")) == Denied(
        "idempotency", "idempotency key 'signal-earlier' was already used"
    )


def test_sufficient_balance_covers_notional_plus_fee_buffer() -> None:
    assert evaluate_buy(account=replace(ACCOUNT, free_cash=Decimal("20.04"))) == Allowed()
    assert evaluate_buy(account=replace(ACCOUNT, free_cash=Decimal("20.03999"))) == Denied(
        "sufficient_balance",
        "order needs 20.0400000 (notional 20.0000 x (1 + 0.002)) but free cash is 20.03999",
    )


def test_drawdown_kill_is_enabled_by_default() -> None:
    deep_drawdown = replace(ACCOUNT, equity=Decimal("100"), peak_equity=Decimal("1000"))
    assert evaluate_buy(account=deep_drawdown) == Denied(
        "drawdown_kill", "equity 100 is below peak equity 1000 x (1 - 0.35) = 650.00"
    )


def test_drawdown_kill_can_be_disabled_deliberately() -> None:
    deep_drawdown = replace(ACCOUNT, equity=Decimal("100"), peak_equity=Decimal("1000"))
    limits = replace_limits(account_drawdown_kill_fraction=None)
    assert evaluate_buy(account=deep_drawdown, limits=limits) == Allowed()


def test_drawdown_kill_denies_entries_below_the_floor_when_configured() -> None:
    limits = replace_limits(account_drawdown_kill_fraction="0.35")
    at_floor = replace(ACCOUNT, equity=Decimal("130"))
    assert evaluate_buy(account=at_floor, limits=limits) == Allowed()
    below_floor = replace(ACCOUNT, equity=Decimal("129.99"))
    assert evaluate_buy(account=below_floor, limits=limits) == Denied(
        "drawdown_kill", "equity 129.99 is below peak equity 200 x (1 - 0.35) = 130.00"
    )


@pytest.mark.parametrize(
    ("rule", "account", "request_changes", "limits"),
    [
        ("kill_switch", ACCOUNT_HOLDING_BTC, {}, RiskLimits()),
        ("strategy_enabled", ACCOUNT_HOLDING_BTC, {"strategy_live_enabled": False}, LIVE_LIMITS),
        ("single_position", ACCOUNT_HOLDING_BTC, {}, LIVE_LIMITS),
        (
            "order_notional",
            replace(ACCOUNT_HOLDING_BTC, equity=Decimal("10")),
            {"equity_fraction": Decimal("0.01")},
            replace_limits(max_order_notional_usdt="10", max_total_exposure_fraction="1"),
        ),
        (
            "total_exposure",
            ACCOUNT_HOLDING_BTC,
            {},
            replace_limits(max_total_exposure_fraction="0.01"),
        ),
        (
            "daily_loss",
            replace(ACCOUNT_HOLDING_BTC, realized_pnl_today=Decimal("-50")),
            {},
            LIVE_LIMITS,
        ),
        ("entries_per_day", replace(ACCOUNT_HOLDING_BTC, entries_today=10), {}, LIVE_LIMITS),
        ("signal_fresh", ACCOUNT_HOLDING_BTC, {"signal_expires_at": None}, LIVE_LIMITS),
        (
            "signal_fresh",
            ACCOUNT_HOLDING_BTC,
            {"signal_expires_at": NOW, "now": NOW.replace(tzinfo=None)},
            LIVE_LIMITS,
        ),
        ("idempotency", ACCOUNT_HOLDING_BTC, {"idempotency_key": "signal-earlier"}, LIVE_LIMITS),
        (
            "sufficient_balance",
            replace(ACCOUNT_HOLDING_BTC, free_cash=Decimal("0")),
            {},
            LIVE_LIMITS,
        ),
        (
            "drawdown_kill",
            replace(ACCOUNT_HOLDING_BTC, equity=Decimal("100"), peak_equity=Decimal("1000")),
            {},
            replace_limits(account_drawdown_kill_fraction="0.1"),
        ),
    ],
)
def test_closing_sell_bypasses_entry_only_rule(
    rule: str, account: AccountState, request_changes: dict[str, Any], limits: RiskLimits
) -> None:
    sell = replace(SELL, **request_changes)
    assert evaluate_order(account, sell, limits) == Allowed()
    buy = replace(BUY, **request_changes)
    entry_account = replace(account, open_positions=(OTHER_STRATEGY_ETH,))
    if rule == "single_position":
        entry_account = account
    verdict = evaluate_order(entry_account, buy, limits)
    assert isinstance(verdict, Denied)
    assert verdict.rule == rule


def test_closing_sell_bypasses_every_entry_only_rule_at_once() -> None:
    incident = replace(
        ACCOUNT_HOLDING_BTC,
        free_cash=Decimal("0"),
        equity=Decimal("10"),
        peak_equity=Decimal("1000"),
        realized_pnl_today=Decimal("-500"),
        entries_today=99,
        seen_idempotency_keys=frozenset({"exit-now"}),
    )
    limits = replace_limits(
        live_trading_enabled=False,
        max_order_notional_usdt="1",
        max_total_exposure_fraction="0.01",
        account_drawdown_kill_fraction="0.01",
    )
    exit_under_incident = replace(
        SELL,
        strategy_live_enabled=False,
        equity_fraction=Decimal("0"),
        signal_expires_at=NOW - timedelta(days=1),
    )
    assert evaluate_order(incident, exit_under_incident, limits) == Allowed()


def test_committed_risk_config_ships_with_the_safe_defaults() -> None:
    limits = load_risk_limits(COMMITTED_RISK_CONFIG)
    assert limits == RiskLimits()
    assert limits.live_trading_enabled is False
    assert limits.account_drawdown_kill_fraction == Decimal("0.35")
    assert limits.max_order_notional_usdt == Decimal("50")
    assert limits.max_total_exposure_fraction == Decimal("1.0")
    assert limits.price_sanity_band_fraction == Decimal("0.05")
    assert limits.daily_loss_limit_usdt == Decimal("20")
    assert limits.max_entries_per_day == 10
    assert limits.fee_buffer_fraction == Decimal("0.002")


def test_empty_risk_config_keeps_live_off_and_the_drawdown_switch_on(tmp_path: Path) -> None:
    config = tmp_path / "risk.toml"
    config.write_text("")
    limits = load_risk_limits(config)
    assert limits == RiskLimits()
    assert limits.live_trading_enabled is False
    assert limits.account_drawdown_kill_fraction == Decimal("0.35")


def test_risk_config_reads_toml_floats_as_exact_decimals(tmp_path: Path) -> None:
    config = tmp_path / "risk.toml"
    config.write_text(
        "live_trading_enabled = true\n"
        "price_sanity_band_fraction = 0.1\n"
        "account_drawdown_kill_fraction = 0.35\n"
    )
    limits = load_risk_limits(config)
    assert limits.live_trading_enabled is True
    assert str(limits.price_sanity_band_fraction) == "0.1"
    assert limits.account_drawdown_kill_fraction == Decimal("0.35")


def test_risk_limits_refuse_floats() -> None:
    with pytest.raises(ValidationError, match="risk limits must be exact decimals, got the float"):
        RiskLimits.model_validate({"fee_buffer_fraction": 0.002})


@pytest.mark.parametrize(
    ("field", "valid", "invalid"),
    [
        ("max_order_notional_usdt", "0.01", "0"),
        ("max_order_notional_usdt", "0.01", "-50"),
        ("max_total_exposure_fraction", "1", "1.0001"),
        ("max_total_exposure_fraction", "0.01", "0"),
        ("price_sanity_band_fraction", "0.99", "1"),
        ("price_sanity_band_fraction", "0.01", "0"),
        ("daily_loss_limit_usdt", "0.01", "0"),
        ("daily_loss_limit_usdt", "0.01", "-20"),
        ("fee_buffer_fraction", "0", "-0.001"),
        ("fee_buffer_fraction", "0.99", "1"),
        ("account_drawdown_kill_fraction", "0.01", "0"),
        ("account_drawdown_kill_fraction", "0.99", "1"),
    ],
)
def test_risk_limits_reject_out_of_range_decimals(field: str, valid: str, invalid: str) -> None:
    assert getattr(RiskLimits.model_validate({field: Decimal(valid)}), field) == Decimal(valid)
    with pytest.raises(ValidationError):
        RiskLimits.model_validate({field: Decimal(invalid)})


def test_max_entries_per_day_must_be_at_least_one() -> None:
    assert RiskLimits(max_entries_per_day=1).max_entries_per_day == 1
    with pytest.raises(ValidationError):
        RiskLimits(max_entries_per_day=0)


def test_negative_limit_in_a_risk_config_file_is_rejected(tmp_path: Path) -> None:
    config = tmp_path / "risk.toml"
    config.write_text("daily_loss_limit_usdt = -20\n")
    with pytest.raises(ValidationError, match="daily_loss_limit_usdt"):
        load_risk_limits(config)


@pytest.mark.parametrize("value", ['"true"', "1"])
def test_kill_switch_accepts_only_a_real_boolean(tmp_path: Path, value: str) -> None:
    config = tmp_path / "risk.toml"
    config.write_text(f"live_trading_enabled = {value}\n")
    with pytest.raises(ValidationError, match="live_trading_enabled"):
        load_risk_limits(config)


def test_misspelled_limit_is_rejected(tmp_path: Path) -> None:
    config = tmp_path / "risk.toml"
    config.write_text("max_order_notional_usd = 1000\n")
    with pytest.raises(ValidationError, match="max_order_notional_usd"):
        load_risk_limits(config)


def test_risk_limits_are_immutable() -> None:
    limits = RiskLimits()
    with pytest.raises(ValidationError):
        limits.live_trading_enabled = True  # type: ignore[misc]


def test_risk_package_imports_no_io_layer() -> None:
    """Domain rule 7: the checks are pure; db, api, scanner, trading and AI stay outside."""
    allowed_roots = {"collections", "dataclasses", "datetime", "decimal", "pathlib", "pydantic"}
    allowed_roots |= {"tomllib", "typing", "uuid", "engine"}
    # The mutated copies risk-mutmut tests import mutmut's trampoline.
    allowed_roots |= {"mutmut"}
    package_directory = Path(engine.risk.__file__).parent
    for source in sorted(package_directory.glob("*.py")):
        for node in ast.walk(ast.parse(source.read_text())):
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                modules = [node.module or ""]
            else:
                continue
            for module in modules:
                assert module.split(".")[0] in allowed_roots, f"{source.name} imports {module}"
                if module.startswith("engine"):
                    assert module.startswith("engine.risk"), f"{source.name} imports {module}"
