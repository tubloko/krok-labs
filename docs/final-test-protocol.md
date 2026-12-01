# Final-test protocol (one-shot, pre-registered)

The final-test period — everything from 2026-05-01 on, physically separated in
`data/final-test/` since day one — is the only price history this project has never
touched: no generator saw it, no gate was tuned against it, no human steered a search
by it. Each read of it spends that purity. This protocol is how it is spent.

## Rules

1. **One shot per candidate, ever.** A strategy faces the final test exactly once.
   Whatever the outcome, the same strategy (or a parameter variation of it) never
   faces the same final-test window again; its next exam is forward data only.
2. **Candidates are named and frozen before the exam.** The selection rule may use
   only train-side information (train metrics, null-baseline percentile, family
   membership). The maintainer approves the named candidates in writing; the approval and
   the selection rule are journaled before the command runs.
3. **The exam is the v4 validation gate applied to the final-test range**: the
   pooled shared-account backtest (execution contract) over the spec's symbols from
   2026-05-01 to the newest final-test bar, after costs; pass = profit factor ≥ 1.05
   with ≥ 10 closed trades and max drawdown ≤ 35%. Bootstrap CI and the per-symbol
   table are reported alongside, pass or fail.
4. **The result is journaled regardless of outcome**, with the exact numbers. A fail
   closes the candidate (status stays exploratory-rejected); a pass promotes the
   candidate to the paper/live pipeline as "passed one clean exam" — still not
   "proven edge": one window is one data point, and the forward track keeps scoring it.
5. **Burn accounting.** Every execution is recorded in the journal with the date and
   candidate. Once a family's representative has been examined, the window is
   considered INFORMATIVE-SPENT for that family: examining a second member of the
   same family against the same window is selection, not confirmation, and is
   forbidden while this window stands. New final-test purity accrues only as new
   months arrive.
6. **Execution is the dedicated manual command** (`engine research final-test`),
   the single sanctioned reader of `data/final-test/` (domain rule 4). Research
   code paths stay structurally blind to that directory.

## Current registration (2026-11-09)

Shortlist source: the 2026-11-08 overnight triage under thresholds v4
(artifacts/triage/20261108T200152Z, not published) — 7 full passes forming two families.

- **Selection rule** (train-side only, stated before any final-test read): from each
  family, the member with the highest null-baseline percentile rank on train under
  v4; tie-break by pooled train profit factor.
- **Family 1 — 20-day-high breakout/base** (4 members).
- **Family 2 — calm carry** (3 members).
- **Selected 2026-11-09** (fresh `research-validate` under v4, train side only;
  reports in artifacts/validation/20261109T0829-0831*, not published; see docs/examples/):

  | Family | Member | Null pct | Train PF | Trades |
  |---|---|---|---|---|
  | breakout | **Base breakout: 20-day high without a prior run-up** ← selected | 1.00 | 1.62 | 314 |
  | breakout | Rejection-bar shakeout at the 20-day high | 1.00 | 1.41 | 540 |
  | breakout | Range-compression breakout | 1.00 | 1.51 | 145 |
  | breakout | Quiet coil under the range ceiling | 1.00 | 1.23 | 499 |
  | calm carry | [sonnet-v3] Quiet carry, market leader intact | 0.96 | 1.49 | 454 |
  | calm carry | **[sonnet-v3] Quiet carry away from the cliff edge** ← selected | 0.97 | 1.34 | 571 |
  | calm carry | [opus-v3] Calm without distribution | 0.95 | 1.49 | 399 |

  Breakout family: all four tie at percentile 1.00, the PF tie-break selects Base
  breakout (1.62). Calm carry: the percentile rule selects the cliff-edge variant
  (0.97) over the two 1.49-PF members — the rule was registered before the numbers
  were computed and is applied as written.
- The operator's explicit go-ahead is required before the
  command runs. Expected sample in the window: a 4h strategy trading the mid-cap or
  major cohorts has had ~6 months of final-test data; if a candidate produces fewer
  than 10 closed trades, the exam reports "insufficient trades" and counts as spent.
