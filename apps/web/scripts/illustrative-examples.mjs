// Writes public-data/illustrative-examples.json: SYNTHETIC backtest reports for the public
// analytics pages. Every number is generated here from a fixed seed to show how a report
// reads; none of them is the result of a real strategy. Run from apps/web:
//   node scripts/illustrative-examples.mjs
import { writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

const outPath = fileURLToPath(
  new URL("../public-data/illustrative-examples.json", import.meta.url),
);

function prng(seed) {
  let state = seed >>> 0;
  return () => {
    state = (state * 1664525 + 1013904223) >>> 0;
    return state / 4294967296;
  };
}
function gaussian(rand) {
  const u = Math.max(rand(), 1e-9);
  return Math.sqrt(-2 * Math.log(u)) * Math.cos(2 * Math.PI * rand());
}
const round = (value, digits = 2) => Number(value.toFixed(digits));

function months(from, to) {
  const out = [];
  let [year, month] = from.split("-").map(Number);
  const [endYear, endMonth] = to.split("-").map(Number);
  while (year < endYear || (year === endYear && month <= endMonth)) {
    out.push(`${year}-${String(month).padStart(2, "0")}`);
    month += 1;
    if (month === 13) {
      month = 1;
      year += 1;
    }
  }
  return out;
}
const PERIODS = [
  ["train", "2017-08", "2024-10"],
  ["validation", "2024-11", "2026-04"],
  ["final-test", "2026-05", "2026-10"],
];

function equityCurve(rand, drift, stopAfter) {
  let equity = 1000;
  const points = [];
  for (const [period, from, to] of PERIODS) {
    if (stopAfter !== undefined && PERIODS.findIndex((p) => p[0] === period) > stopAfter) break;
    for (const month of months(from, to)) {
      equity *= 1 + drift[period] + gaussian(rand) * 0.025;
      points.push({ month, period, equity: round(equity) });
    }
  }
  return points;
}

function nullHistogram(rand, strategyPf, mean, spread) {
  const samples = Array.from({ length: 1000 }, () => mean + gaussian(rand) * spread);
  const bins = [];
  for (let from = 0.5; from < 1.7 - 1e-9; from += 0.05) {
    const count = samples.filter((pf) => pf >= from && pf < from + 0.05).length;
    bins.push({ bin: `${from.toFixed(2)}`, from: round(from), count });
  }
  const percentile = samples.filter((pf) => pf < strategyPf).length / samples.length;
  return { strategy_profit_factor: strategyPf, percentile: round(percentile, 3), histogram: bins };
}

function walkForward(rand, mean) {
  return Array.from({ length: 10 }, (_, index) => ({
    window: `W${index + 1}`,
    return_pct: round(mean + gaussian(rand) * 4, 1),
  }));
}

const gate = (name, result, detail) => ({ gate: name, result, detail });

const examples = [];
{
  const rand = prng(11);
  examples.push({
    slug: "breakout-passes-every-gate",
    title: "A breakout that passes every gate",
    summary:
      "A 20-day-high breakout without a prior run-up, on six majors at 4h. Every gate passes, including the one-shot final test.",
    outcome:
      "Passed all gates. The final test is one window, so this is weak evidence, not a proven edge.",
    timeframe: "4h",
    symbols: ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "ADAUSDT"],
    gates: [
      gate("Train backtest", "pass", "PF 1.58 on 296 trades, max drawdown 31%"),
      gate("Null baseline", "pass", "NULL_TEXT"),
      gate(
        "Profit concentration",
        "pass",
        "PF 1.31 without the top 5% of trades; profitable in 6 of 8 years",
      ),
      gate("Walk-forward", "pass", "8 of 10 out-of-sample windows profitable"),
      gate("Parameter neighborhood", "pass", "Every ±20% perturbation keeps PF above 1.2"),
      gate("Cross-asset", "pass", "No catastrophe; profitable on 17 of 24 symbols"),
      gate("Regime split", "pass", "PF 1.71 with BTC above its 200-day average, 1.22 below"),
      gate("Validation window", "pass", "PF 1.36 on 61 trades"),
      gate("Adversarial review", "pass", "No checklist item failed"),
      gate("One-shot final test", "pass", "PF 1.88 on 21 trades, max drawdown 9%"),
    ],
    metrics: [
      { period: "train", profit_factor: 1.58, trades: 296, max_drawdown: 0.31, win_rate: 0.43 },
      { period: "validation", profit_factor: 1.36, trades: 61, max_drawdown: 0.14, win_rate: 0.41 },
      { period: "final-test", profit_factor: 1.88, trades: 21, max_drawdown: 0.09, win_rate: 0.48 },
    ],
    equity: equityCurve(rand, { train: 0.012, validation: 0.008, "final-test": 0.011 }),
    walk_forward: walkForward(rand, 3.5),
    null_baseline: nullHistogram(rand, 1.58, 0.96, 0.12),
  });
}
{
  const rand = prng(23);
  examples.push({
    slug: "train-real-validation-dead",
    title: "Real on train, dead on the held-out window",
    summary:
      "A leverage-era dip buy on four mid-caps at 4h. It beats the null baseline on train, then loses money on the validation window it never saw.",
    outcome:
      "Died at the validation window. The training-era effect stopped after the regime changed, so nothing later was run.",
    timeframe: "4h",
    symbols: ["SOLUSDT", "AVAXUSDT", "LINKUSDT", "DOTUSDT"],
    gates: [
      gate("Train backtest", "pass", "PF 1.41 on 188 trades, max drawdown 38%"),
      gate("Null baseline", "pass", "NULL_TEXT"),
      gate("Profit concentration", "pass", "PF 1.19 without the top 5% of trades"),
      gate("Walk-forward", "pass", "7 of 10 windows profitable"),
      gate("Parameter neighborhood", "pass", "Lowest perturbed PF 1.12"),
      gate("Cross-asset", "pass", "No catastrophe; profitable on 15 of 24 symbols"),
      gate("Regime split", "pass", "Profitable in both BTC regimes"),
      gate("Validation window", "fail", "PF 0.88 on 74 trades (needs ≥ 1.05)"),
      gate("Adversarial review", "not-run", "Not reached"),
      gate("One-shot final test", "not-run", "Not reached; the final-test data stays unread"),
    ],
    metrics: [
      { period: "train", profit_factor: 1.41, trades: 188, max_drawdown: 0.38, win_rate: 0.52 },
      { period: "validation", profit_factor: 0.88, trades: 74, max_drawdown: 0.27, win_rate: 0.45 },
      {
        period: "final-test",
        profit_factor: null,
        trades: null,
        max_drawdown: null,
        win_rate: null,
      },
    ],
    equity: equityCurve(rand, { train: 0.011, validation: -0.02, "final-test": 0 }, 1),
    walk_forward: walkForward(rand, 2.4),
    null_baseline: nullHistogram(rand, 1.41, 0.98, 0.17),
  });
}
{
  const rand = prng(37);
  examples.push({
    slug: "indistinguishable-from-random",
    title: "Looks profitable, but so does random timing",
    summary:
      "A weekend-overshoot fade on majors at 1h. The train backtest clears the profit-factor bar, but random entries with the same exits and exposure do as well.",
    outcome:
      "Died at the null baseline. Without that gate it would have reached validation and spent the window.",
    timeframe: "1h",
    symbols: ["BTCUSDT", "ETHUSDT", "BNBUSDT"],
    gates: [
      gate("Train backtest", "pass", "PF 1.12 on 412 trades, max drawdown 44%"),
      gate("Null baseline", "fail", "NULL_TEXT"),
      gate("Profit concentration", "not-run", "Not reached"),
      gate("Walk-forward", "not-run", "Not reached"),
      gate("Parameter neighborhood", "not-run", "Not reached"),
      gate("Cross-asset", "not-run", "Not reached"),
      gate("Regime split", "not-run", "Not reached"),
      gate("Validation window", "not-run", "Not reached; the validation window stays untouched"),
      gate("Adversarial review", "not-run", "Not reached"),
      gate("One-shot final test", "not-run", "Not reached"),
    ],
    metrics: [
      { period: "train", profit_factor: 1.12, trades: 412, max_drawdown: 0.44, win_rate: 0.56 },
      {
        period: "validation",
        profit_factor: null,
        trades: null,
        max_drawdown: null,
        win_rate: null,
      },
      {
        period: "final-test",
        profit_factor: null,
        trades: null,
        max_drawdown: null,
        win_rate: null,
      },
    ],
    equity: equityCurve(rand, { train: 0.004, validation: 0, "final-test": 0 }, 0),
    walk_forward: walkForward(rand, 0.6),
    null_baseline: nullHistogram(rand, 1.12, 1.02, 0.11),
  });
}

