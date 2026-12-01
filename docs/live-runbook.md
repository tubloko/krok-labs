# Live trading runbook

How live trading is rehearsed, switched on, operated and stopped. The December
micro-pilot follows `docs/experiment-001-execution-fidelity.md`; nothing here
overrides its gates. Live code ships OFF three independent ways: risk.toml
`live_trading_enabled = false`, no strategy `live_enabled`, and
`KROK_BINANCE_TESTNET=true` by default.

## 1. Testnet dress rehearsal (experiment gate 3)

1. Create a testnet account and API key at https://testnet.binance.vision (GitHub
   login; funds are fake and reset periodically).
2. In the repo `.env`: set `KROK_BINANCE_API_KEY`, `KROK_BINANCE_API_SECRET`,
   leave `KROK_BINANCE_TESTNET=true`.
3. `uv run --project apps/engine engine live status` — must show testnet, no halt,
   no live strategy.
4. Enable one strategy: `engine live enable <strategy-id-prefix>`.
5. In risk.toml set `live_trading_enabled = true` (testnet only; revert after the
   rehearsal so the flag's mainnet flip stays an explicit experiment-gate commit).
6. Wait for (or provoke on a test strategy) a live signal; confirm it in the web.
7. Verify by hand, in order: the signal row (`confirmed`), the order rows
   (`le-...` entry with real fill actuals, `ls-...` resting stop), the position
   row (quantity = filled minus base-asset fee, aligned down to the step), the
   audit events of every step, and on the exchange (testnet UI) the resting stop —
   type STOP_LOSS (stop-market, order row type `stop_loss`); a STOP_LOSS_LIMIT there
   means the pair refused the stop-market (log `stop_market_unsupported`), so check
   that pair's MARKET-order permission before the money release.
8. Drive one full exit (wait for stop/target/time, or `engine live halt` /
   lower the testnet stop): verify cancel-then-sell or stop-fill reconciliation,
   the fills, the realized PnL arithmetic and the audits.
9. Halt drill: `engine live halt "drill"` → confirm BUY/skip are refused and the
   scanner pass creates no live signal, while it still manages the open position
   (stop fills, missing stops, due exits) → `engine live resume-after-halt --note
   "drill over"` → next pass scans the live strategy again.
10. Crash drill: kill the API process between confirm and the stop placement
   (or simulate via the fake in tests); restart; verify reconciliation found the
   entry by its client order id and placed the stop, with no second buy.
11. Journal the rehearsal date and results in `docs/decisions.md`.

## 2. Mainnet keys (experiment gate 4)

On binance.com: create a NEW API key used by nothing else.
- Permissions: "Enable Spot & Margin Trading" ONLY. Withdrawals stay disabled —
  never grant them to this key. Reading is included by default.
- Restrict access to trusted IPs only; whitelist the machine that runs the
  scanner (your current public IP; update it when the IP changes —
  a halt with an auth error after an IP change is expected and harmless).
- Store the key only in the repo `.env` (gitignored). Never paste it into chat,
  code, logs or docs.
- Verify the key cannot withdraw before first use (Binance shows permissions in
  the key list; the runbook check is reading that page, not trying a withdrawal).

## 3. Go-live checklist (experiment gates, all required)

- [ ] Parity replay green at HEAD (`pytest apps/engine/tests/test_execution_parity.py`).
- [ ] `make risk-coverage` and `make risk-mutmut` green at HEAD.
- [ ] Testnet dress rehearsal journaled (section 1).
- [ ] Mainnet key per section 2; `KROK_BINANCE_TESTNET=false` set deliberately.
- [ ] Deposit made (an amount you can afford to lose) and recorded right after it lands:
      `engine live deposit --amount <AMOUNT> --note "initial funding"`;
      `engine live status` shows the real balance and `deposits_total`.
- [ ] One strategy `live enable`d; its id journaled.
- [ ] risk.toml limits reviewed for the pilot (max_order_notional_usdt 50,
      daily_loss_limit_usdt 20, max_entries_per_day 10).
- [ ] An explicitly approved, reviewed commit flips `live_trading_enabled = true`, naming
      experiment 001 (experiment gate 5).

## 4. Operating

- The scanner's live stage manages everything bar by bar; the human's only live
  action is BUY/skip in the web, same as paper.
- Any unexpected exchange state sets a halt. A halt stops new entries only: the
  scanner keeps reconciling order intents, recording stop fills, placing a
  missing stop and executing due exits, so positions stay protected. Read the
  `live_halt_set` audit event (also sent to Telegram, from the scanner and from
  the API), fix the cause, then `engine live resume-after-halt --note "<what
  happened>"`.
- `engine live status` reconciles every unresolved order intent first (an order
  whose send crashed before it was recorded) and reports how many remain.
- Every transfer onto or off the exchange account is recorded the moment it
  lands: `engine live deposit --amount 50 --note "top-up"` (a withdrawal is a
  negative amount, `--amount -50`). Without it the dashboard would read a deposit
  as profit, and a withdrawal as a loss and a drawdown. Record it BEFORE the next
  hourly pass: a snapshot taken after the money arrived but before the record
  counts it twice in the deposit-adjusted peak (a false drawdown, which only
  ever errs toward refusing entries).
- The web dashboard's "Live (real money)" tab appears once a live snapshot,
  position or deposit exists: equity and free cash are the last scanner pass's
  exchange reading (time shown), trading PnL = equity − recorded deposits.
- The scanner's dead-man check (host cron, every 30 minutes) sends "Scanner
  heartbeat failed" to Telegram when no pass for 90 minutes or the last pass
  failed; it repeats every 30 minutes until a good pass lands.
- An open order on the account the engine did not place is reported once
  (`live_unknown_order` audit + Telegram) and left alone.
- A halt unresolved for 48h stops the pilot (experiment stop condition): close
  positions manually on the exchange if needed, then journal the incident.
- Weekly (experiment reporting): reconcile exchange trade history against our
  orders/fills; record per-fill slippage vs the modeled 0.05%.

## 5. Emergency stop

1. `engine live halt "manual emergency"` — blocks all new live work.
2. Positions remain stop-protected on the exchange (a halt never stops the stop
   management). To flatten immediately: cancel the stop and market-sell on the
   exchange UI right away — a scanner pass between the two re-places the stop
   (it locks the coins; cancel it again). The next pass records the sale as
   `live_externally_reduced` and closes (or shrinks) the position at the sale's
   price.
3. If the machine is compromised: delete the API key on binance.com first,
   everything else second.
