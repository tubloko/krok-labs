# Experiment 001 — execution fidelity (REGISTERED)

Status: REGISTERED 2026-11-08 by the maintainer's explicit approval (recorded in the
private decision journal; see `docs/decisions.md` for the public summary). From this moment its rules, criteria and stop conditions may
not change while the experiment runs; a needed change means stopping the experiment,
journaling why, and registering a successor. Scope follows the
second independent review (2026-11-08): paper and a real-money micro-pilot can verify
that the system trades what it promises; they cannot verify profitability
(~3,460 independent trades would be needed for this effect size). Profitability is
therefore explicitly NOT a success criterion here, and no outcome of this experiment
licenses an edge claim.

## Decision this experiment serves

"Is the pipeline trustworthy enough to keep feeding a small, capped live budget and to
prepare a scale-up decision?" A yes requires execution fidelity, not profit. The
scale-up decision itself (position sizes beyond the micro-pilot) additionally
requires a fresh independent audit (audit #3) and is outside this experiment.

## Period and budget

- Paper leg: 2026-11-10 to 2027-01-31 (12 weeks).
- Live micro-pilot leg: starts only when its gates (below) are green; time-boxed.
- Capital: a small fixed budget with a hard total cap. Live order
  size per `apps/engine/config/risk.toml` (max order notional $50; expected
  $20–30 per trade). Expected economic result of the pilot: ≈ 0 minus costs —
  the budget is tuition.

## Subjects

- Paper: every paper-enabled strategy on its own $200 virtual account (currently
  the quiet-carry survivor, operational-learning label, and the learning
  mean-reversion strategy).
- Live: exactly one live-enabled strategy (CLI constraint), chosen at pilot start
  and journaled; sized by the risk engine against the real account.

## Gates for the live leg (all must be green before the first real order)

1. Parity replay green at HEAD (contract 7.1), phases 4b/4c merged.
2. `make risk-coverage` and `make risk-mutmut` green at HEAD.
3. A full dress rehearsal on Binance spot testnet: one complete
   signal → confirm → entry → exchange stop → exit cycle with every row and audit
   event verified by hand.
4. Binance API keys created WITHOUT withdrawal rights, IP-whitelisted; verified by
   attempting (and failing) a withdrawal permission check in the runbook.
5. `live_trading_enabled` flipped true in risk.toml by an explicit maintainer-approved
   commit naming this experiment.

## Success criteria (evaluated 2027-01-31, each pass/fail)

1. **Paper parity in production**: a weekly retro-run of the contract executor over
   the same candles reproduces the week's paper trades; ≥ 95% of trades match
   exactly (bar, price to 1e-9 relative, reason), and 100% of mismatches are
   explained by a journaled cause (e.g. human confirmation latency within its
   one-bar bound).
2. **Signal accounting**: every signal ends in exactly one audited terminal state
   (confirmed / skipped / expired / skipped_insufficient_cash / missed_by_scanner);
   unexplained losses = 0. Signals expired due to scanner downtime ≤ 20% of all
   signals (operation from a workstation is expected to miss some; the number is measured,
   not hidden).
3. **Live order integrity** (pilot leg): 100% of exchange orders carry our
   deterministic client order ids and reconcile to our rows; zero unexplained
   order states; zero risk-rule violations reaching the exchange; every halt has a
   journaled cause and resolution.
4. **Cost model honesty** (pilot leg): per-fill realized slippage vs the modeled
   0.05% is measured and reported with its median and worst case over ≥ 10 real
   fills (if fewer fills occur, the criterion is reported as "insufficient fills",
   not passed).
5. **Data integrity**: weekly data-update and gap checks pass all weeks; any gap is
   journaled with its exchange-side cause.

## Stop conditions (any one stops the affected leg immediately)

- A live halt unresolved for 48 hours.
- Real-account drawdown of 35% from its starting equity.
- Any order discovered on the exchange that our audit trail cannot account for
  (instant stop + incident entry; this is the worst possible outcome).
- The maintainer says stop.

## Reporting

A short journal entry every Sunday (state of each criterion, counts, anomalies);
a final report on 2027-01-31 scoring each criterion pass/fail with the numbers.
PF and returns of both legs are reported descriptively, clearly labeled
"no statistical claim".

## What would come after

All five criteria pass → the system is operationally trustworthy; the next material
decision (scaling, claiming an edge for any strategy) triggers audit #3 with the
deferred methodology items (point-in-time universe, injected-signal calibration,
multiplicity correction). Any criterion fails → fix, journal, and re-run the failed
leg; no scale-up meanwhile.