// Each drawn period must move the way its profit factor says (PF > 1 up, PF < 1 down).
function periodMatchesMetrics(example) {
  return example.metrics.every((row) => {
    const points = example.equity.filter((point) => point.period === row.period);
    if (row.profit_factor === null || points.length === 0) return true;
    const index = example.equity.indexOf(points[0]);
    const start = index === 0 ? 1000 : example.equity[index - 1].equity;
    const end = points[points.length - 1].equity;
    return row.profit_factor > 1 ? end > start * 1.05 : end < start * 0.95;
  });
}

for (const example of examples) {
  if (!periodMatchesMetrics(example)) {
    throw new Error(`${example.slug}: the equity curve contradicts its metrics; change its seed`);
  }
  const share = (example.null_baseline.percentile * 100).toFixed(1);
  const passed = example.null_baseline.percentile >= 0.95;
  for (const item of example.gates) {
    if (item.detail === "NULL_TEXT") {
      item.detail = passed
        ? `Beats ${share}% of 1,000 random-entry strategies (needs 95%)`
        : `Beats only ${share}% of 1,000 random-entry strategies (needs 95%)`;
      if (item.result !== (passed ? "pass" : "fail")) {
        throw new Error(`${example.slug}: null-baseline result disagrees with its percentile`);
      }
    }
  }
}

writeFileSync(
  outPath,
  `${JSON.stringify(
    {
      notice:
        "ILLUSTRATIVE: synthetic data generated by scripts/illustrative-examples.mjs. Not the result of any real strategy, backtest or trade.",
      examples,
    },
    null,
    2,
  )}\n`,
);
console.log(`wrote ${examples.length} illustrative examples to ${outPath}`);
