#!/usr/bin/env node
/*
 * Test: the browser engine (clean_browser.js) must reproduce the Python demo
 * (projects/studio-demos/data-rescue/clean_catalog.py -> out/) on the same input.
 *
 * Run: node test_browser.mjs
 * Compares: clean CSV (EOL-normalised), quarantine count/reasons, fix counts,
 *           flags, input/clean totals, and the report text (Python single
 *           quotes normalised to JSON double quotes).
 * Exit code 0 = all pass.
 */
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import path from "node:path";
import DataRescue from "./clean_browser.js";
const { rescue, toCSV, reportText } = DataRescue;

const here = path.dirname(fileURLToPath(import.meta.url));
const raw = readFileSync(path.join(here, "catalog_raw.csv"), "utf8");
const pyClean = readFileSync(path.join(here, "out", "catalog_clean.csv"), "utf8").replace(/\r\n/g, "\n");
const pyReport = readFileSync(path.join(here, "out", "rescue_report.md"), "utf8");

const r = rescue(raw);
const jsClean = toCSV(r.clean);

let failures = 0;
function check(name, a, b) {
  const ok = a === b;
  if (!ok) failures++;
  console.log(`${ok ? "PASS" : "FAIL"}  ${name}`);
  if (!ok) {
    console.log("  js  :", JSON.stringify(a).slice(0, 900));
    console.log("  py  :", JSON.stringify(b).slice(0, 900));
  }
}

check("clean CSV identical to Python output", jsClean, pyClean);
check("input row count", String(r.inputRows), "16");
check("clean count", String(r.cleanCount), "11");
check("quarantine count", String(r.quarantineCount), "2");
check("quarantine reasons", r.quarantine.map(q => q.reason).join("\n"),
  'no SKU - cannot be keyed\nimpossible date "2024-13-40"');
check("fix counts identical", JSON.stringify(Object.fromEntries(Object.entries(r.fixes).sort())), JSON.stringify({
  "date normalized": 3,
  "duplicate SKU merged": 3,
  "email normalized": 5,
  "price normalized": 11,
  "price unparseable -> left empty": 1,
  "stock non-numeric -> left empty": 1
}));
check("flags identical", JSON.stringify(r.flags), JSON.stringify([
  { sku: "A-1005", field: "stock", value: "seven", reason: "not a number -> left empty" },
  { sku: "A-1006", field: "email", value: "Bob[at]acme.com", reason: "not a valid address" },
  { sku: "A-1008", field: "price", value: "N/A", reason: "unparseable" }
]));

const pyReportNorm = pyReport.replace(/'/g, '"');
check("report identical (quote style normalised)", reportText(r), pyReportNorm);

// edge cases
const merged = rescue("sku,name,price,updated,email,stock\nX-1,Thing,\"1,299.50\",1 Mar 2024,a@b.co,7\nX-1,Thing v2,99,2024-3-5,,");
// rule: the first occurrence wins; later rows only fill fields that are empty
check("duplicate merge keeps first, fills gaps only", merged.clean.length === 1 &&
  merged.clean[0].name === "Thing" && merged.clean[0].price === "1299.50" &&
  merged.clean[0].updated === "2024-03-01" && merged.clean[0].email === "a@b.co" &&
  merged.clean[0].stock === "7" && merged.fixes["duplicate SKU merged"] === 1, true);
check("no SKU quarantined", rescue("sku,price\n,5\n").quarantineCount, 1);
check("impossible date quarantined", rescue("sku,updated\nX-1,2024-13-40\n").quarantineCount, 1);
check("invalid email left empty", rescue("sku,updated,email\nX-1,2024-03-01,bob[at]b.co\n").clean[0].email, "");
check("MM/DD/YYYY read as US order", rescue("sku,updated\nX-1,03/02/2024\n").clean[0].updated, "2024-03-02");
check("empty input", rescue("").inputRows, 0);

console.log(failures === 0 ? "\nALL PASS" : `\n${failures} FAILURE(S)`);
process.exit(failures === 0 ? 0 : 1);
