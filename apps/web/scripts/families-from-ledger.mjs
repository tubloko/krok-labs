// Regenerates public-data/families.json from the public family ledger
// (docs/research-families.md), the only source of the public analytics pages' family data.
// Run from apps/web after editing the ledger:  node scripts/families-from-ledger.mjs
import { readFileSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

const ledgerPath = fileURLToPath(new URL("../../../docs/research-families.md", import.meta.url));
const outPath = fileURLToPath(new URL("../public-data/families.json", import.meta.url));

const GROUP_SLUGS = {
  "Price-shape families": "price-shape",
  "Funding families": "funding",
  "Open-interest families": "open-interest",
  "Calendar families": "calendar",
  "Microstructure / level families": "microstructure",
  "Regime families": "regime",
  "Positioning-direction families": "positioning",
};

/**
 * The deepest stage a family's best member reached, read from the ledger's "Best depth"
 * column: "x/y" = checks passed of the suite of that era (6 = v1 incl. validation period,
 * 8 = v2-audit on incl. validation period; 5 and 7 = the train-side checks only),
 * "+R" = adversarial review passed, "+FT" = one-shot final test passed.
 */
function deepestStage(bestDepth) {
  if (bestDepth.includes("+FT")) return "final-test";
  if (/review failed|\+R/.test(bestDepth)) return "review";
  if (/died at validation|validation death|validation PF/.test(bestDepth)) return "validation";
  const depths = [...bestDepth.matchAll(/(\d+)\/(\d+)/g)].map((m) => [+m[1], +m[2]]);
  if (depths.some(([passed, of]) => (of === 6 || of === 8) && passed >= of - 1)) {
    return "validation";
  }
  return "train";
}

const lines = readFileSync(ledgerPath, "utf8").split("\n");
const snapshot = /Snapshot: (\d{4}-\d{2}-\d{2}), (\d+) hypothesis rows/.exec(lines.join(" "));
let group = null;
let groupTitle = null;
const families = [];
for (const line of lines) {
  const heading = /^## (.+)$/.exec(line);
  if (heading) {
    const title = heading[1].trim();
    const key = Object.keys(GROUP_SLUGS).find((name) => title.startsWith(name));
    group = key ? GROUP_SLUGS[key] : null;
    groupTitle = key ? title : null;
    continue;
  }
  const row = /^\| (\d+) \| (.+?) \| (.+?) \| (.+?) \| (.+?) \| (.+?) \|$/.exec(line);
  if (!row || group === null) continue;
  const [, number, claim, members, bestDepth, status, lesson] = row;
  const [name, ...rest] = claim.split(": ");
  families.push({
    number: Number(number),
    name: name.replaceAll("`", "").trim(),
    mechanism: rest.join(": ").trim() || name.trim(),
    group,
    group_title: groupTitle,
    members_approx: Number(members.replace(/[^\d]/g, "")),
    best_depth: bestDepth.trim(),
    deepest_stage: deepestStage(bestDepth),
    status: status.trim(),
    lesson: lesson.trim(),
  });
}
families.sort((a, b) => a.number - b.number);
const data = {
  source: "docs/research-families.md",
  snapshot_date: snapshot?.[1] ?? null,
  hypothesis_rows: snapshot ? Number(snapshot[2]) : null,
  families,
};
writeFileSync(outPath, `${JSON.stringify(data, null, 2)}\n`);
console.log(`wrote ${families.length} families to ${outPath}`);
