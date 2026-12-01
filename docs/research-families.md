# Research family ledger

How to read: every tested hypothesis belongs to one family (the closest mechanism claim).
Statuses: CLOSED (do not re-enter in any costume) | DEPRIORITIZED-WINDOW (no new members
while the current validation window stands) | OPEN (untried or under-tried) |
CLEAN-EXAM-PASSED (a member passed the one-shot final test). Member counts are approximate.

Snapshot: 2026-11-09, 660 hypothesis rows (one non-research testnet rehearsal and seven
`[forward]` observation copies included). Best depth = checks passed / checks in the suite
of that era: 6 under v1 (5 train-side checks + validation period), 8 from v2-audit on
(null baseline and profit concentration added); "+R" = adversarial review passed,
"+FT" = one-shot final test passed. "Closed (data)" = no journal closure, but many members
and none got past the train-side gates; "closed YYYY-MM-DD" = explicit journal decision.
Every verdict before 2026-11-08 is exploratory (journal 2026-11-08: pre-contract evaluator).

## Price-shape families

| # | Family (mechanism claim) | Members | Best depth | Status | Lesson (one line) |
|---|---|---|---|---|---|
| 1 | Trend persistence: momentum, near-high drift, RSI strength, stacked averages, monthly winners keep going | ~40 | 5/6 (died at validation, ~13 times) | DEPRIORITIZED-WINDOW | All 16 of the first 110 hypotheses' funnel finalists were trend-persistence variants, and all died on one boom-bust validation window. Deprioritized 2026-11-06 as a budget call, not a market verdict. Only its 20-day-high subset (#2) passed the v4 triage. |
| 2 | 20-day-high breakout / base: a new 20-day high without a prior run-up, out of compression or a shakeout | ~16 | 8/8 +R +FT, approved | CLEAN-EXAM-PASSED | Base breakout passed the final test (PF 2.51, 35 trades, CI 0.999–6.78) and was approved 2026-11-09. Shakeout and range-compression passed review (`reviewed`); quiet coil was reviewer-rejected. The final-test window is spent for this family; forward paper is its exam now. |
| 3 | Pullback inside an uptrend: dip, RSI reset or shallow correction in a winner | ~30 | 5/6 (died at validation) | DEPRIORITIZED-WINDOW | Same correlated bet as #1 against the same window (the 2026-11-06 steering counts it there). Its deep members died at validation, the rest at train. |
| 4 | Oversold / capitulation mean reversion: washout, RSI(2), flush, liquidation-cascade bounce (price and volume only) | ~70 | 3/5 | CLOSED (data) | The largest family, and nothing in it ever got past the train gates in any vocabulary. The hand-written learning mean-reversion baseline set the tone: PF 0.66 after costs. |
| 5 | Range-floor / support bounce: band floor, multi-week low, quarter low, secondary test | ~25 | 5/7 (failed train PF, cross-asset) | CLOSED (data) | Support tags revert too weakly to pay round-trip costs. The deepest member was a mid-cap "two-clock" floor turn. |
| 6 | Deep-drawdown recovery / abandonment: beaten-down, dead-turnover or dormant coins turn up | ~25 | 3/7 | CLOSED (data) | Quarter-scale discounts and turnover famine carry no timing information. |
| 7 | Laggard catch-up / relative-value reversion vs BTC: rotation, beta transmission, pair convergence | ~30 | 4/5; 4/7 (lagged transmission into mid-caps) | CLOSED (data) | Alt-vs-BTC gaps do not close predictably at the 1h–4h horizon after costs. |
| 8 | Relative-strength leaders / decoupling: coins that hold up or lead while BTC is weak | ~16 | 3/5 | CLOSED (data) | Leadership in a weak tape does not persist. |
| 9 | Volatility-shock fade: an abnormal move in a normally calm coin reverts | ~12 | 2/5 | CLOSED (data) | Overreaction fades die at train, with or without volatility normalization. |
| 10 | Streak / staircase (`consecutive_bars`): monotone runs exhaust or persist | ~12 | 4/5 (calm up-streak in majors) | CLOSED (data) | Down-streak exhaustion died at 0–1 checks. The only depth came from calm-majors adjacency (#34). The block cannot express "after a run ENDS" (vocabulary gap, 2026-11-07). |
| 11 | Stale-high / age axis (`bars_since_high`, `range_position`): retest of an aged high | ~14 | 6/6, review failed | OPEN (under-tried) | Old-resistance retest passed all gates after the clamp fix, then the review killed it: profit sat in 11 early undefined-regime trades (2026-11-07). The 1h replication died at train, so the effect is 4h only. The axis has depth but has not yet beaten walk-forward and robustness. |
| 12 | Exit-geometry engineering: convex brackets, tail-sized stops, small-take "harvest" | ~6 | 2/5 | CLOSED (data) | Reshaping payoffs around an entry with no information does not create an edge. |

## Funding families (vocabulary v4, 2020+ coverage)

| # | Family (mechanism claim) | Members | Best depth | Status | Lesson (one line) |
|---|---|---|---|---|---|
| 13 | Short squeeze: paid (negative-funding) shorts meet a thrust; ignition, second wave | ~28 | 7/8 (died at validation) | CLOSED 2026-11-08 | Second wave reached PF 1.234, but every added condition made it worse (batch 12). Under the v3-exec shared account it collapsed (PF 1.05, DD 59.9%, 153 of 376 entries skipped for cash). The edge was a capital artifact. |
| 14 | Short crowding as a contrarian signal: shorts piling in, extreme negative print, shorts paying while price rises | ~25 | 3/5 | CLOSED 2026-11-08 | Round 8 went 40/40 rejected without one validation touch; the journal closed the funding vein 2026-11-08. |
| 15 | Crowded-long flush / funding reset: froth purged, then buy | ~8 | 2/5 | CLOSED 2026-11-08 | Closed with the funding vein; all members died at train. |
| 16 | Funding-gated calm carry: "washed-out leverage explains the carry" | ~6 | 4/5 | CLOSED 2026-11-06 | A funding gate WEAKENS the calm carry: fewer trades and worse window consistency. The theory is not supported. |
| 17 | Funding-settlement timing: pre-settlement flinch and post-settlement relief | ~5 | 1/5 | CLOSED (data) | Settlement hours carry no tradable drift. |
| 18 | Positive funding as structural demand: basis bid, premium-paying longs | ~5 | 3/5 | CLOSED 2026-11-08 | Covered by the funding-vein closure; nothing got past train. |

## Open-interest families (vocabulary v6, 2021-12+ coverage)

| # | Family (mechanism claim) | Members | Best depth | Status | Lesson (one line) |
|---|---|---|---|---|---|
| 19 | Leverage vacuum + spot bid: OI well under its mean, then a volume-backed up-bar | ~14 | 7/8 (died at validation) | CLOSED 2026-11-09 | Perfect on the train side, break-even on validation. |
| 20 | OI washout: price and OI fall together (liquidation read from OI), then buy | ~8 | 2/7 | OPEN (caveat) | Batch 15 screened this shape on train and validation data and was quarantined (incident, 2026-11-09). A fresh agent may still explore it, but any pass is judged on final-test or forward data only. |
| 21 | OI regimes: sustained build, expansion or "cold leverage" as a holding regime | ~10 | 1/7 | CLOSED 2026-11-09 | Leverage level as a regime does not separate good periods from bad ones on 4h. |
| 22 | OI–price divergence: coiled leverage, covering rallies, absorbed positioning, price outrunning positioning | ~18 | 3/7 | CLOSED 2026-11-09 | Batch 19 died at depth 1 or less, and the generator itself reported the OI×price grid saturated. |
| 23 | OI as a modifier of known setups: calm carry or breakout gated by OI | ~12 | 8/8, review failed | CLOSED 2026-11-09 | The null gate shows OI adds nothing. Spot-led base breakout was reviewer-killed for per-year decay (PF 3.57 → 0.96) and OR'ed OI conditions that look fitted. |

## Calendar families

| # | Family (mechanism claim) | Members | Best depth | Status | Lesson (one line) |
|---|---|---|---|---|---|
| 24 | Friday / weekend risk appetite: strength into the weekend persists | ~8 | 4/5 (four times) | CLOSED 2026-11-07 | Four distinct constructions died in robustness (neighborhood or walk-forward). Recorded as a non-tradable calendar pocket; no further attempts while this window stands. |
| 25 | Calendar de-gross: OI shed on Friday, Monday or the day close, then buy | ~6 | 7/8 (died at validation); 6/7 | CLOSED 2026-11-09 | Two deep deaths, one at validation and one at the parameter neighborhood. |
| 26 | Session / weekday flow: Asia, London, US-open hours; turnaround Tuesday; daily-open follow-through | ~28 | 3/5 | CLOSED (data) | Session and weekday stories mostly died at train (round 5, 2026-11-06), and later rotations did not change that. |
| 27 | Weekend thin book / CME reopen: weekend overshoot, gap fill, Monday re-link | ~16 | 2/5 | CLOSED (data) | Thin weekend books do not create a reversion that pays costs. |
| 28 | Options-expiry pin release: Friday 08:00 UTC | ~3 | 0/5 | CLOSED (data) | All members died at zero checks. |

## Microstructure / level families

| # | Family (mechanism claim) | Members | Best depth | Status | Lesson (one line) |
|---|---|---|---|---|---|
| 29 | Round-number levels: bid wall, stop-run reclaim, round-cent support | ~38 | 4/5 (walk-forward 57.1% vs the 60% bar); 5/7 | CLOSED 2026-11-06 | Selectivity carried the one near-miss; looser variants were catastrophic, and pure level plays did not reproduce it in round 6. Vein exhausted 2026-11-06. |
| 30 | Stop-run / liquidity sweep: a swept low reclaimed, or a fresh high erased | ~8 | 1/5 | CLOSED (data) | Sweep-and-reclaim shapes died at train in both 1h and 4h. |
| 31 | Volume absorption / effort without result: heavy volume, no price progress | ~18 | 2/5 | CLOSED (data) | Absorption read from OHLCV carries no edge. |
| 32 | Thin-book / information-free moves: low-volume drops, air pockets, dry-ups, "no-news" dips | ~20 | 3/7 | CLOSED (data) | Low participation does not mark a reverting move. |
| 33 | Quiet accumulation / volume awakening: a heavy-volume firm bar in a quiet coin | ~7 | 4/5 (walk-forward) | CLOSED (data) | The deepest member ("accumulation bar near highs without a prior run-up") is a near-twin of #2. Treat any new idea here as a #2 costume. |

## Regime families

| # | Family (mechanism claim) | Members | Best depth | Status | Lesson (one line) |
|---|---|---|---|---|---|
| 34 | Calm carry: hold while the ranges are quiet (volatility-regime block) | ~55 | 6/6 +R (2026-11-06); 8/8 +FT, review failed | CLEAN-EXAM-PASSED, then reviewer-rejected 2026-11-09 | Cliff-edge variant passed FT (PF 1.32/126 trades, CI 0.77–2.01). All 3 forward copies reviewer-rejected (null pct 95.8–96 vs bar 95, 640 trials). Hourly survivor runs paper only: "probably noise", fails cross-asset. Window spent: no new members. |
| 35 | Volatility-regime transitions: post-storm calm, vol-decay re-leveraging, volatility-managed beta | ~10 | 3/5 | CLOSED (data) | Transitions into or out of calm do not inherit the calm carry's shape. |
| 36 | BTC macro phases: secular-bull pullback, early recovery, bear apathy as standalone regimes | ~6 | 2/5 | CLOSED (data) | BTC phase alone is a filter, not an edge. |

## Cross-cutting lessons

- v1 thresholds had near-zero power: a planted 0.4%/trade edge passed 4% of the time
  (calibration, 2026-11-08). A train-PF death before v4 shows the candidate was not a
  monster, not that it was noise.
- Every clean pass to date is majors-native, and every deep pass is 4h. The mid-cap
  cohorts (thin floats, sub-dollar retail coins, veteran low-beta alts) are universe
  costumes, not mechanisms, and none of them added depth.
- When a near-miss is refined with more conditions (volume, bar shape, beta-stripping,
  weekday), the sample shrinks and the result gets worse (batch 12). One extra condition
  has to earn its place against the null baseline.
- Generators never run simulations or read price data (standing rule since the
  batch-15 incident, 2026-11-09).


## Positioning-direction families (vocabulary v7, top-trader ratio, 2021-12+)

| # | Family (mechanism claim) | Members | Best depth | Status | Lesson (one line) |
|---|---|---|---|---|---|
| 37 | Ratio-verified long purge: forced long liquidation observed via OI+ratio+price, bought next bar | ~4 | 7/8 (validation PF 0.906/112) | CLOSED 2026-11-09 | The sharpest null result outside the vacuum family (99.7th pct) — and the fourth train-real/validation-dead dip family. Dip-catching is closed in EVERY costume. |
| 38 | Shorts press a fresh/aged high: top-trader ratio falls as price prints a multi-week high (observed fuel above) | ~5 | 7/8 (mid-cap variant; validation death) | CLOSED 2026-11-09 | Continuation with observed fuel dies at the same wall as the dips: the positioning era's payoffs end 2024-10. |
| 39 | Ratio accumulation / repair / flip / thrust: smart-long share rising in any geometry | ~10 | 4/8 | CLOSED (data) | Every rising-ratio construction died at train or null across two batches. |
| 40 | Aged high x positioning time axis: bars_since_high with ratio direction/inertia | ~5 | 3/8 | CLOSED (data) | The campaign's last structural hope; died at train. The generator's own saturation call. |

### The v6-v7 wall (recorded 2026-11-09)
Four independent constructions reached 6-7 of 8 gates with genuine anti-null evidence and
ALL died on the held-out 2024-11..2026-04 window: positioning-driven effects (both
mean-reversion and continuation) paid in the 2021-2024 leverage era and stopped after
2024-10. Positioning vocabularies are spent at the 4h horizon; the next lever is a new
data PLANE (order flow, unlocks, on-chain), not new geometry on these series.

## Open territory (claims no family covers yet)

- Direction of positioning: the long/short ratios (top-trader position ratio, global
  account ratio). This is vocabulary v7, planned 2026-11-09, and supplies what OI lacked.
- Order-book depth and forward-logged OI snapshots (logged hourly since 2026-11-07, not
  backfillable; usable once enough history accrues).
- Stablecoin flows (named as a new data dimension 2026-11-07; no data plane yet).
- First-turn mechanics "after a run ENDS" (a vocabulary gap noted 2026-11-07;
  `consecutive_bars` cannot express it).
- The 1d timeframe: allowed by the design, but every one of the 660 specs is 1h or 4h.
- Majors-first search: the 2026-11-09 universe question re-aims search at the majors
  as the primary target, pending the cross-asset measurement.

## Maintenance

Update this file at every batch close: map each new hypothesis to a family (add a row
only when its mechanism claim is genuinely new), adjust counts and best depth, and change
a Status only together with a journal entry in `docs/decisions.md`. Generation briefs
receive this file instead of the raw hypothesis history, plus full titles for the active
vocabulary only. When API generation resumes, the generator's raw past-hypothesis list
(MAX_PAST_HYPOTHESES) is replaced by this ledger (journal 2026-11-09).
